"""ChangeMind analyzer v1.0.4: scan project -> graph -> hybrid impact ranking.

Supports Android Java, Kotlin and XML. Files are only read as text; code
from analyzed projects is never executed.
"""
from __future__ import annotations

import tempfile
import zipfile
from pathlib import Path

from . import __version__
from . import history as history_mod
from .graph import DependencyGraph
from .java_parser import parse_java
from .kotlin_parser import parse_kotlin
from .models import AffectedFile, FileNode
from .scoring import hybrid_risk, normalize_weights, risk_band
from .errors import EMPTY_DIFF_MESSAGE, NO_ANDROID_SOURCES_MESSAGE
from .semantic import SemanticEngine, build_semantic_engine
from .xml_parser import parse_xml

SKIP_DIRS = {".git", ".gradle", "build", ".idea", "node_modules",
             "__pycache__", ".venv", "venv", "generated", ".cxx",
             "captures", "intermediates", ".externalNativeBuild"}
SCAN_SUFFIXES = {".java", ".kt", ".xml"}
DEFAULT_MAX_SCAN_FILES = 8000
DEFAULT_MAX_FILE_BYTES = 512_000


def safe_extract_zip(zip_path: Path, destination: Path,
                     max_total_bytes: int = 500 * 1024 * 1024) -> Path:
    """Extract a ZIP with zip-slip + total-size protection. Returns root."""
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    try:
        archive = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as exc:
        raise ValueError(
            "This file could not be read as a ZIP archive. "
            "Please upload a valid ZIP file.") from exc
    with archive:
        total = sum(info.file_size for info in archive.infolist())
        if total > max_total_bytes:
            raise ValueError(
                "This ZIP file is too large to analyze. "
                f"Please upload a project under "
                f"{max_total_bytes // (1024 * 1024)} MB.")
        for member in archive.infolist():
            target = (root / member.filename).resolve()
            if root != target and root not in target.parents:
                raise ValueError(
                    "This ZIP file contains an unsafe file path and "
                    "cannot be processed.")
            try:
                archive.extract(member, root)
            except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
                raise ValueError(
                    "This ZIP file could not be extracted. It may be "
                    "corrupted or password-protected.") from exc
    entries = [p for p in root.iterdir() if not p.name.startswith(".")]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return root


def _scan_priority(rel: str) -> tuple[int, str]:
    if "/src/main/" in rel or "/src/test/" in rel or "/src/androidTest/" in rel:
        return (0, rel)
    return (1, rel)


def scan_project(root: Path, max_files: int = DEFAULT_MAX_SCAN_FILES,
                 max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
                 progress=None) -> tuple[dict[str, FileNode], dict]:
    """Parse Java/Kotlin/XML files under root with size/count limits."""
    candidates: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in SCAN_SUFFIXES:
            continue
        rel_parts = path.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel_parts):
            continue
        candidates.append(path)
    candidates.sort(key=lambda p: _scan_priority(p.relative_to(root).as_posix()))

    stats = {"candidate_files": len(candidates), "skipped_large_files": 0,
             "truncated_files": 0}
    if len(candidates) > max_files:
        stats["truncated_files"] = len(candidates) - max_files
        candidates = candidates[:max_files]

    nodes: dict[str, FileNode] = {}
    for index, path in enumerate(candidates, start=1):
        rel = path.relative_to(root).as_posix()
        try:
            if path.stat().st_size > max_file_bytes:
                stats["skipped_large_files"] += 1
                continue
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        suffix = path.suffix.lower()
        if suffix == ".java":
            nodes[rel] = parse_java(rel, content)
        elif suffix == ".kt":
            nodes[rel] = parse_kotlin(rel, content)
        else:
            nodes[rel] = parse_xml(rel, content)
        if progress and (index % 500 == 0 or index == len(candidates)):
            progress("scan",
                     f"Scanning source files ({index} of {len(candidates)})…")
    return nodes, stats


def _resolve_changed(changed: list[str],
                     nodes: dict[str, FileNode]) -> tuple[list[str], list[str]]:
    resolved, missing = [], []
    for item in changed:
        normalized = item.replace("\\", "/").lstrip("./")
        if normalized in nodes:
            resolved.append(normalized)
            continue
        suffix_matches = [p for p in nodes if p.endswith("/" + normalized)]
        name_matches = [p for p in nodes if Path(p).name == Path(normalized).name]
        matches = suffix_matches or name_matches
        if len(matches) == 1:
            resolved.append(matches[0])
        elif matches:
            resolved.append(sorted(matches, key=len)[0])
        else:
            missing.append(item)
    return sorted(set(resolved)), missing


def gradle_test_command(node: FileNode) -> tuple[str, str]:
    """Suggested (never executed) Gradle command for a test file."""
    parts = node.path.split("/")
    module = "app"
    if "src" in parts:
        idx = parts.index("src")
        if idx > 0:
            module = parts[idx - 1]
    class_name = node.class_names[0] if node.class_names else Path(node.name).stem
    fqcn = f"{node.package}.{class_name}" if node.package else class_name
    if "/androidTest/" in node.path:
        return ("instrumented",
                f"./gradlew :{module}:connectedDebugAndroidTest "
                f"-Pandroid.testInstrumentationRunnerArguments.class={fqcn}")
    return ("unit",
            f"./gradlew :{module}:testDebugUnitTest --tests \"{fqcn}\"")


def _empty_diff_report(project: Path, weights: dict | None,
                       diff_summary: str = "",
                       semantic_backend: dict | None = None) -> dict:
    """Well-structured report for a commit/diff that changed no files.

    This is a normal outcome (e.g. a merge commit whose first-parent diff
    is empty), not an error: there is simply nothing to rank.
    """
    norm_weights = normalize_weights(weights)
    return {
        "tool": "ChangeMind AI",
        "version": __version__,
        "project": project.name or "Project",
        "empty_diff": True,
        "message": EMPTY_DIFF_MESSAGE,
        "changed_files": [],
        "missing_changed_files": [],
        "unscanned_changed_files": [],
        "diff_summary": diff_summary.strip(),
        "weights": {k: round(v, 4) for k, v in norm_weights.items()},
        "semantic_backend": semantic_backend or {
            "requested": "tfidf", "used": "tfidf", "model": None,
            "label": "TF-IDF baseline", "fallback_reason": ""},
        "summary": {
            "files_scanned": 0,
            "candidate_files": 0,
            "graph_edges": 0,
            "affected_files": 0,
            "total_affected_files": 0,
            "high_risk": 0,
            "medium_risk": 0,
            "low_risk": 0,
            "tests_to_run_first": 0,
            "history_available": False,
            "file_kinds": {},
            "languages": {},
            "java_files": 0,
            "kotlin_files": 0,
            "xml_files": 0,
            "test_files": 0,
            "skipped_large_files": 0,
            "truncated_files": 0,
        },
        "affected": [],
        "prioritized_tests": [],
        "graph": {"nodes": [], "edges": []},
        "notes": [EMPTY_DIFF_MESSAGE],
    }


def analyze_project(project_path: str | Path,
                    changed_files: list[str] | None = None,
                    weights: dict | None = None,
                    top: int = 50,
                    diff_range: str | None = None,
                    commit: str | None = None,
                    diff_text: str = "",
                    progress=None,
                    max_scan_files: int = DEFAULT_MAX_SCAN_FILES,
                    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
                    allow_empty_changed_files: bool = False,
                    semantic_backend: str = "tfidf",
                    semantic_model: str | None = None,
                    embedding_cache_dir: str | Path | None = None,
                    semantic_encoder=None) -> dict:
    """Run a full change-impact analysis. Returns a JSON-ready report dict."""
    def report(stage: str, message: str) -> None:
        if progress:
            progress(stage, message)

    project = Path(project_path).expanduser()
    temp_dir: tempfile.TemporaryDirectory | None = None
    if project.suffix.lower() == ".zip":
        if not project.is_file():
            raise FileNotFoundError("The selected ZIP file could not be found.")
        temp_dir = tempfile.TemporaryDirectory(prefix="changemind-")
        root = safe_extract_zip(project, Path(temp_dir.name))
    else:
        if not project.is_dir():
            raise FileNotFoundError(
                "The selected project folder could not be found.")
        root = project

    try:
        diff_summary = ""
        requested = list(changed_files or [])
        if diff_range:
            git_files, diff_summary = history_mod.changed_files_for_diff(root, diff_range)
            requested.extend(git_files)
        if commit:
            git_files, diff_summary = history_mod.changed_files_for_commit(root, commit)
            requested.extend(git_files)
        if not requested:
            # A commit/diff that changed nothing (e.g. a merge commit with
            # an empty first-parent diff) is a valid, empty result — not
            # an error. Only a bare call with no input at all is invalid.
            if allow_empty_changed_files or commit or diff_range:
                report("done", EMPTY_DIFF_MESSAGE)
                return _empty_diff_report(
                    project, weights, diff_summary,
                    semantic_backend={
                        "requested": semantic_backend or "tfidf",
                        "used": semantic_backend or "tfidf",
                        "model": semantic_model, "label": "",
                        "fallback_reason": ""})
            raise ValueError(
                "Select at least one changed file, or choose a commit "
                "to analyze.")

        report("scan", "Scanning source files…")
        nodes, scan_stats = scan_project(
            root, max_files=max_scan_files, max_file_bytes=max_file_bytes,
            progress=progress)
        if not nodes:
            raise ValueError(NO_ANDROID_SOURCES_MESSAGE)

        changed, missing = _resolve_changed(requested, nodes)
        unscanned_changed: list[str] = []
        # Changed files we do not parse (deleted in the commit, .gradle,
        # .md, images, ...) still seed the analysis as synthetic nodes so
        # a real commit always produces a report instead of an error.
        for item in missing:
            normalized = item.replace("\\", "/").lstrip("./")
            if not normalized or normalized in nodes:
                continue
            unscanned_changed.append(normalized)
            nodes[normalized] = FileNode(
                path=normalized, name=Path(normalized).name, kind="other",
                language=Path(normalized).suffix.lstrip("."),
                content=f"{normalized}\n{diff_text[:20000]}")
            changed.append(normalized)
        changed = sorted(set(changed))
        if not changed:
            raise ValueError(
                "The selected changed files could not be found in "
                "this project.")

        report("graph", "Building dependency graph…")
        graph = DependencyGraph(nodes)
        structural = graph.structural_impact(changed)

        report("semantic", "Analyzing code similarity…")
        semantic, semantic_info = build_semantic_engine(
            {p: n.content for p, n in nodes.items()},
            backend=semantic_backend or "tfidf",
            model_name=semantic_model or None,
            cache_dir=embedding_cache_dir,
            encoder=semantic_encoder)

        report("history", "Checking change history…")
        cochange = history_mod.cochange_counts(root, changed)
        max_cochange = max(cochange.values(), default=0)
        norm_weights = normalize_weights(weights)

        report("scoring", "Ranking affected files and regression tests…")
        affected: list[AffectedFile] = []
        for path, node in nodes.items():
            if path in changed:
                continue
            info = structural.get(path, {"score": 0.0, "distance": None,
                                         "path": [], "via": ""})
            struct_score = float(info["score"])
            sem_score = round(semantic.similarity_to_group(changed, path), 4)
            co_count = cochange.get(path, 0)
            hist_score = round(co_count / max_cochange, 4) if max_cochange else 0.0
            risk = hybrid_risk(struct_score, sem_score, hist_score, norm_weights)
            if risk <= 0.01:
                continue

            reasons: list[str] = []
            if info["distance"] == 1:
                reasons.append(
                    f"Direct dependency ({info['via']}) on changed file "
                    f"{Path(info['path'][0]).name}")
            elif info["distance"]:
                chain = " -> ".join(Path(p).name for p in info["path"])
                reasons.append(f"Connected via dependency path: {chain}")
            if sem_score >= 0.15:
                reasons.append(
                    "Semantically similar to changed code "
                    f"({semantic_info.get('label') or 'semantic'} "
                    f"cosine {sem_score:.2f})")
            if co_count:
                reasons.append(
                    f"Changed together with the changed file in {co_count} past commit(s)")
            if not reasons:
                reasons.append("Weak indirect signal only; low priority")

            affected.append(AffectedFile(
                path=path, name=node.name, kind=node.kind, risk=risk,
                band=risk_band(risk), structural=round(struct_score, 4),
                semantic=sem_score, history=hist_score,
                distance=info["distance"], reasons=reasons))

        affected.sort(key=lambda a: (-a.risk, a.path))
        top_affected = affected[:top] if top > 0 else affected

        tests = [a for a in affected if a.kind == "test"]
        prioritized_tests = []
        for index, test in enumerate(tests, start=1):
            test_type, command = gradle_test_command(nodes[test.path])
            prioritized_tests.append({
                "run_order": index, **test.public(),
                "test_type": test_type,
                "gradle_command": command,
                "reason": test.reasons[0] if test.reasons else "Linked to changed code",
            })

        kinds: dict[str, int] = {}
        languages: dict[str, int] = {}
        for node in nodes.values():
            kinds[node.kind] = kinds.get(node.kind, 0) + 1
            if node.language:
                languages[node.language] = languages.get(node.language, 0) + 1

        graph_paths = set(changed) | {a.path for a in top_affected}
        risk_by_path = {a.path: a for a in affected}
        graph_nodes = []
        for path in sorted(graph_paths):
            node = nodes[path]
            item = risk_by_path.get(path)
            graph_nodes.append({
                "path": path, "name": node.name, "kind": node.kind,
                "language": node.language,
                "changed": path in changed,
                "risk": item.risk if item else 1.0,
                "band": item.band if item else "Changed",
                "structural": item.structural if item else 1.0,
                "semantic": item.semantic if item else 1.0,
                "history": item.history if item else 0.0,
                "reasons": item.reasons if item else ["Changed in this commit"],
            })
        graph_edges = [e.public() for e in graph.edges
                       if e.source in graph_paths and e.target in graph_paths]

        notes = [
            f"Semantic similarity backend: "
            f"{semantic_info.get('label') or 'TF-IDF baseline'}.",
            "The history score is 0 when no earlier change history is "
            "available for this repository.",
            "Suggested Gradle commands are shown for you to run; ChangeMind "
            "never executes code from analyzed repositories.",
        ]
        if semantic_info.get("fallback_reason"):
            notes.append(semantic_info["fallback_reason"])
        if scan_stats["truncated_files"]:
            notes.append(
                f"Scan truncated: {scan_stats['truncated_files']} source files "
                f"skipped above the {max_scan_files}-file limit "
                "(src/main and src/test were prioritized).")
        if scan_stats["skipped_large_files"]:
            notes.append(
                f"{scan_stats['skipped_large_files']} files skipped for "
                f"exceeding the {max_file_bytes // 1024} KB parse limit.")
        if unscanned_changed:
            notes.append(
                "Some changed files are not Java/Kotlin/XML (or were deleted); "
                "they seeded the analysis via diff text only: "
                + ", ".join(Path(p).name for p in unscanned_changed[:8]))

        report("done", "Analysis complete.")
        return {
            "tool": "ChangeMind AI",
            "version": __version__,
            "project": project.name or "Project",
            "empty_diff": False,
            "message": "",
            "changed_files": changed,
            "missing_changed_files": [],
            "unscanned_changed_files": unscanned_changed,
            "diff_summary": diff_summary.strip(),
            "weights": {k: round(v, 4) for k, v in norm_weights.items()},
            "semantic_backend": semantic_info,
            "summary": {
                "files_scanned": len(nodes) - len(unscanned_changed),
                "candidate_files": scan_stats["candidate_files"],
                "graph_edges": len(graph.edges),
                "affected_files": len(top_affected),
                "total_affected_files": len(affected),
                "high_risk": sum(1 for a in top_affected if a.band == "High"),
                "medium_risk": sum(1 for a in top_affected if a.band == "Medium"),
                "low_risk": sum(1 for a in top_affected if a.band == "Low"),
                "tests_to_run_first": len(prioritized_tests),
                "history_available": bool(cochange),
                "file_kinds": kinds,
                "languages": languages,
                "java_files": languages.get("java", 0),
                "kotlin_files": languages.get("kotlin", 0),
                "xml_files": languages.get("xml", 0),
                "test_files": kinds.get("test", 0),
                "skipped_large_files": scan_stats["skipped_large_files"],
                "truncated_files": scan_stats["truncated_files"],
            },
            "affected": [a.public() for a in top_affected],
            "prioritized_tests": prioritized_tests,
            "graph": {"nodes": graph_nodes, "edges": graph_edges},
            "notes": notes,
        }
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


def graph_report(project_path: str | Path) -> dict:
    project = Path(project_path).expanduser()
    temp_dir: tempfile.TemporaryDirectory | None = None
    if project.suffix.lower() == ".zip":
        temp_dir = tempfile.TemporaryDirectory(prefix="changemind-")
        root = safe_extract_zip(project, Path(temp_dir.name))
    else:
        if not project.is_dir():
            raise FileNotFoundError(
                "The selected project folder could not be found.")
        root = project
    try:
        nodes, _stats = scan_project(root)
        graph = DependencyGraph(nodes)
        return {
            "project": project.name or "Project",
            "node_count": len(nodes),
            "edge_count": len(graph.edges),
            "nodes": [node.public() for node in nodes.values()],
            "edges": [edge.public() for edge in graph.edges],
        }
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()
