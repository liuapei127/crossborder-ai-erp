from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parents[2]  # backend/
REPO_ROOT = BASE_DIR.parent  # erp-app/


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=[str(REPO_ROOT / ".env"), str(BASE_DIR / ".env")],
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "跨境电商 AI ERP（4 天 MVP · V1.3）"
    app_env: str = "demo"
    brief_user: str = ""
    brief_at: str = "08:30"
    demo_mode: bool = True
    secret_key: str = "dev-demo-secret"

    # Each MySQL database has its own login. Never derive a DSN by changing the schema.
    database_url: str = Field(default=f"sqlite:///{(BASE_DIR / 'data' / 'erp_demo.db').as_posix()}", repr=False)
    demo_database_url: str = Field(default="", repr=False)
    database_target: Literal["configured", "demo"] = "configured"

    # Qwen (Alibaba Cloud DashScope OpenAI-compatible API)
    dashscope_api_key: str = Field(default="", repr=False)  # legacy only
    identity_secret: str = Field(default="", repr=False)
    backend_model_key: str = Field(default="", repr=False)
    model_channel: Literal["off", "mock", "bailian", "bailian_demo"] = "off"
    demo_model_key: str = Field(default="", repr=False)
    model_prices: list[dict] = Field(default_factory=list)
    model_budget_calls: int = Field(default=24, ge=0)
    usage_path: str = ""
    cross_domain: list[str] = Field(default_factory=list)

    @property
    def local_demo(self) -> bool:
        if not self.demo_mode:
            return False
        if self.app_env == "test":
            return self.database_url.startswith("sqlite:") or self.database_url.split("?")[0].endswith("/crossborder_erp_test")
        return self.app_env == "demo" and (self.database_target == "demo" or self.database_url.startswith("sqlite:"))

    @property
    def channel_status(self) -> str:
        import re
        if "plan" in self.llm_base_url.lower() or "coding" in self.llm_base_url.lower():
            return "套餐通道受限"
        if self.model_channel == "mock" and self.local_demo and re.fullmatch(
            r"http://127\.0\.0\.1:[1-9]\d{0,4}/v1", self.llm_base_url
        ):
            return "mock"
        if self.model_channel == "bailian_demo":
            key = self.demo_model_key.strip()
            if (self.app_env == "demo" and self.local_demo and self.database_target == "demo"
                    and self.llm_base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"
                    and key and key not in {self.dashscope_api_key.strip(), self.backend_model_key.strip()}
                    and not key.startswith(('sk-sp-', 'sk-cp-', 'sk-plan-'))):
                return "bailian_demo"
            return "演示百炼未启用：请检查演示库、标准地址及独立 DEMO_MODEL_KEY"
        if (self.model_channel == "bailian" and self.app_env == "production" and not self.demo_mode
                and self.database_target == "configured" and self.backend_model_key.strip()
                and self.backend_model_key.strip() != self.dashscope_api_key.strip()
                and self.llm_base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1"):
            return "bailian"
        return "未启用合规应用通道"
    llm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_model: str = "qwen4-max"
    llm_fast_model: str = "qwen3.8-flash"
    agent08_mode: Literal["auto", "rules", "shadow"] = "auto"
    agent08_timeout_seconds: float = Field(25, ge=1, le=90)
    embedding_model: str = "text-embedding-v3"
    agent12_amazon_store: str = ""
    agent12_amazon_user: str = ""
    agent12_amazon_client_id: str = Field(default="", repr=False)
    agent12_amazon_client_secret: str = Field(default="", repr=False)
    agent12_amazon_refresh_token: str = Field(default="", repr=False)
    agent12_easypost_key: str = Field(default="", repr=False)
    agent12_easypost_routes: str = Field(default="", repr=False)
    agent12_freight_url: str = Field(default="", repr=False)
    agent12_freight_token: str = Field(default="", repr=False)
    llm_timeout_seconds: int = 30
    llm_enable_thinking: bool = False

    # RAG settings (defaults to <repo_root>/docs containing 业务名词.md & 业务流程.md)
    rag_docs_dir: str = str(REPO_ROOT / "docs")
    knowledge_dir: Path = BASE_DIR / "data" / "knowledge"
    rag_chunk_size: int = 500
    rag_chunk_overlap: int = 80
    rag_online_demo: bool = False
    rag_backend: Literal["local", "milvus"] = "local"
    rag_warmup_enabled: bool = True
    rag_search_concurrency: int = Field(8, ge=1, le=32)
    rag_query_batch_size: int = Field(8, ge=1, le=8)
    rag_queue_timeout_ms: int = Field(1000, ge=0, le=5000)
    rag_probe_interval_seconds: float = Field(15, ge=1, le=300)
    rag_retry_seconds: float = Field(30, ge=1, le=300)
    rag_lookup_timeout_seconds: float = Field(5, gt=0, le=60)
    copilot_joint_enabled: bool | None = None  # unset: local demo/test only
    copilot_demo_router: bool = False
    copilot_v4_ir_enabled: bool = True  # set COPILOT_V4_IR_ENABLED=false to roll back to V3 router
    copilot_joint_budget_seconds: float = 5.0  # shared across ERP, retrieval and supplement

    # Optional Offline Self-Training / Local Intent Shadow Router
    copilot_local_classifier_mode: Literal["off", "shadow", "canary"] = "off"
    copilot_local_classifier_path: str = ""
    copilot_learning_dir: Path = BASE_DIR / "data" / "learning"

    milvus_uri: str = "http://127.0.0.1:19530"
    milvus_token: str = Field(default="", repr=False)
    bge_model_path: str = "BAAI/bge-large-zh-v1.5"
    # Bump when model weights/tokenizer are replaced at the same local path.
    bge_model_revision: str = "bge-large-zh-v1.5-r1"

    @property
    def rag_database(self) -> str:
        if self.app_env == "test":
            return "crossborder_erp_test"
        return "crossborder_erp_demo" if self.database_target == "demo" else "crossborder_erp"

    # Optional Redis (short-term Copilot memory & AI rate limit; falls back to in-memory)
    redis_url: str = Field(default="", repr=False)
    redis_memory_ttl_seconds: int = 7200
    ai_rate_limit_per_minute: int = 60

    # Optional Observability
    langfuse_enabled: bool = False
    langfuse_public_key: str = ""
    langfuse_secret_key: str = Field(default="", repr=False)
    langfuse_host: str = "https://cloud.langfuse.com"

    def model_label(self, name: str) -> str:
        """Keep the transport visible to all agents, including structured-output graphs."""
        return ("mock:" if self.model_channel == "mock" else "qwen:") + name

    @property
    def qwen_enabled(self) -> bool:
        # Existing test doubles select the planner without creating an HTTP client.
        if self.app_env == 'test' and self.model_channel == 'off' and self.local_demo:
            return bool(self.dashscope_api_key.strip())
        return self.channel_status in {"mock", "bailian", "bailian_demo"}


settings = Settings()
