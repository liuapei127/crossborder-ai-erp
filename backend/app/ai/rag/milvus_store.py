"""Local BGE embeddings for immutable manuals and separately managed uploads."""
from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import copy_context
from contextlib import suppress
from functools import lru_cache
from math import isfinite
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING, Callable
from uuid import uuid4

from app.core.config import settings

from .deadline import expired, remaining
from .timing import stage

if TYPE_CHECKING:
    from .hybrid_rag import DocChunk

DIM = 1024
MANAGED_COLLECTION = "erp_managed_knowledge_v1"
ENCODER_REVISION = "bge-cls-v1"
QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


_inference_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rag-encoder")


_Encode = Callable[[list[str]], list[list[float]]]


class _QueryBatcher:
    """Batch short cache misses already waiting for the same local encoder."""

    def __init__(self):
        self._lock = Lock()
        self._pending: tuple[list[str], Future[list[list[float]]]] | None = None

    def query(self, text: str, encode: _Encode) -> list[float]:
        # Avoid padding every short question to the length of a large input.
        if len(text) > 128 or settings.rag_query_batch_size == 1:
            return _inference_pool.submit(encode, [text]).result()[0]
        with self._lock:
            if self._pending is None or len(self._pending[0]) >= settings.rag_query_batch_size:
                batch: list[str] = []
                self._pending = batch, _inference_pool.submit(self._run, batch, encode)
            batch, future = self._pending
            row = len(batch)
            batch.append(text)
        return future.result()[row]

    def _run(self, batch: list[str], encode: _Encode) -> list[list[float]]:
        # Seal the batch before encoding. A single request never waits for a timer.
        with self._lock:
            if self._pending is not None and batch is self._pending[0]:
                self._pending = None
        vectors = encode(batch)
        if len(vectors) != len(batch):
            raise ValueError("Unexpected BGE batch size")
        return vectors


class LocalBGE:
    def __init__(self, path: str | None = None):
        import torch
        from transformers import AutoModel, AutoTokenizer

        self.lock = Lock()
        torch.set_num_threads(min(torch.get_num_threads(), 4))
        path = path or settings.bge_model_path
        self.model_path = path
        self.tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
        self.model = AutoModel.from_pretrained(path, local_files_only=True).eval()
        if self.model.config.hidden_size != DIM:
            raise ValueError("Expected a 1024-dimensional BGE model")
        self._queries = _QueryBatcher()

    def encode(self, texts: list[str]) -> list[list[float]]:
        import torch

        with self.lock, torch.inference_mode():
            inputs = self.tokenizer(texts, padding=True, truncation=True, max_length=512, return_tensors="pt")
            cls = self.model(**inputs).last_hidden_state[:, 0]
            return torch.nn.functional.normalize(cls, dim=1).tolist()

    def query(self, text: str) -> list[float]:
        return self._queries.query(QUERY_PREFIX + text, self.encode)


_model_lock = Lock()


class _QueryCache:
    def __init__(self, capacity: int, ttl: float):
        self.capacity = capacity
        self.ttl = ttl
        self.entries: OrderedDict[bytes, tuple[float, tuple[float, ...]]] = OrderedDict()
        self.lock = Lock()
        # Coalesce identical misses without blocking all hits during inference.
        self.stripes = [Lock() for _ in range(64)]

    def query(self, encoder: LocalBGE, fingerprint: str, text: str) -> list[float]:
        key = hashlib.sha256(f"{fingerprint}\0{text}".encode()).digest()
        with self.stripes[key[0] % len(self.stripes)]:
            with self.lock:
                entry = self.entries.get(key)
                if entry and monotonic() < entry[0]:
                    self.entries.move_to_end(key)
                    return list(entry[1])
            vector = encoder.query(text)
            if isinstance(vector, list):
                if not vector or not all(map(isfinite, vector)):
                    raise ValueError("Invalid query embedding")
                with self.lock:
                    self.entries[key] = (monotonic() + self.ttl, tuple(vector))
                    self.entries.move_to_end(key)
                    if len(self.entries) > self.capacity:
                        self.entries.popitem(last=False)
            return vector


_query_cache = _QueryCache(capacity=256, ttl=300)


@lru_cache(maxsize=2)
def _cached_encoder(path: str, fingerprint: str) -> LocalBGE:
    if settings.rag_online_demo:
        from .online_demo import Encoder
        return Encoder()
    return LocalBGE(path)


def encoder_for_process(snapshot: tuple[str, str] | None = None) -> LocalBGE:
    path, fingerprint = snapshot or _model_snapshot()
    with _model_lock:
        return _cached_encoder(path, fingerprint)


def encoder_fingerprint() -> str:
    return _model_snapshot()[1]


def _model_snapshot() -> tuple[str, str]:
    if settings.rag_online_demo:
        from .online_demo import MODEL, check
        check()
        return MODEL, hashlib.sha256((MODEL + ':1024:v1').encode()).hexdigest()[:16]
    path = settings.bge_model_path
    return path, _fingerprint(path, settings.bge_model_revision)


def _fingerprint(path: str, revision: str) -> str:
    payload = {
        "revision": ENCODER_REVISION,
        "model_path": path,
        "model_revision": revision,
        "query_prefix": QUERY_PREFIX,
        "dimension": DIM,
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


# Shared v1 rows have no model metadata. Pin the original BGE v1.5 r1 identity.
LEGACY_FINGERPRINT = "7aa6e8526834cfa5"


def collection_name(chunks: list[DocChunk], fingerprint: str | None = None) -> str:
    # Content and encoder identity are both part of immutable manual snapshots.
    fingerprint = fingerprint or encoder_fingerprint()
    revision = [fingerprint, [(c.chunk_id, c.heading, c.content) for c in chunks]]
    digest = hashlib.sha256(json.dumps(revision, ensure_ascii=False).encode()).hexdigest()
    return f"erp_knowledge_{fingerprint}_{digest[:16]}"


def managed_collection_name(revision: str, generation: str | None = None, *,
                            fingerprint: str | None = None) -> str:
    generation = generation or uuid4().hex
    return f"{MANAGED_COLLECTION}_{fingerprint or encoder_fingerprint()}_{revision}_{generation[:12]}"


def connect(database: str):
    from pymilvus import MilvusClient

    # PyMilvus otherwise reuses a connection for identical URIs and credentials.
    # Closing a short-lived publisher must never disconnect the long-lived reader.
    return MilvusClient(uri=settings.milvus_uri, token=settings.milvus_token, db_name=database,
                        alias=f"erp_{uuid4().hex}", timeout=4)


class SearchScores(dict[int, float]):
    def __init__(self):
        super().__init__()
        self.fallback_rows: set[int] = set()


# Eight simultaneous queries commonly need both a manual and an upload RPC.
_collection_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix='rag-collection')


class MilvusIndex:
    def __init__(self, chunks: list[DocChunk]):
        snapshot = _model_snapshot()
        self.encoder_revision = snapshot[1]
        self.name = collection_name(chunks, self.encoder_revision)
        self.rows = {chunk.chunk_id: i for i, chunk in enumerate(chunks)}
        self._manual_ready = False
        self._manual_lock = Lock()
        self._checking: Future[bool] | None = None
        with stage("encoder_load"):
            self.encoder = encoder_for_process(snapshot)
        with stage("milvus_connect"):
            self.client = connect(settings.rag_database)

    def ready(self) -> bool:
        rows = self.client.query(self.name, filter="", output_fields=["chunk_id"], limit=len(self.rows) + 1,
                                 consistency_level="Strong", timeout=remaining(5))
        return {r["chunk_id"] for r in rows} == self.rows.keys()

    def probe(self) -> bool:
        # Transport errors retire the client. An absent manual must not hide uploads.
        if not self.client.has_collection(self.name, timeout=2):
            with self._manual_lock:
                self._manual_ready = False
            return False
        return self.search("库存管理", 1) is not None

    def _check_manual(self) -> bool:
        # Share one readiness RPC even on failure. Never queue a second RPC behind it.
        with self._manual_lock:
            if self._manual_ready:
                return True
            pending = self._checking
            if pending is None:
                self._checking = check = Future()
        if pending is not None:
            return pending.result(timeout=remaining(5))
        ready = False
        try:
            ready = self.ready()
            return ready
        finally:
            with self._manual_lock:
                self._manual_ready = ready
                self._checking = None
                check.set_result(ready)

    def search(self, text: str, limit: int, extra: list[DocChunk] | None = None) -> SearchScores | None:
        fingerprint = encoder_fingerprint()
        if getattr(self, "encoder_revision", fingerprint) != fingerprint:
            return None
        scores = SearchScores()
        grouped: dict[str, dict[str, int]] = {}
        if self.rows:
            grouped[self.name] = self.rows
        for index, chunk in enumerate(extra or (), len(self.rows)):
            name = chunk.vector_collection
            if name in (None, MANAGED_COLLECTION) and fingerprint == LEGACY_FINGERPRINT:
                name = MANAGED_COLLECTION
            elif not name or not name.startswith(f"{MANAGED_COLLECTION}_{fingerprint}_"):
                scores.fallback_rows.add(index)
                continue
            grouped.setdefault(name, {})[chunk.chunk_id] = index
        if not grouped:
            return None
        try:
            with stage("embedding"):
                remaining(5)
                vector = _query_cache.query(self.encoder, fingerprint, text)
                remaining(5)
        except Exception:
            return None

        def fetch(name, allowed):
            try:
                with stage("manual_search" if name == self.name else "managed_search"):
                    if name == self.name and not getattr(self, "_manual_ready", True) and not self._check_manual():
                        return None
                    options = {}
                    if name == MANAGED_COLLECTION:
                        revisions = sorted({key.partition("#")[0] for key in allowed})
                        options["filter"] = f"revision in {json.dumps(revisions)}"
                    result = self.client.search(
                        name, data=[vector], anns_field="vector", **options,
                        limit=min(limit, len(allowed)), timeout=remaining(5),
                        search_params={"metric_type": "COSINE", "params": {}},
                    )
                hits = result[0] if result else []
                return {allowed[hit['chunk_id']]: float(hit['distance'])
                        for hit in hits if hit['chunk_id'] in allowed}
            except Exception:
                if name == self.name and not expired():
                    with self._manual_lock:
                        self._manual_ready = False
                return None

        # Overlap every authorized collection (manual and each active upload);
        # only the caller thread merges scores and fallback rows.
        if len(grouped) == 1:
            name, allowed = next(iter(grouped.items()))
            result = fetch(name, allowed)
            if result is None:
                scores.fallback_rows.update(allowed.values())
                return None
            scores.update(result)
            return scores
        pending = [
            (name, allowed, _collection_pool.submit(copy_context().run, fetch, name, allowed))
            for name, allowed in grouped.items()
        ]
        succeeded = False
        for name, allowed, future in pending:
            result = future.result()
            if result is None:
                scores.fallback_rows.update(allowed.values())
            else:
                scores.update(result)
                succeeded = True
        return scores if succeeded else None


def publish_vectors(chunks: list[DocChunk]) -> str:
    """Publish a complete immutable generation; callers switch visibility only after return."""
    from pymilvus import DataType

    if not chunks:
        raise ValueError("cannot publish an empty vector generation")
    # Every publication attempt gets a fresh generation. Never overwrite the
    # collection referenced by the currently active version.
    from .generation_gc import register_generation

    snapshot = _model_snapshot()
    revision = chunks[0].chunk_id.split("#")[0]
    name = managed_collection_name(revision, fingerprint=snapshot[1])
    client = connect(settings.rag_database)
    created = False
    try:
        if client.has_collection(name, timeout=5):
            raise RuntimeError("managed generation already exists")
        schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field("chunk_id", DataType.VARCHAR, max_length=128, is_primary=True)
        schema.add_field("revision", DataType.VARCHAR, max_length=96)
        schema.add_field("vector", DataType.FLOAT_VECTOR, dim=DIM)
        indexes = client.prepare_index_params()
        indexes.add_index(field_name="vector", index_type="FLAT", metric_type="COSINE")
        client.create_collection(name, schema=schema, index_params=indexes,
                                 consistency_level="Strong", timeout=60)
        created = True
        register_generation(name)
        client.load_collection(name, timeout=60)
        encoder = encoder_for_process(snapshot)
        for start in range(0, len(chunks), 4):
            batch = chunks[start:start + 4]
            vectors = encoder.encode([f"{c.heading}\n{c.content}" for c in batch])
            client.upsert(name, data=[
                {"chunk_id": c.chunk_id, "revision": revision, "vector": vector}
                for c, vector in zip(batch, vectors, strict=True)
            ], timeout=15)
        rows = client.query(name, filter=f"revision == {json.dumps(revision)}",
                            output_fields=["chunk_id"], consistency_level="Strong", timeout=10)
        if {r["chunk_id"] for r in rows} != {c.chunk_id for c in chunks}:
            raise RuntimeError("向量写入不完整")
        return name
    except Exception:
        if created:
            with suppress(Exception):
                client.drop_collection(name, timeout=10)
        raise
    finally:
        with suppress(Exception):
            client.close()


def build_snapshot(chunks: list[DocChunk]) -> None:
    """Provision only the configured ERP database and its content-addressed collection."""
    from pymilvus import DataType

    if not chunks or any(c.source_file == "builtin-rules.md" for c in chunks):
        raise ValueError("请先准备知识库 Markdown 文档")
    database = settings.rag_database
    snapshot = _model_snapshot()
    name = collection_name(chunks, snapshot[1])
    admin = connect("default")
    try:
        if database not in admin.list_databases(timeout=5):
            admin.create_database(db_name=database, timeout=10)
    finally:
        admin.close()

    client = connect(database)
    try:
        if not client.has_collection(name, timeout=5):
            schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
            schema.add_field("chunk_id", DataType.VARCHAR, max_length=256, is_primary=True)
            schema.add_field("heading", DataType.VARCHAR, max_length=2048)
            schema.add_field("content", DataType.VARCHAR, max_length=65535)
            schema.add_field("vector", DataType.FLOAT_VECTOR, dim=DIM)
            indexes = client.prepare_index_params()
            indexes.add_index(field_name="vector", index_type="FLAT", metric_type="COSINE")
            client.create_collection(name, schema=schema, index_params=indexes, timeout=60,
                                     consistency_level="Strong")
        client.load_collection(name, timeout=60)
        rows = client.query(name, filter="", output_fields=["chunk_id", "content", "heading"],
                            limit=len(chunks) + 1, consistency_level="Strong", timeout=10)
        expected = {c.chunk_id: (c.content, c.heading) for c in chunks}
        if any(expected.get(r["chunk_id"]) != (r["content"], r["heading"]) for r in rows):
            raise RuntimeError("同名集合内容不一致，拒绝覆盖")
        existing = {r["chunk_id"] for r in rows}
        missing = [c for c in chunks if c.chunk_id not in existing]
        if missing:
            encoder = encoder_for_process(snapshot)
            for start in range(0, len(missing), 4):
                batch = missing[start:start + 4]
                embeddings = encoder.encode([f"{c.heading}\n{c.content}" for c in batch])
                client.upsert(name, data=[
                    {"chunk_id": c.chunk_id, "heading": c.heading, "content": c.content, "vector": vector}
                    for c, vector in zip(batch, embeddings, strict=True)
                ], timeout=15)
                print(f"Indexed {len(existing) + start + len(batch)}/{len(chunks)}", flush=True)
            client.flush(name, timeout=60)
        count = client.query(name, filter="", output_fields=["count(*)"], consistency_level="Strong",
                             timeout=10)[0]["count(*)"]
        if count != len(chunks):
            raise RuntimeError(f"索引行数不符 {count}/{len(chunks)}")
        print(f"{database}.{name} rows={count} new={len(missing)} dim={DIM}")
    finally:
        client.close()
