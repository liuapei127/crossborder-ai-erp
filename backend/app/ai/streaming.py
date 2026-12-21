"""Request-local, opt-in NDJSON for synchronous agent runs."""
import asyncio
import json
import logging
from collections.abc import Callable
from contextvars import ContextVar

import anyio
from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from app.ai.schemas import AIScenarioResponse

MEDIA_TYPE = "application/x-ndjson"
logger = logging.getLogger(__name__)
current: ContextVar["AnswerStream | None"] = ContextVar("answer_stream", default=None)


def progress(label: str):
    if stream := current.get():
        stream.send("status", label)


def preview(summary: str):
    if stream := current.get():
        stream.preview(summary)


class AnswerStream(StreamingResponse):
    """Keep the request DB dependency alive until the single worker exits, even on disconnect."""

    def __init__(self, run: Callable[[], AIScenarioResponse]):
        self.run = run
        self.events = asyncio.Queue()
        self.text = ""
        self.closed = False
        super().__init__(self._lines(), media_type=MEDIA_TYPE,
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    def send(self, kind: str, data):
        if not self.closed:
            self.loop.call_soon_threadsafe(self.events.put_nowait, {"type": kind, "data": data})

    def delta(self, text: str):
        if text:
            self.text += text
            self.send("delta", text)

    def preview(self, summary: str):
        # A retry, a rule fallback or a reviewed answer can replace an earlier preview.
        if not summary.startswith(self.text):
            self.send("reset", "")
            self.text = ""
        for start in range(len(self.text), len(summary), 48):
            self.delta(summary[start:start + 48])

    def _produce(self):
        token = current.set(self)
        try:
            progress("正在核对授权范围内的数据")
            result = self.run()
            self.send("result", result.model_dump(mode="json"))
        except HTTPException as exc:
            self.send("error", {"status": exc.status_code, "detail": exc.detail})
        except Exception:
            logger.exception("Agent stream failed")
            self.send("error", {"status": 500, "detail": "分析未完成，请查看执行记录后重试。"})
        finally:
            current.reset(token)

    async def _lines(self):
        while True:
            event = await self.events.get()
            yield json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n"
            if event["type"] in {"result", "error"}:
                return

    async def __call__(self, scope, receive, send):
        self.loop = asyncio.get_running_loop()
        async with anyio.create_task_group() as group:
            group.start_soon(anyio.to_thread.run_sync, self._produce)
            try:
                await super().__call__(scope, receive, send)
            finally:
                self.closed = True
