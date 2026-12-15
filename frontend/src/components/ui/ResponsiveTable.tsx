import { useLayoutEffect, useRef, type ComponentPropsWithoutRef } from "react";
import "./responsive-table.css";

/**
 * Reuse the rendered headings as mobile field captions. Taking them from the
 * table keeps conditional columns (permissions, currencies) aligned with data.
 * The original thead remains available to assistive technology.
 */
export function ResponsiveTable({ className = "", ...props }: ComponentPropsWithoutRef<"table">) {
  const ref = useRef<HTMLTableElement>(null);
  useLayoutEffect(() => {
    const table = ref.current;
    const headings = table?.tHead?.rows[0];
    if (!table || !headings) return;
    const labels = Array.from(headings.cells, cell =>
      cell.getAttribute("aria-label") || cell.textContent?.trim() || "");
    for (const header of headings.cells) {
      header.toggleAttribute("data-actions", /操作|动作/.test(labels[header.cellIndex]));
    }
    for (const body of table.tBodies) {
      for (const row of body.rows) {
        let column = 0;
        for (const cell of row.cells) {
          const label = cell.colSpan > 1 ? "" : labels[column] ?? "";
          if (cell.dataset.column !== label) cell.dataset.column = label;
          column += cell.colSpan;
        }
      }
    }
  }, [props.children]);

  return <table {...props} role="table" ref={ref} className={`responsive-table ${className}`}/>;
}
