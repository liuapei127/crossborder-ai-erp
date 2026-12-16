"""Run from backend with python -m tests.check_agent09 (external Qwen + local BGE)."""
import sys

from app.ai.agents.finance_rma.return_intelligence.model import label
from app.ai.agents.finance_rma.return_intelligence.semantics import THEMES, classify, excerpt
from app.ai.rag.milvus_store import encoder_for_process
from app.core.config import settings
from tests.agent09_samples import CASES


def score(name, results):
    missed = [(i, expected, actual) for i, ((_, expected), actual) in enumerate(zip(CASES, results, strict=True), 1)
              if set(expected) != set(actual)]
    print(name, len(CASES) - len(missed), "/", len(CASES), missed, flush=True)


def mixed_sources():
    """Synthetic feedback across three channels, with no connection to a shared business DB."""
    from datetime import datetime

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from app.ai.agents.finance_rma.tools import run_agent_09
    from app.core.database import Base
    from app.core.security import get_current_user
    from app.models.entities import CustomerTicket, ProductReview, ReturnOrder
    from app.seed import seed_demo_data

    local = create_engine("sqlite://")
    Base.metadata.create_all(local)
    day = datetime(2026, 12, 15)
    with Session(local) as db:
        seed_demo_data(db)
        ret = db.get(ReturnOrder, "ret-sz-005")
        ret.requested_at, ret.customer_comment = day, CASES[3][0]
        for i, (order, sample) in enumerate([("so-0006",4),("so-0006",1),("so-0011",0),("so-0011",6)]):
            db.add(CustomerTicket(id=f"mix-{i}", ticket_no=f"MIX-{i}", store_id=ret.store_id,
                                  order_id=order, sku_code="SKU-A100", subject="case",
                                  customer_message=CASES[sample][0], created_at=day))
        for i, sample in enumerate([5,10]):
            db.add(ProductReview(id=f"rev-{i}", review_no=f"MIX-REV-{i}", store_id=ret.store_id,
                                 sku_id=ret.sku_id, rating=1, topic="unclassified",
                                 content=CASES[sample][0], created_at=day))
        db.commit()
        result = run_agent_09(db, get_current_user("admin", db),
                              dict(sku_code="SKU-A100", as_of=day.date(), days=1))
        assert result.model_used.startswith("qwen:") and all(t.status=="ok" for t in result.graph_trace)
        totals = result.evidence[0].value
        assert (totals["orders"], totals["unlinked"], totals["damaged"]) == (2, 2, None)
        topics = {f.title:f for f in result.findings}
        runtime = topics["电池续航短"]
        print("Mixed", result.model_used, totals, runtime.detail, [s.node for s in result.graph_trace], flush=True)
        assert len(runtime.evidence_ids)==5 and "确认 2 单" in runtime.detail and "跨来源 1 组" in runtime.detail
        assert len(topics["无法充电"].evidence_ids) == len(topics["包装破损"].evidence_ids) == 1
        assert db.scalar(select(ReturnOrder.status).where(ReturnOrder.id == ret.id)) == "authorized"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    inputs = {f"E{i}": excerpt(text) for i, (text, _) in enumerate(CASES, 1)}
    print(inputs, flush=True)
    score("rules", [classify(s)[0] for s in inputs.values()])
    predictions = label(inputs, 18)
    score(settings.llm_model, [predictions[k].topics for k in inputs])
    score("validated", [classify(s, predictions[k])[0] for k, s in inputs.items()])
    mixed_sources()
    import numpy as np

    prototypes = [t[0] for t in THEMES.values()]
    vectors = np.asarray(encoder_for_process().encode(prototypes + list(inputs.values())))
    scores = vectors[len(prototypes):] @ vectors[:len(prototypes)].T
    score("BGE top1", [[list(THEMES)[i]] for i in scores.argmax(axis=1)])
    retrieved = [{list(THEMES)[i] for i in picks} for picks in scores.argsort(axis=1)[:, -3:]]
    hits = sum(len(candidates.intersection(expected)) for candidates, (_, expected) in zip(retrieved, CASES))
    print("BGE recall@3", hits, "/", sum(len(expected) for _, expected in CASES))
