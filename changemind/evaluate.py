"""Evaluation metrics: Precision@k, Recall@k, MRR, F1.

Labelled file format (JSON):
{
  "cases": [
    {"changed": ["...LoginActivity.java"],
     "expected_affected": ["...AuthRepository.java", "..."],
     "predicted": ["...AuthRepository.java", "..."]}
  ]
}
`predicted` is the ranked list produced by a system under test
(ChangeMind hybrid, or a keyword/static-only/semantic-only baseline).
Paths are matched by suffix so labels can use short file names.
"""
from __future__ import annotations

import json
from pathlib import Path


def _matches(predicted: str, expected: str) -> bool:
    p, e = predicted.replace("\\", "/"), expected.replace("\\", "/")
    return p == e or p.endswith("/" + e) or e.endswith("/" + p)


def _hits(predicted: list[str], expected: list[str]) -> list[bool]:
    return [any(_matches(p, e) for e in expected) for p in predicted]


def precision_at_k(predicted: list[str], expected: list[str], k: int) -> float:
    if k <= 0:
        return 0.0
    return sum(_hits(predicted[:k], expected)) / k


def recall_at_k(predicted: list[str], expected: list[str], k: int) -> float:
    if not expected:
        return 0.0
    found = sum(1 for e in expected
                if any(_matches(p, e) for p in predicted[:k]))
    return found / len(expected)


def reciprocal_rank(predicted: list[str], expected: list[str]) -> float:
    for index, hit in enumerate(_hits(predicted, expected), start=1):
        if hit:
            return 1.0 / index
    return 0.0


def f1_at_k(predicted: list[str], expected: list[str], k: int = 10) -> float:
    precision = precision_at_k(predicted, expected, k)
    recall = recall_at_k(predicted, expected, k)
    if precision + recall == 0:
        return 0.0
    return 2 * precision * recall / (precision + recall)


def evaluate_cases(cases: list[dict]) -> dict:
    if not cases:
        return {"cases": 0}
    totals = {"precision_at_5": 0.0, "recall_at_10": 0.0, "mrr": 0.0, "f1_at_10": 0.0}
    per_case = []
    for case in cases:
        predicted = case.get("predicted", [])
        expected = case.get("expected_affected", [])
        scores = {
            "precision_at_5": precision_at_k(predicted, expected, 5),
            "recall_at_10": recall_at_k(predicted, expected, 10),
            "mrr": reciprocal_rank(predicted, expected),
            "f1_at_10": f1_at_k(predicted, expected, 10),
        }
        for key, value in scores.items():
            totals[key] += value
        per_case.append({"changed": case.get("changed", []),
                         **{k: round(v, 4) for k, v in scores.items()}})
    averages = {k: round(v / len(cases), 4) for k, v in totals.items()}
    return {"cases": len(cases), "averages": averages, "per_case": per_case}


def evaluate_file(path: str | Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return evaluate_cases(data.get("cases", []))


if __name__ == "__main__":
    # python -m changemind.evaluate --repo <path-or-url> --commits N
    # benchmarks ranking on real history (see changemind.evaluation).
    from .evaluation import main

    raise SystemExit(main())
