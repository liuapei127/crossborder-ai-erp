export const orderTypes = { normal: "普通订单", gift: "赠品", replacement: "补发" } as const;

export function validOrderPrice(kind: string, price: string, reason: string) {
  if (!/^\d{1,10}(?:\.\d{1,2})?$/.test(price)) return false;
  if (kind === "normal") return Number(price) > 0;
  return (kind === "gift" || kind === "replacement") && Number(price) === 0 &&
    reason.trim().length > 0 && Array.from(reason.trim()).length <= 255;
}

export interface Order {
  order_type: keyof typeof orderTypes;
  reason?: string;
  id: string;
  order_no: string;
  platform_order_no: string;
  order_date: string;
  store_code: string;
  pairing_skus?: { id: string; sku_code: string; title: string }[];
  currency: string;
  total_amount: number;
  status: string;
  review_status: string;
  frozen_reason?: string;
  msku_raw?: string;
  items: { id: string; sku_code: string; ordered_qty: number; shipped_qty: number; remaining_qty: number }[];
}

export const orderLabels: Record<string, string> = {
  cancel_pending: "取消退款中", paid: "已付款", partially_shipped: "部分发货", shipped: "已发货", delivered: "已妥投",
  unpaid: "未付款", mapping_exception: "待配对", frozen: "已冻结", cancelled: "已取消",
};

export const reviewLabels: Record<string, string> = {
  pending_verify: "待核实", reviewed: "已审核", frozen: "已冻结",
};

// A paid order awaiting manual verification is never in the dispatch queue.
export function orderStage(order: Order) {
  if (order.status === "cancelled") return "cancelled";
  if (order.status === "frozen" || order.review_status === "frozen") return "frozen";
  if (order.status === "mapping_exception") return "mapping";
  if (order.review_status === "pending_verify" && ["unpaid", "paid", "partially_shipped"].includes(order.status)) return "verify";
  if (order.status === "unpaid") return "unpaid";
  if (order.status === "shipped") return "shipped";
  if (order.status === "delivered") return "delivered";
  if (order.review_status === "reviewed" && ["paid", "partially_shipped"].includes(order.status)) return "dispatch";
  return "other";
}

export const queues = [
  { key: "all", label: "全部订单" },
  { key: "dispatch", label: "待发货" },
  { key: "verify", label: "待核实" },
  { key: "unpaid", label: "未收款" },
  { key: "frozen", label: "已冻结" },
  { key: "mapping", label: "待配对" },
] as const;
export type Queue = typeof queues[number]["key"] | "valid";

export function inQueue(order: Order, queue: Queue) {
  if (queue === "all") return true;
  const stage = orderStage(order);
  if (queue === "valid") return ["shipped", "delivered", "dispatch"].includes(stage);
  return stage === queue;
}

export function orderWeek(orders: Order[], currency: string) {
  const sample = orders.filter(order => order.currency === currency);
  const end = Math.max(...sample.map(order => Date.parse(order.order_date)));
  const days = Number.isFinite(end) ? Array.from({ length: 7 }, (_, i) => {
    const name = new Date(end - (6 - i) * 86400000).toISOString().slice(0, 10);
    const rows = sample.filter(order => order.order_date === name);
    const valid = rows.filter(order => inQueue(order, "valid"));
    const sales = valid.reduce((sum, order) => sum + order.total_amount, 0);
    const v = ["delivered", "shipped", "dispatch", "verify", "unpaid", "frozen"].map(stage =>
      rows.filter(order => orderStage(order) === stage).length);
    return { name, rows, sales, count: valid.length, v };
  }) : [];
  return { days, rows: days.flatMap(d => d.rows), range: days.length ? days[0].name + " 至 " + days[6].name : "" };
}
