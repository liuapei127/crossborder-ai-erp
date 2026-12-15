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
    )

    app_name: str = "跨境电商 AI ERP（4 天 MVP · V1.3）"
    app_env: str = "demo"
    demo_mode: bool = True
    secret_key: str = "dev-demo-secret"

    # Database (SQLite by default; switch to PostgreSQL via DATABASE_URL)
    database_url: str = f"sqlite:///{(BASE_DIR / 'data' / 'erp_demo.db').as_posix()}"

    # Qwen (Alibaba Cloud DashScope OpenAI-compatible API)
    dashscope_api_key: str = ""
    llm_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_model: str = "qwen-plus"
    llm_fast_model: str = "qwen-turbo"
    embedding_model: str = "text-embedding-v3"
    llm_timeout_seconds: int = 30

    # RAG settings (defaults to <repo_root>/docs containing 业务名词.md & 业务流程.md)
    database_target: Literal["configured", "demo"] = "configured"
    rag_docs_dir: str = str(REPO_ROOT / "docs")
    knowledge_dir: Path = BASE_DIR / "data" / "knowledge"
    rag_chunk_size: int = 500
    rag_chunk_overlap: int = 80
    rag_backend: Literal["local", "milvus"] = "local"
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

    redis_url: str = Field(default="", repr=False)
    redis_memory_ttl_seconds: int = 7200

    # Optional Observability
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    @property
    def qwen_enabled(self) -> bool:
        return bool(self.dashscope_api_key and self.dashscope_api_key.strip())


settings = Settings()
