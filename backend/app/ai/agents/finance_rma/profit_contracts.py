from datetime import date
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domains.finance_rma.profit_evidence import AD, REFUND, ORDER


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Options(Strict):
    as_of: date | None = Field(None, ge=date(1900, 1, 1))
    currency: str | None = Field(None, pattern="^[A-Z]{3}$")
    analysis_mode: Literal["quick", "auto"] = "auto"


class ProfitInput(Strict):
    sku_code: str | None = Field(None, min_length=1, max_length=80)
    store_id: str | None = Field(None, min_length=1, max_length=40)
    question: str = Field("", max_length=500)
    sales_window_days: int = Field(7, ge=1, le=30, strict=True)
    extra: Options = Field(default_factory=Options)


def parse_profit_request(data):
    body = ProfitInput.model_validate(data)
    return {**body.model_dump(exclude_none=True, exclude={"extra"}), **body.extra.model_dump(mode="json", exclude_none=True)}


DETAILS = {AD: r"广告效率|广告活动|广告明细|ACOS|ROAS|广告转化",
           REFUND: r"退款明细|退货原因|退款原因|哪些原因.*退款|退款单",
           ORDER: r"订单明细|订单行|订单号|销量|单价|均价|单位成本"}


def validate_question(user, params):
    from app.domains.finance_rma.profit_evidence import MODULES
    q = params.get("question", "")
    for tool, pattern in DETAILS.items():
        if re.search(pattern, q, re.I):
            user.require_module_access(MODULES[tool])
    for pattern, sid, cur in [(r"美国|美站|美区", "store-amz-us", "USD"),
                              (r"英国|英站|英区", "store-amz-uk", "GBP")]:
        if re.search(pattern, q, re.I):
            user.require_store_access(sid)
            if params.get("store_id", sid) != sid or params.get("currency", cur) != cur:
                raise ValueError("问题中的站点与所选范围冲突")
            params["store_id"] = sid
    for pattern, currency in [(r"美元|USD","USD"), (r"英镑|GBP","GBP")]:
        if re.search(pattern, q, re.I):
            if params.get("currency", currency) != currency:
                raise ValueError("问题中的币种与所选范围冲突")
            params["currency"] = currency
    codes = set(re.findall(r"SKU-[A-Z0-9_-]+", q.upper()))
    codes.update("SKU-" + c for c in re.findall(r"(?<![A-Z0-9_-])(A\d{3})(?![A-Z0-9])", q.upper()))
    if codes:
        if len(codes) > 1 or (params.get("sku_code") and params["sku_code"].upper() not in codes):
            raise ValueError("问题与所选 SKU 不一致，请重新选择")
        params["sku_code"] = next(iter(codes))
    window = re.search(r"(?:最近|近|过去)\s*(\d+)\s*天", q)
    if window and int(window[1]) != params.get("sales_window_days", 7):
        raise ValueError("问题与分析天数不一致，请调整时间窗口")


class Decision(Strict):
    decision: Literal["investigate", "finish"]
    checks: list[Literal["get_profit_ad_evidence", "get_profit_refund_evidence", "get_profit_order_evidence"]] = Field(default_factory=list, max_length=2)
    evidence_ids: list[str] = Field(default_factory=list, max_length=8)
    actions: list[str] = Field(default_factory=list, max_length=6)
