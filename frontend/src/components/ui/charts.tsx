import { useState } from "react";

export function Sparkline({
  values,
  color = "#4f46e5",
  width = 76,
  height = 28,
}: {
  values: number[];
  color?: string;
  width?: number;
  height?: number;
}) {
  const clean = values.filter((v) => Number.isFinite(v));
  if (clean.length < 2) return null;
  const min = Math.min(...clean);
  const max = Math.max(...clean);
  const span = max - min || 1;
  const pad = 3;
  const pts = clean.map((v, i) => {
    const x = pad + (i / (clean.length - 1)) * (width - pad * 2);
    const y = height - pad - ((v - min) / span) * (height - pad * 2);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const area = `${pad},${height - pad} ${pts.join(" ")} ${width - pad},${height - pad}`;
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true" className="overflow-visible">
      <polygon points={area} fill={color} fillOpacity="0.1" />
      <polyline fill="none" stroke={color} strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" points={pts.join(" ")} />
    </svg>
  );
}

export interface DualAxisPoint {
  label: string;
  barValue: number;
  barSecondary?: number;
  lineValue: number | null;
  extraNote?: string;
}

export function DualAxisTrendChart({
  data,
  barLabel,
  barSecondaryLabel,
  lineLabel,
  currency = "USD",
  rightMaxPreset,
  lineUnit = "%",
  height = 210,
}: {
  data: DualAxisPoint[];
  barLabel: string;
  barSecondaryLabel?: string;
  lineLabel: string;
  currency?: string;
  rightMaxPreset?: number;
  lineUnit?: string;
  height?: number;
}) {
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  if (!data.length) {
    return <div className="py-10 text-center text-xs text-[#64748B]">当前筛选范围暂无趋势数据</div>;
  }

  const w = 680;
  const h = height;
  const padL = 52;
  const padR = 48;
  const padT = 18;
  const padB = 30;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const maxLeft = Math.max(
    1,
    ...data.map((d) => Math.max(d.barValue || 0, d.barSecondary || 0)),
  ) * 1.15;

  const rawMaxRight = Math.max(0, ...data.map((d) => (d.lineValue !== null && Number.isFinite(d.lineValue) ? d.lineValue : 0)));
  const maxRight = rightMaxPreset
    ? rawMaxRight > rightMaxPreset
      ? Math.ceil(rawMaxRight * 1.15)
      : rightMaxPreset
    : Math.max(10, Math.ceil(rawMaxRight * 1.2));

  const stepX = plotW / data.length;
  const barW = Math.min(24, Math.max(8, stepX * (barSecondaryLabel ? 0.28 : 0.42)));

  const linePts = data
    .map((d, i) => {
      if (d.lineValue === null || !Number.isFinite(d.lineValue)) return null;
      const cx = padL + stepX * i + stepX / 2;
      const cy = padT + plotH - (Math.min(maxRight, Math.max(0, d.lineValue)) / maxRight) * plotH;
      return { i, cx, cy, val: d.lineValue };
    })
    .filter((p): p is { i: number; cx: number; cy: number; val: number } => p !== null);

  const active = hoverIdx !== null ? data[hoverIdx] : null;

  return (
    <div className="relative space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[#64748B]">
        <div className="flex flex-wrap items-center gap-3">
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-xs bg-indigo-500" />
            {barLabel} ({currency})
          </span>
          {barSecondaryLabel && (
            <span className="inline-flex items-center gap-1.5">
              <span className="h-2.5 w-2.5 rounded-xs bg-emerald-500/80" />
              {barSecondaryLabel} ({currency})
            </span>
          )}
          <span className="inline-flex items-center gap-1.5">
            <span className="h-0.5 w-3.5 bg-amber-500" />
            {lineLabel} ({lineUnit})
          </span>
        </div>
        {active && (
          <div className="rounded-md border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] font-medium text-slate-800 tabular-nums">
            {active.label}：{barLabel} {currency} {active.barValue.toFixed(2)}
            {barSecondaryLabel && active.barSecondary !== undefined ? ` · ${barSecondaryLabel} ${currency} ${active.barSecondary.toFixed(2)}` : ""}
            {" · "}
            {lineLabel} {active.lineValue !== null ? `${active.lineValue.toFixed(2)}${lineUnit}` : "—"}
          </div>
        )}
      </div>

      <svg viewBox={`0 0 ${w} ${h}`} className="w-full select-none overflow-visible">
        {[0, 0.25, 0.5, 0.75, 1].map((ratio) => {
          const y = padT + plotH - ratio * plotH;
          const leftVal = maxLeft * ratio;
          const rightVal = maxRight * ratio;
          return (
            <g key={ratio}>
              <line x1={padL} y1={y} x2={w - padR} y2={y} stroke="#E7E9F1" strokeDasharray={ratio === 0 ? undefined : "3 3"} />
              <text x={padL - 6} y={y + 3.5} textAnchor="end" className="fill-[#64748B] text-[10px] tabular-nums">
                {leftVal >= 1000 ? `${(leftVal / 1000).toFixed(1)}k` : leftVal.toFixed(0)}
              </text>
              <text x={w - padR + 6} y={y + 3.5} textAnchor="start" className="fill-[#64748B] text-[10px] tabular-nums">
                {maxRight <= 5 ? rightVal.toFixed(1) : rightVal.toFixed(0)}
                {lineUnit}
              </text>
            </g>
          );
        })}

        {data.map((d, i) => {
          const cx = padL + stepX * i + stepX / 2;
          const h1 = (Math.max(0, d.barValue) / maxLeft) * plotH;
          const h2 = d.barSecondary !== undefined ? (Math.max(0, d.barSecondary) / maxLeft) * plotH : 0;
          const isHover = hoverIdx === i;
          return (
            <g
              key={d.label}
              onMouseEnter={() => setHoverIdx(i)}
              onMouseLeave={() => setHoverIdx(null)}
              className="cursor-pointer"
            >
              <rect x={padL + stepX * i} y={padT} width={stepX} height={plotH} fill={isHover ? "#EEF2FF" : "transparent"} opacity={0.6} />
              {barSecondaryLabel && d.barSecondary !== undefined ? (
                <>
                  <rect x={cx - barW - 1} y={padT + plotH - h1} width={barW} height={h1} rx={2.5} fill="#4F46E5" />
                  <rect x={cx + 1} y={padT + plotH - h2} width={barW} height={h2} rx={2.5} fill="#10B981" fillOpacity={0.82} />
                </>
              ) : (
                <rect x={cx - barW / 2} y={padT + plotH - h1} width={barW} height={h1} rx={3} fill="#4F46E5" fillOpacity={0.88} />
              )}
              <text x={cx} y={h - 9} textAnchor="middle" className="fill-[#64748B] text-[10px] tabular-nums">
                {d.label.slice(-5)}
              </text>
            </g>
          );
        })}

        {linePts.length > 1 && (
          <polyline
            fill="none"
            stroke="#F59E0B"
            strokeWidth="2.2"
            strokeLinecap="round"
            strokeLinejoin="round"
            points={linePts.map((p) => `${p.cx.toFixed(1)},${p.cy.toFixed(1)}`).join(" ")}
          />
        )}
        {linePts.map((p) => (
          <circle
            key={p.i}
            cx={p.cx}
            cy={p.cy}
            r={hoverIdx === p.i ? 4.5 : 3}
            fill="#FFFFFF"
            stroke="#D97706"
            strokeWidth="2"
            onMouseEnter={() => setHoverIdx(p.i)}
            onMouseLeave={() => setHoverIdx(null)}
            className="cursor-pointer"
          />
        ))}
      </svg>
    </div>
  );
}

export interface CompareBarRow {
  id: string;
  label: string;
  subLabel?: string;
  primary: number;
  secondary?: number;
  unit?: string;
  status?: "danger" | "warn" | "ok";
  note?: string;
}

export function HorizontalCompareChart({
  rows,
  primaryLegend,
  secondaryLegend,
}: {
  rows: CompareBarRow[];
  primaryLegend: string;
  secondaryLegend?: string;
}) {
  const [hovered, setHovered] = useState<string | null>(null);
  if (!rows.length) {
    return <div className="py-8 text-center text-xs text-[#64748B]">暂无对比数据</div>;
  }
  const minVal = Math.min(0, ...rows.flatMap(r => [r.primary, r.secondary ?? 0]));
  const maxVal = Math.max(0, ...rows.flatMap(r => [r.primary, r.secondary ?? 0]));
  const span = maxVal - minVal || 1;
  const zero = -minVal / span * 100;
  const barStyle = (value: number) => ({
    left: `${zero + Math.min(0, value) / span * 100}%`,
    width: `${Math.abs(value) / span * 100}%`,
  });
  const colorOf = (s?: "danger" | "warn" | "ok") =>
    s === "danger" ? "bg-rose-500" : s === "warn" ? "bg-amber-500" : "bg-indigo-600";

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-4 text-xs text-[#64748B]">
        <span className="inline-flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-xs bg-indigo-600" />
          {primaryLegend}
        </span>
        {secondaryLegend && (
          <span className="inline-flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-xs border border-slate-400 bg-slate-200" />
            {secondaryLegend}
          </span>
        )}
      </div>
      <div className="space-y-2.5">
        {rows.map((r) => {
          return (
            <div
              key={r.id}
              onMouseEnter={() => setHovered(r.id)}
              onMouseLeave={() => setHovered(null)}
              className={`rounded-lg border px-3 py-2 transition ${
                hovered === r.id ? "border-indigo-200 bg-indigo-50/35" : "border-slate-100 bg-slate-50/50"
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="font-semibold text-[#171826]">
                  {r.label}
                  {r.subLabel && <span className="ml-1.5 font-normal text-[#64748B]">{r.subLabel}</span>}
                </div>
                <div className="tabular-nums text-xs">
                  <span className={r.status === "danger" ? "font-bold text-rose-600" : "font-semibold text-slate-900"}>
                    {r.primary}
                    {r.unit || ""}
                  </span>
                  {r.secondary !== undefined && (
                    <span className="text-[#64748B]">
                      {" "}
                      / 基准 {r.secondary}
                      {r.unit || ""}
                    </span>
                  )}
                  {r.note && <span className="ml-2 text-[11px] text-rose-600 font-medium">{r.note}</span>}
                </div>
              </div>
              <div className="relative mt-1.5 h-2.5 w-full overflow-hidden rounded-full bg-slate-200/70">
                {r.secondary !== undefined && (
                  <div
                    className="absolute inset-y-0 rounded-full bg-slate-300/80"
                    style={barStyle(r.secondary)}
                  />
                )}
                <div
                  className={`absolute h-full rounded-full transition-all ${colorOf(r.primary < 0 ? "danger" : r.status)}`}
                  style={barStyle(r.primary)}
                />
                {minVal < 0 && <div className="absolute inset-y-0 w-px bg-slate-600" style={{ left: `${zero}%` }} />}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export interface DonutSlice {
  label: string;
  value: number;
  color: string;
}

export function DonutBreakdownChart({
  slices,
  centerTitle,
  unit = "",
}: {
  slices: DonutSlice[];
  centerTitle: string;
  unit?: string;
}) {
  const activeSlices = slices.filter((s) => s.value > 0);
  const total = activeSlices.reduce((acc, s) => acc + s.value, 0);
  const r = 42;
  const c = 2 * Math.PI * r;
  let offset = 0;

  return (
    <div className="flex flex-wrap items-center gap-5">
      <div className="relative h-28 w-28 shrink-0">
        <svg viewBox="0 0 110 110" className="h-full w-full -rotate-90">
          <circle cx="55" cy="55" r={r} fill="none" stroke="#E7E9F1" strokeWidth="14" />
          {total > 0 &&
            activeSlices.map((s) => {
              const len = (s.value / total) * c;
              const dash = `${len} ${c - len}`;
              const dashOffset = -offset;
              offset += len;
              return (
                <circle
                  key={s.label}
                  cx="55"
                  cy="55"
                  r={r}
                  fill="none"
                  stroke={s.color}
                  strokeWidth="14"
                  strokeDasharray={dash}
                  strokeDashoffset={dashOffset}
                />
              );
            })}
        </svg>
        <div className="absolute inset-0 flex flex-col items-center justify-center text-center">
          <span className="text-[10px] text-[#64748B]">{centerTitle}</span>
          <span className="text-sm font-bold text-[#171826] tabular-nums">
            {total}
            {unit}
          </span>
        </div>
      </div>

      <div className="min-w-[140px] flex-1 space-y-1.5 text-xs">
        {slices.map((s) => (
          <div key={s.label} className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 text-slate-700">
              <span className="h-2.5 w-2.5 rounded-full" style={{ backgroundColor: s.color }} />
              {s.label}
            </span>
            <span className="font-semibold text-[#171826] tabular-nums">
              {s.value}
              {unit}
              {total > 0 && (
                <span className="ml-1 font-normal text-[#64748B]">({Math.round((s.value / total) * 100)}%)</span>
              )}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}
