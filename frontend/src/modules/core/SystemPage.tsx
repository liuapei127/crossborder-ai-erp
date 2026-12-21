import { ResponsiveTable } from "@/components/ui/ResponsiveTable";
import { DataState, Head } from "@/components/ui/Workspace";
import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, RefreshCw, Search, UserCog } from "lucide-react";
import {
  apiFetch,
  type AuditLogItem,
  type DeepLinkTarget,
  type DemoUser,
  type NavModuleKey,
  type RolePermissionItem,
} from "@/lib/api";
import {
  AccessibleModal,
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CopyCode,
  CsvExportButton,
  SubTabs,
  erpInputClass,
  erpSelectClass,
} from "@/components/ui/primitives";

const ALL_MODULES: { key: NavModuleKey; label: string }[] = [
  { key: "dashboard", label: "经营驾驶舱" },
  { key: "catalog", label: "商品中心" },
  { key: "procurement", label: "采购供应链" },
  { key: "sales", label: "销售中心" },
  { key: "inventory", label: "库存仓储" },
  { key: "logistics", label: "物流履约" },
  { key: "ads", label: "广告中心" },
  { key: "finance", label: "财务中心" },
  { key: "rma", label: "售后中心" },
  { key: "ai_workbench", label: "AI 工作台" },
  { key: "system", label: "系统管理" },
];

const ALL_ACTIONS: { key: string; label: string }[] = [
  { key: "final", label: "终审拍板 (final)" },
  { key: "download", label: "报表导出 (download)" },
  { key: "ops", label: "订单客服作业 (ops)" },
  { key: "listing", label: "Listing 编辑 (listing)" },
  { key: "ads", label: "广告投放操作 (ads)" },
  { key: "purchase", label: "采购建单核价 (purchase)" },
  { key: "stock", label: "出入库盘点 (stock)" },
  { key: "refund", label: "财务记账退款 (refund)" },
  { key: "coordinate", label: "产品协同结案 (coordinate)" },
];

export function SystemPage({
  userVersion,
  deepLink,
  onPermissionsChanged,
}: {
  userVersion: number;
  deepLink?: DeepLinkTarget | null;
  onPermissionsChanged: () => void;
}) {
  const [tab, setTab] = useState<"users" | "roles" | "audit" | "scope" | "rules">("users");
  useEffect(() => {
    if (deepLink?.module !== "system") return;
    if (deepLink.tab === "roles" || deepLink.refId?.startsWith("RBAC-")) setTab("roles");
    else if (deepLink.tab === "users") setTab("users");
    else if (deepLink.tab === "scope") {
      chooseScope(deepLink.refId ?? "");
      setTab("scope");
    } else if (deepLink.tab === "audit") {
      setPrefixFilter("");
      setResultFilter("");
      setQ(deepLink.refId ?? "");
      setTab("audit");
    }
  }, [deepLink]);
  const [users, setUsers] = useState<DemoUser[]>([]);
  const [roles, setRoles] = useState<RolePermissionItem[]>([]);
  const [logs, setLogs] = useState<AuditLogItem[]>([]);
  const [q, setQ] = useState("");
  const [resultFilter, setResultFilter] = useState("");
  const [prefixFilter, setPrefixFilter] = useState("");
  const [ready, setReady] = useState(false);
  const [loading, setLoading] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const [editingUser, setEditingUser] = useState<DemoUser | null>(null);
  const [creatingUser, setCreatingUser] = useState(false);
  const [userForm, setUserForm] = useState({
    username: "",
    display_name: "",
    role: "operator",
    allowed_store_ids: "store-amz-us",
    allowed_warehouse_ids: "wh-sz-cn,wh-fba-us",
    status: "active" as "active" | "disabled",
  });

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const logQuery = new URLSearchParams({ limit: "80" });
      if (q.trim()) logQuery.set("q", q.trim());
      if (resultFilter) logQuery.set("result", resultFilter);
      if (prefixFilter) logQuery.set("action_prefix", prefixFilter);

      const [uRes, rRes, lRes] = await Promise.all([
        apiFetch<{ items: DemoUser[] }>("/api/system/users"),
        apiFetch<{ items: RolePermissionItem[] }>("/api/system/roles"),
        apiFetch<{ items: AuditLogItem[] }>(`/api/system/audit-logs?${logQuery.toString()}`),
      ]);
      setUsers(uRes.items);
      setRoles(rRes.items);
      setLogs(lRes.items);
      setReady(true);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [q, resultFilter, prefixFilter]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, userVersion]);

  async function saveEmployee() {
    setErr(null);
    setNotice(null);
    try {
      if (creatingUser) {
        await apiFetch("/api/system/users", {
          method: "POST",
          body: JSON.stringify(userForm),
        });
        setNotice(`已创建员工账号 ${userForm.username}`);
      } else if (editingUser) {
        await apiFetch(`/api/system/users/${editingUser.id}`, {
          method: "PATCH",
          body: JSON.stringify({
            display_name: userForm.display_name,
            role: userForm.role,
            status: userForm.status,
            allowed_store_ids: userForm.allowed_store_ids,
            allowed_warehouse_ids: userForm.allowed_warehouse_ids,
          }),
        });
        setNotice(`已更新员工 ${userForm.display_name} 的岗位与数据范围`);
      }
      setCreatingUser(false);
      setEditingUser(null);
      onPermissionsChanged();
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function quickToggleStatus(u: DemoUser) {
    setErr(null);
    setNotice(null);
    try {
      const nextStatus = u.status === "disabled" ? "active" : "disabled";
      await apiFetch(`/api/system/users/${u.id}`, {
        method: "PATCH",
        body: JSON.stringify({ status: nextStatus }),
      });
      setNotice(`账号 ${u.username} 已${nextStatus === "disabled" ? "停用" : "恢复启用"}`);
      onPermissionsChanged();
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  async function saveRole(r: RolePermissionItem) {
    setErr(null);
    setNotice(null);
    try {
      await apiFetch(`/api/system/roles/${r.role}`, {
        method: "PUT",
        body: JSON.stringify(r.role === "admin" ? { home_module: r.home_module } : {
          allowed_modules: r.allowed_modules,
          allowed_actions: r.allowed_actions,
          home_module: r.home_module,
          sop_hint: r.sop_hint,
        }),
      });
      setNotice(r.role === "admin" ? "管理员首页已保存，权限保持不变" : `已保存岗位「${r.title} (${r.role})」权限矩阵，对应账号重登或刷新后立即生效`);
      onPermissionsChanged();
      await loadAll();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  function updateLocalRole(roleKey: string, patch: Partial<RolePermissionItem>) {
    setRoles((prev) => prev.map((r) => (r.role === roleKey ? { ...r, ...patch } : r)));
  }

  const [resetUser,setResetUser]=useState<DemoUser|null>(null);
  const [password,setPassword]=useState("");
  const passwordLength = Array.from(password.trim()).length;
  const passwordValid = passwordLength >= 6 && passwordLength <= 128;
  async function resetPassword(){
    if(!resetUser||!passwordValid)return;
    try{
      await apiFetch("/api/system/users/"+resetUser.id,{method:"PATCH",body:JSON.stringify({password: password.trim()})});
      setNotice("已更新 "+resetUser.username+" 的演示登录密码");
      setResetUser(null);setPassword("");await loadAll();
    }catch(e){setErr(e instanceof Error?e.message:String(e))}
  }
  const [roleKey,setRoleKey]=useState("");
  const [scopeUser,chooseScope]=useState("");
  const scoped=users.find(u=>u.id===scopeUser)??users.find(u=>u.role!=="admin");
  const activeRole=roles.find(r=>r.role===roleKey)??roles.find(r=>r.role!=="admin")??roles[0];
  if (!ready) return <DataState title="系统管理" loading={loading} error={err} retry={loadAll}/>;
  return (
    <div className="v214 system">
      {loading && <div className="workspace-refresh" role="status">正在更新系统管理…</div>}
      <Head title="系统管理" sub="组织、授权与审计 · 本地演示"/>
      {resetUser&&<AccessibleModal title={"重置密码 · "+resetUser.display_name} onClose={()=>{setResetUser(null);setPassword("")}}
        footer={<><Button variant="outline" onClick={()=>{setResetUser(null);setPassword("")}}>取消</Button>
        <Button disabled={!passwordValid} onClick={()=>void resetPassword()}>确认保存</Button></>}>
        <label className="mt-4"><span>演示密码（去掉首尾空格后 6 至 128 个字符）</span>
        <input className={erpInputClass} type="password" autoComplete="new-password" placeholder="新密码" value={password} onChange={e=>setPassword(e.target.value)} aria-invalid={!!password && !passwordValid}/></label>
        {password && !passwordValid && <p role="status" className="text-rose-700">{passwordLength > 128 ? "密码超过 128 个字符，请缩短后再保存。" : "请至少输入 6 个有效字符。"}</p>}
        {err&&<p role="alert">{err}</p>}
      </AccessibleModal>}
      <SubTabs
        active={tab}
        onChange={setTab}
        tabs={[
          {key:"users",label:"员工账号管理"},{key:"roles",label:"角色与菜单权限"},
          {key:"scope",label:"数据范围与店铺授权"},{key:"rules",label:"审批流与业务规则"},
          {key:"audit",label:"全局审计日志"},
        ]}
      />

      {err && <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs text-rose-800">{err}</div>}
      {notice && (
        <div className="flex items-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-xs text-emerald-800">
          <CheckCircle2 className="h-4 w-4 shrink-0" />
          <span>{notice}</span>
        </div>
      )}

      {tab==="users"&&<Card>
        <CardHeader className="flex items-center justify-between">
          <div>员工账号 · {users.length} 人<p className="text-xs">演示配置保存在本地数据库，权限范围在切换账号后重新加载。</p></div>
            <Button
              size="sm"
              onClick={() => {
                setUserForm({
                  username: "",
                  display_name: "",
                  role: "operator",
                  allowed_store_ids: "store-amz-us",
                  allowed_warehouse_ids: "wh-sz-cn,wh-fba-us",
                  status: "active",
                });
                setCreatingUser(true);
              }}
            >
              新增演示员工
            </Button>
        </CardHeader>
        <CardContent>
          <ResponsiveTable className="min-w-[720px]">
            <thead><tr>{["员工","账号","岗位","数据范围","状态","账号操作"].map(x=><th key={x}>{x}</th>)}</tr></thead>
            <tbody>{users.map(u=><tr key={u.id} className={u.id === deepLink?.refId ? "bg-indigo-50" : ""}>
              <td>{u.display_name.split("·")[0]}</td><td>{u.username}</td><td>{u.job_title||u.role}</td>
              <td>{u.role==="warehouse"?u.allowed_warehouse_ids.replace("wh-sz-cn","SZ-CN"):u.allowed_store_ids==="*"?"全店铺":u.allowed_store_ids.replaceAll("store-amz-","AMZ-").toUpperCase()||"无"}</td>
              <td><Badge tone={u.status==="disabled"?"rose":"emerald"}>{u.status==="disabled"?"停用":"正常"}</Badge></td>
              <td><Button size="sm" disabled={u.id==="u-admin"} variant="outline" onClick={()=>void quickToggleStatus(u)}>{u.status==="disabled"?"启用":"停用"}</Button>
              <Button size="sm" variant="outline" onClick={()=>setResetUser(u)}>重置密码</Button></td>
            </tr>)}</tbody>
          </ResponsiveTable>
        </CardContent>
      </Card>}
      {tab==="rules"&&<Card>
        <CardHeader>订单规则、业务配置与审批路线<p className="text-xs">审批分工取自当前角色授权。更改权限请前往「角色与菜单权限」。</p></CardHeader>
        <CardContent>
          <ResponsiveTable className="min-w-[620px]"><thead><tr><th>业务</th><th>发起岗位</th><th>复核或执行岗位</th><th>生效条件</th></tr></thead>
          <tbody>{[["采购订单","purchase","final","审批通过后方可收货"],["请款与付款","final","refund","终审后由财务登记水单，审批与付款分离"],["广告变更","ads","final","草稿经终审生效"],["售后退款","ops","refund","核对原收、已退与在审占额"]].map(([name,first,last,note])=>
            <tr key={name}><td>{name}</td>{[first,last].map(k=><td key={k}>{roles.filter(r=>r.allowed_actions.includes(k)).map(r=>r.title).join(" / ")||"未授权"}</td>)}<td>{note}</td></tr>)}</tbody></ResponsiveTable>
        </CardContent>
      </Card>}
      {tab==="scope" && (
        <Card>
          <div className="d-head"><div><h3>员工数据范围</h3><p>仅可在授权范围内选择店铺和仓库。提交后写入审计日志。</p></div>
          {scoped&&scoped.role!=="admin"&&<Button onClick={()=>{const u=scoped;
                            setEditingUser(u);
                            setUserForm({
                              username: u.username,
                              display_name: u.display_name,
                              role: u.role,
                              allowed_store_ids: u.allowed_store_ids,
                              allowed_warehouse_ids: u.allowed_warehouse_ids,
                              status: u.status || "active",
                            });
          }}>编辑授权范围</Button>}</div>
          <label>员工　<select value={scoped?.id||""} onChange={e=>chooseScope(e.target.value)}>{users.map(u=><option key={u.id} value={u.id}>{u.display_name} · {u.username}</option>)}</select></label>
          {scoped&&<div className="my-4 grid gap-4">{[["授权店铺",scoped.allowed_store_ids,["store-amz-us","store-amz-uk"]],["授权仓库",scoped.allowed_warehouse_ids,["wh-sz-cn","wh-fba-us","wh-fba-uk"]]].map(([name,value,ids])=>
            <div key={String(name)}><b>{name}</b><div className="mt-2 flex flex-wrap gap-3">{(ids as string[]).map(id=><label key={id} className="rounded-lg border border-slate-200 px-3 py-2"><input type="checkbox" disabled checked={value==="*"||String(value).split(",").includes(id)}/> {id.toUpperCase().replace(/^(WH|STORE)-/,"")}</label>)}</div></div>)}</div>}
          <CardHeader className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <UserCog className="h-4 w-4 text-indigo-600" />
              <span className="text-sm font-semibold text-[#171826]">员工账号与店铺/仓库授权范围</span>
            </div>
            <span className="text-xs text-[#64748B]">修改店铺或仓库范围后立即写入审计日志并实时过滤 API 与 AI 工具</span>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[820px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">账号 / 姓名</th>
                  <th className="px-4 py-2.5">岗位角色</th>
                  <th className="px-4 py-2.5">授权店铺 (Store Scope)</th>
                  <th className="px-4 py-2.5">授权仓库 (Warehouse Scope)</th>
                  <th className="px-4 py-2.5">敏感字段权限</th>
                  <th className="px-4 py-2.5">状态</th>
                  <th className="px-4 py-2.5 text-right">操作</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {users.map((u) => (
                  <tr key={u.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-3">
                      <div className="font-semibold text-[#171826]">{u.display_name}</div>
                      <div className="font-mono text-[11px] text-[#64748B]">{u.username}</div>
                    </td>
                    <td className="px-4 py-3">
                      <Badge tone="indigo">{u.role}</Badge>
                      <div className="mt-1 text-[11px] text-[#64748B]">首页: {u.home_module || "dashboard"}</div>
                    </td>
                    <td className="px-4 py-3 font-mono text-slate-700">{u.allowed_store_ids || "无"}</td>
                    <td className="px-4 py-3 font-mono text-slate-700">{u.allowed_warehouse_ids || "无"}</td>
                    <td className="px-4 py-3">
                      {u.can_view_cost ? (
                        <Badge tone="emerald">可见成本与金额</Badge>
                      ) : u.can_view_money === false ? (
                        <Badge tone="amber">零金额纯实物</Badge>
                      ) : (
                        <Badge tone="sky">可见售价 · 脱敏成本</Badge>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <Badge tone={u.status === "disabled" ? "rose" : "emerald"}>
                        {u.status === "disabled" ? "已停用" : "启用中"}
                      </Badge>
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => {
                            setEditingUser(u);
                            setUserForm({
                              username: u.username,
                              display_name: u.display_name,
                              role: u.role,
                              allowed_store_ids: u.allowed_store_ids,
                              allowed_warehouse_ids: u.allowed_warehouse_ids,
                              status: u.status || "active",
                            });
                          }}
                        >
                          编辑授权
                        </Button>
                        {u.id !== "u-admin" && (
                          <Button
                            size="sm"
                            variant={u.status === "disabled" ? "primary" : "ghost"}
                            onClick={() => void quickToggleStatus(u)}
                          >
                            {u.status === "disabled" ? "启用" : "停用"}
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card>
      )}

      {tab === "roles" && (
        <div className="space-y-3">
          {roles.filter(r=>r===activeRole).map((r) => {
            const isAdmin = r.role === "admin";
            return (
              <Card key={r.role}>
                <CardHeader className="flex flex-wrap items-center justify-between gap-2">
                  <div><h3>发布角色权限</h3><p className="text-xs">系统管理员权限锁定。发布后重新切换账号加载授权。</p></div>
                  <div className="flex items-center gap-2">
                    <label className="flex items-center gap-1.5 text-xs text-[#64748B]">
                      默认着陆模块:
                      <select
                        aria-label={`${r.title}默认首页`}
                        value={r.home_module}
                        onChange={(e) => updateLocalRole(r.role, { home_module: e.target.value as NavModuleKey })}
                        className={erpSelectClass}
                      >
                        {ALL_MODULES.filter((m) => r.allowed_modules.includes(m.key)).map((m) => (
                          <option key={m.key} value={m.key}>
                            {m.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    <Button size="sm" onClick={() => void saveRole(r)}>
                      {isAdmin ? "保存管理员首页" : "保存角色权限"}
                    </Button>
                  </div>
                </CardHeader>
                <CardContent className="space-y-3 text-xs">
                  <label>选择岗位　<select value={r.role} onChange={e=>setRoleKey(e.target.value)}>{roles.map(item=><option key={item.role} value={item.role}>{item.title} · {item.role}</option>)}</select></label>
                  <div>
                    <div className="mt-5 mb-2 font-semibold">一级菜单</div>
                    <div className="flex flex-wrap gap-2">
                      {ALL_MODULES.map((m) => {
                        const checked = r.allowed_modules.includes(m.key);
                        return (
                          <label
                            key={m.key}
                            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 cursor-pointer ${
                              checked ? "border-indigo-200 bg-indigo-50 text-indigo-700 font-medium" : "border-slate-200 bg-white text-slate-600"
                            }`}
                          >
                            <input
                              type="checkbox"
                              disabled={isAdmin}
                              checked={checked}
                              onChange={(e) => {
                                const next = e.target.checked
                                  ? [...r.allowed_modules, m.key]
                                  : r.allowed_modules.filter((x) => x !== m.key);
                                updateLocalRole(r.role, { allowed_modules: next });
                              }}
                            />
                            {m.label}
                          </label>
                        );
                      })}
                    </div>
                  </div>
                  <div>
                    <div className="mb-1.5 font-semibold text-[#64748B]">可执行关键动作 (allowed_actions)：</div>
                    <div className="flex flex-wrap gap-2">
                      {ALL_ACTIONS.map((a) => {
                        const checked = r.allowed_actions.includes(a.key);
                        return (
                          <label
                            key={a.key}
                            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 cursor-pointer ${
                              checked ? "border-emerald-200 bg-emerald-50 text-emerald-700 font-medium" : "border-slate-200 bg-white text-slate-600"
                            }`}
                          >
                            <input
                              type="checkbox"
                              disabled={isAdmin}
                              checked={checked}
                              onChange={(e) => {
                                const next = e.target.checked
                                  ? [...r.allowed_actions, a.key]
                                  : r.allowed_actions.filter((x) => x !== a.key);
                                updateLocalRole(r.role, { allowed_actions: next });
                              }}
                            />
                            {a.label}
                          </label>
                        );
                      })}
                    </div>
                  </div>
                  <label className="block space-y-1">
                    <span className="font-semibold text-[#64748B]">岗位作业 SOP 提示：</span>
                    <input
                      value={r.sop_hint}
                      onChange={(e) => updateLocalRole(r.role, { sop_hint: e.target.value })}
                      className={erpInputClass}
                    />
                  </label>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}
      {tab==="audit"&&(<Card>
        <div className="d-head"><div><h3>全局审计日志</h3><p>会话、关键业务操作和审批记录 · 按当前授权范围过滤。</p></div><div className="flex gap-2">
          <CsvExportButton
            filename="system_audit_logs.csv"
            headers={["时间", "操作人", "角色", "动作", "资源类型", "资源ID", "结果", "详情"]}
            rows={logs.map((l) => [
              l.created_at,
              l.actor_name,
              l.actor_role,
              l.action,
              l.resource_type,
              l.resource_id,
              l.result,
              l.detail,
            ])}
            label="导出审计 CSV"
          />
          <Button variant="outline" size="sm" onClick={() => void loadAll()} disabled={loading}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            刷新
          </Button>
        </div></div>
        <CardHeader className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <select
                value={prefixFilter}
                onChange={(e) => setPrefixFilter(e.target.value)}
                className={erpSelectClass}
                aria-label="动作域筛选"
              >
                <option value="">全部动作域</option>
                <option value="system.">系统与登录 (system.)</option>
                <option value="ai.">AI 场景与越权 (ai.)</option>
                <option value="catalog.">商品与报价 (catalog.)</option>
                <option value="sales.">销售订单 (sales.)</option>
                <option value="ads.">广告治理 (ads.)</option>
                <option value="inventory.">库存与物流 (inventory.)</option>
                <option value="finance.">财务结算请款 (finance.)</option>
                <option value="rma.">售后退货退款 (rma.)</option>
              </select>
              <select
                value={resultFilter}
                onChange={(e) => setResultFilter(e.target.value)}
                className={erpSelectClass}
                aria-label="执行结果筛选"
              >
                <option value="">全部结果</option>
                <option value="success">成功 (success)</option>
                <option value="denied">越权拒绝 (denied)</option>
              </select>
              <div className="flex items-center gap-1">
                <input
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && void loadAll()}
                  placeholder="搜索单号、动作或员工..."
                  className={`${erpInputClass} w-48`}
                />
                <Button size="sm" variant="outline" onClick={() => void loadAll()}>
                  <Search className="h-3.5 w-3.5" />
                </Button>
              </div>
            </div>
          </CardHeader>
          <CardContent className="overflow-x-auto p-0">
            <ResponsiveTable className="w-full min-w-[820px] text-left text-xs">
              <thead className="bg-slate-50 text-[#64748B]">
                <tr>
                  <th className="px-4 py-2.5">时间</th>
                  <th className="px-4 py-2.5">操作人 / 岗位</th>
                  <th className="px-4 py-2.5">动作</th>
                  <th className="px-4 py-2.5">对象 ID</th>
                  <th className="px-4 py-2.5">结果</th>
                  <th className="px-4 py-2.5">详情 / Trace</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {logs.map((l) => (
                  <tr key={l.id} className="hover:bg-slate-50/70">
                    <td className="px-4 py-2.5 whitespace-nowrap text-[#64748B] tabular-nums">
                      {l.created_at.replace("T", " ").slice(0, 19)}
                    </td>
                    <td className="px-4 py-2.5">
                      <span className="font-medium text-[#171826]">{l.actor_name}</span>
                      {l.actor_role && <span className="ml-1.5 text-[11px] text-[#64748B]">({l.actor_role})</span>}
                    </td>
                    <td className="px-4 py-2.5 font-mono text-indigo-700">{l.action}</td>
                    <td className="px-4 py-2.5">
                      <CopyCode text={l.resource_id} />
                    </td>
                    <td className="px-4 py-2.5">
                      <Badge tone={l.result === "denied" ? "rose" : "emerald"}>{l.result}</Badge>
                    </td>
                    <td className="px-4 py-2.5 text-[#64748B]">
                      {l.detail || "—"}
                      {l.trace_id && <span className="ml-2 font-mono text-[11px] text-slate-400">Trace:{l.trace_id}</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </ResponsiveTable>
          </CardContent>
        </Card>
      )}

      {(editingUser || creatingUser) && (
        <AccessibleModal footer={<>
<Button
                variant="outline"
                onClick={() => {
                  setEditingUser(null);
                  setCreatingUser(false);
                }}
              >
                取消
              </Button>
              <Button onClick={() => void saveEmployee()}>保存授权变更</Button>
          </>}
          title={creatingUser ? "新增演示员工" : `编辑员工授权 · ${editingUser?.display_name}`}
          subtitle="店铺范围填 * 或逗号分隔 store-amz-us,store-amz-uk；仓库范围填 * 或 wh-sz-cn,wh-fba-us,wh-fba-uk"
          onClose={() => {
            setEditingUser(null);
            setCreatingUser(false);
          }}
        >
          <div className="space-y-3 text-xs">
            {creatingUser && (
              <label className="block space-y-1">
                <span className="font-medium text-slate-700">登录名 (username)</span>
                <input
                  value={userForm.username}
                  onChange={(e) => setUserForm({ ...userForm, username: e.target.value })}
                  placeholder="如 uk_ops"
                  className={erpInputClass}
                />
              </label>
            )}
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">显示名称</span>
              <input
                value={userForm.display_name}
                onChange={(e) => setUserForm({ ...userForm, display_name: e.target.value })}
                placeholder="如 周琳 · 英国站运营"
                className={erpInputClass}
              />
            </label>
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="block space-y-1">
                <span className="font-medium text-slate-700">岗位角色</span>
                <select
                  value={userForm.role}
                  disabled={editingUser?.id === "u-admin"}
                  onChange={(e) => setUserForm({ ...userForm, role: e.target.value })}
                  className={`${erpSelectClass} w-full`}
                >
                  {roles.map((r) => (
                    <option key={r.role} value={r.role}>
                      {r.title} ({r.role})
                    </option>
                  ))}
                </select>
              </label>
              <label className="block space-y-1">
                <span className="font-medium text-slate-700">账号状态</span>
                <select
                  value={userForm.status}
                  disabled={editingUser?.id === "u-admin"}
                  onChange={(e) => setUserForm({ ...userForm, status: e.target.value as "active" | "disabled" })}
                  className={`${erpSelectClass} w-full`}
                >
                  <option value="active">启用 (active)</option>
                  <option value="disabled">停用 (disabled)</option>
                </select>
              </label>
            </div>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">授权店铺 IDs (逗号分隔或 *)</span>
              <input
                value={userForm.allowed_store_ids}
                onChange={(e) => setUserForm({ ...userForm, allowed_store_ids: e.target.value })}
                placeholder="store-amz-us,store-amz-uk 或 *"
                className={erpInputClass}
              />
              <div className="flex gap-1.5 pt-1">
                {["*", "store-amz-us", "store-amz-uk", "store-amz-us,store-amz-uk"].map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    onClick={() => setUserForm({ ...userForm, allowed_store_ids: preset })}
                    className="rounded border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] text-slate-600 hover:border-indigo-300 cursor-pointer"
                  >
                    {preset}
                  </button>
                ))}
              </div>
            </label>
            <label className="block space-y-1">
              <span className="font-medium text-slate-700">授权仓库 IDs (逗号分隔或 *)</span>
              <input
                value={userForm.allowed_warehouse_ids}
                onChange={(e) => setUserForm({ ...userForm, allowed_warehouse_ids: e.target.value })}
                placeholder="wh-sz-cn,wh-fba-us,wh-fba-uk 或 *"
                className={erpInputClass}
              />
              <div className="flex flex-wrap gap-1.5 pt-1">
                {["*", "wh-sz-cn", "wh-sz-cn,wh-fba-us", "wh-sz-cn,wh-fba-us,wh-fba-uk"].map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    onClick={() => setUserForm({ ...userForm, allowed_warehouse_ids: preset })}
                    className="rounded border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] text-slate-600 hover:border-indigo-300 cursor-pointer"
                  >
                    {preset}
                  </button>
                ))}
              </div>
            </label>
            </div>
        </AccessibleModal>
      )}
    </div>
  );
}
