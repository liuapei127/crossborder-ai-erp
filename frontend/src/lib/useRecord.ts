import { useEffect, useRef, useState } from "react";
import { apiFetch } from "./api";

// Retry the same payload with the same key, including after a lost response.
export function useRecord<T>(path: string, saved: (row: T) => void) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const pending = useRef(false);
  const active = useRef(true);
  const previous = useRef({ payload: "", key: "" });
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  async function submit(data: object) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError("");
    const payload = path + JSON.stringify(data);
    if (previous.current.payload !== payload) previous.current = { payload, key: crypto.randomUUID() };
    try {
      const row = await apiFetch<T>(path, {
        method: "POST", body: JSON.stringify({ ...data, request_key: previous.current.key }),
      });
      if (active.current) saved(row);
    } catch (err) {
      if (active.current) setError(err instanceof Error ? err.message : String(err));
    } finally {
      pending.current = false;
      if (active.current) setBusy(false);
    }
  }
  return { busy, error, submit };
}
