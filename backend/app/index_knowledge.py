"""Run explicitly with python -m app.index_knowledge. Never run during API startup."""
from app.ai.rag.hybrid_rag import HybridRAGEngine
from app.ai.rag.milvus_store import build_snapshot
from app.core.config import settings


def main():
    engine = HybridRAGEngine()
    if len(engine._discover_markdown_files()) != 2:
        raise RuntimeError("知识库需要业务名词.md 和业务流程.md")
    engine.ensure_indexed()
    print(f"Building {settings.rag_database} ({len(engine.chunks)} chunks)", flush=True)
    build_snapshot(engine.chunks)


if __name__ == "__main__":
    main()
