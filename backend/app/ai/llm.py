from __future__ import annotations

"""
LangChain 统一模型工厂（默认对接阿里云百炼通义千问 Qwen OpenAI 兼容接口）。
- 只使用明确允许的通道，旧套餐密钥不用于后端。
- 当未配置 Key 或远程超时/报错时：优雅降级，返回 None 交由业务确定性规则/模板兜底，确保系统永远不崩且不编造数字。
"""

import logging
import time
import httpx
from app.ai import streaming
from app.ai.meter import active, phase, Request
from typing import TypeVar

from langchain_core.language_models.chat_models import generate_from_stream
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from pydantic import BaseModel

from app.core.config import settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


def _provider_error(exc):
    code = getattr(exc, "status_code", None)
    if code == 400 and (getattr(exc, "code", None) == "Arrearage" or "overdue-payment" in str(exc)):
        return "account_overdue"
    if "Timeout" in type(exc).__name__:
        return "timeout"
    if "Connection" in type(exc).__name__:
        return "connection"
    return "429" if code == 429 else "5xx" if code and code >= 500 else "invalid_response"


class MeteredChat(ChatOpenAI):
    attempts: int = 1

    def _answer_chunks(self, messages, stream, **kwargs):
        for chunk in super()._stream(messages, stream_usage=True, **kwargs):
            if isinstance(chunk.message.content, str):
                stream.delta(chunk.message.content)
            yield chunk

    def _generate(self, messages, **kwargs):
        req = active.get() or Request('unattributed')
        stream = streaming.current.get() if kwargs.pop("public_answer", False) else None
        for retry in range(self.attempts):
            step = req.reserve()
            start = time.monotonic()
            state, usage = 'failed', None
            try:
                stage = phase.get()
                streaming.progress("正在分析业务数据" if stage == "业务处理" else stage)
                if stream:
                    stream.preview("")
                    result = generate_from_stream(self._answer_chunks(messages, stream, **kwargs))
                else:
                    result = super()._generate(messages, **kwargs)
                msg = result.generations[0].message
                usage = msg.usage_metadata
                tools = {t['function']['name'] for t in kwargs.get('tools', []) if 'function' in t}
                if msg.invalid_tool_calls or any(t['name'] not in tools for t in msg.tool_calls):
                    state = 'invalid_tool'
                elif msg.additional_kwargs.get('refusal'):
                    state = 'refused'
                elif not msg.tool_calls and not str(msg.content or '').strip():
                    state = 'empty'
                else:
                    state = 'ok'
                    return result
                raise ValueError(state)
            except Exception as exc:
                if stream:
                    stream.preview("")
                if state == 'failed':
                    state = _provider_error(exc)
                if retry+1 == self.attempts or state not in {'timeout','connection','429','5xx'}:
                    raise RuntimeError(state) from None
            finally:
                req.record(step, self.model_name, retry, int((time.monotonic()-start)*1000), state, usage)
            time.sleep(0.2)


def get_qwen_chat_model(*, fast: bool = False, temperature: float = 0.2,
                        timeout: float | None = None, max_retries: int = 1) -> ChatOpenAI | None:
    channel = settings.channel_status
    if channel not in {'mock', 'bailian', 'bailian_demo'}:
        return None
    model_name = settings.llm_fast_model if fast else settings.llm_model
    key = settings.demo_model_key.strip() if channel == 'bailian_demo' else settings.backend_model_key
    return MeteredChat(
        model=model_name,
        api_key='local' if channel == 'mock' else key,
        http_client=httpx.Client(trust_env=False, follow_redirects=False),
        base_url=settings.llm_base_url,
        temperature=temperature,
        timeout=timeout or settings.llm_timeout_seconds,
        max_retries=0, attempts=1+min(1,max_retries),
        extra_body={"enable_thinking": settings.llm_enable_thinking},
    )


def get_qwen_embeddings() -> OpenAIEmbeddings | None:
    if settings.channel_status not in {'mock', 'bailian'}:
        return None
    return OpenAIEmbeddings(
        model=settings.embedding_model,
        api_key='local' if settings.model_channel == 'mock' else settings.backend_model_key,
        http_client=httpx.Client(trust_env=False, follow_redirects=False), max_retries=0,
        base_url=settings.llm_base_url,
        check_embedding_ctx_length=False,
    )


def invoke_qwen_text(
    system_prompt: str,
    user_prompt: str,
    *,
    fast: bool = False,
    fallback_text: str,
    timeout: float | None = None,
    json_object: bool = False,
    public_answer: bool = False,
) -> tuple[str, str]:
    """
    通过 LangChain 调用 Qwen 生成中文业务分析文本。
    返回 (text, model_used)。
    """
    llm = (get_qwen_chat_model(fast=fast,timeout=timeout,max_retries=0)
           if timeout else get_qwen_chat_model(fast=fast))
    if llm is None:
        return fallback_text, f"deterministic-fallback (规则降级：{settings.channel_status})"
    try:
        if json_object:
            llm = llm.bind(response_format={"type": "json_object"})
        elif public_answer and streaming.current.get() and settings.channel_status != "mock":
            # Only final free text is eligible. Never forward plans, SQL or unvalidated JSON.
            llm = llm.bind(public_answer=True)
        resp = llm.invoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ])
        content = resp.content if isinstance(resp.content, str) else ''
        if not content.strip():
            return fallback_text, 'deterministic-fallback (空响应)'
        model_label = settings.llm_fast_model if fast else settings.llm_model
        return content.strip(), settings.model_label(model_label)
    except Exception as exc:
        logger.warning("模型调用降级: %s", type(exc).__name__)
        return (
            f"{fallback_text}\n\n[注：大模型服务暂不可用，已自动降级为确定性规则结果]",
            "deterministic-fallback (Qwen 降级)",
        )


def invoke_qwen_structured(
    schema: type[T],
    system_prompt: str,
    user_prompt: str,
    *,
    fast: bool = False,
) -> tuple[T | None, str]:
    """LangChain with_structured_output：强制校验 Pydantic Schema。"""
    llm = get_qwen_chat_model(fast=fast, temperature=0.1)
    if llm is None:
        return None, "deterministic-fallback"
    try:
        structured_llm = llm.with_structured_output(schema)
        result = structured_llm.invoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ])
        model_label = settings.llm_fast_model if fast else settings.llm_model
        return schema.model_validate(result), settings.model_label(model_label)
    except Exception as exc:
        logger.warning("模型结构校验降级: %s", type(exc).__name__)
        return None, "deterministic-fallback (Schema校验降级)"
