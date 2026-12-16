"""Conservative, labelled facts. Ambiguous values remain visible but never become defaults."""
import base64
from collections import Counter
import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .tables import column, tables


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1, max_length=80, pattern=r"^[^/\\\x00-\x1f]+$")
    kind: Literal["supplier", "measurement", "packaging"] = "supplier"
    text: str = Field(default="", max_length=10000)
    data: str = Field(default="", max_length=1400000)
    valid_until: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sources: list[Source] = Field(default_factory=list, max_length=4)
    rules: bool = False


# key, display label, English request, base unit, additional aliases
COLUMNS = [
    ("material", "材质", "material", "", "主材质|材料|main material"),
    ("product_cm", "产品实测尺寸", "product dimensions", "cm", "实物|实测|实物尺寸|产品尺寸|商品尺寸|净尺寸|product size|item dimensions|item size"),
    ("box_cm", "单件包装尺寸", "package dimensions", "cm", "包装尺寸|单件包装|包装|package size|box size|unit package"),
    ("net_weight_g", "净重", "net weight", "g", "单件净重|nw|n.w."),
    ("weight_g", "单件毛重", "gross weight", "g", "包装毛重|毛重|gw|g.w.|package weight"),
    ("carton_cm", "运输外箱尺寸", "carton dimensions", "cm", "外箱尺寸|外箱规格|carton size|master carton dimensions"),
    ("carton_qty", "装箱数", "units per carton", "件", "外箱|每箱数量|每箱|qty/ctn|pcs/ctn|carton qty|carton quantity"),
    ("carton_weight_kg", "外箱毛重", "carton gross weight", "kg", "外箱总重|整箱毛重|carton weight|ctn gw"),
    ("multiple", "供应商订货倍数", "order multiple", "件", "订货倍数|包装倍数"),
    ("moq", "起订量", "MOQ", "件", "minimum order quantity|最小起订量"),
    ("hs_code", "HS 编码", "HS code", "", "海关编码|税号"),
    ("origin_country", "原产地", "country of origin", "", "原产国|origin"),
    ("declared_name", "申报品名", "declared name", "", "报关品名"),
    ("declared_value", "申报价值", "declared value and currency", "", "申报金额|declared value"),
    ("certification", "认证凭证", "certification documents", "", "认证|证书|certification|certificate"),
]
LABELS = {k: label for k, label, *_ in COLUMNS}
UNITS = {k: unit for k, _, _, unit, _ in COLUMNS}
EDITABLE = {"product_cm", "box_cm", "net_weight_g", "weight_g", "material"}
ALIAS = {a.lower(): k for k, zh, en, _, more in COLUMNS for a in [k, zh, en, *more.split("|")]}
ALIAS.update(dict.fromkeys(["sku", "内部sku", "内部 sku", "sku_code", "sku code", "商品编码"], "sku"))
ALIAS.update(dict.fromkeys(["变体", "variant", "颜色", "color", "colour"], "variant"))
ALIAS.update(dict.fromkeys(["商品名称", "品名", "商品名", "product name", "title"], "title"))
ALIAS.update(msku="msku", asin="asin")
for name, key in (("产品", "product_cm"), ("实物", "product_cm"), ("商品", "product_cm"),
                  ("包装", "box_cm"), ("单件包装", "box_cm"), ("外箱", "carton_cm"),
                  ("product ", "product_cm"), ("item ", "product_cm"), ("package ", "box_cm"),
                  ("carton ", "carton_cm")):
    for axis, zh, en in (("l", "长", "length"), ("w", "宽", "width"), ("h", "高", "height")):
        suffix = en if name.isascii() else zh
        ALIAS[name + suffix] = key + ":" + axis
        if name.isascii():
            ALIAS[name.strip() + "_" + suffix] = key + ":" + axis
DIM = {"cm": "1", "厘米": "1", "公分": "1", "mm": ".1", "毫米": ".1",
       "in": "2.54", "英寸": "2.54", "inch": "2.54", "inches": "2.54", '"': "2.54"}
MASS = {"g": "1", "克": "1", "kg": "1000", "公斤": "1000", "千克": "1000",
        "lb": "453.59237", "lbs": "453.59237", "磅": "453.59237"}
MATERIALS = {"steel": "钢", "stainless steel": "不锈钢", "nylon": "尼龙", "silicone": "硅胶",
             "cotton": "棉", "plastic": "塑料", "aluminum": "铝", "aluminium": "铝", "wood": "木",
             "bamboo": "竹", "abs": "ABS", "pp": "PP", "pvc": "PVC", "polyester": "聚酯纤维",
             "leather": "皮革", "glass": "玻璃", "waterproof nylon": "防水尼龙"}
MATERIALS.update({v.lower(): v for v in MATERIALS.values()})
TOKEN = "|".join(map(re.escape, sorted(ALIAS, key=len, reverse=True)))
UNIT = "|".join(map(re.escape, sorted(DIM.keys() | MASS.keys(), key=len, reverse=True)))
LABEL = re.compile(rf"^({TOKEN})\s*(?:[（(\[]?\s*({UNIT})\s*[）)\]]?)?\s*(?:[:：=]\s*|\s+|(?=\d))(.+)$", re.I)
HEADER = re.compile(rf"^({TOKEN})(?:[\s_(（\[]*({UNIT})[)）\]]?)?$", re.I)


def parse(key, raw, header=""):
    value = raw.strip().lower()
    if value in {"", "-", "—", "n/a", "null", "未知", "待定", "无", "暂无"}:
        return None, "空值或待定"
    if len(value) > 120 or re.search(r"^[=+@-]|https?://|ignore|忽略|指令|<|>", value):
        return None, "可疑内容或格式不符"
    if key == "material":
        return (MATERIALS[value], "") if value in MATERIALS else (None, "材质名称待人工核验")
    unit = UNITS[key]
    if not unit:
        return None, "仅为资料声明，须另核原始凭证"
    if unit == "件":
        m = re.fullmatch(r"(\d{1,8})\s*(?:件|pcs?|units?|个)?", value)
        return (int(m[1]), "") if m and int(m[1]) else (None, "数量须为正整数")
    factors = DIM if unit == "cm" else MASS
    parts = re.split("[x×*✕]", value)
    if len(parts) != (3 if unit == "cm" else 1):
        return None, "请核对长宽高或重量格式"
    parsed = [re.fullmatch(r"(\d{1,8}(?:\.\d{1,6})?|\.\d{1,6})\s*([^\d\s]*)", p.strip()) for p in parts]
    if not all(parsed):
        return None, "数值或精度无效"
    units = {m[2] for m in parsed if m[2]} | ({header} if header else set())
    if len(units) > 1:
        return None, "同一字段混用单位，请复测"
    if not units or not (header or parsed[-1][2]) or not units <= factors.keys():
        return None, "缺少明确单位或量纲错误"
    factor = Decimal(factors[units.pop()]) / (1000 if unit == "kg" else 1)
    numbers = [float((Decimal(m[1]) * factor).quantize(Decimal(".0001"), rounding=ROUND_HALF_UP)) for m in parsed]
    if min(numbers) <= 0:
        return None, "零值或低于记录精度"
    if unit == "cm" and not (min(numbers) >= .1 and max(numbers) <= 10000):
        return None, "尺寸超出主档可记录范围"
    return (numbers if unit == "cm" else numbers[0]), ""


def match(cells, sku, mappings):
    variants, identities = [], {}
    for key, _, value, *_ in cells:
        if key == "sku" and value != sku["sku_code"]:
            return "SKU 不匹配"
        if key == "title" and value != sku["title"]:
            return "品名与目标不一致"
        if key in ("msku", "asin"):
            identities.setdefault(key, set()).add(value)
        if key == "variant":
            variants.append(value.lower())
    if identities and not any(all(values == {row[k]} for k, values in identities.items()) for row in mappings):
        return "站点映射不匹配"
    colors = {"black": "黑色", "gray": "灰色", "grey": "灰色", "navy": "藏青"}
    if any(not v or not sku["title"].lower().endswith("-" + colors.get(v, v)) for v in variants):
        return "变体不匹配或无法核实"
    return ""


def join_axes(cells):
    """Require a full L/W/H triplet from a single row with explicit units per column."""
    groups = {}
    for cell in cells:
        key, _, _axis = cell[0].partition(":")
        if _axis:
            groups.setdefault(key, []).append(cell)
        else:
            yield cell
    for key, axes in groups.items():
        by_axis = {c[0][-1]: c for c in axes}
        pos = " / ".join(c[3] for c in axes)
        excerpt = "；".join(c[4] for c in axes)
        if len(axes) != 3 or len(by_axis) != 3:
            yield key, "", "长宽高缺列或重复", pos, excerpt
            continue
        parts = []
        for axis in "lwh":
            _, header, raw, *_ = by_axis[axis]
            if header and re.fullmatch(r"[0-9.]+", raw):
                raw += header
            elif not raw or not any(raw.lower().endswith(u) for u in DIM) or (header and not raw.lower().endswith(header)):
                raw = "需核对单位"
            parts.append(raw)
        yield key, "", "×".join(parts), pos, excerpt


def documents(source, sku, mappings):
    if bool(source.data) == bool(source.text.strip()):
        raise ValueError("每份资料请提供文字或单个表格")
    if source.text:
        cells = []
        for n, line in enumerate(source.text.splitlines(), 1):
            for phrase in re.split(r"[;；，,。|\t]|(?<=\.)\s+(?=[A-Z])", line):
                phrase = phrase.strip()
                if not phrase:
                    continue
                # Preserve the source interval even when normalising common supplier prose.
                normal = re.sub(r"^(?:the )?(?:item |product )?(?:is )?made (?:of|from) ", "material: ", phrase, flags=re.I)
                normal = re.sub(r"^(?:产品|本品)?(?:采用|材质为)(.+?)(?:制成)?$", r"材质：\1", normal)
                normal = re.sub(r"^(?:the )?(?:product|item) measures ", "product size: ", normal, flags=re.I)
                normal = re.sub(r"^(?:the )?(net weight|gross weight|material) is ", r"\1: ", normal, flags=re.I)
                m = LABEL.fullmatch(re.sub(r"\s+", " ", normal.rstrip(".")))
                if m:
                    cells.append((ALIAS[m[1].lower()], (m[2] or "").lower(), m[3].strip(), f"第{n}行", phrase))
                else:
                    cells.append(("?", "", "", f"第{n}行", "未识别片段"))
        codes = re.findall(r"\bSKU-[a-z0-9_-]+", source.text, re.I)
        reason = "混入其他 SKU" if any(v != sku["sku_code"] for v in codes) else match(cells, sku, mappings)
        yield "文本", list(join_axes(cells)), reason
        return

    data = base64.b64decode(source.data, validate=True)
    parsed = []
    count = 0
    for sheet, rows in tables(source.name, data):
        if len(rows) < 2:
            raise ValueError("表格须包含表头及商品数据")
        count += len(rows) - 1
        if count > 300 or len(sheet) > 64:
            raise ValueError("每个文件最多 300 行，表名最多 64 字")
        _, titles = rows[0]
        headers = [HEADER.fullmatch(t) for t in titles]
        keys = [ALIAS[h[1].lower()] if h else "?" for h in headers]
        named = [t.lower() for t in titles if t]
        if (any(len(t) > 100 for t in titles) or keys.count("sku") != 1
                or len(keys) > 48 or len(set(named)) != len(named)):
            raise ValueError("请检查唯一 SKU 列、重复表头及列数（最多 48 列）")
        parsed.append((sheet, rows[1:], titles, headers, keys))
    ids = Counter(row[keys.index("sku")] for _, body, _, _, keys in parsed
                  for _, row in body if len(row) == len(keys))
    for sheet, body, titles, headers, keys in parsed:
        for n, row in body:
            location = f"{sheet} 第{n}行"
            if (len(row) != len(keys) or any(v and not t for v, t in zip(row, titles))
                    or any(len(v) > 500 or v.startswith(("=", "@", "+")) for v in row)):
                yield location, [], "错列或疑似公式"
                continue
            cells = [(k, (h[2] or "").lower() if h else "", v, f"{sheet}!{column(i)}{n}", f"{t}={v}")
                     for i, (k, h, v, t) in enumerate(zip(keys, headers, row, titles), 1) if t]
            identity = row[keys.index("sku")]
            reason = match(cells, sku, mappings)
            if not reason and ids[identity] > 1:
                reason = "重复行，需核对"
            yield location, list(join_axes(cells)), reason
    if not count:
        raise ValueError("未找到可读数据")


def extract(sources, sku, mappings):
    preview, facts = [], []
    try:
        for i, source in enumerate(sources, 1):
            expired = bool(source.valid_until and date.fromisoformat(source.valid_until) < date.today())
            for location, cells, reason in documents(source, sku, mappings):
                duplicate = reason.startswith("重复")
                ignored = [c[3] for c in cells if c[0] == "?"]
                status = "匹配" if any(c[0] == "sku" for c in cells) else "按所选 SKU 关联，请确认变体"
                if not any(c[0] in LABELS for c in cells):
                    status = "未识别规格，请核对字段名"
                preview.append(dict(file=source.name, location=location, status=reason or ("过期" if expired else status),
                                    ignored=ignored[:8], fields=[LABELS[k] for k, *_ in cells if k in LABELS][:20]))
                if reason and not duplicate:
                    continue
                for key, header, raw, pos, excerpt in cells:
                    if key not in LABELS:
                        continue
                    value, issue = parse(key, raw, header)
                    measured = source.kind == "measurement" or excerpt.startswith(("实物", "实测", "产品实测"))
                    facts.append(dict(key=key, kind="measurement" if measured else source.kind,
                                      file=f"{i} · {source.name}", position=pos, excerpt=excerpt[:150],
                                      value=value, issue="凭证已过期" if expired else issue, expired=expired,
                                      valid_until=source.valid_until, duplicate=duplicate))
                    if len(facts) > 80:
                        raise ValueError("匹配字段过多，请拆分资料")
    except (ValueError, UnicodeError) as exc:
        if type(exc) is ValueError and re.search("[一-龥]", str(exc)):
            raise
        raise ValueError("文件编码、日期或表格内容无效") from None
    except Exception:
        raise ValueError("表格无法读取，请导出为普通 CSV 或 XLSX") from None
    return preview, facts
