from __future__ import annotations

"""
LangChain 统一模型工厂（默认对接阿里云百炼通义千问 Qwen OpenAI 兼容接口）。
- 当 .env 配置了 DASHSCOPE_API_KEY 时：使用 LangChain ChatOpenAI 调用真实 Qwen（qwen-plus / qwen-turbo）。
- 当未配置 Key 或远程超时/报错时：优雅降级，返回 None 交由业务确定性规则/模板兜底，确保系统永远不崩且不编造数字。
"""

import logging
from typing import TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from pydantic import BaseModel

from app.core.config import settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


def get_qwen_chat_model(*, fast: bool = False, temperature: float = 0.2,
                        timeout: float | None = None, max_retries: int = 1) -> ChatOpenAI | None:
    if not settings.qwen_enabled:
        return None
    model_name = settings.llm_fast_model if fast else settings.llm_model
    return ChatOpenAI(
        model=model_name,
        api_key=settings.dashscope_api_key,
        base_url=settings.llm_base_url,
        temperature=temperature,
        timeout=timeout or settings.llm_timeout_seconds,
        max_retries=max_retries,
        extra_body={"enable_thinking": settings.llm_enable_thinking},
    )


def get_qwen_embeddings() -> OpenAIEmbeddings | None:
    if not settings.qwen_enabled:
        return None
    return OpenAIEmbeddings(
        model=settings.embedding_model,
        api_key=settings.dashscope_api_key,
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
) -> tuple[str, str]:
    """
    通过 LangChain 调用 Qwen 生成中文业务分析文本。
    返回 (text, model_used)。
    """
    llm = (get_qwen_chat_model(fast=fast,timeout=timeout,max_retries=0)
           if timeout else get_qwen_chat_model(fast=fast))
    if llm is None:
        return fallback_text, "deterministic-fallback (未配置 DASHSCOPE_API_KEY)"
    try:
        resp = llm.invoke([
            SystemMessage(content=system_prompt),
            HumanMessage(content=user_prompt),
        ])
        content = resp.content if isinstance(resp.content, str) else str(resp.content)
        model_label = settings.llm_fast_model if fast else settings.llm_model
        return content.strip() or fallback_text, f"qwen:{model_label}"
    except Exception as exc:
        logger.warning("Qwen 调用失败，自动降级为确定性输出: %s", exc)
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
        return result, f"qwen:{model_label}"
    except Exception as exc:
        logger.warning("Qwen 结构化输出失败，自动降级: %s", exc)
        return None, "deterministic-fallback (Schema校验降级)"
