import { useState } from "react";
import { KeyRound, ShieldAlert, UserCheck } from "lucide-react";
import { apiFetch, type DemoUser, type UserProfile } from "@/lib/api";
import { AccessibleModal, Badge, Button, erpInputClass } from "@/components/ui/primitives";

export function AuthModal({
  open,
  onClose,
  users,
  currentUserId,
  onLoggedIn,
  loginRequired = false,
}: {
  open: boolean;
  onClose: () => void;
  users: DemoUser[];
  currentUserId: string;
  onLoggedIn: (profile: UserProfile) => void;
  loginRequired?: boolean;
}) {
  const current = users.find((u) => u.id === currentUserId);
  const [username, setUsername] = useState(current?.username || "");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  if (!open) return null;

  async function submitLogin(targetUsername?: string, targetPassword?: string) {
    const u = (targetUsername ?? username).trim();
    const p = targetPassword ?? password;
    if (!u || !p) {
      setErr("请输入账号与密码");
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      const profile = await apiFetch<UserProfile>("/api/system/auth/login", {
        method: "POST",
        body: JSON.stringify({ username: u, password: p }),
      });
      onLoggedIn(profile);
      onClose();
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <AccessibleModal
      title="Aether ERP · 员工登录"
      dismissible={!loginRequired}
      subtitle="默认演示密码均为 123456；停用账号登录将触发 403 拦截并写入审计日志"
      onClose={onClose}
      maxWidth="max-w-3xl"
    >
      <div className="space-y-4">
        {err && (
          <div role="alert" className="flex items-start gap-2 rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800">
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-rose-600" />
            <span>{err}</span>
          </div>
        )}

        <form
          onSubmit={(e) => {
            e.preventDefault();
            void submitLogin();
          }}
          className="grid gap-3 rounded-xl border border-slate-200 bg-slate-50/70 p-4 sm:grid-cols-[1fr_1fr_auto]"
        >
          <label className="space-y-1 text-xs font-medium text-slate-700">
            <span>登录账号 (username)</span>
            <input
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="如 admin / boss / pm_chen / us_ops"
              className={erpInputClass}
            />
          </label>
          <label className="space-y-1 text-xs font-medium text-slate-700">
            <span>登录密码</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="默认 123456"
              className={erpInputClass}
            />
          </label>
          <div className="flex items-end">
            <Button type="submit" disabled={busy} className="w-full sm:w-auto">
              <KeyRound className="h-3.5 w-3.5" />
              {busy ? "验证中…" : "验证登录"}
            </Button>
          </div>
        </form>

        <div>
          <div className="mb-2 text-xs font-semibold text-[#64748B]">点击下方 {users.length} 大演示岗位卡片可一键切换登录：</div>
          <div className="grid gap-2.5 sm:grid-cols-2">
            {users.map((u) => {
              const active = u.id === currentUserId;
              const disabled = u.status === "disabled";
              return (
                <div
                  key={u.id}
                  className={`flex flex-col justify-between rounded-xl border p-3 text-xs transition ${
                    active
                      ? "border-indigo-300 bg-indigo-50/60"
                      : disabled
                        ? "border-rose-200 bg-rose-50/40"
                        : "border-slate-200 bg-white hover:border-indigo-200"
                  }`}
                >
                  <div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-bold text-[#171826]">{u.display_name}</span>
                      <div className="flex items-center gap-1">
                        <Badge tone={disabled ? "rose" : active ? "indigo" : "slate"}>
                          {disabled ? "已停用" : active ? "当前登录" : u.username}
                        </Badge>
                      </div>
                    </div>
                    <div className="mt-1.5 flex flex-wrap gap-1.5 text-[11px] text-[#64748B]">
                      <span>店铺: {u.allowed_store_ids || "无"}</span>
                      <span>·</span>
                      <span>仓库: {u.allowed_warehouse_ids || "无"}</span>
                    </div>
                    {u.sop_hint && <p className="mt-1.5 text-[11px] text-slate-500">{u.sop_hint}</p>}
                  </div>
                  <div className="mt-3 flex items-center justify-between border-t border-slate-100 pt-2">
                    <span className="text-[11px] text-[#64748B]">
                      {u.can_view_cost ? "含成本权限" : u.can_view_money === false ? "纯实物无金额" : "脱敏成本"}
                    </span>
                    <Button
                      size="sm"
                      variant={active ? "outline" : "primary"}
                      disabled={busy}
                      onClick={() => {
                        setUsername(u.username);
                        void submitLogin(u.username, "123456");
                      }}
                    >
                      <UserCheck className="h-3.5 w-3.5" />
                      {disabled ? "测试停用拦截" : active ? "重新登录" : `以 ${u.username} 登录`}
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </AccessibleModal>
  );
}
