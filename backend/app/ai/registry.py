from __future__ import annotations

"""
【公共契约】ToolRegistry & AgentRegistry：
- 各业务域将只读查询/指标计算工具统一注册到这里，供 LangGraph（Agent 10 Copilot / Agent 11 晨报）统一编排。
- 所有工具执行前自动透传 UserContext，捕获 PermissionError 并显式上抛（绝不把 403 当作空数据）。
- 同时维护 12 个 Agent 的元数据注册表（编号、归属业务域、优先级、能力类型、处理函数）。
"""

from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.ai.runtime.audit import active_tool_tracker
from app.core.security import UserContext


@dataclass
class RegisteredTool:
    name: str
    owner: str  # 业务域归属（如 procurement | catalog | sales_ads | inventory | finance_rma | core）
    domain: str
    description: str
    mode: str  # read_only | calc | draft_only
    fn: Callable[..., Any]


@dataclass
class RegisteredAgent:
    scenario_key: str
    agent_id: str  # Agent 01 .. Agent 12
    name: str
    owner: str
    priority: str  # P0 | P1 | P1/P2
    tech_stack: list[str] = field(default_factory=list)
    description: str = ""
    handler: Callable[..., Any] | None = None


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    def register(
        self,
        *,
        name: str,
        owner: str,
        domain: str,
        description: str,
        mode: str = "read_only",
    ):
        def decorator(fn: Callable[..., Any]):
            self._tools[name] = RegisteredTool(
                name=name,
                owner=owner,
                domain=domain,
                description=description,
                mode=mode,
                fn=fn,
            )
            return fn

        return decorator

    def invoke(self, name: str, db: Session, user: UserContext, **kwargs: Any) -> Any:
        if name not in self._tools:
            raise KeyError(f"工具不在白名单中: {name}")
        tool = self._tools[name]
        tracker = active_tool_tracker.get()
        if tracker is None:
            return tool.fn(db=db, user=user, **kwargs)
        return tracker.track(name, lambda: tool.fn(db=db, user=user, **kwargs))

    def list_metadata(self) -> list[dict[str, Any]]:
        return [
            {
                "name": t.name,
                "owner": t.owner,
                "domain": t.domain,
                "mode": t.mode,
                "description": t.description,
            }
            for t in self._tools.values()
        ]


class AgentRegistry:
    def __init__(self) -> None:
        self._agents: dict[str, RegisteredAgent] = {}

    def register(
        self,
        *,
        scenario_key: str,
        agent_id: str,
        name: str,
        owner: str,
        priority: str,
        tech_stack: list[str],
        description: str,
    ):
        def decorator(fn: Callable[..., Any]):
            self._agents[scenario_key] = RegisteredAgent(
                scenario_key=scenario_key,
                agent_id=agent_id,
                name=name,
                owner=owner,
                priority=priority,
                tech_stack=tech_stack,
                description=description,
                handler=fn,
            )
            return fn

        return decorator

    def get(self, scenario_key: str) -> RegisteredAgent:
        if scenario_key not in self._agents:
            raise KeyError(f"未注册的 AI 场景: {scenario_key}")
        return self._agents[scenario_key]

    def list_metadata(self) -> list[dict[str, Any]]:
        return sorted(
            [
                {
                    "scenario_key": a.scenario_key,
                    "agent_id": a.agent_id,
                    "name": a.name,
                    "owner": a.owner,
                    "priority": a.priority,
                    "tech_stack": a.tech_stack,
                    "description": a.description,
                }
                for a in self._agents.values()
            ],
            key=lambda x: x["agent_id"],
        )


tool_registry = ToolRegistry()
agent_registry = AgentRegistry()
