import { useEffect, useRef } from "react";
import type { DeepLinkTarget } from "./api";

// The destination may render after a tab change and a separate data request.
// Only move the viewport once per navigation, never on routine data refreshes.
export function useLinkedRecord(target: DeepLinkTarget | null | undefined, ready: boolean) {
  const shown = useRef<number | null>(null);
  useEffect(() => {
    if (!ready || !target?.refId || shown.current === target.nonce) return;
    const match = Array.from(document.querySelectorAll<HTMLElement>("[data-erp-ref]"))
      .find(row => row.dataset.erpRef === target.refId && row.getClientRects().length);
    if (!match) return;
    shown.current = target.nonce;
    match.scrollIntoView({ block: "center", inline: "nearest" });
    match.animate([{ backgroundColor: "#e0e7ff" }, { backgroundColor: "transparent" }], { duration: 2400 });
  });
}
