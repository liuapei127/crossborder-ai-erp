"""真实通义千问验收：12 个 AI 场景必须实际使用 Qwen，而非规则降级。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.ai.llm import get_qwen_chat_model
from app.core.config import settings
from app.main import app


pytestmark = [
    pytest.mark.usefixtures("fresh_demo_db"),
    pytest.mark.skipif(
        not settings.qwen_enabled,
        reason="未配置 DASHSCOPE_API_KEY；跳过真实 Qwen 联调验收",
    ),
]

client = TestClient(app)


def _request_for(scenario: str) -> dict:
    common = {"sku_code": "SKU-A100"}
    if scenario == "supplier_evaluation":
        return {}
    if scenario == "listing_optimization":
        return {"sku_code": "SKU-A100", "store_id": "store-amz-us"}
    if scenario == "global_copilot":
        return {"question": "请分析 SKU-A100 最近的库存、广告和贡献利润表现"}
    if scenario == "morning_brief":
        return {}
    if scenario == "smart_replenishment":
        return {"sku_code": "SKU-A100", "target_cover_days": 30}
    return common


SCENARIOS = [
    "product_enrichment",
    "supplier_evaluation",
    "listing_optimization",
    "sales_anomaly",
    "ad_diagnosis",
    "inventory_health",
    "logistics_eta_risk",
    "profit_attribution",
    "return_insights",
    "global_copilot",
    "morning_brief",
    "smart_replenishment",
]


def test_qwen_connection_is_available():
    """Fail early with a useful error if the configured Qwen client cannot be built."""
    assert get_qwen_chat_model() is not None
    assert settings.llm_base_url.endswith("/v1")
    assert settings.llm_model.strip()
    assert settings.llm_fast_model.strip()


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_all_12_scenarios_use_real_qwen(scenario: str):
    response = client.post(
        f"/api/ai/scenarios/{scenario}",
        headers={"X-Demo-User": "u-admin"},
        json=_request_for(scenario),
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is True, body
    assert body["demo"] is True
    assert body["scenario"] == scenario
    assert body["agent_id"].startswith("Agent ")
    assert body["summary"].strip()
    assert 0 <= body["confidence"] <= 1
    assert body["trace_id"].startswith("tr-")
    assert body["model_used"].startswith("qwen:"), (
        f"{scenario} 未使用真实 Qwen: {body['model_used']}"
    )

    if scenario == "smart_replenishment":
        assert body["requires_approval"] is False
        assert body["draft_ref"] is None and body["decision"]["plan_hash"]
    else:
        assert body["requires_approval"] is False or scenario in {
            "product_enrichment",
            "listing_optimization",
            "ad_diagnosis",
            "global_copilot",
            "morning_brief",
        }

    if scenario in {"global_copilot", "morning_brief"}:
        assert body["graph_trace"]
    else:
        assert body["evidence"] or body["findings"]
