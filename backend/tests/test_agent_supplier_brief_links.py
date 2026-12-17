"""Verify that 02 and 11 use the same physical evidence as 09."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.ai.agents.executive_brief import facts
from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.security import get_current_user
from app.domains.procurement import service
from app.seed import US
from tests.test_agent09_outbound import order, paths, post, inventory
from tests.test_agent09_resale import seed, dispatch
from tests.test_agent09_return_units import SERIAL, sale, authorize, payload, unit


@pytest.fixture(autouse=True)
def offline(fresh_demo_db, monkeypatch):
    monkeypatch.setattr(settings, "dashscope_api_key", "")


def check_links(expected, count):
    before = inventory()
    scope = dict(store_id=US, sku_code="SKU-A100")
    data = post("/api/ai/scenarios/supplier_evaluation", scope)["supplier_analysis"]
    proof = data["quality_trace"]
    assert not proof["attributed_to_supplier_defect_rate"]
    assert {(x["return_no"], x["batch_no"]) for x in proof["confirmed_links"]} == expected
    with SessionLocal() as db:
        admin = get_current_user("admin", db)
        query = facts.scopes(db, admin, scope)
    markers = facts.read(engine, admin, query, "quality", US, scope["sku_code"])
    assert f"逐件核实退件 {count} 件" in markers[0]["text"]
    assert "责任待核" in markers[0]["text"]
    assert SERIAL not in json.dumps([markers, data], ensure_ascii=False)
    assert inventory() == before


def test_split_pick_only_matching_serial_links_to_return():
    row, _, b, _ = sale()
    ret, url, _ = authorize(row, 1)
    post(url, payload(unit(batch=b)), user="wh_wang")
    check_links({(ret["return_no"], b)}, 1)


def test_resale_reports_two_verified_units_for_two_different_returns():
    batch, _, _, first, _ = seed()
    row = order("RESELL-REPORT", 1)
    post(paths(row)[0], dispatch(row, batch, "again", reuse=1), user="us_ops")
    second, url, _ = authorize(row, 1)
    post(url, payload(unit(), key="second-qc"), user="wh_wang")
    check_links({(x["return_no"], batch) for x in (first, second)}, 2)


def test_new_return_only_extends_default_demo_trace(monkeypatch):
    row, _, batch, _ = sale()
    ret, url, _ = authorize(row, 1)
    post(url, payload(unit(batch=batch)), user="wh_wang")
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    monkeypatch.setattr(service, "decision_day", lambda: yesterday)
    scope = dict(store_id=US, sku_code="SKU-A100")

    def linked(**filters):
        data = post("/api/ai/scenarios/supplier_evaluation", dict(scope, **filters))["supplier_analysis"]
        return {x["return_no"] for x in data["quality_trace"]["confirmed_links"]}

    assert ret["return_no"] in linked()
    assert ret["return_no"] not in linked(as_of=yesterday.isoformat())
    assert ret["return_no"] not in linked(period_days=7)


def test_label_without_serial_does_not_prove_which_of_two_lots():
    row, _, b, _ = sale(serials=False)
    ret, url, _ = authorize(row, 1)
    post(url, payload(unit(None, batch=b)), user="wh_wang")
    check_links(set(), 0)
