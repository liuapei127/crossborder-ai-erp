from __future__ import annotations


def register_all_agents_and_tools() -> None:
    """Import all 5 member packages so their @tool_registry and @agent_registry decorators execute."""
    import app.ai.agents.leader.tools  # noqa: F401
    import app.ai.agents.member_a.tools  # noqa: F401
    import app.ai.agents.member_b.tools  # noqa: F401
    import app.ai.agents.member_c.tools  # noqa: F401
    import app.ai.agents.member_d.tools  # noqa: F401
