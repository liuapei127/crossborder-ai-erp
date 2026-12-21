from __future__ import annotations

"""
Hybrid RAG 知识检索引擎（BM25 关键词检索 + 向量余弦检索 + RRF 倒排融合）：
- 只读取配置目录中的《业务名词.md》与《业务流程.md》，按标题/段落切片。
- 检索阶段同时运行：
  1) BM25（针对中文字符+英文专有词分词，精准命中 SKU/ACOS/ROAS/FBA/RMA/request_key 等缩写）
  2) BGE + Milvus 语义检索；未启用或不可用时使用进程内 TF-IDF
  3) Reciprocal Rank Fusion (RRF) 融合排序，输出带来源文档与段落号的 Citation。
- 无证据拒答机制：最高相关度低于阈值时返回 found=False，严禁大模型编造公司政策。
"""

from collections import Counter, OrderedDict, deque
from contextvars import Context
from copy import copy
from dataclasses import dataclass
from pathlib import Path
import logging
import math
import re
from threading import BoundedSemaphore, Lock, Thread
import time
from typing import Any

import numpy as np
from rank_bm25 import BM25Okapi

from app.core.config import settings
from .chunking import sections
from .deadline import expired, reads, remaining
from .milvus_store import MilvusIndex, encoder_fingerprint
from .query_rewrite import expand_query
from .reranker import rerank
from .timing import measure, stage

logger = logging.getLogger(__name__)

# Conservative cutoffs for the local Chinese BGE model and the two ERP manuals.
MIN_SEMANTIC_SCORE = 0.53
POLICY_TOPICS = re.compile(r"差旅|报销|年假|考勤|请假|入职|晋升|休假|薪资|补贴|津贴")


@dataclass
class DocChunk:
    chunk_id: str
    source_file: str
    heading: str
    content: str
    tokens: list[str]
    vector_collection: str | None = None
    parent_context: str = ""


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
        self._matrix: list[dict[int, float]] | None = None
        self._loaded = False
        self._index: MilvusIndex | None = None
        self._lock = Lock()
        self._search_slots = BoundedSemaphore(settings.rag_search_concurrency)
        self._readers: Counter[int] = Counter()
        self._lifetime = object()
        self._queue_timeouts = 0
        self._last_probe: float | None = None
        self._probe_failures = 0
        self._recoveries = 0
        self._probe_failed = False
        self._retry_after = 0.0
        self._unavailable = False
        self._warmup: dict[str, Any] = {"state": "disabled"}
        self._metrics_lock = Lock()
        self._backends: Counter[str] = Counter()
        self._hits = self._fallbacks = 0
        self._latencies: deque[float] = deque(maxlen=1024)
        self._stages: dict[str, deque[float]] = {}
        self._scope_lock = Lock()
        self._scopes = OrderedDict()
        self._scope_hits = 0
        self._terms: dict[str, tuple[int, str]] = {}

    def _use_milvus(self) -> bool:
        # Automated tests must never read the configured demo or production index.
        return settings.rag_backend == "milvus" and settings.app_env != "test"

    def status(self) -> str:
        if not self._use_milvus():
            return "local"
        if self._retry_after or self._unavailable:
            return "fallback"
        return "milvus" if self._index else "pending"

    def warmup_status(self) -> dict[str, Any]:
        # Each attempt replaces the snapshot. Health checks never queue behind inference.
        return self._warmup.copy()

    def _record_probe_locked(self, ok: bool) -> None:
        self._last_probe = time.monotonic()
        self._probe_failures += not ok
        self._recoveries += ok and self._probe_failed
        self._probe_failed = not ok

    def health(self) -> dict[str, Any]:
        """Read snapshots only, including during cold startup or a Milvus outage."""
        now = time.monotonic()
        backend = self.status()
        last = self._last_probe
        stale = last is not None and now - last > 2 * settings.rag_probe_interval_seconds + 10
        stats = self.metrics()
        return {
            "backend": backend,
            "ready": backend == "local" or (backend == "milvus" and not self._probe_failed and not stale),
            "probe_stale": stale,
            "probe_age_seconds": None if last is None else round(max(0, now - last), 1),
            "retry_in_seconds": max(0, math.ceil(self._retry_after - now)),
            "probe_failures": self._probe_failures, "recoveries": self._recoveries,
            "requests": stats["count"], "fallbacks": stats["fallback"],
            "fallback_rate": stats["fallback"] / max(1, stats["count"]),
            "queue_timeouts": stats["vector_queue_timeouts"],
            **reads.metrics(),
            "p50_ms": round(stats["p50_ms"], 2), "p95_ms": round(stats["p95_ms"], 2),
        }

    def probe(self, lifetime: object) -> None:
        """A background probe leases the reader like a query, without touching user metrics."""
        with self._lock:
            if (lifetime is not self._lifetime or not self._use_milvus()
                    or self._warmup["state"] == "warming" or time.monotonic() < self._retry_after):
                return
            index = self._index
            if index is None:
                if settings.rag_warmup_enabled:
                    self._start_warmup_locked()
                return
            self._readers[id(index)] += 1
        ok, error = False, None
        try:
            ok = index.probe()
        except Exception as exc:
            error = exc
        finally:
            self._release_index(index, ok, error, probe=True)

    async def monitor(self) -> None:
        import asyncio

        lifetime = self._lifetime
        while lifetime is self._lifetime:
            await asyncio.sleep(settings.rag_probe_interval_seconds)
            await asyncio.to_thread(self.probe, lifetime)

    def start_warmup(self) -> None:
        if not settings.rag_warmup_enabled or not self._use_milvus():
            return
        self.ensure_indexed()
        with self._lock:
            if self._index is None and time.monotonic() >= self._retry_after:
                self._start_warmup_locked()

    def _start_warmup_locked(self) -> None:
        if self._warmup["state"] == "warming":
            return
        # An empty context keeps retries independent of the triggering user's request.
        attempt = {"state": "warming"}
        self._warmup = attempt
        try:
            Thread(target=Context().run, args=(self._warm_index, attempt, self.chunks),
                   name="rag-warmup", daemon=False).start()
        except RuntimeError as exc:
            self._warmup = {"state": "failed"}
            self._backoff_locked(exc)

    def _warm_index(self, attempt: dict, chunks: list[DocChunk]) -> None:
        started = time.perf_counter()
        index = None
        error = None
        state = "failed"
        # Build privately. Neither model loading nor the probe holds the query lock.
        with measure() as stages:
            try:
                index = MilvusIndex(chunks)
                if self._warmup is attempt:
                    # A missing manual collection need not disable authorized uploads.
                    state = "ready" if index.search("库存管理", 1) is not None else "degraded"
            except Exception as exc:
                error = exc
        with self._lock:
            # close() may have invalidated this attempt or a new lifespan may have started.
            if self._warmup is attempt:
                self._record_probe_locked(state == "ready")
                if error is None:
                    self._index, index = index, None
                    self._retry_after = 0.0
                    self._unavailable = state != "ready"
                else:
                    self._backoff_locked(error)
                self._warmup = {
                    "state": state,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                    "stages_ms": {k: round(v, 2) for k, v in stages.items()},
                }
        if index is not None:
            self._dispose(index)

    def _backoff_locked(self, exc: Exception) -> None:
        self._retry_after = time.monotonic() + settings.rag_retry_seconds
        logger.warning("Milvus unavailable (%s), retry in %gs", type(exc).__name__, settings.rag_retry_seconds)

    def close(self) -> None:
        with self._lock:
            self._lifetime = object()
            self._last_probe = None
            self._probe_failed = False
            self._warmup = {"state": "disabled"}
            self._close_locked()
            self._unavailable = False
            self._retry_after = 0.0

    def _close_locked(self) -> None:
        if self._index is not None:
            index, self._index = self._index, None
            # Retire immediately. The last in-flight reader owns final disposal.
            if not self._readers[id(index)]:
                self._dispose(index)

    @staticmethod
    def _dispose(index: MilvusIndex) -> None:
        try:
            index.client.close()
        except Exception as exc:
            logger.warning("Milvus close failed (%s)", type(exc).__name__)

    def _acquire_index(self, lifetime: object) -> MilvusIndex | None:
        with self._lock:
            if lifetime is not self._lifetime or time.monotonic() < self._retry_after:
                return None
            try:
                revision = getattr(self._index, "encoder_revision", None)
                if isinstance(revision, str) and revision != encoder_fingerprint():
                    self._close_locked()
                if self._index is None:
                    if self._warmup["state"] != "disabled":
                        self._start_warmup_locked()
                        return None
                    self._index = MilvusIndex(self.chunks)
                self._readers[id(self._index)] += 1
                return self._index
            except Exception as exc:
                self._backoff_locked(exc)
                self._close_locked()
                return None

    def _release_index(self, index: MilvusIndex, available: bool, error: Exception | None,
                       *, probe: bool = False) -> bool:
        with self._lock:
            if index is self._index and (probe or not expired()):
                if probe:
                    self._record_probe_locked(available)
                if error is not None:
                    self._backoff_locked(error)
                    self._close_locked()
                else:
                    self._unavailable = not available
                    self._retry_after = 0.0
            current = index is self._index
            self._readers[id(index)] -= 1
            last = not self._readers[id(index)]
            if last:
                del self._readers[id(index)]
        if last and not current:
            self._dispose(index)
        return current

    def _semantic_hits(self, query: str, limit: int, extra: list[DocChunk] | None = None) -> dict[int, float] | None:
        if not self._use_milvus() or self._warmup["state"] == "warming":
            return None
        lifetime = self._lifetime
        with stage("vector_queue"):
            admitted = self._search_slots.acquire(timeout=remaining(settings.rag_queue_timeout_ms / 1000))
        if not admitted:
            with self._metrics_lock:
                self._queue_timeouts += 1
            return None
        try:
            index = self._acquire_index(lifetime)
            if index is None:
                return None
            # Encoding, RPCs and per-request ACL mappings run outside the lifecycle lock.
            hits = None
            error = None
            try:
                hits = index.search(query, limit, extra) if extra else index.search(query, limit)
            except Exception as exc:
                error = exc
            finally:
                current = self._release_index(index, hits is not None, error)
            return hits if current else None
        finally:
            self._search_slots.release()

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
        if settings.rag_online_demo:
            from .online_demo import public
            return public(file_path)
        raw = file_path.read_text(encoding="utf-8", errors="ignore")
        chunks: list[DocChunk] = []
        buf: list[str] = []
        max_len = settings.rag_chunk_size

        def _flush():
            nonlocal buf
            text = "\n".join(buf).strip()
            if text:
                cid = f"{file_path.name}#C{len(chunks) + 1:03d}"
                chunks.append(
                    DocChunk(
                        chunk_id=cid,
                        source_file=file_path.name,
                        heading=current_heading,
                        content=text,
                        tokens=_tokenize_mixed(f"{file_path.stem} {parent} {current_heading} {text}"),
                        parent_context=parent,
                    )
                )
            buf = []

        for current_heading, parent, lines in sections(file_path.stem, raw):
            length = 0
            for i, line in enumerate(lines):
                buf.append(line)
                length += len(line)
                if length >= max_len and (i or not line.startswith("#")):
                    _flush()
                    length = 0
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

        return self._prepare(all_chunks)

    def _prepare(self, all_chunks: list[DocChunk]) -> int:
        with self._scope_lock:
            self._scopes.clear()
        self._terms.clear()
        self.chunks = all_chunks
        for i, chunk in enumerate(self.chunks):
            if chunk.source_file == "业务名词.md" and "英文缩写" in chunk.heading:
                for line in chunk.content.splitlines():
                    match = re.match(r"^\|\s*([A-Z][A-Z\s-]{1,})\s*\|", line)
                    if match:
                        self._terms[match[1].strip().lower()] = (i, line)
        corpus = [c.tokens for c in self.chunks]
        self._bm25 = BM25Okapi(corpus)

        # Keep sparse rows so uploaded documents do not allocate a corpus × vocabulary array.
        df: dict[str, int] = {}
        for tokens in corpus:
            for tok in set(tokens):
                df[tok] = df.get(tok, 0) + 1
        n_docs = len(corpus)
        # Keep informative terms
        self._vocab = {tok: idx for idx, tok in enumerate(df.keys())}
        self._idf = np.array([math.log((n_docs + 1) / (df[tok] + 1)) + 1.0 for tok in self._vocab], dtype=np.float32)

        mat = []
        for tokens in corpus:
            counts: dict[str, int] = {}
            for tok in tokens:
                counts[tok] = counts.get(tok, 0) + 1
            row = {self._vocab[t]: cnt * float(self._idf[self._vocab[t]]) for t, cnt in counts.items()}
            norm = math.sqrt(sum(v * v for v in row.values())) or 1.0
            mat.append({i: value / norm for i, value in row.items()})
        self._matrix = mat
        self._loaded = True
        return len(self.chunks)

    def metrics(self) -> dict[str, Any]:
        """Lifetime counts and nearest-rank percentiles over the last 1024 requests."""
        with self._metrics_lock:
            samples = sorted(self._latencies) or [0.0]
            stages = {}
            for name, durations in self._stages.items():
                ordered = sorted(durations)
                stages[name] = {"samples": len(ordered), "p50_ms": ordered[math.ceil(len(ordered)*.50)-1],
                                "p95_ms": ordered[math.ceil(len(ordered)*.95)-1]}
            return {
                "stages": stages, "lexical_cache_hits": self._scope_hits,
                "vector_queue_timeouts": self._queue_timeouts,
                "count": self._backends.total(), "hit": self._hits,
                "backend": dict(self._backends), "fallback": self._fallbacks,
                "p50_ms": samples[math.ceil(len(samples) * .50) - 1],
                "p95_ms": samples[math.ceil(len(samples) * .95) - 1],
            }

    def search(self, query: str, top_k: int = 4, *, extra: list[DocChunk] | None = None) -> dict[str, Any]:
        started = time.perf_counter()
        result = {}
        try:
            with measure() as times:
                result = self._search(query, top_k, extra)
            return result
        finally:
            backend = result.get("rag_backend", "error")
            with self._metrics_lock:
                for name, duration in times.items():
                    if name not in self._stages:
                        self._stages[name] = deque(maxlen=1024)
                    self._stages[name].append(duration)
                self._backends[backend] += 1
                self._hits += bool(result.get("found"))
                self._fallbacks += backend == "fallback" or bool(result.get("partial_fallback"))
                self._latencies.append((time.perf_counter() - started) * 1000)

    def _lexical_scope(self, extra: list[DocChunk]) -> HybridRAGEngine:
        # Reattach only the current request's authorized chunks, in exact row order.
        chunks = self.chunks + extra
        key = tuple((c.chunk_id, tuple(c.tokens)) for c in extra)
        with self._scope_lock:
            now = time.monotonic()
            while self._scopes and next(iter(self._scopes.values()))[0] <= now:
                self._scopes.popitem(last=False)
            if key in self._scopes:
                scoped = copy(self._scopes[key][1])
                with self._metrics_lock:
                    self._scope_hits += 1
            else:
                scoped = HybridRAGEngine()
                scoped._prepare(chunks)
                if len(extra) <= 1000:
                    cached = copy(scoped)
                    cached.chunks = []
                    self._scopes[key] = (now + 300, cached)
                    if len(self._scopes) > 8:
                        self._scopes.popitem(last=False)
            scoped.chunks = chunks
            return scoped

    def _search(self, query: str, top_k: int, extra: list[DocChunk] | None) -> dict[str, Any]:
        self.ensure_indexed()
        top_k = max(0, min(int(top_k), 10))
        if top_k == 0 or not _tokenize_mixed(query):
            return {"found": False, "total_indexed_chunks": len(self.chunks), "hits": [], "retrieval_mode": "empty", "rag_backend": self.status()}
        with stage('rewrite'):
            expanded = query if POLICY_TOPICS.search(query) else expand_query(query)
        with stage('lexical_index'):
            scoped = self._lexical_scope(extra) if extra else self
        with stage('semantic_total'):
            limit = max(32, top_k * 4)
            semantic = self._semantic_hits(expanded, limit, extra) if extra else self._semantic_hits(expanded, limit)
        with stage('lexical_fusion'):
            result = scoped._rank(query, top_k, semantic, expanded=expanded)
            original = []
            if expanded != query and result['retrieval_mode'] != 'glossary':
                # A second lexical pass preserves original wording without another vector RPC.
                original = scoped._rank(query, top_k, None)['hits']
        with stage('rerank'):
            hits = result['hits']
            if expanded != query and result['retrieval_mode'] != 'glossary':
                known = {h['chunk_id'] for h in hits}
                hits.extend(h for h in original if h['chunk_id'] not in known)
                initial = {h['chunk_id']: i for i, h in enumerate(hits)}
                ranked = rerank(query, expanded, hits)
                positions = {h['chunk_id']: i for i, h in enumerate(ranked)}
                hits = sorted(hits, key=lambda h: initial[h['chunk_id']] * 2 + positions[h['chunk_id']])
                # Prefer distinct sections; keep repeated chunks available to fill spare slots.
                seen = set()
                distinct, rest = [], []
                for h in hits:
                    section = (h['source_file'], h['heading'])
                    (rest if section in seen else distinct).append(h)
                    seen.add(section)
                hits = distinct + rest
                if original and top_k > 1 and original[0]['chunk_id'] not in {h['chunk_id'] for h in hits[:top_k]}:
                    direct = next(h for h in hits if h['chunk_id'] == original[0]['chunk_id'])
                    hits.remove(direct)
                    hits.insert(top_k - 1, direct)
                result['found'] = bool(hits)
            if settings.rag_online_demo and len(hits)>1:
                from .online_demo import rank
                try:
                    hits = rank(query, hits[:16])
                    result['retrieval_mode'] += '+qwen3.7-text-rerank'
                except Exception:
                    result['partial_fallback'] = True
            result['hits'] = hits[:top_k]
        if semantic is None and self._use_milvus():
            result["rag_backend"] = "fallback"
        return result

    def _snippet(self, idx: int, query: str, limit: int = 420) -> str:
        chunk = self.chunks[idx]
        text = self._excerpt(chunk.content, query, limit)
        key, sep, number = chunk.chunk_id.rpartition("#C")
        if not sep or not number.isdecimal():
            return text
        for offset in (-1, 1):
            if not 0 <= idx + offset < len(self.chunks):
                continue
            other = self.chunks[idx + offset]
            if (other.chunk_id != f"{key}#C{int(number) + offset:03d}"
                    or other.source_file != chunk.source_file or other.heading != chunk.heading
                    or other.parent_context != chunk.parent_context):
                continue
            label = f"\n[{other.chunk_id}] "
            room = min(120, limit - len(text) - len(label))
            if room <= 0:
                break
            text += label + (other.content[-room:] if offset < 0 else other.content[:room])
        return text

    @staticmethod
    def _excerpt(content: str, query: str, limit: int = 420) -> str:
        if len(content) <= limit:
            return content
        terms = re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{1,}|[一-鿿]{2,}", query)
        positions = [content.lower().find(term.lower()) for term in terms]
        positions = [pos for pos in positions if pos >= 0]
        start = max(0, (min(positions) if positions else 0) - limit // 4)
        end = min(len(content), start + limit)
        if start > 0:
            boundary = max(content.rfind(ch, 0, start) for ch in "。！？\n")
            if boundary >= 0:
                start = boundary + 1
                end = min(len(content), start + limit)
        if end < len(content):
            boundary = max(content.rfind(ch, start, end) for ch in "。！？\n")
            if boundary > start + limit // 2:
                end = boundary + 1
        return content[start:end].strip()

    def _rank(self, query: str, top_k: int, semantic: dict[int, float] | None,
              *, expanded: str | None = None) -> dict[str, Any]:
        q_tokens = _tokenize_mixed(expanded or query)
        if not q_tokens or not self.chunks or self._bm25 is None or self._matrix is None or self._idf is None:
            return {"found": False, "hits": [], "retrieval_mode": "empty", "rag_backend": self.status()}

        # 1. BM25 scores
        bm25_scores = np.array(self._bm25.get_scores(q_tokens), dtype=np.float32)
        bm25_rank = np.argsort(-bm25_scores)

        # 2. Keep local cosine for the existing lexical relevance gate and offline fallback.
        q_vec = np.zeros(len(self._vocab), dtype=np.float32)
        for tok in q_tokens:
            if tok in self._vocab:
                col = self._vocab[tok]
                q_vec[col] += self._idf[col]
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm > 0:
            q_vec /= q_norm
            weights = [(i, float(q_vec[i])) for i in np.flatnonzero(q_vec)]
            vec_scores = np.array([sum(row.get(i, 0) * w for i, w in weights) for row in self._matrix])
        else:
            vec_scores = np.zeros(len(self.chunks), dtype=np.float32)
        local_scores = vec_scores
        fallback_rows = getattr(semantic, "fallback_rows", set())
        if semantic is not None:
            vec_scores = np.zeros(len(self.chunks), dtype=np.float64)
            for idx, score in semantic.items():
                vec_scores[idx] = score
            for idx in fallback_rows:
                vec_scores[idx] = local_scores[idx]
        vec_rank = np.argsort(-vec_scores)

        # 3. Reciprocal Rank Fusion (RRF)
        rrf_k = 60.0
        rrf_scores = np.zeros(len(self.chunks), dtype=np.float32)
        candidate_limit = min(len(self.chunks), max(top_k * 8, 32))
        for rank_pos, doc_idx in enumerate(bm25_rank[:candidate_limit]):
            if bm25_scores[doc_idx] > 0:
                rrf_scores[doc_idx] += 1.0 / (rrf_k + rank_pos + 1)
        for rank_pos, doc_idx in enumerate(vec_rank[:candidate_limit]):
            if vec_scores[doc_idx] > 0:
                rrf_scores[doc_idx] += 1.0 / (rrf_k + rank_pos + 1)

        term = re.fullmatch(r"\s*([a-zA-Z][a-zA-Z\s-]{1,})\s*(?:是什么|是什么意思|的定义)?[？?]?\s*", query)
        exact = self._terms.get(term[1].strip().lower()) if term else None
        top_indices = [exact[0]] if exact else np.argsort(-rrf_scores)[:candidate_limit]
        # Do not infer a company policy from unrelated matches on department names.
        policy_topics = set(POLICY_TOPICS.findall(query))
        warehouse_question = re.search(r"(库房|仓库).*(卖|销售)(?!家)", query)
        q_set = set(q_tokens)
        hits = []
        for idx in top_indices:
            bm25_s = float(bm25_scores[idx])
            vec_s = float(vec_scores[idx])
            c = self.chunks[idx]
            # Policy evidence may be carried by the section heading (for example,
            # a short "年假制度" section), so inspect the complete chunk context.
            chunk_context = f"{c.source_file}\n{c.parent_context}\n{c.heading}\n{c.content}"
            topic_matches = {topic for topic in policy_topics if topic in chunk_context}
            if policy_topics and not topic_matches:
                continue
            overlap = len(q_set & set(c.tokens))
            overlap_ratio = overlap / max(1, len(q_set))
            # Multi-topic questions may require one chunk per policy topic; allow
            # each topic-bearing chunk through the lexical gate, then cap at top_k.
            multi_policy = len(policy_topics) > 1 and bool(topic_matches)
            # Strict relevance gate to enforce A06 refusal when KB has no real evidence
            lexical = overlap > 0 and (
                local_scores[idx] >= 0.16
                or (bm25_s >= 4.5 and overlap_ratio >= 0.18)
                or multi_policy
            )
            # Semantic candidates are already limited to the fused top window. Do
            # not let an unrelated semantic winner suppress a qualifying candidate.
            semantic_hit = semantic is not None and idx in semantic and idx not in fallback_rows and (
                vec_s >= MIN_SEMANTIC_SCORE or
                (vec_s >= 0.43 and warehouse_question and "可售库存" in chunk_context)
            )
            if not (exact or lexical or semantic_hit):
                continue
            hits.append({
                "chunk_id": c.chunk_id,
                "source_file": c.source_file,
                "heading": c.heading,
                "snippet": exact[1] if exact else self._snippet(int(idx), query),
                "bm25_score": round(bm25_s, 3),
                "vector_score": round(vec_s, 3),
                "rrf_score": round(float(rrf_scores[idx]), 5),
            })
            if len(hits) >= (16 if expanded else top_k):
                break

        return {
            "found": len(hits) > 0,
            "total_indexed_chunks": len(self.chunks),
            "retrieval_mode": "glossary" if exact else "hybrid_bm25_vector_rrf",
            "rag_backend": "milvus" if semantic is not None else ("fallback" if self._use_milvus() else "local"),
            "partial_fallback": bool(fallback_rows),
            "hits": hits,
        }


hybrid_rag = HybridRAGEngine()
