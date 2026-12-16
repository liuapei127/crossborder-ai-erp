"""Exercise the public diagnose → confirm protocol, without bypassing either validation."""
from uuid import uuid4


PATH = "/api/ai/scenarios/smart_replenishment"


def confirmation(client, payload, user="u-admin"):
    response = client.post(PATH, headers={"X-Demo-User": user}, json={**payload, "mode": "diagnose"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["draft_ref"] is None and not body["requires_approval"]
    return dict(payload, mode="create_draft", receiving_warehouse_id="wh-sz-cn",
                accept_overdue=body["decision"]["overdue_qty"] > 0,
                request_key=uuid4().hex, plan_hash=body["decision"]["plan_hash"])
