import { useId, useLayoutEffect, useRef, useState } from "react";
import { Check, ChevronDown } from "lucide-react";
import { ProductThumb } from "../catalog/ProductThumb";

export type WorkbenchSku = {
  sku_code: string;
  title: string;
  product_name: string;
  status: string;
};

type Props = {
  label: string;
  options: WorkbenchSku[] | null;
  value: string;
  required: boolean;
  error: string;
  onChange: (value: string) => void;
};

export function WorkbenchSkuInput({ label, options, value, required, error, onChange }: Props) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [above, setAbove] = useState(false);
  const [active, setActive] = useState(-1);
  const [filtering, setFiltering] = useState(false);
  const previous = useRef(value);
  const selected = options?.find(item => item.sku_code.toLowerCase() === value.trim().toLowerCase());
  const query = open && filtering ? value.trim().toLowerCase() : "";
  const matches = (options ?? []).filter(item =>
    [item.sku_code, item.title, item.product_name].some(field => field?.toLowerCase().includes(query))
  );
  const rows = !required && !query ? [null, ...matches] : matches;
  const display = selected ? [selected.sku_code, selected.product_name || selected.title].join(" · ") : value;

  useLayoutEffect(() => {
    if ((!open || !filtering) && document.activeElement === input.current) input.current?.select();
  }, [open, filtering]);

  function show() {
    if (open || !options) return;
    const rect = input.current!.getBoundingClientRect();
    previous.current = value;
    setAbove(window.innerHeight - rect.bottom < 280 && rect.top > window.innerHeight - rect.bottom);
    setFiltering(false);
    setActive(-1);
    setOpen(true);
  }

  function choose(code: string) {
    onChange(code);
    setOpen(false);
    setActive(-1);
  }

  return <div className="relative min-w-0">
    <div className="relative">
      <input ref={input} type="text" role="combobox" aria-label={label} aria-required={required}
        aria-expanded={open} aria-autocomplete="list" aria-controls={open ? id : undefined}
        aria-activedescendant={open && active >= 0 ? id + "-" + active : undefined}
        aria-invalid={!!error} aria-describedby={error && !open ? id + "-error" : undefined}
        className="w-full min-w-0 text-ellipsis focus:outline-2 focus:outline-indigo-400"
        style={{ paddingRight: options ? 36 : 10 }} autoComplete="off" spellCheck={false}
        placeholder={open ? "搜索 SKU 或商品名" : required ? "请选择补货商品" : "全部授权商品"}
        value={open ? value : display}
        onFocus={show}
        onClick={show}
        onBlur={() => setOpen(false)}
        onChange={e => { show(); setFiltering(true); setActive(-1); onChange(e.target.value); }}
        onKeyDown={e => {
          if (e.nativeEvent.isComposing || !options) return;
          if (e.key === "Escape" && open) {
            e.preventDefault();
            choose(previous.current);
          } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            show();
            if (!rows.length) return;
            const next = e.key === "ArrowDown" ? (active + 1) % rows.length : active <= 0 ? rows.length - 1 : active - 1;
            setActive(next);
            requestAnimationFrame(() => document.getElementById(id + "-" + next)?.scrollIntoView({ block: "nearest" }));
          } else if (open && e.key === "Enter") {
            e.preventDefault();
            if (active < 0 && !query) {
              setOpen(false);
              return;
            }
            const row = active >= 0 ? rows[active] : selected ?? matches[0];
            if (row !== undefined) choose(row?.sku_code ?? "");
          }
        }}
      />
      {options && <button type="button" aria-label={label + "列表"} tabIndex={-1}
        className="absolute inset-y-0 right-0 grid w-9 place-items-center rounded-lg text-slate-500 hover:text-indigo-600"
        onMouseDown={e => e.preventDefault()}
        onClick={() => {
          if (open) setOpen(false);
          else { input.current?.focus(); show(); }
        }}>
        <ChevronDown size={16} className={open ? "rotate-180" : ""} />
      </button>}
      {open && <div id={id} role="listbox" aria-label={label + "选项"}
        className={`absolute inset-x-0 z-20 max-h-[min(17rem,45vh)] overflow-y-auto overscroll-contain rounded-lg border border-slate-200 bg-white p-1 text-xs shadow-lg ${above ? "bottom-full mb-1" : "top-full mt-1"}`}
        onMouseDown={e => e.preventDefault()}>
        {rows.map((row, i) => {
          const code = row?.sku_code ?? "";
          return <div role="option" key={code} id={id + "-" + i} aria-selected={value === code}
            className={`grid cursor-pointer grid-cols-[1fr_auto] items-center gap-1 rounded-md p-2 hover:bg-indigo-50 aria-selected:text-indigo-700 ${active === i ? "bg-indigo-50" : ""}`}
            onClick={() => choose(code)}>
            {row ? <div className="inline-flex min-w-0 items-center">
              <ProductThumb code={code} size={28} />
              <div className="min-w-0"><b>{code}</b><div className="text-slate-600">{row.title || row.product_name}</div></div>
            </div> : "全部授权商品"}
            {value === code && <Check size={15} />}
          </div>;
        })}
        {!rows.length && <p className="p-2 text-slate-500">未找到匹配的授权商品</p>}
      </div>}
    </div>
    {error && !open && <p id={id + "-error"} className="mt-1 text-xs text-amber-800">{error}</p>}
  </div>;
}
