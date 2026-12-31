"""Semantic similarity engines: TF-IDF baseline and optional CodeBERT.

Two interchangeable backends share one small interface
(``similarity`` / ``similarity_to_group``):

* :class:`SemanticEngine` — TF-IDF cosine over identifier/comment tokens,
  standard library only. This is the default and the fallback; it is an
  honest, lightweight baseline, not a trained model.
* :class:`CodeBERTSemanticEngine` — code embeddings from a
  sentence-transformers model, loaded lazily and only when the optional
  dependencies are installed (see ``requirements-optional.txt``).

Use :func:`build_semantic_engine` to pick a backend: it never raises for a
missing or failing CodeBERT setup, it falls back to TF-IDF and reports why
in the returned info dict. :func:`semantic_backend_status` reports
availability for a settings UI without loading or downloading anything.

Default model choice
--------------------
``flax-sentence-embeddings/st-codesearch-distilroberta-base``:

* It is a native sentence-transformers model (transformer + pooling config
  included), so ``SentenceTransformer(name)`` works out of the box.
  ``microsoft/codebert-base`` is a masked-language-model checkpoint with no
  sentence-embedding pooling/training, so raw cosine over its outputs is
  not a meaningful similarity without extra fine-tuning.
* It was trained contrastively for code search (CodeSearchNet, which
  includes Java), so cosine similarity between code documents is exactly
  what it was optimised for.
* It needs no ``trust_remote_code`` (unlike e.g.
  ``jinaai/jina-embeddings-v2-base-code``), so loading it never executes
  model-repository code.
* DistilRoBERTa-sized, so CPU inference is practical.

Callers can override the model via the ``model_name`` parameter (the parent
application wires this to an environment variable); any
sentence-transformers-compatible model name works.
"""
from __future__ import annotations

import hashlib
import importlib.util
from array import array
import json
import math
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path

STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "is", "it", "for",
    "on", "with", "as", "at", "by", "this", "that", "be", "are", "was",
    "public", "private", "protected", "class", "void", "return", "new",
    "import", "package", "extends", "implements", "static", "final",
    "if", "else", "for", "while", "try", "catch", "null", "true", "false",
    "android", "androidx", "java", "com", "org", "xml", "utf", "version",
    "layout", "width", "height", "match", "parent", "wrap", "content",
    "xmlns", "app", "tools", "res", "src", "main", "string",
}

_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]*")

#: Default sentence-transformers code-embedding model (see module docstring
#: for the justification). Overridable per engine / per build call.
DEFAULT_CODEBERT_MODEL = (
    "flax-sentence-embeddings/st-codesearch-distilroberta-base"
)

#: Long documents are split into chunks of at most this many characters
#: and the chunk embeddings are mean-pooled into one document vector.
#: Note the default model's sentence-transformers config caps sequences
#: at 128 tokens, so the encoder sees roughly the first 375 characters
#: of each chunk; chunking therefore samples across the file rather
#: than embedding every character. This is a known accuracy limit of
#: the optional backend, measured in docs/evaluation.md.
_CHUNK_CHARS = 1800
#: At most this many chunks per document are embedded, so at most
#: ``_CHUNK_CHARS * _MAX_CHUNKS`` (14,400) characters of a file influence
#: its vector; the tail of very long files is ignored.
_MAX_CHUNKS = 8
#: Chunks sent to the encoder per call, to bound memory on large repos.
_ENCODE_BATCH = 32
#: Bump when chunking/pooling changes so stale cached vectors are ignored.
_CACHE_FORMAT = 1
#: Process-wide embedding memo in front of the on-disk cache, keyed by
#: (cache dir, model, content digest). Benchmarks and repeat analyses
#: reuse the same file versions across many snapshots; without this
#: layer every snapshot would re-read and re-parse thousands of cache
#: JSON files. Bounded FIFO so memory stays predictable.
_MEMORY_CACHE: dict[tuple[str, str, str], list[float]] = {}
_MEMORY_CACHE_MAX = 12000
#: Chunk-level memo (same key shape, chunk digest instead of document
#: digest). File versions share most chunks, so embedding each unique
#: chunk once is mathematically identical and much faster on history
#: benchmarks. Vectors are stored as float32 arrays to bound memory.
_CHUNK_CACHE: dict[tuple[str, str, str], array] = {}
_CHUNK_CACHE_MAX = 120000
#: Loaded sentence-transformers models by name, shared across engine
#: instances so repeat analyses and benchmark cases do not reload the
#: model (seconds each) every time.
_MODEL_CACHE: dict[str, object] = {}

__all__ = [
    "DEFAULT_CODEBERT_MODEL",
    "CodeBERTSemanticEngine",
    "SemanticBackendUnavailable",
    "SemanticEngine",
    "build_semantic_engine",
    "semantic_backend_status",
    "tokenize",
]


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for word in _WORD.findall(text):
        for part in _CAMEL.findall(word):
            token = part.lower()
            if len(token) > 2 and token not in STOPWORDS:
                tokens.append(token)
    return tokens


class SemanticEngine:
    """TF-IDF cosine similarity between project files."""

    def __init__(self, documents: dict[str, str]):
        self._vectors: dict[str, dict[str, float]] = {}
        doc_tokens = {path: tokenize(text) for path, text in documents.items()}
        doc_freq: Counter[str] = Counter()
        for tokens in doc_tokens.values():
            doc_freq.update(set(tokens))
        total = max(len(documents), 1)
        idf = {t: math.log((1 + total) / (1 + df)) + 1.0
               for t, df in doc_freq.items()}
        for path, tokens in doc_tokens.items():
            counts = Counter(tokens)
            vector = {t: (1 + math.log(c)) * idf.get(t, 1.0)
                      for t, c in counts.items()}
            norm = math.sqrt(sum(v * v for v in vector.values())) or 1.0
            self._vectors[path] = {t: v / norm for t, v in vector.items()}

    def similarity(self, path_a: str, path_b: str) -> float:
        vec_a = self._vectors.get(path_a, {})
        vec_b = self._vectors.get(path_b, {})
        if not vec_a or not vec_b:
            return 0.0
        if len(vec_a) > len(vec_b):
            vec_a, vec_b = vec_b, vec_a
        score = sum(weight * vec_b.get(token, 0.0)
                    for token, weight in vec_a.items())
        return max(0.0, min(1.0, score))

    def similarity_to_group(self, changed: list[str], candidate: str) -> float:
        if not changed:
            return 0.0
        return max(self.similarity(c, candidate) for c in changed)


class SemanticBackendUnavailable(Exception):
    """The optional CodeBERT backend cannot be used.

    ``user_message`` is a professional, display-ready sentence (no raw
    exception text, paths, or tracebacks). ``reason`` is a stable machine
    code: ``"not_installed"``, ``"load_failed"``, ``"encode_failed"``, or
    ``"invalid_output"``.
    """

    def __init__(self, user_message: str, reason: str = "load_failed"):
        super().__init__(user_message)
        self.user_message = user_message
        self.reason = reason


def _chunk_document(text: str) -> list[str]:
    """Split ``text`` into newline-aware chunks, capped in count."""
    chunks: list[str] = []
    remaining = text
    while remaining and len(chunks) < _MAX_CHUNKS:
        if len(remaining) <= _CHUNK_CHARS:
            chunks.append(remaining)
            break
        window = remaining[:_CHUNK_CHARS]
        # Prefer breaking at a line boundary in the second half of the
        # window so identifiers/statements are not cut in half.
        cut = window.rfind("\n", _CHUNK_CHARS // 2)
        if cut <= 0:
            cut = _CHUNK_CHARS
        chunks.append(remaining[:cut])
        remaining = remaining[cut:].lstrip("\n")
    return [chunk for chunk in chunks if chunk.strip()]


def _as_float_list(value: object) -> list[float] | None:
    """Convert a vector (list, tuple, or numpy array) to finite floats."""
    tolist = getattr(value, "tolist", None)
    if callable(tolist):
        value = tolist()
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        return None
    try:
        vector = [float(item) for item in value]
    except (TypeError, ValueError):
        return None
    if not vector or not all(math.isfinite(item) for item in vector):
        return None
    return vector


class CodeBERTSemanticEngine:
    """Embedding cosine similarity between project files.

    ``documents`` maps path -> file content, exactly like
    :class:`SemanticEngine`. ``encoder`` may inject a callable
    ``list[str] -> list[list[float]]`` (used by tests, and by callers with
    their own embedding service); when it is ``None`` a
    sentence-transformers model is lazy-loaded on first use — importing
    this module and constructing the engine never downloads anything.

    Embeddings are computed on first use (:meth:`warm_up` forces it).
    When ``cache_dir`` is given, each document vector is cached as JSON
    under ``sha256(model_name + content)`` so repeat analyses of unchanged
    files skip the model entirely; a corrupt or stale cache entry is
    treated as a miss and overwritten. Note the cache key contains the
    model name, not the encoder identity: callers injecting a custom
    encoder should pass a distinct ``model_name`` or ``cache_dir``.

    Raises :class:`SemanticBackendUnavailable` (on first use) if
    sentence-transformers/torch are missing or the model cannot load/run.
    """

    def __init__(
        self,
        documents: dict[str, str],
        model_name: str = DEFAULT_CODEBERT_MODEL,
        cache_dir: str | Path | None = None,
        encoder: Callable[[list[str]], Iterable[Iterable[float]]] | None = None,
    ):
        self._documents = dict(documents)
        self.model_name = model_name or DEFAULT_CODEBERT_MODEL
        self._cache_dir = Path(cache_dir) if cache_dir else None
        self._encoder = encoder
        self._default_encoder: Callable | None = None
        self._vectors: dict[str, list[float]] | None = None

    # -- public interface -------------------------------------------------

    def warm_up(self) -> None:
        """Force model loading and document embedding now.

        Raises :class:`SemanticBackendUnavailable` if the backend cannot
        be used. :func:`build_semantic_engine` calls this so failures
        surface at build time (where the TF-IDF fallback happens) rather
        than mid-analysis.
        """
        self._ensure_vectors()

    def similarity(self, path_a: str, path_b: str) -> float:
        self._ensure_vectors()
        assert self._vectors is not None
        vec_a = self._vectors.get(path_a)
        vec_b = self._vectors.get(path_b)
        if not vec_a or not vec_b or len(vec_a) != len(vec_b):
            return 0.0
        dot = sum(a * b for a, b in zip(vec_a, vec_b))
        norm_a = math.sqrt(sum(a * a for a in vec_a))
        norm_b = math.sqrt(sum(b * b for b in vec_b))
        if not norm_a or not norm_b:
            return 0.0
        # Embedding cosine can be negative; the shared interface is 0..1.
        return max(0.0, min(1.0, dot / (norm_a * norm_b)))

    def similarity_to_group(self, changed: list[str], candidate: str) -> float:
        if not changed:
            return 0.0
        return max(self.similarity(c, candidate) for c in changed)

    # -- embedding ---------------------------------------------------------

    def _ensure_vectors(self) -> None:
        if self._vectors is not None:
            return
        vectors: dict[str, list[float]] = {}
        misses: dict[str, str] = {}
        for path, text in self._documents.items():
            if not text or not text.strip():
                continue  # empty document: no vector, similarity 0.0
            cached = self._cache_read(text)
            if cached is not None:
                vectors[path] = cached
            else:
                misses[path] = text

        # Cached vectors from a different embedding dimension (e.g. the
        # model behind the same name changed) cannot be compared with
        # each other; re-embed them instead of silently scoring 0.
        if len({len(v) for v in vectors.values()}) > 1:
            misses.update({p: self._documents[p] for p in vectors})
            vectors = {}

        if misses:
            encoded = self._embed_documents(misses)
            encoded_dim = len(next(iter(encoded.values())))
            stale = [p for p, v in vectors.items() if len(v) != encoded_dim]
            if stale:
                re_encoded = self._embed_documents(
                    {p: self._documents[p] for p in stale})
                encoded.update(re_encoded)
                for path in stale:
                    vectors.pop(path, None)
            for path, vector in encoded.items():
                vectors[path] = vector
                self._cache_write(self._documents[path], vector)

        self._vectors = vectors

    def _embed_documents(
        self, documents: dict[str, str]
    ) -> dict[str, list[float]]:
        """Embed each document (chunked, mean-pooled) in batched calls."""
        chunks_by_path = {path: _chunk_document(text)
                          for path, text in documents.items()}
        flat: list[str] = []
        spans: dict[str, tuple[int, int]] = {}
        for path, chunks in chunks_by_path.items():
            spans[path] = (len(flat), len(flat) + len(chunks))
            flat.extend(chunks)
        if not flat:
            return {}

        # Embed each unique chunk once: identical chunk text always
        # produces the identical vector, and file versions share most
        # chunks. The memo is keyed like the document cache and only
        # active when a cache directory is configured.
        def chunk_key(text: str):
            if self._cache_dir is None:
                return None
            return (str(self._cache_dir), self.model_name,
                    hashlib.sha256(text.encode("utf-8")).hexdigest())

        vectors_by_chunk: dict[str, list[float]] = {}
        misses: list[str] = []
        miss_set: set[str] = set()
        for text in flat:
            if text in vectors_by_chunk or text in miss_set:
                continue
            key = chunk_key(text)
            cached = _CHUNK_CACHE.get(key) if key else None
            if cached is not None:
                vectors_by_chunk[text] = cached.tolist()
            else:
                misses.append(text)
                miss_set.add(text)
        # Longest first so batches pad less.
        misses.sort(key=len, reverse=True)
        if misses:
            encoder = self._resolve_encoder()
            for start in range(0, len(misses), _ENCODE_BATCH):
                batch = misses[start:start + _ENCODE_BATCH]
                try:
                    raw = encoder(batch)
                except SemanticBackendUnavailable:
                    raise
                except Exception as exc:
                    raise SemanticBackendUnavailable(
                        "The CodeBERT model could not be run. "
                        "Check the optional CodeBERT installation and "
                        "try again.",
                        reason="encode_failed",
                    ) from exc
                tolist = getattr(raw, "tolist", None)
                if callable(tolist):
                    raw = tolist()
                try:
                    batch_vectors = [_as_float_list(item) for item in raw]
                except TypeError:
                    batch_vectors = []
                if (len(batch_vectors) != len(batch)
                        or any(v is None for v in batch_vectors)):
                    raise SemanticBackendUnavailable(
                        "The CodeBERT model returned an unexpected result. "
                        "Check the configured CodeBERT model and try again.",
                        reason="invalid_output",
                    )
                for text, vector in zip(batch, batch_vectors):
                    assert vector is not None
                    vectors_by_chunk[text] = vector
                    key = chunk_key(text)
                    if key is not None:
                        _CHUNK_CACHE[key] = array("f", vector)
                        while len(_CHUNK_CACHE) > _CHUNK_CACHE_MAX:
                            _CHUNK_CACHE.pop(next(iter(_CHUNK_CACHE)))
        raw_vectors = [vectors_by_chunk[text] for text in flat]

        if len({len(v) for v in raw_vectors}) > 1:
            raise SemanticBackendUnavailable(
                "The CodeBERT model returned inconsistent embeddings. "
                "Check the configured CodeBERT model and try again.",
                reason="invalid_output",
            )

        pooled: dict[str, list[float]] = {}
        for path, (start, end) in spans.items():
            chunk_vectors = raw_vectors[start:end]
            dim = len(chunk_vectors[0])
            pooled[path] = [
                sum(vector[i] for vector in chunk_vectors) / len(chunk_vectors)
                for i in range(dim)
            ]
        return pooled

    def _resolve_encoder(self) -> Callable:
        if self._encoder is not None:
            return self._encoder
        if self._default_encoder is not None:
            return self._default_encoder
        try:
            from sentence_transformers import SentenceTransformer
        except Exception as exc:  # ImportError, or broken torch install
            raise SemanticBackendUnavailable(
                "CodeBERT is not installed. Install the optional CodeBERT "
                "dependencies to enable CodeBERT embeddings.",
                reason="not_installed",
            ) from exc
        try:
            # trust_remote_code stays at its default (False): models that
            # need repository code will fail to load and fall back safely.
            model = _MODEL_CACHE.get(self.model_name)
            if model is None:
                model = SentenceTransformer(self.model_name)
                _MODEL_CACHE[self.model_name] = model
        except Exception as exc:
            raise SemanticBackendUnavailable(
                "The CodeBERT model could not be loaded. Check the model "
                "name and your network connection, then try again.",
                reason="load_failed",
            ) from exc

        def encode(texts: list[str]):
            # BF16 autocast on CPU is several times faster on modern
            # hardware and changes embeddings negligibly (cosine
            # > 0.9999 versus FP32 in local measurement); fall back to
            # plain FP32 if the platform rejects it.
            try:
                import torch
                with torch.autocast("cpu", dtype=torch.bfloat16):
                    return model.encode(texts, batch_size=32,
                                        show_progress_bar=False)
            except Exception:
                return model.encode(texts, batch_size=32,
                                    show_progress_bar=False)

        self._default_encoder = encode
        return encode

    # -- cache -------------------------------------------------------------

    def _cache_digest(self, content: str) -> str:
        return hashlib.sha256(
            f"{self.model_name}\0{content}".encode("utf-8")).hexdigest()

    def _cache_path(self, content: str) -> Path | None:
        if self._cache_dir is None:
            return None
        return self._cache_dir / f"{self._cache_digest(content)}.json"

    def _memory_key(self, content: str) -> tuple[str, str, str] | None:
        if self._cache_dir is None:
            return None
        return (str(self._cache_dir), self.model_name,
                self._cache_digest(content))

    def _memory_store(self, content: str, vector: list[float]) -> None:
        key = self._memory_key(content)
        if key is None:
            return
        _MEMORY_CACHE[key] = vector
        while len(_MEMORY_CACHE) > _MEMORY_CACHE_MAX:
            _MEMORY_CACHE.pop(next(iter(_MEMORY_CACHE)))

    def _cache_read(self, content: str) -> list[float] | None:
        key = self._memory_key(content)
        if key is not None and key in _MEMORY_CACHE:
            return _MEMORY_CACHE[key]
        path = self._cache_path(content)
        if path is None:
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None  # missing or corrupt cache: treat as a miss
        if not isinstance(payload, dict):
            return None
        if (payload.get("format") != _CACHE_FORMAT
                or payload.get("model") != self.model_name):
            return None
        vector = _as_float_list(payload.get("vector"))
        if vector is not None:
            self._memory_store(content, vector)
        return vector

    def _cache_write(self, content: str, vector: list[float]) -> None:
        self._memory_store(content, vector)
        path = self._cache_path(content)
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps({
                "format": _CACHE_FORMAT,
                "model": self.model_name,
                "vector": vector,
            }), encoding="utf-8")
            os.replace(tmp, path)  # atomic: readers never see a partial file
        except OSError:
            pass  # cache is an optimisation; never fail analysis for it


def _normalize_backend(backend: str | None) -> str:
    return str(backend or "tfidf").strip().lower()


_TFIDF_ALIASES = {"tfidf", "tf-idf"}
_CODEBERT_ALIASES = {"codebert", "code-bert"}

_FALLBACK_REASONS = {
    "not_installed": (
        "CodeBERT is not installed, so the built-in TF-IDF similarity "
        "was used."
    ),
    "load_failed": (
        "The CodeBERT model could not be loaded, so the built-in TF-IDF "
        "similarity was used."
    ),
    "encode_failed": (
        "The CodeBERT model could not be run, so the built-in TF-IDF "
        "similarity was used."
    ),
    "invalid_output": (
        "The CodeBERT model returned an unexpected result, so the "
        "built-in TF-IDF similarity was used."
    ),
}


def build_semantic_engine(
    documents: dict[str, str],
    backend: str = "tfidf",
    model_name: str | None = None,
    cache_dir: str | Path | None = None,
    encoder: Callable[[list[str]], Iterable[Iterable[float]]] | None = None,
) -> tuple[SemanticEngine | CodeBERTSemanticEngine, dict]:
    """Build the requested semantic engine, falling back to TF-IDF.

    Returns ``(engine, info)`` where ``info`` has ``requested``, ``used``,
    ``model``, ``fallback_reason`` (``""`` when the requested backend was
    used) and a human ``label``. This function never raises because
    CodeBERT is missing or broken, and an unknown ``backend`` value (for
    example a typo in an environment variable) also falls back to TF-IDF
    with the reason recorded, instead of crashing the analysis.
    """
    requested = _normalize_backend(backend)

    if requested in _TFIDF_ALIASES:
        return SemanticEngine(documents), {
            "requested": "tfidf",
            "used": "tfidf",
            "model": None,
            "fallback_reason": "",
            "label": "TF-IDF baseline",
        }

    if requested in _CODEBERT_ALIASES:
        resolved_model = model_name or DEFAULT_CODEBERT_MODEL
        try:
            engine = CodeBERTSemanticEngine(
                documents,
                model_name=resolved_model,
                cache_dir=cache_dir,
                encoder=encoder,
            )
            engine.warm_up()  # surface load/encode failures here
        except SemanticBackendUnavailable as exc:
            reason = _FALLBACK_REASONS.get(
                exc.reason, _FALLBACK_REASONS["load_failed"])
            return SemanticEngine(documents), {
                "requested": "codebert",
                "used": "tfidf",
                "model": resolved_model,
                "fallback_reason": reason,
                "label": "TF-IDF baseline",
            }
        except Exception:
            # Any other load/encode error: same safe fallback, no raw
            # exception text in the user-facing reason.
            return SemanticEngine(documents), {
                "requested": "codebert",
                "used": "tfidf",
                "model": resolved_model,
                "fallback_reason": _FALLBACK_REASONS["load_failed"],
                "label": "TF-IDF baseline",
            }
        return engine, {
            "requested": "codebert",
            "used": "codebert",
            "model": resolved_model,
            "fallback_reason": "",
            "label": f"CodeBERT embeddings ({resolved_model})",
        }

    shown = requested[:40]
    return SemanticEngine(documents), {
        "requested": requested,
        "used": "tfidf",
        "model": None,
        "fallback_reason": (
            f"Unknown semantic backend '{shown}', so the built-in TF-IDF "
            "similarity was used."
        ),
        "label": "TF-IDF baseline",
    }


def semantic_backend_status(
    backend: str, model_name: str | None = None
) -> dict:
    """Availability of a backend for a settings UI.

    Returns ``{requested, available, label, install_hint}``. This only
    checks whether the ``sentence_transformers`` package is importable
    (``importlib.util.find_spec``); it never imports it, loads a model, or
    downloads anything. ``available`` therefore means "installed", not
    "model already downloaded" — the first CodeBERT analysis may still
    download the model, and :func:`build_semantic_engine` falls back to
    TF-IDF if that fails.
    """
    requested = _normalize_backend(backend)

    if requested in _TFIDF_ALIASES:
        return {
            "requested": "tfidf",
            "available": True,
            "label": "TF-IDF baseline",
            "install_hint": "",
        }

    if requested in _CODEBERT_ALIASES:
        resolved_model = model_name or DEFAULT_CODEBERT_MODEL
        try:
            available = (
                importlib.util.find_spec("sentence_transformers") is not None
            )
        except (ImportError, ValueError):
            available = False
        return {
            "requested": "codebert",
            "available": available,
            "label": f"CodeBERT embeddings ({resolved_model})",
            "install_hint": "" if available else (
                "Install the optional CodeBERT dependencies with: "
                "pip install -r requirements-optional.txt"
            ),
        }

    return {
        "requested": requested,
        "available": False,
        "label": f"Unknown backend '{requested[:40]}'",
        "install_hint": (
            "Set the semantic backend to 'tfidf' or 'codebert'."
        ),
    }
