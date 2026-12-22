"""Local feature encoders, balanced multinomial logistic regression and JSON artifacts."""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zlib import crc32

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from app.core.config import settings

from .dataset import TASK_KINDS

_DIMS = {"ngram": 512, "bge": 1024}
_SIGNALS = tuple((re.compile(pattern), scale) for pattern, scale in (
    (r"\d", 0.6),
    (r"假如|假设|如果|若|按.+算|试算", 1.7),
    (r"怎么|如何|什么|为什么|多少|几|吗|呢", 0.6),
    (r"流程|口径|步骤|怎么|如何|区别|通常|一般|分别指", 1.7),
    (r"要不要|应不应该|该不该|应该|分析|风险|原因|划算|建议|适合|有必要|会不会", 1.7),
    (r"刚才|上面|同样|那.+呢|还是|其中|换成|上一|这几个|再看", 1.7),
    (r"你好|早上好|谢谢|辛苦|再见|在吗|聊|你能|多谢|介绍一下|笑话|打气", 1.7),
    (r"查|列出|列一下|看一下|当前|最近|上月|昨天|本周|本月|昨日|这周", 1.7),
    (r"[a-z]\d{3}", 0.6),
    (r"\d\D+\d", 1.7),  # Two quantities, not two digits in a single SKU.
    (r"呢$", 1.7),
    (r"站|仓", 0.6),
    (r"多少|几天|几件|多久|几号", 0.6),
))
_LENGTH_BINS = 7
_HASH_DIM = _DIMS["ngram"] - len(_SIGNALS) - _LENGTH_BINS


def _revision(encoder: str) -> str:
    if encoder == "ngram":
        return "char123-crc32-struct-v1"
    return f"bge-cls-v1:{settings.bge_model_revision}"


@lru_cache(maxsize=1)
def _local_bge(path: str, revision: str):
    from app.ai.rag.milvus_store import LocalBGE

    return LocalBGE(path)


def _ngram(text: str, vector: np.ndarray) -> None:
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold()).strip("?!。,")
    # Signed hashing avoids a positive similarity floor. Reserve the tail for
    # structural signals so collisions with individual grams cannot cancel them.
    for size in (1, 2, 3):
        for i in range(len(text) - size + 1):
            code = crc32(text[i:i + size].encode("utf-8"))
            vector[code % _HASH_DIM] += 1 if code & 0x80000000 else -1
    weight = math.sqrt(max(1, len(text)))
    for i, (pattern, scale) in enumerate(_SIGNALS):
        if pattern.search(text):
            vector[_HASH_DIM + i] = weight * scale
    vector[-_LENGTH_BINS + min(len(text) // 6, _LENGTH_BINS - 1)] = weight * 0.6


def encode_texts(texts: Sequence[str], encoder: str = "ngram") -> np.ndarray:
    if encoder not in _DIMS:
        raise ValueError("Unknown encoder")
    matrix = np.zeros((len(texts), _DIMS[encoder]), dtype=np.float64)
    if not len(texts):
        return matrix
    if encoder == "ngram":
        for row, text in zip(matrix, texts):
            _ngram(text, row)
    else:
        bge = _local_bge(settings.bge_model_path, settings.bge_model_revision)
        for start in range(0, len(texts), 16):
            batch = list(texts[start:start + 16])
            vectors = np.asarray(bge.encode(batch), dtype=np.float64)
            if vectors.shape != (len(batch), _DIMS[encoder]):
                raise ValueError("Invalid BGE shape")
            matrix[start:start + len(batch)] = vectors
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or (norms == 0).any():
        raise ValueError("Invalid feature vector")
    return matrix / norms


@dataclass(frozen=True)
class Prediction:
    task_kind: str
    confidence: float
    scores: dict[str, float]
    encoder: str
    model_version: str


class _Artifact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    version: str = Field(min_length=1, max_length=128)
    encoder: Literal["ngram", "bge"]
    encoder_revision: str
    dim: int
    labels: list[str]
    weights: list[list[FiniteFloat]]
    bias: list[FiniteFloat]
    confidence_threshold: float = Field(ge=0, le=1)
    dataset_sha256: str = Field(pattern=r"^(?:[0-9a-f]{64})?$")
    prompt_version: str
    created_at: str
    metrics_val: dict
    metrics_holdout: dict
    gate_passed: bool
    promotion_decision: Literal["reject", "shadow_only", "canary_ready"]


def _digest(payload: dict) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _check_labels(labels: Sequence[str]) -> None:
    if len(labels) < 2 or len(set(labels)) != len(labels) or not set(labels).issubset(TASK_KINDS):
        raise ValueError("Invalid classifier labels")


class LocalIntentClassifier:
    def __init__(self, encoder: str = "ngram", model_version: str = "v4-intent-1"):
        if encoder not in _DIMS:
            raise ValueError("Unknown encoder")
        self.model_version = model_version
        self.encoder = encoder
        self.dim = _DIMS[encoder]
        self.encoder_revision = _revision(encoder)
        self.labels: list[str] = []
        self.weights = np.empty((self.dim, 0))
        self.bias = np.empty(0)
        self._reset_metadata()

    def _reset_metadata(self) -> None:
        self.confidence_threshold = 0.95
        self.dataset_sha256 = ""
        self.prompt_version = "v4-intent-ir-local-1"
        self.created_at = datetime.now(timezone.utc).isoformat()
        self.metrics_val: dict = {}
        self.metrics_holdout: dict = {}
        self.gate_passed = False
        self.promotion_decision = "reject"
        self.artifact_sha256 = ""

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        return encode_texts(texts, self.encoder)

    def _probabilities(self, X: np.ndarray) -> np.ndarray:
        if not self.labels or X.ndim != 2 or X.shape[1] != self.dim:
            raise ValueError("Classifier not fitted or feature dimension mismatch")
        logits = np.einsum("nd,dk->nk", X, self.weights) + self.bias
        probs = np.exp(logits - logits.max(axis=1, keepdims=True))
        if not np.isfinite(probs).all():
            raise ValueError("Invalid logits")
        return probs / probs.sum(axis=1, keepdims=True)

    def fit(
        self, X: np.ndarray, y_idx: Sequence[int], *, labels: Sequence[str], l2: float = 1e-2,
        lr: float = 0.8, epochs: int = 400, seed: int = 42, balanced: bool = True,
    ) -> LocalIntentClassifier:
        _check_labels(labels)
        X = np.asarray(X, dtype=np.float64)
        y = np.asarray(y_idx)
        k = len(labels)
        if (not y.size or y.shape != (len(X),) or y.dtype.kind not in "iu"
                or y.min() < 0 or y.max() >= k or X.shape != (len(y), self.dim)
                or not np.isfinite(X).all()):
            raise ValueError("Invalid training data")
        if epochs < 1 or not 0 <= l2 < math.inf or not 0 < lr < math.inf:
            raise ValueError("Invalid optimizer settings")
        self._reset_metadata()
        self.labels = list(labels)
        self.weights = np.random.default_rng(seed).normal(0, 0.001, (self.dim, k))
        self.bias = np.zeros(k)
        targets = np.eye(k)[y]
        mass = 1 / np.bincount(y.astype(int), minlength=k)[y] if balanced else np.ones(len(y))
        mass = (mass / mass.sum())[:, None]
        for _ in range(epochs):
            residual = (self._probabilities(X) - targets) * mass
            grad = np.einsum("nd,nk->dk", X, residual) + l2 * self.weights
            self.weights -= lr * grad
            self.bias -= lr * residual.sum(axis=0)
        return self

    def predict_proba(self, texts: Sequence[str]) -> list[dict[str, float]]:
        return [dict(zip(self.labels, row)) for row in self._probabilities(self.encode(texts)).tolist()]

    def predict_encoded(self, X: np.ndarray) -> list[Prediction]:
        predictions = []
        for row in self._probabilities(X).tolist():
            scores = dict(zip(self.labels, row))
            kind = max(scores, key=scores.__getitem__)
            predictions.append(Prediction(kind, scores[kind], scores, self.encoder, self.model_version))
        return predictions

    def predict_one(self, text: str) -> Prediction:
        return self.predict_encoded(self.encode([text]))[0]

    def calibrate_threshold(
        self, val_X: np.ndarray, val_y: Sequence[int | str], *, min_accuracy: float = 0.95,
    ) -> float:
        probs = self._probabilities(np.asarray(val_X))
        truth = np.asarray([self.labels.index(y) if isinstance(y, str) else y for y in val_y])
        if truth.shape != (len(probs),) or not 0 <= min_accuracy <= 1:
            raise ValueError("Invalid calibration arguments")
        confidence = probs.max(axis=1)
        correct = probs.argmax(axis=1) == truth
        self.confidence_threshold = 0.95
        # Coverage is non-increasing, so the first qualifying candidate is optimal.
        for percent in range(55, 96, 2):
            mask = confidence >= percent / 100
            if mask.any() and correct[mask].mean() >= min_accuracy:
                self.confidence_threshold = percent / 100
                break
        return self.confidence_threshold

    def save_json(self, path: Path) -> None:
        _check_labels(self.labels)
        payload = _Artifact(
            version=self.model_version, encoder=self.encoder, encoder_revision=self.encoder_revision,
            dim=self.dim, labels=self.labels, weights=self.weights.tolist(), bias=self.bias.tolist(),
            confidence_threshold=self.confidence_threshold, dataset_sha256=self.dataset_sha256,
            prompt_version=self.prompt_version, created_at=self.created_at, metrics_val=self.metrics_val,
            metrics_holdout=self.metrics_holdout, gate_passed=self.gate_passed,
            promotion_decision=self.promotion_decision,
        ).model_dump()
        self.artifact_sha256 = _digest(payload)
        payload["artifact_sha256"] = self.artifact_sha256
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False), encoding="utf-8")

    @classmethod
    def load_json(cls, path: Path) -> LocalIntentClassifier:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Expected JSON model object")
        checksum = payload.pop("artifact_sha256", None)
        if checksum != _digest(payload):
            raise ValueError("Invalid artifact_sha256")
        data = _Artifact.model_validate(payload)
        _check_labels(data.labels)
        model = cls(data.encoder, data.version)
        if (data.encoder_revision != model.encoder_revision or data.dim != model.dim
                or data.gate_passed != (data.promotion_decision == "canary_ready")):
            raise ValueError("Inconsistent artifact metadata")
        weights, bias = np.asarray(data.weights), np.asarray(data.bias)
        if (weights.shape != (data.dim, len(data.labels)) or bias.shape != (len(data.labels),)
                or not np.isfinite(weights).all() or not np.isfinite(bias).all()):
            raise ValueError("Invalid model parameters")
        model.weights, model.bias = weights, bias
        model.artifact_sha256 = checksum
        model.labels = data.labels
        model.confidence_threshold = data.confidence_threshold
        model.dataset_sha256 = data.dataset_sha256
        model.prompt_version = data.prompt_version
        model.created_at = data.created_at
        model.metrics_val = data.metrics_val
        model.metrics_holdout = data.metrics_holdout
        model.gate_passed = data.gate_passed
        model.promotion_decision = data.promotion_decision
        return model
