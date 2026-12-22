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


@dataclass(frozen=True)
class ToolCapability:
    """Declarative read-only parameter contract enforced uniformly by ToolRegistry."""

    supported_sales_windows: frozenset[int] | None = None
    sales_window_range: tuple[int, int] | None = None
    supported_target_days: frozenset[int] | None = None
    supported_metrics: frozenset[str] = frozenset()
    supported_aggs: frozenset[str] = frozenset()
    required_scopes: frozenset[str] = frozenset()
    read_only: bool = True
    creates_draft: bool = False
    unsupported_window_hint: str = ""
    unsupported_target_hint: str = ""

    def to_metadata(self) -> dict[str, Any]:
        return {
            "supported_sales_windows": (
                sorted(self.supported_sales_windows) if self.supported_sales_windows is not None else None
            ),
            "sales_window_range": list(self.sales_window_range) if self.sales_window_range is not None else None,
            "supported_target_days": (
                sorted(self.supported_target_days) if self.supported_target_days is not None else None
            ),
            "supported_metrics": sorted(self.supported_metrics),
            "supported_aggs": sorted(self.supported_aggs),
            "required_scopes": sorted(self.required_scopes),
            "read_only": self.read_only,
            "creates_draft": self.creates_draft,
        }


BUILTIN_TOOL_CAPABILITIES: dict[str, ToolCapability] = {
    "get_replenishment_calculation": ToolCapability(
        supported_sales_windows=frozenset({7}),
        supported_target_days=frozenset({30}),
        required_scopes=frozenset({"sku"}),
        read_only=True,
        creates_draft=False,
        unsupported_window_hint="当前补货测算固定按近 7 天销量计算，暂不支持按 {window} 天销量测算，请确认后再测算。",
        unsupported_target_hint="当前仅支持目标覆盖 30 天的补货测算，暂不支持按 {target} 天测算，请确认目标天数。",
    ),
    "get_sku_inventory": ToolCapability(
        supported_sales_windows=frozenset({7, 14, 30}),
        supported_metrics=frozenset({"available", "coverage_days", "inbound", "average_age"}),
        supported_aggs=frozenset({"sum", "avg", "min", "max"}),
        read_only=True,
    ),
    "get_sku_sales_metrics": ToolCapability(
        sales_window_range=(1, 30),
        read_only=True,
    ),
    "get_ad_metrics": ToolCapability(
        sales_window_range=(1, 30),
        read_only=True,
    ),
}

_TOOL_DISPLAY_NAMES: dict[str, str] = {
    "get_sku_inventory": "库存查询",
    "get_replenishment_calculation": "补货测算",
    "get_sku_sales_metrics": "销量查询",
    "get_ad_metrics": "广告查询",
}


@dataclass
class RegisteredTool:
    name: str
    owner: str  # 业务域归属（如 procurement | catalog | sales_ads | inventory | finance_rma | core）
    domain: str
    description: str
    mode: str  # read_only | calc | draft_only
    fn: Callable[..., Any]
    capability: ToolCapability | None = None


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
        capability: ToolCapability | None = None,
    ):
        def decorator(fn: Callable[..., Any]):
            self._tools[name] = RegisteredTool(
                name=name,
                owner=owner,
                domain=domain,
                description=description,
                mode=mode,
                fn=fn,
                capability=capability if capability is not None else BUILTIN_TOOL_CAPABILITIES.get(name),
            )
            return fn

        return decorator

    def get_capability(self, name: str) -> ToolCapability | None:
        tool = self._tools.get(name)
        if tool is not None and tool.capability is not None:
            return tool.capability
        return BUILTIN_TOOL_CAPABILITIES.get(name)

    def validate_parameters(
        self,
        name: str,
        *,
        sales_window_days: int | None = None,
        target_cover_days: int | None = None,
        metric: str | None = None,
        agg: str | None = None,
        extra_windows: tuple[int, ...] | list[int] = (),
        extra_targets: tuple[int, ...] | list[int] = (),
        unparseable_target: bool = False,
    ) -> int | None:
        cap = self.get_capability(name)
        label = _TOOL_DISPLAY_NAMES.get(name, "当前查询")

        targets = list(
            dict.fromkeys(t for t in (target_cover_days, *extra_targets) if t is not None)
        )
        if len(targets) > 1:
            if name == "get_replenishment_calculation":
                raise ValueError("补货测算包含多个冲突的目标覆盖天数，当前仅支持目标覆盖 30 天。")
            raise ValueError(f"{label}包含多个冲突的目标覆盖天数，请确认目标天数。")
        if not targets and unparseable_target:
            if name == "get_replenishment_calculation":
                raise ValueError("请明确补货测算的目标覆盖天数，当前仅支持目标覆盖 30 天。")
            raise ValueError(f"请明确{label}的目标覆盖天数。")
        target_days = targets[0] if targets else None
        if target_days is not None:
            if isinstance(target_days, bool) or not isinstance(target_days, int):
                raise ValueError("目标覆盖天数必须为整数。")
            if cap is not None and cap.supported_target_days is not None and target_days not in cap.supported_target_days:
                if cap.unsupported_target_hint:
                    raise ValueError(cap.unsupported_target_hint.format(target=target_days))
                allowed = "、".join(str(d) for d in sorted(cap.supported_target_days))
                raise ValueError(f"{label}仅支持目标覆盖 {allowed} 天，暂不支持 {target_days} 天。")

        windows = list(
            dict.fromkeys(w for w in (sales_window_days, *extra_windows) if w is not None)
        )
        if len(windows) > 1:
            if name == "get_replenishment_calculation":
                raise ValueError("补货测算包含多个冲突的销量窗口，当前补货测算固定按近 7 天销量计算，请确认后再测算。")
            raise ValueError(f"{label}包含多个冲突的销量窗口，请确认后再查询。")
        window_days = windows[0] if windows else None
        if window_days is not None:
            if isinstance(window_days, bool) or not isinstance(window_days, int):
                raise ValueError("销量窗口必须为整数。")
            if cap is not None and cap.supported_sales_windows is not None and window_days not in cap.supported_sales_windows:
                if cap.unsupported_window_hint:
                    raise ValueError(cap.unsupported_window_hint.format(window=window_days))
                allowed = "、".join(str(d) for d in sorted(cap.supported_sales_windows))
                raise ValueError(f"{label}的销量窗口仅支持 {allowed} 天，暂不支持 {window_days} 天。")
            if cap is not None and cap.sales_window_range is not None:
                low, high = cap.sales_window_range
                if not (low <= window_days <= high):
                    if cap.unsupported_window_hint:
                        raise ValueError(cap.unsupported_window_hint.format(window=window_days))
                    raise ValueError(f"{label}的销量窗口仅支持 {low} 至 {high} 天，暂不支持 {window_days} 天。")

        if metric is not None and cap is not None and cap.supported_metrics:
            if metric not in cap.supported_metrics:
                allowed = "、".join(sorted(cap.supported_metrics))
                raise ValueError(f"{label}不支持指标 {metric}，仅支持：{allowed}。")
        if agg is not None and cap is not None and cap.supported_aggs:
            agg_norm = str(agg).lower()
            if agg_norm not in cap.supported_aggs:
                allowed = "、".join(sorted(cap.supported_aggs))
                raise ValueError(f"{label}不支持聚合方式 {agg}，仅支持：{allowed}。")

        return target_days

    def invoke(self, name: str, db: Session, user: UserContext, **kwargs: Any) -> Any:
        if name not in self._tools:
            raise KeyError(f"工具不在白名单中: {name}")
        tool = self._tools[name]
        tracker = active_tool_tracker.get()
        if tracker is None:
            return tool.fn(db=db, user=user, **kwargs)
        return tracker.track(name, lambda: tool.fn(db=db, user=user, **kwargs))

    def list_metadata(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for t in self._tools.values():
            cap = self.get_capability(t.name)
            entry: dict[str, Any] = {
                "name": t.name,
                "owner": t.owner,
                "domain": t.domain,
                "mode": t.mode,
                "description": t.description,
            }
            if cap is not None:
                entry["capability"] = cap.to_metadata()
            items.append(entry)
        return items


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
