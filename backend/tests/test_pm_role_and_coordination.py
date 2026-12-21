"""产品经理 (PM) 岗位权限边界与跨部门协同整改单全链路回归测试。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import SessionLocal
from app.main import app
from app.models.entities import AuditLog, CoordinationTask, HandoffTodo

client = TestClient(app)


pytestmark = pytest.mark.usefixtures("fresh_demo_db")


def api(method: str, path: str, user: str = "u-pm", data: dict | None = None, expected: int = 200):
    resp = client.request(method, f"/api/{path}", headers={"X-Demo-User": user}, json=data)
    assert resp.status_code == expected, f"{method} /api/{path} ({user}) -> {resp.status_code}: {resp.text}"
    return resp.json()


def test_pm_role_capabilities_and_strict_boundaries(monkeypatch):
    from app.ai.agents.catalog import tools as catalog_tools
    from app.ai.agents.finance_rma import tools as finance_tools

    monkeypatch.setattr(catalog_tools, "invoke_qwen_text", lambda *a, **kw: (kw["fallback_text"], "demo"))
    monkeypatch.setattr(finance_tools, "invoke_qwen_text", lambda *a, **kw: (kw["fallback_text"], "demo"))

    # 1. PM 账号与权限矩阵核验（支持 pm_chen 与别名 pm）
    me = api("GET", "system/me", "pm_chen")
    assert me["user_id"] == "u-pm"
    assert me["role"] == "pm"
    assert me["can_view_cost"] is True
    assert me["can_view_money"] is True
    assert "coordinate" in me["allowed_actions"]
    assert "listing" in me["allowed_actions"]
    assert "final" not in me["allowed_actions"]
    assert "purchase" not in me["allowed_actions"]
    assert api("GET", "system/me", "pm")["user_id"] == "u-pm"

    # 2. PM 允许做的业务：看成本与贡献利润试算、运行产品/利润类 Agent
    sku = api("GET", "catalog/skus/SKU-A100", "u-pm")
    assert sku["cost_masked"] is False and sku["unit_cost"] == 9.2
    pricing = api(
        "POST",
        "catalog/pricing-calc",
        "u-pm",
        {"sku_code": "SKU-A100", "target_price": 40, "fulfillment_fee": 0, "head_haul_cost": 0},
    )
    assert pricing["cost_masked"] is False and pricing["contribution_profit"] == 14.8

    for scenario, payload in (
        ("product_enrichment", {"sku_code": "SKU-A100"}),
        ("listing_optimization", {"sku_code": "SKU-A100", "store_id": "store-amz-us"}),
        ("profit_attribution", {"sku_code": "SKU-A100"}),
    ):
        res = api("POST", f"ai/scenarios/{scenario}", "u-pm", payload)
        assert res["success"] is True

    # 3. PM 严格禁止做的越权操作（职责分离）
    # 不能下单采购 / 跑补货草稿 / 调广告预算 / 进系统管理 / 改经营目标
    api("POST", "ai/scenarios/smart_replenishment", "u-pm", {"sku_code": "SKU-A100"}, expected=403)
    api(
        "POST",
        "procurement/purchase-orders",
        "u-pm",
        {"supplier_id": "sup-sz-home", "warehouse_id": "wh-sz-cn", "sku_id": "sku-a100", "ordered_qty": 20, "unit_cost": 9.2},
        expected=403,
    )
    api("POST", "system/users", "u-pm", {"username": "hack", "display_name": "越权新建", "job_title": "测试", "role": "pm"}, expected=403)
    api("PUT", "system/roles/pm", "u-pm", {"allowed_actions": ["final"]}, expected=403)
    logs = api("GET", "system/audit-logs", "u-pm")
    assert all(item["user_id"] == "u-pm" for item in logs["items"])
    api("POST", "system/goals/US", "u-pm", {"version": 10, "amount": 210000, "reason": "PM尝试改目标", "request_key": "pm-g1"}, expected=403)


def test_coordination_rejects_blank_fields_before_mutating_tasks():
    root = "system/coordination"
    case = api("GET", root)["items"][0]
    task = case["tasks"][0]
    path = f"{root}/{case['id']}/tasks/{task['id']}"
    for blank in ("  ", "\t\n\u3000"):
        api("POST", root, data={"sku_code": "SKU-A100", "title": blank}, expected=422)
        api("POST", root, data={"sku_code": "SKU-A100", "title": "业务整改",
            "tasks": [{"title": blank, "target_role": "operator"}]}, expected=422)
        api("PATCH", path + "/assign", data={"assignee_name": blank}, expected=422)
        api("POST", path + "/receipt", "u-us-ops", {"note": blank}, expected=422)
    api("POST", path + "/receipt", "u-us-ops", {"note": "  短  "}, expected=422)
    assert api("GET", root)["items"][0] == case


def test_coordination_legacy_empty_receipt_must_be_completed_before_closing():
    root = "system/coordination"
    case = api("GET", root)["items"][0]
    with SessionLocal() as db:
        for i, task in enumerate(case["tasks"]):
            row = db.get(CoordinationTask, task["id"])
            row.status = "done"
            row.receipt_note = "   " if i == 0 else "已复核"
        db.commit()
    path = f"{root}/{case['id']}"
    api("POST", path + "/close", data={}, expected=400)
    current = api("GET", root)["items"][0]
    assert current["done_count"] == 2 and not current["can_close"]
    fixed = api("POST", f"{path}/tasks/{case['tasks'][0]['id']}/receipt", "u-us-ops", {"note": " 已复核 "})
    assert fixed["all_done"] and fixed["tasks"][0]["receipt_note"] == "已复核"
    assert api("POST", path + "/close", data={})["status"] == "closed"


def test_coordination_case_end_to_end_separation_of_duties():
    # 1. 期初种子单 COORD-A100 已落库，PM 可管但未齐回执前不可结案；老板/管理员无权处理则列表不展示
    for non_handler in ("u-boss", "u-admin"):
        hidden = api("GET", "system/coordination", non_handler)
        assert hidden["items"] == [] and hidden["can_create"] is False
    for exec_user in ("u-us-ops", "u-us-ads", "u-buyer"):
        exec_listed = api("GET", "system/coordination", exec_user)
        assert any(c["case_no"] == "COORD-A100" for c in exec_listed["items"])
        assert exec_listed["can_create"] is False

    listed = api("GET", "system/coordination", "u-pm")
    assert listed["can_create"] is True
    case = next(c for c in listed["items"] if c["case_no"] == "COORD-A100")
    assert case["status"] == "open" and case["done_count"] == 0 and case["total_count"] == 3
    assert case["can_manage"] is True and case["can_close"] is False

    t_ops, t_ads, t_buyer = case["tasks"]
    assert (t_ops["target_role"], t_ads["target_role"], t_buyer["target_role"]) == ("operator", "ads_specialist", "buyer")

    # 2. 严格职责分离：PM 不能代运营填回执，不能提前结案；管理员/老板也不能结案或发起
    api("POST", f"system/coordination/{case['id']}/tasks/{t_ops['id']}/receipt", "u-pm", {"note": "PM代填"}, expected=403)
    api("POST", f"system/coordination/{case['id']}/close", "u-pm", {"note": "未完强行结案"}, expected=400)
    api("POST", f"system/coordination/{case['id']}/close", "u-admin", {"note": "管理员代批"}, expected=403)
    api("POST", f"system/coordination/{case['id']}/close", "u-boss", {"note": "老板代批"}, expected=403)
    api("POST", "system/coordination", "u-admin", {"sku_code": "SKU-A100", "title": "管理员越权发起"}, expected=403)

    # 3. 运营只能填自己的回执，不能跨岗填广告回执
    api("POST", f"system/coordination/{case['id']}/tasks/{t_ads['id']}/receipt", "u-us-ops", {"note": "越权填广告"}, expected=403)
    after_1 = api("POST", f"system/coordination/{case['id']}/tasks/{t_ops['id']}/receipt", "u-us-ops", {"note": "已更新 US Listing 主图与五点尺寸标注 v1.2"})
    assert after_1["done_count"] == 1 and after_1["all_done"] is False

    # 4. 广告专员和采购专员分别填回执
    after_2 = api("POST", f"system/coordination/{case['id']}/tasks/{t_ads['id']}/receipt", "u-us-ads", {"note": "已提交 2 个高耗零转化词否词草稿"})
    assert after_2["done_count"] == 2
    after_3 = api("POST", f"system/coordination/{case['id']}/tasks/{t_buyer['id']}/receipt", "u-buyer", {"note": "已按最新退货率复核下批次补货量并通知工厂质检"})
    assert after_3["done_count"] == 3 and after_3["all_done"] is True

    # 5. 全部回执完成后，仍禁止管理员代结案；仅 PM 可复核结案
    api("POST", f"system/coordination/{case['id']}/close", "u-admin", {"note": "管理员尝试结案"}, expected=403)
    closed = api("POST", f"system/coordination/{case['id']}/close", "u-pm", {"note": "3项整改均已落地，退货闭环结案"})
    assert closed["status"] == "closed" and closed["closed_by"] == "u-pm"
    api("POST", f"system/coordination/{case['id']}/close", "u-pm", {"note": "重复结案"}, expected=400)

    # 6. PM 发起新协同单 + 调整指派人 + 核对审计日志和待办推送
    new_case = api("POST", "system/coordination", "u-pm", {"sku_code": "SKU-A200", "title": "A200 包装破损联合改进"})
    assert new_case["sku_code"] == "SKU-A200" and new_case["total_count"] == 3
    assigned = api(
        "PATCH",
        f"system/coordination/{new_case['id']}/tasks/{new_case['tasks'][0]['id']}/assign",
        "u-pm",
        {"assignee_name": "张薇(主责)"},
    )
    assert assigned["tasks"][0]["assignee_name"] == "张薇(主责)"

    with SessionLocal() as db:
        actions = set(db.scalars(select(AuditLog.action).where(AuditLog.action.like("coordination.%"))))
        assert {"coordination.task_receipt", "coordination.close", "coordination.create", "coordination.task_assign"}.issubset(actions)
        new_todos = db.scalars(select(HandoffTodo).where(HandoffTodo.ref_id == new_case["case_no"])).all()
        assert len(new_todos) == 3
