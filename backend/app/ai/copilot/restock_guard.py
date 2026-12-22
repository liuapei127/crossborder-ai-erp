"""Pre-call constraint checks for read-only replenishment calculations.

Keep extraction local to the legacy text paths. The registry owns all
parameter checks, including disagreements between the quote and the clause.
"""
from __future__ import annotations

from app.ai.registry import tool_registry
from app.ai.runtime.goals import (
    extract_restock_target_days,
    extract_sales_windows,
    has_unparseable_restock_target,
)


def validate_restock_constraints(*, quote: str = "", clause: str = "") -> int | None:
    """Validate explicit restock target and sales-window constraints before tool invocation.

    Returns the explicit target cover days (currently only ``30``) when provided,
    or ``None`` when the caller did not specify an explicit target horizon and may
    use the replenishment tool's default (7-day sales, 30-day target coverage).

    Raises ``ValueError`` if an explicit target cover horizon or sales lookback
    window is unsupported, conflicting, or cannot be reliably parsed.
    """
    quote_targets = extract_restock_target_days(quote) if quote else []
    clause_targets = extract_restock_target_days(clause) if clause else []
    all_targets = list(dict.fromkeys([*quote_targets, *clause_targets]))
    unparseable = not all_targets and any(has_unparseable_restock_target(text) for text in (quote, clause) if text)

    quote_windows = extract_sales_windows(quote) if quote else []
    clause_windows = extract_sales_windows(clause) if clause else []
    all_windows = list(dict.fromkeys([*quote_windows, *clause_windows]))
    # Unequal nonempty sets always contribute at least one distinct extra
    # value. Pass every extra so conflicts take priority over unsupported days.
    target_days = all_targets[0] if all_targets else None
    tool_registry.validate_parameters(
        "get_replenishment_calculation",
        sales_window_days=all_windows[0] if all_windows else None,
        target_cover_days=target_days,
        extra_windows=tuple(all_windows[1:]),
        extra_targets=tuple(all_targets[1:]),
        unparseable_target=unparseable,
    )
    return target_days
