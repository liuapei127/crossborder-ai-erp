import { useEffect, useRef, useState } from "react";
import { LoaderCircle } from "lucide-react";
import { runAIScenario, streamAnswer, type AgentProgress } from "@/lib/api";

export function StreamPreview({ progress }: { progress: AgentProgress }) {
  const text = "【演示数据】".startsWith(progress.text) ? "" : progress.text.replace(/^【演示数据】\s*/, "");
  return <div className="min-w-0 space-y-2 text-sm">
    <div role="status" className="flex items-center gap-2 text-xs text-slate-600">
      <LoaderCircle aria-hidden size={14} className="shrink-0 motion-safe:animate-spin" />
      演示数据 · {progress.status}…
    </div>
    {text && <div aria-live="off" className="whitespace-pre-wrap leading-6 text-slate-800 [overflow-wrap:anywhere]">
      {text}<span aria-hidden className="ml-0.5 inline-block h-4 w-0.5 translate-y-0.5 bg-indigo-600 motion-safe:animate-pulse" />
    </div>}
  </div>;
}

export function useAgentStream() {
  const [progress, setProgress] = useState<AgentProgress>();
  const current = useRef<AbortController | null>(null);
  useEffect(() => () => current.current?.abort(), []);

  async function run(scenario: string | null, payload: Record<string, unknown>, signal?: AbortSignal) {
    signal?.throwIfAborted();
    current.current?.abort();
    const controller = new AbortController();
    current.current = controller;
    const cancel = () => controller.abort();
    signal?.addEventListener("abort", cancel);
    setProgress({status: "正在准备分析", text: ""});
    try {
      const options = { signal: controller.signal, update: setProgress };
      return scenario === null ? await streamAnswer("/api/ai/chat", payload, options)
        : await runAIScenario(scenario, payload, options);
    } finally {
      signal?.removeEventListener("abort", cancel);
      if (current.current === controller) {
        current.current = null;
        setProgress(undefined);
      }
    }
  }

  const preview = progress && <div className="my-3 rounded-xl border border-slate-200 bg-white p-4">
    <StreamPreview progress={progress} />
  </div>;
  const chat = (payload: Record<string, unknown>) => run(null, payload);
  return { run, chat, preview };
}
