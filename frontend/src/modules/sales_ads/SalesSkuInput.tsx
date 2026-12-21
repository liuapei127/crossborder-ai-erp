import { useEffect, useId, useRef, useState } from 'react';
import { Check, ChevronDown } from 'lucide-react';
import { apiFetch } from '@/lib/api';

type Props = {
  store: string;
  canReadCatalog: boolean;
  codes: string[];
  value: string;
  onChange: (value: string) => void;
  inputClass: string;
};

export function SalesSkuInput({ store, canReadCatalog, codes, value, onChange, inputClass }: Props) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [listed, setListed] = useState<string[]>([]);
  // Only typing filters the list. Reopening a selected SKU must show the other choices.
  const [filter, setFilter] = useState<string | null>(null);
  const [active, setActive] = useState(-1);
  const open = filter !== null;

  useEffect(() => {
    if (!canReadCatalog) return;
    const controller = new AbortController();
    const query = store ? '?store_id=' + encodeURIComponent(store) : '';
    apiFetch<{ items: { sku_code: string }[] }>('/api/catalog/listings' + query, { signal: controller.signal })
      .then(({ items }) => setListed(items.map(item => item.sku_code)))
      .catch(() => {
        // Order and investigation codes remain usable when the catalog is unavailable.
        if (!controller.signal.aborted) setListed([]);
      });
    return () => controller.abort();
  }, [canReadCatalog, store]);

  const search = filter?.trim().toLowerCase() || '';
  const matches = [...new Set([...listed, ...codes])].sort()
    .filter(code => code.toLowerCase().includes(search));
  const options = search ? matches : ['', ...matches];

  function show(next: string | null) {
    setFilter(next);
    setActive(-1);
  }

  function choose(code: string) {
    if (code !== value) onChange(code);
    show(null);
    input.current?.focus();
  }

  return (
    <div className="relative min-w-0 text-[11.5px] font-medium text-slate-600">
      <label htmlFor={id}>SKU（选填）</label>
      <input
        ref={input} id={id} className={inputClass} style={{ paddingRight: 36 }}
        role="combobox" aria-expanded={open} aria-autocomplete="list"
        aria-controls={open ? id + '-list' : undefined}
        aria-activedescendant={active >= 0 ? id + '-' + active : undefined}
        autoComplete="off" spellCheck={false} placeholder="全部 SKU（如 SKU-A100）"
        value={value}
        onClick={() => show('')}
        onBlur={() => show(null)}
        onChange={e => { onChange(e.target.value); show(e.target.value); }}
        onKeyDown={e => {
          if (e.nativeEvent.isComposing) return;
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            if (!open) setFilter('');
            const count = options.length;
            if (!count) return;
            const next = e.key === 'ArrowDown' ? (active + 1) % count : active <= 0 ? count - 1 : active - 1;
            setActive(next);
            requestAnimationFrame(() => document.getElementById(id + '-' + next)?.scrollIntoView({ block: 'nearest' }));
          } else if (open && e.key === 'Enter' && options[active] !== undefined) {
            e.preventDefault();
            choose(options[active]);
          } else if (open && e.key === 'Escape') {
            e.preventDefault();
            show(null);
          } else if (e.key === 'Enter') {
            show(null);
          }
        }}
      />
      <button
        type="button" tabIndex={-1} aria-label="切换 SKU 列表" aria-expanded={open}
        className="absolute right-0 bottom-0 grid size-9 place-items-center rounded-lg hover:bg-indigo-50"
        onMouseDown={e => e.preventDefault()}
        onClick={() => { input.current?.focus(); show(filter === '' ? null : ''); }}
      >
        <ChevronDown size={15} className={open ? 'rotate-180' : ''} />
      </button>
      {open && (
        <div id={id + '-list'} role="listbox" aria-label="SKU 选项"
          className="absolute inset-x-0 top-full z-10 mt-1 max-h-56 overflow-y-auto rounded-lg border border-slate-200 bg-white p-1 text-xs text-slate-800 shadow-lg"
          onMouseDown={e => e.preventDefault()}
        >
          {options.map((code, index) => (
            <div key={code} id={id + '-' + index} role="option" aria-selected={code === value}
              className={`flex cursor-pointer items-center justify-between gap-1 rounded-md px-2 py-2 hover:bg-indigo-50 aria-selected:text-indigo-700 ${index === active ? 'bg-indigo-100' : ''}`}
              onClick={() => choose(code)}
            >
              <span className="break-all">{code || '全部 SKU'}</span>
              {code === value && <Check size={14} className="shrink-0" />}
            </div>
          ))}
          {!matches.length && <div className="px-2 py-2 text-slate-500">暂无匹配项，可手动输入 SKU</div>}
        </div>
      )}
    </div>
  );
}
