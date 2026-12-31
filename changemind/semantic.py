"""Semantic similarity engine (v0.1 baseline).

TF-IDF cosine over identifier/comment tokens, implemented with the
standard library only. This is an honest, lightweight semantic baseline —
NOT a trained model. The interface (`SemanticEngine.similarity`) is kept
small so Sentence-Transformers or CodeBERT embeddings can replace it in a
later version without touching the analyzer.
"""
from __future__ import annotations

import math
import re
from collections import Counter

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
