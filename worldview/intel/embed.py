"""Optional meaning-based comparison of headlines with a small free local model.

OFF by default (settings.yaml -> ai.embeddings.enabled). Nothing here is needed
for the rest of the system, and nothing is downloaded unless the owner installs
requirements-embeddings.txt and runs `python -m worldview embed`.

- Model: BAAI/bge-small-en-v1.5 (MIT licence, ~67 MB ONNX file from Qdrant/bge-small-en-v1.5-onnx-Q, 384 numbers per
  text) run on the CPU through fastembed + onnxruntime (both free, open source).
- Text compared: the headline plus the first clean sentence of the feed summary.
- Vectors are stored in Article.embedding as float32 bytes with the model name
  in Article.embedding_model, so changing the model never mixes vectors.
- A free-memory check runs before the model loads; below the limit the step is
  skipped (the strict word rules still group copies of the same story).

Pure Python is used to read vectors and compare them, so topic grouping does not
need numpy or the model to be installed.
"""

from __future__ import annotations

import logging
import math
from array import array
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from worldview.db import models

log = logging.getLogger(__name__)

DEFAULT_MODEL = "BAAI/bge-small-en-v1.5"
DEFAULT_THRESHOLD = 0.88
DEFAULT_MIN_FREE_MB = 800
BATCH = 32
LOOKBACK = timedelta(days=7)

Embedder = Callable[[list[str]], Iterable[Iterable[float]]]


class EmbeddingsUnavailable(RuntimeError):
    """The optional packages are not installed, or memory is too low to load the model."""


@dataclass
class EmbedSummary:
    embedded: int = 0
    skipped_reason: str | None = None


def to_bytes(vec: Iterable[float]) -> bytes:
    """Unit-length float32 bytes (so a dot product is the cosine)."""
    vals = [float(x) for x in vec]
    norm = math.sqrt(sum(x * x for x in vals)) or 1.0
    return array("f", (x / norm for x in vals)).tobytes()


def from_bytes(raw: bytes | None) -> array | None:
    if not raw:
        return None
    out = array("f")
    out.frombytes(raw)
    return out


def similarity(a: array | None, b: array | None) -> float:
    if a is None or b is None or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


def embed_text(art: models.Article) -> str:
    from worldview.intel.assess import sentences
    first = sentences(art.summary, limit=1)
    return (art.title or "") + (". " + first[0] if first else "")


def free_memory_mb() -> float | None:
    try:
        import psutil
    except ImportError:
        return None
    return psutil.virtual_memory().available / (1024 * 1024)


def load_fastembed(model: str, cache_dir: Path, threads: int = 2) -> Embedder:
    """Load the local model. Downloads the model files on first use only."""
    try:
        from fastembed import TextEmbedding
    except ImportError as exc:
        raise EmbeddingsUnavailable(
            "Optional packages not installed. Run: pip install -r requirements-embeddings.txt") from exc
    cache_dir.mkdir(parents=True, exist_ok=True)
    m = TextEmbedding(model_name=model, cache_dir=str(cache_dir), threads=threads)
    return lambda texts: m.embed(texts, batch_size=BATCH)


def embed_articles(factory: sessionmaker[Session], embedder: Embedder, model: str,
                   now: datetime | None = None, limit: int | None = None) -> EmbedSummary:
    """Store vectors for recent processed articles that have none for this model."""
    now = now or datetime.now(timezone.utc)
    summary = EmbedSummary()
    with factory() as s:
        q = (select(models.Article)
             .where(models.Article.published_at >= now - LOOKBACK,
                    models.Article.processed_at.is_not(None),
                    or_(models.Article.embedding.is_(None),
                        models.Article.embedding_model.is_(None),
                        models.Article.embedding_model != model))
             .order_by(models.Article.published_at.desc(), models.Article.id))
        if limit:
            q = q.limit(limit)
        arts = s.scalars(q).all()
        for i in range(0, len(arts), BATCH):
            chunk = arts[i:i + BATCH]
            vecs = list(embedder([embed_text(a) for a in chunk]))
            for a, v in zip(chunk, vecs):
                a.embedding = to_bytes(v)
                a.embedding_model = model
            s.commit()
            summary.embedded += len(chunk)
    log.info("Embeddings: %d articles embedded with %s", summary.embedded, model)
    return summary


@dataclass
class EmbedSettings:
    enabled: bool = False
    model: str = DEFAULT_MODEL
    threshold: float = DEFAULT_THRESHOLD
    min_free_mb: float = DEFAULT_MIN_FREE_MB
    threads: int = 2


def embed_settings(cfg) -> EmbedSettings:
    raw = (cfg.settings.get("ai") or {}).get("embeddings") or {}
    return EmbedSettings(enabled=bool(raw.get("enabled", False)),
                         model=str(raw.get("model", DEFAULT_MODEL)),
                         threshold=float(raw.get("threshold", DEFAULT_THRESHOLD)),
                         min_free_mb=float(raw.get("min_free_mb", DEFAULT_MIN_FREE_MB)),
                         threads=int(raw.get("threads", 2)))


def run_embeddings(cfg, factory: sessionmaker[Session], force: bool = False,
                   limit: int | None = None) -> EmbedSummary:
    """Memory check, load the model, embed. Never raises for a skip; returns the reason."""
    es = embed_settings(cfg)
    free = free_memory_mb()
    if not force and free is not None and free < es.min_free_mb:
        reason = f"only {free:.0f} MB free memory (needs {es.min_free_mb:.0f} MB)"
        log.warning("Embeddings skipped: %s", reason)
        return EmbedSummary(skipped_reason=reason)
    try:
        embedder = load_fastembed(es.model, cfg.data_dir / "models", es.threads)
    except EmbeddingsUnavailable as exc:
        log.warning("Embeddings skipped: %s", exc)
        return EmbedSummary(skipped_reason=str(exc))
    return embed_articles(factory, embedder, es.model, limit=limit)
