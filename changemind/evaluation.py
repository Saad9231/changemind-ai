"""Leakage-safe evaluation of ChangeMind impact ranking on real history.

Protocol (also documented in docs/evaluation.md):

- Cases come from the first-parent history of a real Git repository.
  A commit is eligible when it is not a merge commit, its parent is
  present in the clone, it is dated 2019-01-01 or later (modern
  Android code), at least 20 older first-parent commits are available
  for history, and it changed between 2 and 15 Android source files
  (Java/Kotlin/XML, excluding build/generated/vendor trees).
  Eligible commits are sampled evenly across the available history so
  the benchmark is not just the most recent work.
- The seed (the "changed file" given to the ranker) is the modified or
  deleted non-test source file with the largest line churn in that
  commit (ties broken by path; if only tests changed, the largest
  test file). Added files cannot be seeds: they do not
  exist in the parent tree the ranker is allowed to see.
- Ground truth is the other modified/deleted source files changed in
  the same commit. This is a co-change proxy for impact, not perfect
  impact truth: a commit can bundle unrelated edits, and a truly
  impacted file that needed no edit is invisible to this protocol.
- Leakage guard: ranking uses only the parent tree snapshot (graph,
  semantic index and candidate set) and co-change history from the
  500 first-parent commits strictly before the target commit. The
  target commit itself never contributes to any score.
- Every method ranks the same candidate set (all parent-tree source
  files except the seed): keyword name/token match, structural-only,
  semantic-only (TF-IDF), history-only, and the hybrid combination.
  When CodeBERT scoring is requested, semantic-only (CodeBERT) and
  hybrid (CodeBERT) rank the identical cases and candidates, with
  embeddings computed from parent-tree content only.
- CodeBERT adoption rule (predeclared before benchmark results are
  seen): CodeBERT is recommended for accuracy only if hybrid
  (CodeBERT) F1@10 beats hybrid (TF-IDF) by at least 0.01 on the full
  case set and MRR does not regress by more than 0.01. Even then the
  shipped default stays TF-IDF, because the CodeBERT install (torch
  plus model download) is hundreds of megabytes; CodeBERT remains the
  documented opt-in for users who want the measured gain.
- Weight tuning grid-searches the structural/semantic/history simplex
  (step 0.1) on the older half of cases (validation, by commit date,
  pooled across repositories) maximizing F1@10, tie-broken by MRR and
  then closeness to the shipped defaults. The newer half is the
  held-out test split. Tuned weights are adopted as defaults only if
  validation F1@10 improves by at least 0.01 and test F1@10 does not
  regress; otherwise the shipped defaults stay and the report says so.

Repository code is only read as text (git object reads); nothing from
an evaluated repository is executed.
"""
from __future__ import annotations

import json
import logging
import math
import os
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .analyzer import SKIP_DIRS, SCAN_SUFFIXES, DEFAULT_MAX_FILE_BYTES
from .errors import ANALYSIS_FAILED_MESSAGE, classify_git_failure
from .evaluate import f1_at_k, precision_at_k, recall_at_k, reciprocal_rank
from .graph import DependencyGraph
from .history import GitError
from .java_parser import parse_java
from .kotlin_parser import parse_kotlin
from .models import FileNode
from .scoring import DEFAULT_WEIGHTS, hybrid_risk, normalize_weights
from .semantic import (DEFAULT_CODEBERT_MODEL, CodeBERTSemanticEngine,
                       SemanticBackendUnavailable, tokenize)
from .xml_parser import parse_xml

log = logging.getLogger("changemind.evaluation")

MIN_CHANGED_SOURCE = 2
MAX_CHANGED_SOURCE = 15
HISTORY_COMMITS = 500
MIN_COMMIT_DATE = "2019-01-01"
MIN_PRIOR_COMMITS = 20
METHODS = ("keyword", "structural", "semantic", "history", "hybrid")
CODEBERT_METHODS = ("semantic_codebert", "hybrid_codebert")
METHOD_LABELS = {
    "keyword": "Keyword",
    "structural": "Structural only",
    "semantic": "Semantic only (TF-IDF)",
    "semantic_codebert": "Semantic only (CodeBERT)",
    "history": "History only",
    "hybrid": "Hybrid (TF-IDF, shipped weights)",
    "hybrid_codebert": "Hybrid (CodeBERT, shipped weights)",
    "hybrid_tuned": "Hybrid (tuned weights)",
}
CODEBERT_F1_MARGIN = 0.01
CODEBERT_MRR_TOLERANCE = 0.01
_EXTRA_SKIP_SEGMENTS = {"vendor", "third_party", "thirdparty", "generated",
                        "build", ".gradle", "node_modules"}


def _is_source_path(path: str) -> bool:
    if Path(path).suffix.lower() not in SCAN_SUFFIXES:
        return False
    parts = set(path.split("/"))
    return not (parts & SKIP_DIRS) and not (parts & _EXTRA_SKIP_SEGMENTS)


def _is_test_path(path: str) -> bool:
    parts = path.split("/")
    if "test" in parts or "androidTest" in parts:
        return True
    stem = Path(path).stem
    return stem.endswith(("Test", "Tests"))


def _git(project: Path, *args: str, timeout: int = 120) -> bytes:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="echo")
    try:
        result = subprocess.run(
            ["git", "-C", str(project), "-c", "core.quotepath=false", *args],
            capture_output=True, timeout=timeout, env=env)
    except FileNotFoundError as exc:
        raise GitError("Git is not available on this machine. Please "
                       "install Git and try again.", detail=str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise GitError(ANALYSIS_FAILED_MESSAGE,
                       detail=f"timed out: {args}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        _kind, message, _status = classify_git_failure(detail)
        if _kind == "generic":
            message = ANALYSIS_FAILED_MESSAGE
        log.warning("evaluation git command failed: %s | %s", args, detail)
        raise GitError(message, detail=detail)
    return result.stdout


@dataclass
class _Commit:
    sha: str
    parents: list[str]
    date: str
    # path -> status letter (A/M/D/T/...) for source files only
    source_status: dict[str, str] = field(default_factory=dict)
    all_files: list[str] = field(default_factory=list)


@dataclass
class EvalCase:
    repo: str
    commit: str
    parent: str
    date: str
    seed: str
    ground_truth: list[str]
    # path -> (structural, semantic TF-IDF, history, keyword,
    #          semantic CodeBERT or None when not benchmarked)
    scores: dict[str, tuple]
    candidates: int


def _first_parent_history(project: Path, ref: str) -> list[_Commit]:
    """First-parent chain, newest first, with per-commit file statuses."""
    out = _git(project, "log", "--first-parent", "--no-renames",
               "--pretty=format:COMMIT%x09%H%x09%P%x09%cs",
               "--name-status", ref).decode("utf-8", "replace")
    commits: list[_Commit] = []
    current: _Commit | None = None
    for line in out.splitlines():
        if line.startswith("COMMIT\t"):
            _tag, sha, parents, date = line.split("\t", 3)
            current = _Commit(sha=sha, parents=parents.split(), date=date)
            commits.append(current)
        elif current is not None and "\t" in line:
            status, path = line.split("\t", 1)
            path = path.strip()
            if not path:
                continue
            current.all_files.append(path)
            if _is_source_path(path):
                current.source_status[path] = status[:1]
    return commits


def _churn(project: Path, parent: str, commit: str) -> dict[str, int]:
    out = _git(project, "diff", "--numstat", "--no-renames",
               parent, commit).decode("utf-8", "replace")
    churn: dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        added, deleted, path = parts
        try:
            churn[path] = int(added) + int(deleted)
        except ValueError:  # binary file
            churn[path] = 0
    return churn


class _SnapshotCache:
    """Blob-keyed parse/token caches shared across cases of one repo."""

    def __init__(self) -> None:
        self.nodes: dict[tuple[str, str], FileNode] = {}
        self.tokens: dict[str, Counter] = {}
        self.contents: dict[str, str] = {}

    def node(self, path: str, blob: str, content: str) -> FileNode:
        key = (path, blob)
        node = self.nodes.get(key)
        if node is None:
            suffix = Path(path).suffix.lower()
            if suffix == ".java":
                node = parse_java(path, content)
            elif suffix == ".kt":
                node = parse_kotlin(path, content)
            else:
                node = parse_xml(path, content)
            node.content = ""  # tokens are cached separately; save memory
            self.nodes[key] = node
        if blob not in self.tokens:
            self.tokens[blob] = Counter(tokenize(content))
        if content and blob not in self.contents:
            self.contents[blob] = content
        return node


def _parent_snapshot(project: Path, parent: str,
                     cache: _SnapshotCache) -> tuple[dict[str, FileNode],
                                                      dict[str, str]]:
    """Source files of the parent tree: {path: node}, {path: blob sha}."""
    out = _git(project, "ls-tree", "-r", "-l", "-z", parent)
    entries: list[tuple[str, str]] = []  # (path, blob)
    for record in out.split(b"\0"):
        if not record or b"\t" not in record:
            continue
        meta, raw_path = record.split(b"\t", 1)
        fields = meta.split()
        if len(fields) != 4 or fields[1] != b"blob":
            continue
        path = raw_path.decode("utf-8", "replace")
        if not _is_source_path(path):
            continue
        try:
            size = int(fields[3])
        except ValueError:
            continue
        if size > DEFAULT_MAX_FILE_BYTES:
            continue
        entries.append((path, fields[2].decode()))
    nodes: dict[str, FileNode] = {}
    blobs: dict[str, str] = {}
    missing = [(p, b) for p, b in entries if (p, b) not in cache.nodes
               or b not in cache.tokens]
    contents: dict[str, str] = {}
    if missing:
        wanted = sorted({b for _p, b in missing})
        proc = subprocess.run(
            ["git", "-C", str(project), "cat-file", "--batch"],
            input=("\n".join(wanted) + "\n").encode(),
            capture_output=True, timeout=300,
            env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
        if proc.returncode != 0:
            detail = proc.stderr.decode("utf-8", "replace").strip()
            log.warning("cat-file failed: %s", detail)
            raise GitError(ANALYSIS_FAILED_MESSAGE, detail=detail)
        stream = proc.stdout
        pos = 0
        for blob in wanted:
            newline = stream.index(b"\n", pos)
            header = stream[pos:newline].decode("utf-8", "replace").split()
            pos = newline + 1
            if len(header) < 3 or header[1] == "missing":
                contents[blob] = ""
                continue
            size = int(header[2])
            contents[blob] = stream[pos:pos + size].decode(
                "utf-8", "replace")
            pos += size + 1  # trailing newline after each object
    for path, blob in entries:
        nodes[path] = cache.node(path, blob, contents.get(blob, ""))
        blobs[path] = blob
    return nodes, blobs


def _semantic_scores(seed: str, nodes: dict[str, FileNode],
                     blobs: dict[str, str],
                     cache: _SnapshotCache) -> dict[str, float]:
    """TF-IDF cosine of every file against the seed (parent tree only).

    Mirrors SemanticEngine's weighting; computed directly so candidate
    norms are shared and only the seed vector is needed.
    """
    doc_freq: Counter[str] = Counter()
    for blob in blobs.values():
        doc_freq.update(cache.tokens[blob].keys())
    total = max(len(blobs), 1)
    idf = {t: math.log((1 + total) / (1 + df)) + 1.0
           for t, df in doc_freq.items()}

    def vector(blob: str) -> dict[str, float]:
        vec = {t: (1 + math.log(c)) * idf.get(t, 1.0)
               for t, c in cache.tokens[blob].items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {t: v / norm for t, v in vec.items()}

    seed_vec = vector(blobs[seed])
    scores: dict[str, float] = {}
    for path, blob in blobs.items():
        if path == seed:
            continue
        cand = vector(blob)
        if len(seed_vec) <= len(cand):
            score = sum(w * cand.get(t, 0.0) for t, w in seed_vec.items())
        else:
            score = sum(w * seed_vec.get(t, 0.0) for t, w in cand.items())
        scores[path] = round(max(0.0, min(1.0, score)), 4)
    return scores


def _codebert_scores(seed: str, blobs: dict[str, str],
                     cache: _SnapshotCache, cache_dir,
                     model_name: str, encoder=None) -> dict[str, float]:
    """CodeBERT cosine of every file against the seed (parent tree only).

    Documents are keyed by blob sha so identical content at several
    paths is embedded once; the on-disk embedding cache is shared
    across cases and repositories, so each unique file version is
    embedded at most once per benchmark run.
    """
    documents = {blob: cache.contents.get(blob, "")
                 for blob in set(blobs.values())}
    engine = CodeBERTSemanticEngine(
        documents, model_name=model_name, cache_dir=cache_dir,
        encoder=encoder)
    try:
        engine.warm_up()
    except SemanticBackendUnavailable as exc:
        raise GitError(exc.user_message) from exc
    seed_blob = blobs[seed]
    return {path: round(engine.similarity(seed_blob, blob), 4)
            for path, blob in blobs.items() if path != seed}


def _keyword_scores(seed: str, nodes: dict[str, FileNode]) -> dict[str, float]:
    seed_node = nodes[seed]
    seed_text = " ".join([Path(seed).stem, *seed_node.class_names])
    seed_tokens = set(tokenize(seed_text))
    scores: dict[str, float] = {}
    for path, node in nodes.items():
        if path == seed:
            continue
        cand_tokens = set(tokenize(
            " ".join([path, *node.class_names])))
        scores[path] = (round(len(seed_tokens & cand_tokens)
                              / len(seed_tokens), 4)
                        if seed_tokens else 0.0)
    return scores


def _history_scores(chain: list[_Commit], index: int,
                    seed: str) -> dict[str, float]:
    """Co-change counts from commits strictly before the target commit."""
    counts: Counter[str] = Counter()
    for older in chain[index + 1:index + 1 + HISTORY_COMMITS]:
        if seed in older.all_files:
            for path in older.all_files:
                if path != seed:
                    counts[path] += 1
    peak = max(counts.values(), default=0)
    if not peak:
        return {}
    return {p: round(c / peak, 4) for p, c in counts.items()}


def collect_cases(project: Path, repo_name: str, max_cases: int = 40,
                  ref: str = "HEAD", progress=None,
                  codebert_cache_dir=None,
                  codebert_model: str = DEFAULT_CODEBERT_MODEL,
                  codebert_encoder=None) -> tuple[list[EvalCase], dict]:
    """Build leakage-safe evaluation cases from a local Git repository."""
    if not project.is_dir():
        raise GitError("The selected repository folder could not be found.")
    chain = _first_parent_history(project, ref)
    if not chain:
        raise GitError("This repository has no commit history to evaluate.")
    in_chain = {c.sha for c in chain}
    exclusions: Counter[str] = Counter()
    eligible: list[int] = []
    for index, commit in enumerate(chain):
        if len(commit.parents) != 1:
            exclusions["merge_or_root"] += 1
            continue
        if commit.parents[0] not in in_chain:
            exclusions["parent_not_in_clone"] += 1
            continue
        if commit.date < MIN_COMMIT_DATE:
            exclusions["before_2019"] += 1
            continue
        if len(chain) - index - 1 < MIN_PRIOR_COMMITS:
            exclusions["insufficient_prior_history"] += 1
            continue
        changed = commit.source_status
        if not (MIN_CHANGED_SOURCE <= len(changed) <= MAX_CHANGED_SOURCE):
            exclusions["changed_source_out_of_range"] += 1
            continue
        existing = [p for p, s in changed.items() if s in ("M", "D", "T")]
        if len(existing) < 2:
            exclusions["fewer_than_two_existing_files"] += 1
            continue
        eligible.append(index)
    # Evenly spaced sample across eligible history (newest..oldest).
    if len(eligible) > max_cases:
        step = len(eligible) / max_cases
        picked = [eligible[int(i * step)] for i in range(max_cases)]
    else:
        picked = eligible
    cache = _SnapshotCache()
    cases: list[EvalCase] = []
    for number, index in enumerate(picked, start=1):
        commit = chain[index]
        parent = commit.parents[0]
        churn = _churn(project, parent, commit.sha)
        existing = [p for p, s in commit.source_status.items()
                    if s in ("M", "D", "T")]
        production = [p for p in existing if not _is_test_path(p)]
        seed_pool = production or existing
        seed = sorted(seed_pool, key=lambda p: (-churn.get(p, 0), p))[0]
        nodes, blobs = _parent_snapshot(project, parent, cache)
        if seed not in nodes:
            exclusions["seed_not_in_parent_snapshot"] += 1
            continue
        ground_truth = sorted(p for p in existing
                              if p != seed and p in nodes)
        if not ground_truth:
            exclusions["empty_ground_truth"] += 1
            continue
        graph = DependencyGraph(nodes)
        structural = graph.structural_impact([seed])
        semantic = _semantic_scores(seed, nodes, blobs, cache)
        keyword = _keyword_scores(seed, nodes)
        history = _history_scores(chain, index, seed)
        codebert: dict[str, float] = {}
        if codebert_cache_dir is not None or codebert_encoder is not None:
            codebert = _codebert_scores(
                seed, blobs, cache, codebert_cache_dir, codebert_model,
                encoder=codebert_encoder)
        scores = {
            path: (float(structural.get(path, {}).get("score", 0.0)),
                   semantic.get(path, 0.0),
                   history.get(path, 0.0),
                   keyword.get(path, 0.0),
                   codebert.get(path) if codebert else None)
            for path in nodes if path != seed
        }
        cases.append(EvalCase(
            repo=repo_name, commit=commit.sha, parent=parent,
            date=commit.date, seed=seed, ground_truth=ground_truth,
            scores=scores, candidates=len(scores)))
        if progress:
            progress(f"{repo_name}: case {number} of {len(picked)}")
    meta = {
        "history_commits": len(chain),
        "eligible_commits": len(eligible),
        "exclusions": dict(sorted(exclusions.items())),
    }
    return cases, meta


def rank_case(case: EvalCase, method: str,
              weights: dict | None = None) -> list[str]:
    """Ranked candidate paths for one method; ties broken by path."""
    norm = normalize_weights(weights)
    column = {"structural": 0, "semantic": 1, "history": 2,
              "keyword": 3, "semantic_codebert": 4}.get(method)
    if column is not None:
        keyed = [(-(vals[column] or 0.0), path)
                 for path, vals in case.scores.items()]
    else:  # hybrid / hybrid_tuned / hybrid_codebert
        semantic_column = 4 if method == "hybrid_codebert" else 1
        keyed = [(-hybrid_risk(vals[0], vals[semantic_column] or 0.0,
                                vals[2], norm), path)
                 for path, vals in case.scores.items()]
    keyed.sort()
    return [path for _neg, path in keyed]


def method_metrics(cases: list[EvalCase], method: str,
                   weights: dict | None = None) -> dict:
    if not cases:
        return {"cases": 0, "precision_at_5": 0.0, "recall_at_10": 0.0,
                "mrr": 0.0, "f1_at_10": 0.0}
    totals = Counter()
    for case in cases:
        ranked = rank_case(case, method, weights)
        totals["precision_at_5"] += precision_at_k(
            ranked, case.ground_truth, 5)
        totals["recall_at_10"] += recall_at_k(ranked, case.ground_truth, 10)
        totals["mrr"] += reciprocal_rank(ranked, case.ground_truth)
        totals["f1_at_10"] += f1_at_k(ranked, case.ground_truth, 10)
    return {"cases": len(cases),
            **{k: round(v / len(cases), 4) for k, v in totals.items()}}


def grid_search(cases: list[EvalCase],
                method: str = "hybrid") -> tuple[dict, dict]:
    """Best simplex weights (step 0.1) by F1@10, then MRR, then default."""
    best_weights, best_key, best_metrics = None, None, None
    for s10 in range(11):
        for e10 in range(11 - s10):
            h10 = 10 - s10 - e10
            weights = {"structural": s10 / 10, "semantic": e10 / 10,
                       "history": h10 / 10}
            metrics = method_metrics(cases, method, weights)
            distance = sum(abs(weights[k] - DEFAULT_WEIGHTS[k])
                           for k in weights)
            key = (metrics["f1_at_10"], metrics["mrr"], -distance)
            if best_key is None or key > best_key:
                best_weights, best_key, best_metrics = weights, key, metrics
    return best_weights, best_metrics


def _split(cases: list[EvalCase]) -> tuple[list[EvalCase], list[EvalCase]]:
    """Older half = validation, newer half = test (per repo, pooled)."""
    validation, test = [], []
    by_repo: dict[str, list[EvalCase]] = {}
    for case in cases:
        by_repo.setdefault(case.repo, []).append(case)
    for repo_cases in by_repo.values():
        ordered = sorted(repo_cases, key=lambda c: (c.date, c.commit))
        half = len(ordered) // 2
        validation.extend(ordered[:half])
        test.extend(ordered[half:])
    return validation, test


def benchmark(repositories: list[dict], cases_per_repo: int = 40,
              progress=None, codebert_cache_dir=None,
              codebert_model: str = DEFAULT_CODEBERT_MODEL,
              codebert_encoder=None) -> dict:
    """Run the full benchmark. Each repository dict: name, path, url.

    A repository dict may carry ``max_cases`` to override
    ``cases_per_repo``. When ``codebert_cache_dir`` (or a test encoder)
    is given, CodeBERT semantic and hybrid methods are benchmarked on
    the identical cases and candidates.
    """
    with_codebert = (codebert_cache_dir is not None
                     or codebert_encoder is not None)
    methods = METHODS + CODEBERT_METHODS if with_codebert else METHODS
    all_cases: list[EvalCase] = []
    repo_rows = []
    for repo in repositories:
        cases, meta = collect_cases(
            Path(repo["path"]), repo["name"],
            max_cases=int(repo.get("max_cases", cases_per_repo)),
            progress=progress,
            codebert_cache_dir=codebert_cache_dir,
            codebert_model=codebert_model,
            codebert_encoder=codebert_encoder)
        all_cases.extend(cases)
        dates = sorted(c.date for c in cases)
        repo_rows.append({
            "name": repo["name"],
            "url": repo.get("url", ""),
            "cases": len(cases),
            "commit_date_range": [dates[0], dates[-1]] if dates else [],
            "mean_ground_truth": round(
                sum(len(c.ground_truth) for c in cases) / len(cases), 2)
            if cases else 0.0,
            "mean_candidates": round(
                sum(c.candidates for c in cases) / len(cases), 1)
            if cases else 0.0,
            **meta,
            "methods": {m: method_metrics(cases, m) for m in methods},
        })
    aggregate = {m: method_metrics(all_cases, m) for m in methods}
    # Predeclared CodeBERT adoption rule (see module docstring): the
    # winning semantic backend is CodeBERT only on a clear F1 gain
    # without a material MRR regression; otherwise TF-IDF.
    codebert_comparison = None
    winning_method = "hybrid"
    if with_codebert and all_cases:
        f1_delta = round(aggregate["hybrid_codebert"]["f1_at_10"]
                         - aggregate["hybrid"]["f1_at_10"], 4)
        mrr_delta = round(aggregate["hybrid_codebert"]["mrr"]
                          - aggregate["hybrid"]["mrr"], 4)
        rule_met = (f1_delta >= CODEBERT_F1_MARGIN
                    and mrr_delta >= -CODEBERT_MRR_TOLERANCE)
        if rule_met:
            winning_method = "hybrid_codebert"
        codebert_comparison = {
            "model": codebert_model,
            "rule": "Recommend CodeBERT for accuracy only if hybrid "
                    "(CodeBERT) F1@10 beats hybrid (TF-IDF) by >= 0.01 "
                    "on the full case set and MRR does not regress by "
                    "more than 0.01",
            "f1_at_10_delta": f1_delta,
            "mrr_delta": mrr_delta,
            "rule_met": rule_met,
            "recommended_semantic_backend": (
                "codebert" if rule_met else "tfidf"),
            "shipped_default": "tfidf",
            "default_reason": "TF-IDF stays the shipped default "
                              "because it needs no extra install; "
                              "CodeBERT requires torch plus a model "
                              "download (hundreds of megabytes) and "
                              "is slower per analysis, so it is an "
                              "opt-in setting.",
        }
    validation, test = _split(all_cases)
    tuned_weights, tuned_validation = grid_search(validation,
                                                  winning_method)
    current_validation = method_metrics(validation, winning_method)
    current_test = method_metrics(test, winning_method)
    tuned_test = method_metrics(test, winning_method, tuned_weights)
    adopt = (tuned_validation["f1_at_10"]
             >= current_validation["f1_at_10"] + 0.01
             and tuned_test["f1_at_10"] >= current_test["f1_at_10"])
    aggregate["hybrid_tuned"] = method_metrics(
        all_cases, winning_method, tuned_weights)
    return {
        "tool": "ChangeMind AI",
        "version": __version__,
        "protocol": {
            "seed_rule": "Modified/deleted non-test source file with "
                         "the largest line churn in the commit (ties "
                         "by path; largest test file if only tests "
                         "changed)",
            "ground_truth": "Other modified/deleted source files changed "
                            "in the same commit (co-change proxy)",
            "snapshot": "Parent tree only; history from the 500 "
                        "first-parent commits strictly before the target",
            "eligibility": f"Non-merge commits dated {MIN_COMMIT_DATE} "
                           f"or later, with at least {MIN_PRIOR_COMMITS} "
                           f"older first-parent commits, changing "
                           f"{MIN_CHANGED_SOURCE}-{MAX_CHANGED_SOURCE} "
                           f"Java/Kotlin/XML source files, sampled "
                           f"evenly across first-parent history",
            "candidates": "All parent-tree source files except the seed",
            "metrics": "Precision@5, Recall@10, MRR, F1@10 "
                       "(harmonic mean of Precision@10 and Recall@10), "
                       "averaged per case",
            "split": "Older half of cases per repository = validation "
                     "(weight tuning), newer half = held-out test",
            "adoption_rule": "Adopt tuned weights only if validation "
                             "F1@10 improves by >= 0.01 and test F1@10 "
                             "does not regress",
            "semantic_backends": "TF-IDF identifier-token cosine"
                                 + (f" and CodeBERT embeddings "
                                    f"({codebert_model}) computed from "
                                    f"parent-tree content only, ranked "
                                    f"on identical cases/candidates"
                                    if with_codebert else
                                    " (CodeBERT not benchmarked in "
                                    "this run)"),
            "codebert_adoption_rule": "Recommend CodeBERT for "
                                      "accuracy only if hybrid "
                                      "(CodeBERT) F1@10 beats hybrid "
                                      "(TF-IDF) by >= 0.01 on the full "
                                      "case set and MRR does not "
                                      "regress by more than 0.01; the "
                                      "shipped default stays TF-IDF "
                                      "for a light install either way",
        },
        "codebert_comparison": codebert_comparison,
        "repositories": repo_rows,
        "aggregate": {
            "cases": len(all_cases),
            "mean_ground_truth": round(
                sum(len(c.ground_truth) for c in all_cases)
                / len(all_cases), 2) if all_cases else 0.0,
            "methods": aggregate,
        },
        "weight_tuning": {
            "semantic_backend": ("codebert"
                                 if winning_method == "hybrid_codebert"
                                 else "tfidf"),
            "validation_cases": len(validation),
            "test_cases": len(test),
            "current_weights": DEFAULT_WEIGHTS,
            "tuned_weights": tuned_weights,
            "current_validation": current_validation,
            "tuned_validation": tuned_validation,
            "current_test": current_test,
            "tuned_test": tuned_test,
            "adopt_tuned_weights": adopt,
        },
        "cases": [{
            "repo": c.repo, "commit": c.commit[:12], "date": c.date,
            "seed": c.seed, "ground_truth": c.ground_truth,
            "hybrid_top_10": rank_case(c, "hybrid")[:10],
            **({"hybrid_codebert_top_10":
                rank_case(c, "hybrid_codebert")[:10]}
               if with_codebert else {}),
        } for c in sorted(all_cases, key=lambda c: (c.repo, c.date))],
    }


def _metrics_table(methods: dict) -> list[str]:
    lines = ["| Method | Precision@5 | Recall@10 | MRR | F1@10 |",
             "|---|---:|---:|---:|---:|"]
    for method, metrics in methods.items():
        lines.append(
            f"| {METHOD_LABELS.get(method, method)} "
            f"| {metrics['precision_at_5']:.4f} "
            f"| {metrics['recall_at_10']:.4f} "
            f"| {metrics['mrr']:.4f} "
            f"| {metrics['f1_at_10']:.4f} |")
    return lines


def render_markdown(results: dict) -> str:
    agg = results["aggregate"]
    tuning = results["weight_tuning"]
    lines = [
        "# ChangeMind evaluation",
        "",
        "Co-change prediction benchmark on real open-source Android "
        "repositories. These numbers measure how well the ranker "
        "predicts which other files changed in the same commit as a "
        "seed file. They are not a claim of perfect impact accuracy: "
        "ground truth is a co-change proxy (see Limitations).",
        "",
        "## Protocol",
        "",
    ]
    for label, text in results["protocol"].items():
        lines.append(f"- **{label.replace('_', ' ').title()}:** {text}")
    lines += ["", "## Repositories", "",
              "| Repository | Cases | Commit dates | Mean ground truth "
              "| Mean candidates |",
              "|---|---:|---|---:|---:|"]
    for repo in results["repositories"]:
        dates = repo["commit_date_range"]
        span = f"{dates[0]} to {dates[1]}" if dates else "-"
        name = (f"[{repo['name']}]({repo['url']})" if repo["url"]
                else repo["name"])
        lines.append(f"| {name} | {repo['cases']} | {span} "
                     f"| {repo['mean_ground_truth']} "
                     f"| {repo['mean_candidates']} |")
    selection = results.get("repository_selection")
    if selection:
        lines += ["", "Repository selection was fixed before any "
                  "scores were computed, using eligibility and size "
                  "only:", ""]
        for entry in selection:
            lines.append(f"- {entry}")
    lines += ["",
              f"Total: **{agg['cases']} cases**, mean ground-truth size "
              f"{agg['mean_ground_truth']} files.",
              "", "## Results (all cases)", ""]
    lines += _metrics_table(agg["methods"])
    for repo in results["repositories"]:
        lines += ["", f"### {repo['name']} ({repo['cases']} cases)", ""]
        lines += _metrics_table(repo["methods"])
    comparison = results.get("codebert_comparison")
    subset = results.get("codebert_subset")
    if subset:
        lines += [
            "", "## CodeBERT versus TF-IDF (subset)", "",
            f"CodeBERT was benchmarked on a {subset['cases']}-case "
            f"subset ({', '.join(subset['repositories'])}) where "
            "embeddings were already computed; extending CodeBERT to "
            "the full case set is deferred future work, so this "
            "comparison is provisional and must not be read as a "
            "full-benchmark result. Both backends rank identical "
            "cases and candidates within the subset.",
            "",
        ]
        lines += _metrics_table(subset["methods"])
        lines += [""]
    if comparison:
        lines += [
            "" if subset else "## CodeBERT versus TF-IDF",
            f"Model: `{comparison['model']}`, embeddings from "
            "parent-tree content only, identical cases and candidates "
            "for both backends.",
            "",
            f"- Hybrid F1@10 delta (CodeBERT - TF-IDF): "
            f"{comparison['f1_at_10_delta']:+.4f}",
            f"- Hybrid MRR delta (CodeBERT - TF-IDF): "
            f"{comparison['mrr_delta']:+.4f}",
            f"- Predeclared rule: {comparison['rule']}.",
            f"- Rule met: {'yes' if comparison['rule_met'] else 'no'}. "
            f"Recommended semantic backend: "
            f"{comparison['recommended_semantic_backend']}. "
            f"{comparison['default_reason']}",
        ]
        run = results.get("benchmark_run")
        if run:
            lines.append(
                f"- Benchmark wall time: {run['elapsed_seconds']}s "
                f"including {run['new_embeddings_computed']} newly "
                f"computed document embeddings (CPU, BF16 autocast, "
                f"chunk-level deduplication, embedding cache reused "
                f"across cases).")
    cur, tuned = tuning["current_weights"], tuning["tuned_weights"]
    lines += [
        "", "## Weight tuning", "",
        f"Validation: {tuning['validation_cases']} older cases. "
        f"Test: {tuning['test_cases']} newer held-out cases. "
        f"Tuning uses the winning semantic backend "
        f"({tuning.get('semantic_backend', 'tfidf')}).",
        "",
        f"- Shipped weights: structural {cur['structural']:.2f}, "
        f"semantic {cur['semantic']:.2f}, history {cur['history']:.2f} "
        f"— validation F1@10 "
        f"{tuning['current_validation']['f1_at_10']:.4f}, test F1@10 "
        f"{tuning['current_test']['f1_at_10']:.4f}, test MRR "
        f"{tuning['current_test']['mrr']:.4f}.",
        f"- Tuned weights: structural {tuned['structural']:.2f}, "
        f"semantic {tuned['semantic']:.2f}, history {tuned['history']:.2f} "
        f"— validation F1@10 "
        f"{tuning['tuned_validation']['f1_at_10']:.4f}, test F1@10 "
        f"{tuning['tuned_test']['f1_at_10']:.4f}, test MRR "
        f"{tuning['tuned_test']['mrr']:.4f}.",
        f"- Decision: {'adopt tuned weights as defaults' if tuning['adopt_tuned_weights'] else 'keep shipped weights'} "
        f"(predeclared rule: {results['protocol']['adoption_rule']}).",
        "", "## Limitations", "",
        "- Ground truth is a co-change proxy. Commits bundle unrelated "
        "edits (false ground truth) and truly impacted files that "
        "needed no edit are invisible (missing ground truth), so "
        "absolute values understate and distort true impact quality; "
        "method comparison on identical cases is the meaningful read.",
        "- History has a structural advantage under this protocol: it "
        "predicts co-change from past co-change. Its score should not "
        "be read as impact understanding.",
        ("- CodeBERT embeddings chunk each file (at most 14,400 "
         "characters, mean-pooled), but the model's configuration "
         "caps sequences at 128 tokens, so the encoder sees roughly "
         "the first 375 characters of each 1,800-character chunk; "
         "the model was also trained for code search, not impact "
         "analysis, and XML layout files are outside its training "
         "distribution. CodeBERT also costs a large optional install "
         "and slower per-analysis runtime than TF-IDF."
         if comparison else
         "- Semantic similarity is TF-IDF over identifier tokens, not "
         "a trained embedding model such as CodeBERT."),
        "- Parsers are lightweight: reflection, dependency injection "
        "and generated code can hide dependency edges; Kotlin/Compose "
        "support is type-reference based.",
        "- One seed file per commit (largest churn) simplifies real "
        "multi-file changes; added files are never seeds or ground "
        "truth because they do not exist in the parent tree.",
        "- Cases are sampled evenly from first-parent history of a "
        "small set of public repositories; results may not transfer "
        "to other codebases or private development workflows.",
        "",
        "## Reproduce",
        "",
        "```bash",
        "python -m changemind evaluate --repo https://github.com/owner/repository --commits 40 --out evaluation-report.json --markdown evaluation-report.md",
        "```",
        "",
        "A local checkout path works too; deeper local history gives "
        "more eligible commits and richer co-change history.",
        "",
    ]
    return "\n".join(lines)


def resolve_repository(raw: str, commits: int) -> tuple[Path, str, str]:
    """Return (local path, display name, url) for a path or GitHub URL."""
    candidate = Path(raw).expanduser()
    if candidate.is_dir():
        return candidate, candidate.name, ""
    from .config import load_settings
    from .github_repos import clone_or_update, parse_github_url
    ref = parse_github_url(raw)  # raises RepoError with clean copy
    settings = load_settings()
    settings.clone_depth = max(1000, commits * 25)
    path = clone_or_update(ref, settings)
    return path, ref.full_name, f"https://github.com/{ref.full_name}"


def run_evaluation_cli(repo: str, commits: int = 40,
                       out: str | None = None,
                       markdown: str | None = None,
                       semantic: str = "tfidf") -> dict:
    path, name, url = resolve_repository(repo, commits)
    codebert_cache_dir = None
    codebert_model = DEFAULT_CODEBERT_MODEL
    if semantic in ("codebert", "both"):
        from .config import load_settings
        settings = load_settings()
        codebert_cache_dir = settings.embedding_cache_dir
        codebert_model = settings.semantic_model or DEFAULT_CODEBERT_MODEL
    results = benchmark(
        [{"name": name, "path": str(path), "url": url}],
        cases_per_repo=commits,
        progress=lambda message: print(message),
        codebert_cache_dir=codebert_cache_dir,
        codebert_model=codebert_model)
    if results["aggregate"]["cases"] == 0:
        raise GitError("No eligible commits were found to evaluate in "
                       "this repository. A repository with more "
                       "multi-file Android commits is needed.")
    if out:
        Path(out).write_text(json.dumps(results, indent=2),
                             encoding="utf-8")
        print("Evaluation report written.")
    if markdown:
        Path(markdown).write_text(render_markdown(results),
                                  encoding="utf-8")
        print("Evaluation summary written.")
    print(f"\n{name}: {results['aggregate']['cases']} cases, mean "
          f"ground truth {results['aggregate']['mean_ground_truth']}")
    for line in _metrics_table(results["aggregate"]["methods"]):
        print(line)
    tuning = results["weight_tuning"]
    print(f"Tuned weights {tuning['tuned_weights']} "
          f"(adopt: {tuning['adopt_tuned_weights']})")
    return results


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    from .errors import GENERIC_FAILED_MESSAGE, user_message_for_exception
    from .github_repos import RepoError

    parser = argparse.ArgumentParser(
        prog="changemind.evaluate",
        description="Evaluate ChangeMind ranking on real commit history.")
    parser.add_argument("--repo", required=True,
                        help="Local Git checkout path or public GitHub URL")
    parser.add_argument("--commits", type=int, default=40,
                        help="Maximum evaluated cases (default 40)")
    parser.add_argument("--out", help="Write JSON results to this file")
    parser.add_argument("--markdown",
                        help="Write Markdown summary to this file")
    parser.add_argument("--semantic", choices=("tfidf", "both"),
                        default="tfidf",
                        help="Also benchmark CodeBERT embeddings "
                             "(needs the optional dependencies)")
    args = parser.parse_args(argv)
    try:
        run_evaluation_cli(args.repo, commits=args.commits, out=args.out,
                           markdown=args.markdown,
                           semantic=args.semantic)
    except (GitError, RepoError, ValueError, FileNotFoundError) as exc:
        print("Error: " + user_message_for_exception(
            exc, ANALYSIS_FAILED_MESSAGE), file=sys.stderr)
        return 2
    except OSError:
        print("Error: The selected file could not be read or written. "
              "Check the path and try again.", file=sys.stderr)
        return 2
    except Exception:  # never show a traceback or internal detail
        log.exception("evaluation failed")
        print("Error: " + GENERIC_FAILED_MESSAGE, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
