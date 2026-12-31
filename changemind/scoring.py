"""Hybrid risk scoring: structural + semantic + history."""
from __future__ import annotations

DEFAULT_WEIGHTS = {"structural": 0.50, "semantic": 0.30, "history": 0.20}


def normalize_weights(weights: dict | None) -> dict:
    merged = {**DEFAULT_WEIGHTS, **(weights or {})}
    total = sum(max(0.0, float(v)) for v in merged.values()) or 1.0
    return {k: max(0.0, float(v)) / total for k, v in merged.items()}


def risk_band(risk: float) -> str:
    if risk >= 0.45:
        return "High"
    if risk >= 0.22:
        return "Medium"
    return "Low"


def hybrid_risk(structural: float, semantic: float, history: float,
                weights: dict) -> float:
    score = (weights["structural"] * structural
             + weights["semantic"] * semantic
             + weights["history"] * history)
    return round(max(0.0, min(1.0, score)), 4)
