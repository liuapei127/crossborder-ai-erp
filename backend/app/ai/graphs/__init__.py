from __future__ import annotations


def register_all_graphs() -> None:
    import app.ai.graphs.profit_attribution_graph  # noqa: F401
    import app.ai.graphs.copilot_graph  # noqa: F401
    import app.ai.graphs.morning_brief_graph  # noqa: F401
    import app.ai.graphs.replenishment_graph  # noqa: F401
    import app.ai.graphs.shipment_eta_graph  # noqa: F401
    import app.ai.graphs.supplier_evaluation_graph  # noqa: F401
