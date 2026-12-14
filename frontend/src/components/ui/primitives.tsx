import { useEffect, useId, useRef, useState, type ButtonHTMLAttributes, type HTMLAttributes, type ReactNode } from "react";
import { Check, Copy, Download, HelpCircle, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { exportCsv } from "@/lib/api";

export function Card({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return (
    <div
      className={cn("v-card rounded-xl border border-[#E7E9F1] bg-white shadow-[0_1px_2px_rgba(23,24,38,0.04)]", className)}
      {...props}
    />
  );
}

export function CardHeader({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("v-card-head border-b border-slate-100 px-5 py-3.5", className)} {...props} />;
}

export function CardContent({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("v-card-body p-5", className)} {...props} />;
}

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "primary" | "secondary" | "outline" | "danger" | "ghost";
  size?: "sm" | "md";
}

export function Button({
  variant = "primary",
  size = "md",
  className,
  type = "button",
  ...props
}: ButtonProps) {
  const styles = {
    primary: "bg-indigo-600 text-white hover:bg-indigo-700 shadow-xs",
    secondary: "bg-slate-900 text-white hover:bg-slate-800",
    outline: "border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 hover:border-slate-300",
    danger: "bg-rose-600 text-white hover:bg-rose-700",
    ghost: "text-slate-600 hover:bg-slate-100 hover:text-slate-900",
  };
  const sizes = {
    sm: "h-8 px-3 text-xs",
    md: "h-9 px-4 text-sm",
  };
  return (
    <button
      type={type}
      className={cn(
        "v-btn inline-flex items-center justify-center gap-1.5 rounded-lg font-medium transition duration-150 focus-visible:ring-2 focus-visible:ring-indigo-500/40 focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-50 cursor-pointer",
        styles[variant],
        sizes[size],
        className,
      )}
      {...props}
    />
  );
}

export type BadgeTone = "slate" | "indigo" | "emerald" | "amber" | "rose" | "sky";

export function Badge({
  children,
  tone = "slate",
  className,
}: {
  children: ReactNode;
  tone?: BadgeTone;
  className?: string;
}) {
  const map: Record<BadgeTone, string> = {
    slate: "bg-slate-100 text-slate-700 border-slate-200",
    indigo: "bg-indigo-50 text-indigo-700 border-indigo-200",
    emerald: "bg-emerald-50 text-emerald-700 border-emerald-200",
    amber: "bg-amber-50 text-amber-800 border-amber-200",
    rose: "bg-rose-50 text-rose-700 border-rose-200",
    sky: "bg-sky-50 text-sky-700 border-sky-200",
  };
  return (
    <span data-badge={tone}
      className={cn(
        "inline-flex items-center rounded-md border px-2 py-0.5 text-xs font-medium",
        map[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

export function KpiCard({
  label,
  value,
  sub,
  badge,
  badgeTone = "slate",
  sparkline,
  accent = "default",
  onClick,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  badge?: ReactNode;
  badgeTone?: BadgeTone;
  sparkline?: ReactNode;
  accent?: "default" | "indigo" | "rose" | "amber" | "emerald";
  onClick?: () => void;
}) {
  const borderMap = {
    default: "border-[#E7E9F1]",
    indigo: "border-indigo-200/90",
    rose: "border-rose-200/90",
    amber: "border-amber-200/90",
    emerald: "border-emerald-200/90",
  };
  return (
    <Card
      onClick={onClick}
      className={cn(
        borderMap[accent],
        onClick && "cursor-pointer transition hover:border-indigo-300 hover:shadow-sm",
      )}
    >
      <CardContent className="p-4">
        <div className="flex items-start justify-between gap-2">
          <span className="text-xs font-medium text-[#64748B]">{label}</span>
          {badge && <Badge tone={badgeTone} className="shrink-0 whitespace-nowrap">{badge}</Badge>}
        </div>
        <div className="mt-2 flex items-end justify-between gap-3">
          <div className="min-w-0">
            <div className="text-xl font-bold tracking-tight text-[#171826] tabular-nums">{value}</div>
            {sub && <div className="mt-1 text-xs text-[#64748B]">{sub}</div>}
          </div>
          {sparkline && <div className="shrink-0">{sparkline}</div>}
        </div>
      </CardContent>
    </Card>
  );
}

export function ScopePopover({
  label = "口径说明",
  title,
  children,
}: {
  label?: string;
  title: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div ref={wrapRef} className="relative inline-block">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-[#64748B] transition hover:border-indigo-300 hover:text-indigo-700 cursor-pointer"
      >
        <HelpCircle className="h-3.5 w-3.5 text-indigo-500" />
        {label}
      </button>
      {open && (
        <div
          role="region"
          aria-label={title}
          className="absolute left-0 top-full z-40 mt-2 w-80 sm:w-96 rounded-xl border border-slate-200 bg-white p-4 text-xs leading-relaxed text-slate-600 shadow-xl"
        >
          <div className="mb-1.5 flex items-center justify-between">
            <span className="font-semibold text-slate-900">{title}</span>
            <button
              type="button"
              aria-label="关闭说明"
              onClick={() => setOpen(false)}
              className="rounded p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700 cursor-pointer"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="space-y-1.5">{children}</div>
        </div>
      )}
    </div>
  );
}

export function SubTabs<T extends string>({
  tabs,
  active,
  onChange,
  ariaLabel = "子页签导航",
}: {
  tabs: { key: T; label: string; badge?: string | number; alert?: boolean }[];
  active: T;
  onChange: (key: T) => void;
  ariaLabel?: string;
}) {
  return (
    <nav aria-label={ariaLabel} className="flex gap-1 overflow-x-auto border-b border-slate-200">
      {tabs.map((t) => {
        const isCurrent = active === t.key;
        return (
          <button
            key={t.key}
            type="button"
            aria-current={isCurrent ? "page" : undefined}
            onClick={() => onChange(t.key)}
            className={cn(
              "flex shrink-0 items-center gap-1.5 border-b-2 px-3.5 py-2.5 text-xs font-semibold transition cursor-pointer",
              isCurrent
                ? "border-indigo-600 text-indigo-700"
                : "border-transparent text-[#64748B] hover:border-slate-300 hover:text-slate-900",
            )}
          >
            <span>{t.label}</span>
            {t.badge !== undefined && (
              <span
                className={cn(
                  "rounded-full px-1.5 py-0.2 text-[10px] tabular-nums",
                  t.alert
                    ? "bg-rose-100 text-rose-700"
                    : isCurrent
                      ? "bg-indigo-100 text-indigo-700"
                      : "bg-slate-100 text-slate-600",
                )}
              >
                {t.badge}
              </span>
            )}
          </button>
        );
      })}
    </nav>
  );
}

export function PillSwitch<T extends string>({
  options,
  value,
  onChange,
  ariaLabel = "视图切换",
}: {
  options: { key: T; label: string; count?: number }[];
  value: T;
  onChange: (key: T) => void;
  ariaLabel?: string;
}) {
  return (
    <div role="group" aria-label={ariaLabel} className="inline-flex flex-wrap items-center gap-1 rounded-lg border border-slate-200 bg-slate-50 p-1">
      {options.map((opt) => {
        const selected = value === opt.key;
        return (
          <button
            key={opt.key}
            type="button"
            aria-pressed={selected}
            onClick={() => onChange(opt.key)}
            className={cn(
              "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition cursor-pointer",
              selected
                ? "bg-white text-indigo-700 shadow-xs ring-1 ring-slate-200"
                : "text-[#64748B] hover:text-slate-900",
            )}
          >
            <span>{opt.label}</span>
            {opt.count !== undefined && (
              <span className="rounded bg-slate-100 px-1 text-[10px] tabular-nums text-slate-600">{opt.count}</span>
            )}
          </button>
        );
      })}
    </div>
  );
}

export function AccessibleModal({
  title,
  subtitle,
  children,
  onClose,
  drawer = false,
  dismissible = true,
  maxWidth = "max-w-2xl",
}: {
  title: string;
  subtitle?: string;
  children: ReactNode;
  onClose: () => void;
  drawer?: boolean;
  dismissible?: boolean;
  maxWidth?: string;
}) {
  const panelRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  const headingId = useId();

  useEffect(() => {
    const previousFocus = document.activeElement as HTMLElement | null;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    const focusables = () =>
      Array.from(
        panelRef.current?.querySelectorAll<HTMLElement>(
          'input:not(:disabled), select:not(:disabled), textarea:not(:disabled), button:not(:disabled), [tabindex="0"]',
        ) || [],
      );

    requestAnimationFrame(() => {
      const firstInput = panelRef.current?.querySelector<HTMLElement>(
        "input:not(:disabled), select:not(:disabled), textarea:not(:disabled)",
      );
      if (firstInput) firstInput.focus();
      else panelRef.current?.focus();
    });

    const onKeyDown = (e: KeyboardEvent) => {
      if (dismissible && e.key === "Escape") {
        e.stopPropagation();
        closeRef.current();
        return;
      }
      if (e.key === "Tab") {
        const list = focusables();
        if (!list.length) return;
        const first = list[0];
        const last = list[list.length - 1];
        if (e.shiftKey && (document.activeElement === first || document.activeElement === panelRef.current)) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && (document.activeElement === last || document.activeElement === panelRef.current)) {
          e.preventDefault();
          first.focus();
        }
      }
    };

    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.body.style.overflow = prevOverflow;
      document.removeEventListener("keydown", onKeyDown);
      previousFocus?.focus();
    };
  }, [dismissible]);

  return (
    <div
      className={cn(
        "fixed inset-0 z-50 flex bg-slate-950/35 backdrop-blur-[1px]",
        drawer ? "justify-end" : "items-center justify-center p-4",
      )}
      onMouseDown={(e) => {
        if (dismissible && e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={headingId}
        tabIndex={-1}
        className={cn(
          "flex max-h-full w-full flex-col overflow-hidden bg-white shadow-2xl outline-none",
          drawer ? cn(maxWidth, "h-full border-l border-slate-200") : cn(maxWidth, "rounded-2xl border border-slate-200"),
        )}
      >
        <div className="flex shrink-0 items-center justify-between gap-4 border-b border-slate-200 bg-slate-50/80 px-5 py-3.5">
          <div>
            <h2 id={headingId} className="text-sm font-bold text-[#171826]">
              {title}
            </h2>
            {subtitle && <p className="mt-0.5 text-xs text-[#64748B]">{subtitle}</p>}
          </div>
          {dismissible && <Button variant="ghost" size="sm" aria-label="关闭弹窗" onClick={onClose}>
            <X className="h-4 w-4" />
          </Button>}
        </div>
        <div className="flex-1 overflow-y-auto p-5">{children}</div>
      </div>
    </div>
  );
}

export function CopyCode({ text, className }: { text: string; className?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      title={`点击复制 ${text}`}
      onClick={(e) => {
        e.stopPropagation();
        navigator.clipboard?.writeText(text);
        setCopied(true);
        setTimeout(() => setCopied(false), 1200);
      }}
      className={cn(
        "group inline-flex items-center gap-1 font-mono text-xs font-semibold text-slate-800 hover:text-indigo-700 cursor-pointer",
        className,
      )}
    >
      <span>{text}</span>
      {copied ? (
        <Check className="h-3 w-3 text-emerald-600" />
      ) : (
        <Copy className="h-3 w-3 text-slate-400 opacity-0 transition group-hover:opacity-100" />
      )}
    </button>
  );
}

export function CsvExportButton({
  filename,
  headers,
  rows,
  label = "导出 CSV",
  disabled = false,
}: {
  filename: string;
  headers: string[];
  rows: (string | number | null | undefined)[][];
  label?: string;
  disabled?: boolean;
}) {
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={disabled || rows.length === 0}
      onClick={() => exportCsv(filename, headers, rows)}
    >
      <Download className="h-3.5 w-3.5" />
      {label}
    </Button>
  );
}

export const erpInputClass =
  "h-9 w-full rounded-lg border border-slate-300 bg-white px-3 text-xs text-slate-800 outline-none transition focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100 disabled:bg-slate-100 disabled:text-slate-500";
export const erpSelectClass =
  "h-9 rounded-lg border border-slate-300 bg-white px-2.5 text-xs text-slate-800 outline-none transition focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100 cursor-pointer";
