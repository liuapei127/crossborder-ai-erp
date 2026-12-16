"""Scoped snapshots, reproducible evidence and safety checks, shared by graph and confirmation."""
import json
import re
from collections import defaultdict
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import select

from app.domains.catalog.listing_optimization.facts import digest
from app.domains.catalog.service import CatalogScope, market_of
from app.domains.procurement.packing import rules
from app.models.entities import Listing, SKU, SupplierQuote

from .extract import COLUMNS, EDITABLE, LABELS, MATERIALS, UNITS, extract, parse

SOURCES = {"master": "主档记录", "measurement": "实测待复核", "supplier": "供应商待核",
           "packaging": "包装资料待核", "listing": "文案线索", "quote": "默认供方已选报价"}
LINKS = ["03 · 用最新实测尺寸、材质重新诊断各站文案",
         "02 · 核实供方 MOQ、订货倍数与装箱要求，重新评估报价",
         "12 · 复算包装倍数、箱数、体积和计费重量，不自动调整采购"]


def authorize(user):
    user.require_module_access("catalog")
    if not user.can_view_money:
        raise PermissionError("无商品金额查看权")


def snapshot(db, user, code, store=None, lock=False):
    authorize(user)
    if store is not None:
        user.require_store_access(store)
    scope = CatalogScope(db, user)
    if store is not None and store not in scope.stores:
        raise PermissionError("未找到授权店铺")
    query = select(SKU).where(SKU.sku_code == code).execution_options(populate_existing=True)
    sku = db.scalar(query.with_for_update() if lock else query)
    if not sku or sku.sku_code != code:
        raise HTTPException(404, "未找到对应的内部 SKU")
    scope.require_sku(sku)
    if sku.status == "archived":
        raise HTTPException(409, "商品已归档，不能复核采纳")
    q = select(Listing).where(Listing.sku_id == sku.id, Listing.store_id.in_(scope.stores))
    if store:
        q = q.where(Listing.store_id == store)
    q = q.order_by(Listing.id).execution_options(populate_existing=True)
    rows = list(db.scalars(q.with_for_update() if lock else q))
    if store and not rows and not (scope._draft_visible(sku) and
                                   json.loads(sku.attributes_json)["draft_store_id"] == store):
        raise PermissionError("商品未关联所选授权店铺")
    item = scope.sku_item(sku)
    markets = {market_of(scope.stores[store])} if store else scope.markets
    item["sites"] = {m: item["visible_compliance"].get(m) for m in sorted(markets)}
    item["listings"] = [dict(id=r.id, store=r.store_id, msku=r.msku, asin=r.asin,
                             version=r.version_label, status=r.listing_status,
                             title=r.title, points=r.bullet_points or "") for r in rows]
    item["packs_visible"] = user.can_access_module("procurement") and not item["cost_masked"]
    item["multiple"] = (rules(sku).get(sku.default_supplier_id or "*", {}).get("multiple")
                        if item["packs_visible"] else None)
    item["terms"] = []
    if item["packs_visible"]:
        quoted = select(SupplierQuote).where(
            SupplierQuote.sku_id == sku.id, SupplierQuote.supplier_id == sku.default_supplier_id,
            SupplierQuote.is_selected.is_(True),
        ).order_by(SupplierQuote.id).execution_options(populate_existing=True)
        item["terms"] = [dict(id=r.id, version=r.version_no, moq=r.moq) for r in
                         db.scalars(quoted.with_for_update() if lock else quoted)]
    item["restricted"] = not scope.unrestricted
    item["store_id"] = store
    item["fingerprint"] = digest([item, sku.specs_json, user.role, user.allowed_store_ids,
                                   user.allowed_warehouse_ids, user.allowed_modules, user.allowed_actions])
    return sku, item


def evidence(key, value, kind, file, position, excerpt, issue=""):
    return dict(key=key, value=value, kind=kind, file=file, position=position,
                excerpt=excerpt[:160], issue=issue, expired=False, duplicate=False)


def listing_facts(item):
    for row in item["listings"]:
        name = f"{row['store']} · {row['msku']} {row['version']}"
        for pos in ("title", "points"):
            text = row[pos].lower()
            for word in sorted(set(re.findall(r"\b(?:stainless steel|steel|waterproof nylon|nylon|silicone|wood|bamboo|plastic|cotton)\b", text))):
                yield evidence("material", MATERIALS[word], "listing", name, pos, word)
            for m in re.finditer(r"(product|item|package) (?:dimensions|size)\s*[:：]?\s*(?:approx\.?\s*)?"
                                 r"((?:\d+(?:\.\d+)?\s*(?:cm|mm|inches|inch|in|\x22)?\s*[×x*]\s*){2}"
                                 r"\d+(?:\.\d+)?\s*(?:cm|mm|inches|inch|in|\x22))", text):
                key = "box_cm" if m[1] == "package" else "product_cm"
                value, issue = parse(key, m[2])
                yield evidence(key, value, "listing", name, pos, m[0], issue)


def compare(item, sources):
    preview, facts = extract(sources, item, item["listings"])
    facts.extend(listing_facts(item))
    for term in item["terms"]:
        facts.append(evidence("moq", term["moq"], "quote", f"已选报价 v{term['version']}",
                              term["id"], f"MOQ {term['moq']}"))
    by_key = defaultdict(list)
    for i, fact in enumerate(facts, 1):
        fact.update(id=f"E{i}", trust=SOURCES[fact["kind"]])
        by_key[fact["key"]].append(fact)
    dims = [item[f"carton_{d}_cm"] for d in ("length", "width", "height")]
    current = {k: item.get(k) for k in LABELS}
    current.update({k: item["specs"].get(k) for k in EDITABLE | {"certification"}})
    current["carton_cm"] = dims if any(v is not None for v in dims) else None
    fields = {}
    labels = {**LABELS, **{f"site_{m}": m + " 站合规记录" for m in item["sites"]}}
    for m, state in item["sites"].items():
        current["site_" + m] = state
    for key, label in labels.items():
        old = current[key]
        unit = UNITS.get(key, "")
        restricted = ((key == "multiple" and not item["packs_visible"]) or
                      (key == "declared_value" and not item["currency"]))
        if key == "declared_value":
            unit = "币种待核" if not restricted else ""
        if restricted:
            old = None
        missing = old is None or old == "" or (isinstance(old, list) and None in old)
        invalid = False
        if not missing and unit:
            values = old if isinstance(old, list) else [old]
            invalid = ((unit == "cm" and len(values) != 3) or
                       not all(type(v) in (int, float) and v > 0 for v in values))
        master = evidence(key, old, "master", "ERP · " + item["sku_code"],
                          ("specs." if key in EDITABLE else "") + key,
                          "受限" if restricted else str(old if old is not None else "未记录"))
        if key == "product_cm":
            master["file"] = "ERP · 产品实测"
        master.update(id="M-" + key, trust="主档记录")
        docs = by_key[key] if not restricted else []
        active = [f for f in docs if not f["issue"] and f["value"] is not None]
        candidates = [f for f in active if f["kind"] not in {"listing", "quote"}]
        issues = list(dict.fromkeys(f["issue"] for f in docs if f["issue"]))
        if invalid:
            issues.append("主档零值或格式无效")
        if any(f["duplicate"] for f in docs):
            issues.append("同表重复行，请去重后重查")
        values = [f["value"] for f in active]
        if not missing and not invalid:
            values.append(old)
        conflict = bool(values and any(v != values[0] for v in values))
        if key == "material":
            # A recognised material in the internal variant name is a warning, never a proposed value.
            named = next((m for m in ("不锈钢", "硅胶", "防水尼龙", "尼龙", "钢") if m in item["title"]), None)
            if named and any(v != named for v in values):
                title = evidence(key, named, "master", "ERP · 商品名称", "title", item["title"])
                title.update(id="M-title", trust="名称线索")
                docs.append(title)
                conflict = True
        if conflict:
            issues.append("多来源不一致，请核对变体并复测")
        if key == "product_cm" and candidates and not any(f["kind"] == "measurement" for f in candidates):
            issues.append("标称尺寸不能作为产品实测，请补实测记录")
        if key.startswith("site_") and not missing and re.search("待|过期|失效|缺|未", str(old)):
            issues.append("核对本站凭证、适用范围和有效期")
        if key not in EDITABLE and not restricted and not missing and not UNITS.get(key):
            issues.append("仅核对记录，需人工核验凭证")
        if key == "declared_value" and not restricted and not missing:
            issues.append("未记录独立申报币种，请查原始凭证，不按 SKU 售价币种推断")
        candidate = candidates[0]["value"] if candidates and not conflict else None
        if key == "multiple":
            master["position"] = "默认供方 · purchase_packs.multiple"
        if key == "carton_cm":
            master["position"] = "carton_length_cm / carton_width_cm / carton_height_cm"
        fields[key] = dict(key=key, label=label, unit=unit, current=old, candidate=candidate,
                           missing=missing and not restricted, conflict=conflict, issues=issues,
                           restricted=restricted, evidence=[master, *docs], editable=key in EDITABLE)
    return preview, fields


def too_light(kg, grams, count):
    # The last recorded digit is rounded independently for carton and unit weight.
    return (Decimal(str(kg)) * 1000 + Decimal("0.05") <
            (Decimal(str(grams)) - Decimal("0.00005")) * count)


def check_weight(fields):
    def values(key):
        return {e["value"] for e in fields[key]["evidence"]
                if not e["issue"] and type(e["value"]) in (float, int) and e["value"] > 0}

    def flag(keys, reason):
        for k in keys:
            fields[k]["conflict"] = True
            fields[k]["issues"].append(reason)

    net, gross, count, total = map(values, ("net_weight_g", "weight_g", "carton_qty", "carton_weight_kg"))
    if gross and net and min(gross) < max(net):
        flag(["weight_g", "net_weight_g"], "单件毛重小于净重，请分别称重")
    for weights, key in [(gross, "weight_g"), (net, "net_weight_g")]:
        if weights and count and total and too_light(min(total), max(weights), max(count)):
            flag([key, "carton_qty", "carton_weight_kg"], f"外箱毛重低于{LABELS[key]} × 装箱数，请核对整箱称重")


def check_sizes(fields):
    product, package = (fields[k] for k in ("product_cm", "box_cm"))
    def triple(f):
        v = f["candidate"] or f["current"]
        return v if isinstance(v, list) and len(v) == 3 and all(type(x) in (float, int) for x in v) else None
    a, b = triple(product), triple(package)
    if a and b and any(x > y for x, y in zip(sorted(a), sorted(b))):
        for field in (product, package):
            field["issues"].append("实物边长可能超过包装，请复核折叠状态和包装方式")


def check_documents(fields):
    for k, f in fields.items():
        if k.startswith("site_") and f["missing"]:
            f["issues"].append("缺站点记录，请向合规负责人索取凭证")
        if k in {"hs_code", "declared_name", "origin_country", "declared_value", "certification"} and f["missing"]:
            f["issues"].append("缺主档凭证记录，不从供应商声明推断")


CHECKS = {"weigh": check_weight, "dimensions": check_sizes, "documents": check_documents}


def finish(fields, item):
    needs = []
    for k, f in fields.items():
        if f["restricted"]:
            f["state"] = "受限"
        elif f["conflict"]:
            f["state"] = "冲突"
        elif any(e["expired"] for e in f["evidence"]):
            f["state"] = "过期"
        elif f["issues"]:
            f["state"] = "缺失" if f["missing"] and len(f["evidence"]) == 1 else "待核"
        elif f["missing"]:
            f["state"] = "缺失"
            if f["candidate"] is not None:
                f["state"] = "可补" if f["editable"] else "待核"
        else:
            f["state"] = "已记录"
        f["adoptable"] = f["state"] == "可补" and f["editable"]
        if f["state"] in {"缺失", "待核", "冲突", "过期"}:
            needs.append(k)
    english = {k: en for k, _, en, *_ in COLUMNS}
    code = item["sku_code"]
    zh = "、".join(fields[k]["label"] for k in needs)
    en = ", ".join(english.get(k, k[5:] + " marketplace documents") for k in needs)
    return [fields[k]["label"] for k in needs], (
        f"请确认 {code} 的以下资料并提供原始凭证、单位和有效期：{zh}。\n"
        f"Please confirm the following for {code} with supporting documents, units and validity dates: {en}."
        if needs else "暂无待补项，仍需人工核验原始凭证。")
