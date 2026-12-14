from __future__ import annotations


def register_all_agents_and_tools() -> None:
    """Import all domain agent packages so their @tool_registry and @agent_registry decorators execute."""
    import app.ai.agents.procurement.tools  # noqa: F401
    import app.ai.agents.catalog.tools  # noqa: F401
    import app.ai.agents.sales_ads.tools  # noqa: F401
    import app.ai.agents.inventory.tools  # noqa: F401
    import app.ai.agents.finance_rma.tools  # noqa: F401
