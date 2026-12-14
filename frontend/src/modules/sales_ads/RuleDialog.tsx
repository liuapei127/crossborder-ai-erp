import { useState } from "react";
import { apiFetch } from "@/lib/api";
import { AccessibleModal, Button } from "@/components/ui/primitives";

const templates = {
  negative_keyword: "高耗零转化止损",
  decrease_budget: "低库存防断货控预算",
  increase_budget: "高投产放量",
  skip: "小样本保护",
};
type Action = keyof typeof templates;
interface Rule {
  id: string;
  name: string;
  action_type: Action;
  params: Record<string, number | string>;
}

export function RuleDialog({rule, currency, close, saved}: {
  rule?: Rule;
  currency: string;
  close: () => void;
  saved: () => void;
}) {
  const [action, setAction] = useState<Action>(rule?.action_type ?? "negative_keyword");
  const [name, setName] = useState(rule?.name ?? "");
  const [values, update] = useState<Record<string, string | number>>(rule?.params ?? {});
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const down = action === "decrease_budget";
  const negative = action === "negative_keyword";
  const skip = action === "skip";
  const code = String(values.currency ?? currency);
  const number = (key: string, fallback: number) => Number(values[key] ?? fallback);
  const clicks = number(skip ? "clicks_lt" : "min_clicks", 10);
  const spend = number("min_spend", 30);
  const acos = number(down ? "acos_gt" : "acos_lt", down ? 45 : 25);
  const days = number(down ? "cover_lt" : "cover_gte", down ? 7 : 14);
  const percent = number("percent", down ? 30 : 20);
  const orders = number("orders", 0);
  const utilization = action === "increase_budget" && values.utilization_gte != null
    ? "，利用率 ≥ " + values.utilization_gte + "%" : "";
  const condition = skip ? "点击少于 " + clicks + " 次时跳过"
    : negative ? "花费 ≥ " + code + " " + spend + "，点击 ≥ " + clicks + "，订单 = " + orders
    : "ACOS " + (down ? "> " : "< ") + acos + "%" + utilization + "，覆盖 " + (down ? "< " : "≥ ") + days +
      " 天，预算" + (down ? "下调 " : "上调 ") + percent + "%";

  async function submit() {
    if (saving || !name.trim()) return;
    setSaving(true);
    try {
      const params = negative ? {min_spend: spend, min_clicks: clicks, currency: code, orders}
        : skip ? {clicks_lt: clicks}
        : down ? {acos_gt: acos, cover_lt: days, percent} : {acos_lt: acos, cover_gte: days, percent};
      await apiFetch("/api/sales-ads/ads/rules" + (rule ? "/" + rule.id : ""), {
        method: rule ? "PATCH" : "POST",
        body: JSON.stringify({
          name: name.trim(), condition_text: condition, params: {...rule?.params, ...params},
          ...(!rule && {rule_code: "RULE-" + Date.now(), action_type: action, enabled: false}),
        }),
      });
      saved();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  function field(label: string, key: string, value: number, min=0, step=0.01, max?: number) {
    return <label><span>{label}</span><input type="number" required min={min} step={step} max={max}
      value={values[key] ?? value} onChange={e=>update({...values,[key]:e.target.value})}/></label>;
  }
  return <AccessibleModal title="自动化规则" onClose={close} footer={<>
    <Button variant="outline" onClick={close}>取消</Button>
    <Button type="submit" form="rule-editor" disabled={saving || !name.trim()}>保存规则</Button>
  </>}>
    <form id="rule-editor" className="grid gap-4" onSubmit={e=>{e.preventDefault();void submit()}}>
      <label><span>规则名称</span><input required maxLength={120} value={name} onChange={e=>setName(e.target.value)}/></label>
      <label><span>条件模板</span><select value={action} disabled={!!rule} onChange={e=>{setAction(e.target.value as Action);update({})}}>
        {Object.entries(templates).map(([key,title])=><option key={key} value={key}>{title}</option>)}
      </select></label>
      {negative ? <div className="d-fields">{field("最低花费 · "+code,"min_spend",spend)}
        {field("最少点击","min_clicks",clicks,10,1)}</div> : skip ? field("最少点击","clicks_lt",clicks,10,1)
        : <div className="d-fields">{field("ACOS 阈值（%）",down?"acos_gt":"acos_lt",acos,down?0:.01)}
          {field("可售覆盖天数",down?"cover_lt":"cover_gte",days)}
          {field("预算调整幅度（%）","percent",percent,.01,.01,99.99)}</div>}
      <p className="d-note">{condition}。规则供投放团队共用，新规则默认停用。启用后可试跑，投放变更需要人工审批。</p>
      {error&&<p role="alert">{error}</p>}
    </form>
  </AccessibleModal>;
}
