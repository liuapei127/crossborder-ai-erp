import type { UserProfile } from "@/lib/api";

const sources = [
  { id: "wh-sz-cn", name: "深圳仓" },
  { id: "wh-fba-us", name: "美西 FBA" },
  { id: "wh-fba-uk", name: "英国 FBA" },
];
const targets = [
  { id: "wh-fba-us", name: "美西 FBA", store: "store-amz-us", site: "US" },
  { id: "wh-fba-uk", name: "英国 FBA", store: "store-amz-uk", site: "UK" },
];

export function transferRoutes(profile?: UserProfile | null) {
  const allowed = (scope: string[] | undefined, id: string) =>
    profile?.role === "admin" || scope?.includes("*") || scope?.includes(id);
  return sources.filter(s => allowed(profile?.allowed_warehouse_ids, s.id)).flatMap(source =>
    targets.filter(t => t.id !== source.id && allowed(profile?.allowed_store_ids, t.store)).map(target => {
      const domestic = source.id === "wh-sz-cn";
      return {
        from_warehouse_id: source.id,
        to_warehouse_id: target.id,
        store_id: target.store,
        channel_code: (domestic ? "SEA-" : "FBA-") + target.site,
        label: (domestic ? "国内头程" : "海外仓调拨") + " · " + source.name + " → " + target.name,
      };
    })
  );
}

export function validPlanQuantity(value: string) {
  return /^\d+$/.test(value) && Number(value) > 0 && Number(value) <= 2147483647;
}
