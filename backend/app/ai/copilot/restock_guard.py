"""Pre-call constraint checks for read-only replenishment calculations.

Reuses Window A's shared time-window and target-cover extractors from
``app.ai.runtime.goals`` so plan execution and direct chat routing enforce the
same contract before invoking ``get_replenishment_calculation``.
"""
from __future__ import annotations

from app.ai.runtime.goals import (
    SUPPORTED_RESTOCK_TARGET_DAYS,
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
    if len(all_targets) > 1 or (
        quote_targets and clause_targets and set(quote_targets) != set(clause_targets)
    ):
        raise ValueError("补货测算包含多个冲突的目标覆盖天数，当前仅支持目标覆盖 30 天。")
    if not all_targets and (
        (quote and has_unparseable_restock_target(quote))
        or (clause and has_unparseable_restock_target(clause))
    ):
        raise ValueError("请明确补货测算的目标覆盖天数，当前仅支持目标覆盖 30 天。")

    target_days: int | None = None
    if all_targets:
        target_days = all_targets[0]
        if target_days not in SUPPORTED_RESTOCK_TARGET_DAYS:
            raise ValueError(
                f"当前仅支持目标覆盖 30 天的补货测算，暂不支持按 {target_days} 天测算，请确认目标天数。"
            )

    quote_windows = extract_sales_windows(quote) if quote else []
    clause_windows = extract_sales_windows(clause) if clause else []
    all_windows = list(dict.fromkeys([*quote_windows, *clause_windows]))
    if len(all_windows) > 1 or (
        quote_windows and clause_windows and set(quote_windows) != set(clause_windows)
    ):
        raise ValueError("补货测算包含多个冲突的销量窗口，当前补货测算固定按近 7 天销量计算，请确认后再测算。")
    if all_windows and any(window != 7 for window in all_windows):
        raise ValueError(
            f"当前补货测算固定按近 7 天销量计算，暂不支持按 {all_windows[0]} 天销量测算，请确认后再测算。"
        )

    return target_days
