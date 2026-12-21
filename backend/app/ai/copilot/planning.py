"""Resolve stock questions without sending documents, user permissions or data to a model."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

# Imminent depletion is a risk query. "卖完前能否到仓" remains an ETA question.
SELLING_OUT = re.compile(
    r"(?:(?:(?<!尽)快要?|即将|马上要?|就要)(?:卖完|卖光|售罄|没货|没库存)(?!前)|"
    r"库存快要?没(?:有)?了)"
)
STOCK = re.compile(
    r"库存|在途|在路上|到货|到仓|断货|缺货|可售|库龄|滞销|积压|补货|覆盖天数|现货覆盖|有现货|已售罄|"
    r"(?:卖|撑|维持|够用|覆盖)(?:几天|多久|多少天)|能否赶上|来得及|够卖|卖完前|还有多少货|还剩多少货|"
    + SELLING_OUT.pattern
)
GUIDANCE = re.compile(
    r"手册|知识库|指南|SOP|流程|口径|公式|怎么算|如何计算|怎么计算|规范|规定|制度|政策|"
    r"该查什么|该核对|下一步|怎么办|怎么处理|如何处理|操作步骤|安全库存天数|应该怎么做|该怎么做", re.I
)
TIMING = re.compile(r"赶[上在得]|来得及|售罄前|卖完前|断货前|延误|物流风险|缺货空窗|能否.*到")
LOW_COVER = re.compile(r"(?:库存|覆盖|可售)(?:覆盖)?(?:天数)?\s*(?:不足|低于|不到|少于|小于|<)\s*[7七]\s*天")
STOCK_RISK = re.compile(rf"断货|卖没|滞销|卖不动|堆仓|{LOW_COVER.pattern}|{SELLING_OUT.pattern}")
STOCK_AGE = re.compile(r"(?:库存[和与、及](?:平均)?库龄|平均库龄)")
OTHER_DOMAIN = re.compile(r"广告|利润|毛利|退款|退货|售后|ACOS|ROAS", re.I)
_CODE = re.compile(r"(?<![A-Z0-9_-])(?:SKU-[A-Z0-9]+(?:-[A-Z0-9]+)*|A\d{3})(?![A-Z0-9_-])")
_WAREHOUSES = {
    "wh-sz-cn": r"深圳(?:中转)?仓|深圳国内|国内(?:中转)?仓|SZ-CN",
    "wh-fba-us": r"美西仓|美国仓|美(?:国)?站\s*FBA|FBA[- ]?(?:US|美国|美西)|ONT8",
    "wh-fba-uk": r"英国仓|英(?:国)?站\s*FBA|FBA[- ]?(?:UK|英国)|BHX4",
}


def sku_codes(text: str) -> set[str]:
    codes = set()
    for match in _CODE.finditer(text.upper()):
        if re.search(r"(?:MSKU|ASIN|FNSKU)\s*[:：=]?\s*$", text[:match.start()], re.I):
            continue
        code = match.group()
        codes.add(code if code.startswith("SKU-") else "SKU-" + code)
    return codes


def warehouse_ids(text: str) -> set[str]:
    return {key for key, pattern in _WAREHOUSES.items() if re.search(pattern, text, re.I)}


class InventoryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    sku_code: str
    warehouse_id: str | None = None
    fba_only: bool = False
    check_eta: bool
    require_approved: bool = False
    needs: tuple[Literal["stock", "review", "coverage", "available", "threshold"], ...]


def inventory_plan(question: str, sku: str, warehouse_id: str | None, fba_only: bool) -> InventoryPlan:
    eta = bool(TIMING.search(question))
    needs = []
    if re.search(r"怎么算|如何计算|怎么计算|口径|公式", question):
        needs.append("available" if re.search(r"可用库存|可售库存", question) and "覆盖" not in question else "coverage")
    if re.search(r"安全库存|公司.*(?:天数|阈值|标准)", question):
        needs.append("threshold")
    if not needs or re.search(r"SOP|补货流程|手册|复核|下一步", question, re.I):
        needs.append("stock")
        if not eta or re.search(r"补货|复核", question):
            needs.append("review")
    return InventoryPlan(sku_code=sku, warehouse_id=warehouse_id, fba_only=fba_only,
                         check_eta=eta, needs=tuple(needs),
                         require_approved=bool(re.search(r"正式|批准|生效|公司统一|强制", question)))
