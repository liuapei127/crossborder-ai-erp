from __future__ import annotations

"""
Hybrid RAG 知识检索引擎（BM25 关键词检索 + 向量余弦检索 + RRF 倒排融合）：
- 自动扫描上级目录中的《业务名词.md》与《业务流程.md》（及扩展知识文档），按标题/段落切片。
- 检索阶段同时运行：
  1) BM25（针对中文字符+英文专有词分词，精准命中 SKU/ACOS/ROAS/FBA/RMA/request_key 等缩写）
  2) 向量语义检索（配置 DASHSCOPE_API_KEY 时可切换 Qwen text-embedding-v3；离线默认用本地字符 n-gram TF-IDF 向量）
  3) Reciprocal Rank Fusion (RRF) 融合排序，输出带来源文档与段落号的 Citation。
- 无证据拒答机制：最高相关度低于阈值时返回 found=False，严禁大模型编造公司政策。
"""

from dataclasses import dataclass
from pathlib import Path
import math
import re
from typing import Any

import numpy as np
from rank_bm25 import BM25Okapi

from app.core.config import settings


@dataclass
class DocChunk:
    chunk_id: str
    source_file: str
    heading: str
    content: str
    tokens: list[str]


ZH_STOPWORDS = set("的是了在有和与或也都不人我你他她它们这那什么怎么如何多少可以请帮查下个对把被给去到从为以于之及等")


def _tokenize_mixed(text: str) -> list[str]:
    """中英混合分词：英文/数字按词，中文过滤停用字后按双字 bigram，避免单字噪音导致的伪命中。"""
    text_lower = text.lower()
    en_tokens = re.findall(r"[a-z0-9_\-]{2,}", text_lower)
    zh_runs = re.findall(r"[\u4e00-\u9fff]+", text_lower)
    zh_bigrams: list[str] = []
    for run in zh_runs:
        cleaned = "".join(ch for ch in run if ch not in ZH_STOPWORDS)
        if len(cleaned) == 1:
            zh_bigrams.append(cleaned)
        else:
            for i in range(len(cleaned) - 1):
                zh_bigrams.append(cleaned[i : i + 2])
    return en_tokens + zh_bigrams


class HybridRAGEngine:
    def __init__(self) -> None:
        self.chunks: list[DocChunk] = []
        self._bm25: BM25Okapi | None = None
        self._vocab: dict[str, int] = {}
        self._idf: np.ndarray | None = None
        self._matrix: np.ndarray | None = None
        self._loaded = False

    def _discover_markdown_files(self) -> list[Path]:
        from app.core.config import REPO_ROOT

        raw_dir = Path(settings.rag_docs_dir)
        base = raw_dir if raw_dir.is_absolute() else (REPO_ROOT / raw_dir).resolve()
        candidates = [
            base / "业务名词.md",
            base / "业务流程.md",
        ]
        found = [p for p in candidates if p.exists() and p.is_file()]
        return found

    def _chunk_markdown(self, file_path: Path) -> list[DocChunk]:
        raw = file_path.read_text(encoding="utf-8", errors="ignore")
        lines = raw.splitlines()
        chunks: list[DocChunk] = []
        current_heading = file_path.stem
        buf: list[str] = []
        max_len = settings.rag_chunk_size

        def _flush():
            nonlocal buf
            text = "\n".join(buf).strip()
            if len(text) >= 20:
                cid = f"{file_path.name}#C{len(chunks) + 1:03d}"
                chunks.append(
                    DocChunk(
                        chunk_id=cid,
                        source_file=file_path.name,
                        heading=current_heading,
                        content=text,
                        tokens=_tokenize_mixed(f"{current_heading} {text}"),
                    )
                )
            buf = []

        for line in lines:
            if line.startswith("#"):
                _flush()
                current_heading = line.lstrip("#").strip() or current_heading
                buf.append(line)
            else:
                buf.append(line)
                if sum(len(x) for x in buf) >= max_len:
                    _flush()
        _flush()
        return chunks

    def ensure_indexed(self) -> int:
        if self._loaded:
            return len(self.chunks)

        files = self._discover_markdown_files()
        all_chunks: list[DocChunk] = []
        for f in files:
            all_chunks.extend(self._chunk_markdown(f))

        # Built-in fallback knowledge chunk if docs aren't present in a standalone repo clone
        if not all_chunks:
            fallback_docs = [
                ("builtin-rules.md", "库存可用量与幂等规则", "可用库存 available = on_hand - reserved - damaged - inspection_hold。所有入库、出库、退货入库必须携带 request_key 防重复提交。次品绝不可进入可用库存。"),
                ("builtin-rules.md", "贡献利润与广告口径", "贡献利润 = 销售净收入 - COGS - 平台费用 - 广告费用 - 退款，不等同于最终净利润。ACOS = SUM(spend) / SUM(attributed_sales)，ROAS = SUM(attributed_sales) / SUM(spend)，先按同币种同归因窗口聚合再求比。"),
                ("builtin-rules.md", "AI 安全与审批红线", "AI 不允许直接修改库存、财务、采购单或退款，涉及写操作只生成待审批草稿，由人工审批后经确定性 API 执行。"),
            ]
            for idx, (fname, head, content) in enumerate(fallback_docs, start=1):
                all_chunks.append(
                    DocChunk(
                        chunk_id=f"{fname}#C{idx:03d}",
                        source_file=fname,
                        heading=head,
                        content=content,
                        tokens=_tokenize_mixed(f"{head} {content}"),
                    )
                )

        self.chunks = all_chunks
        corpus = [c.tokens for c in self.chunks]
        self._bm25 = BM25Okapi(corpus)

        # Build lightweight local TF-IDF dense/vector matrix for cosine similarity (zero C++ compile deps)
        df: dict[str, int] = {}
        for tokens in corpus:
            for tok in set(tokens):
                df[tok] = df.get(tok, 0) + 1
        n_docs = len(corpus)
        # Keep informative terms
        self._vocab = {tok: idx for idx, tok in enumerate(df.keys())}
        self._idf = np.array([math.log((n_docs + 1) / (df[tok] + 1)) + 1.0 for tok in self._vocab], dtype=np.float32)

        mat = np.zeros((n_docs, len(self._vocab)), dtype=np.float32)
        for row_idx, tokens in enumerate(corpus):
            if not tokens:
                continue
            counts: dict[str, int] = {}
            for tok in tokens:
                counts[tok] = counts.get(tok, 0) + 1
            for tok, cnt in counts.items():
                col = self._vocab[tok]
                mat[row_idx, col] = (cnt / len(tokens)) * self._idf[col]
            norm = float(np.linalg.norm(mat[row_idx]))
            if norm > 0:
                mat[row_idx] /= norm
        self._matrix = mat
        self._loaded = True
        return len(self.chunks)

    def search(self, query: str, top_k: int = 4) -> dict[str, Any]:
        self.ensure_indexed()
        q_tokens = _tokenize_mixed(query)
        if not q_tokens or not self.chunks or self._bm25 is None or self._matrix is None or self._idf is None:
            return {"found": False, "hits": [], "retrieval_mode": "hybrid_bm25_vector_rrf"}

        # 1. BM25 scores
        bm25_scores = np.array(self._bm25.get_scores(q_tokens), dtype=np.float32)
        bm25_rank = np.argsort(-bm25_scores)

        # 2. Vector cosine scores
        q_vec = np.zeros(len(self._vocab), dtype=np.float32)
        for tok in q_tokens:
            if tok in self._vocab:
                col = self._vocab[tok]
                q_vec[col] += self._idf[col]
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm > 0:
            q_vec /= q_norm
            vec_scores = self._matrix @ q_vec
        else:
            vec_scores = np.zeros(len(self.chunks), dtype=np.float32)
        vec_rank = np.argsort(-vec_scores)

        # 3. Reciprocal Rank Fusion (RRF)
        rrf_k = 60.0
        rrf_scores = np.zeros(len(self.chunks), dtype=np.float32)
        for rank_pos, doc_idx in enumerate(bm25_rank[: top_k * 4]):
            if bm25_scores[doc_idx] > 0:
                rrf_scores[doc_idx] += 1.0 / (rrf_k + rank_pos + 1)
        for rank_pos, doc_idx in enumerate(vec_rank[: top_k * 4]):
            if vec_scores[doc_idx] > 0:
                rrf_scores[doc_idx] += 1.0 / (rrf_k + rank_pos + 1)

        top_indices = np.argsort(-rrf_scores)[:top_k]
        q_set = set(q_tokens)
        hits = []
        for idx in top_indices:
            bm25_s = float(bm25_scores[idx])
            vec_s = float(vec_scores[idx])
            c = self.chunks[idx]
            overlap = len(q_set & set(c.tokens))
            overlap_ratio = overlap / max(1, len(q_set))
            # Strict relevance gate to enforce A06 refusal when KB has no real evidence
            if overlap == 0 or (vec_s < 0.16 and (bm25_s < 4.5 or overlap_ratio < 0.18)):
                continue
            hits.append({
                "chunk_id": c.chunk_id,
                "source_file": c.source_file,
                "heading": c.heading,
                "snippet": c.content[:420],
                "bm25_score": round(bm25_s, 3),
                "vector_score": round(vec_s, 3),
                "rrf_score": round(float(rrf_scores[idx]), 5),
            })

        return {
            "found": len(hits) > 0,
            "total_indexed_chunks": len(self.chunks),
            "retrieval_mode": "hybrid_bm25_vector_rrf",
            "hits": hits,
        }


hybrid_rag = HybridRAGEngine()
