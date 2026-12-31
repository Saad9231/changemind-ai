"""Command-line interface: python -m changemind analyze|graph|evaluate"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .analyzer import analyze_project, graph_report
from .errors import (ANALYSIS_FAILED_MESSAGE, GENERIC_FAILED_MESSAGE,
                     user_message_for_exception)
from .evaluate import evaluate_file
from .github_repos import RepoError
from .history import GitError


def _print_text(report: dict) -> None:
    summary = report["summary"]
    print(f"ChangeMind AI v{report['version']} — {report['project']}")
    print("Changed:", ", ".join(report["changed_files"]) or "(none)")
    if report.get("message"):
        print(report["message"])
    print(f"Scanned {summary['files_scanned']} files, "
          f"{summary['graph_edges']} dependency edges")
    print(f"Affected: {summary['affected_files']} "
          f"(High {summary['high_risk']} / Medium {summary['medium_risk']} "
          f"/ Low {summary['low_risk']})")
    print("\nTop affected files:")
    for item in report["affected"]:
        print(f"  [{item['band']:>6}] {item['risk']:.3f}  {item['name']} "
              f"({item['kind']}) — {item['reasons'][0]}")
    print("\nRegression tests to run first:")
    if report["prioritized_tests"]:
        for test in report["prioritized_tests"]:
            print(f"  {test['run_order']}. {test['name']} "
                  f"(risk {test['risk']:.3f}) — {test['reason']}")
    else:
        print("  (no linked tests found)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="changemind",
        description="ChangeMind AI: hybrid semantic + structural change "
                    "impact analysis for Android Java/Kotlin/XML projects.")
    sub = parser.add_subparsers(dest="command", required=True)

    analyze = sub.add_parser("analyze", help="Analyze impact of changed files")
    analyze.add_argument("--project", required=True,
                         help="Android project folder or .zip path")
    analyze.add_argument("--changed", action="append", default=[],
                         help="Changed file (repeatable; name or relative path)")
    analyze.add_argument("--diff", help="Git diff range, e.g. HEAD~1..HEAD")
    analyze.add_argument("--commit", help="Git commit SHA to analyze")
    analyze.add_argument("--top", type=int, default=50,
                         help="Max affected files to report (default 50)")
    analyze.add_argument("--format", choices=["json", "text"], default="text")
    analyze.add_argument("--output", help="Write JSON report to this file")
    analyze.add_argument("--weight-structural", type=float)
    analyze.add_argument("--weight-semantic", type=float)
    analyze.add_argument("--weight-history", type=float)
    analyze.add_argument("--semantic", choices=["tfidf", "codebert"],
                         default=None,
                         help="Semantic backend (default: tfidf, or "
                              "CHANGEMIND_SEMANTIC)")
    analyze.add_argument("--pdf",
                         help="Also write a PDF report to this file")

    graph = sub.add_parser("graph", help="Dump dependency graph as JSON")
    graph.add_argument("--project", required=True)
    graph.add_argument("--output", help="Write JSON to this file instead of stdout")

    evaluate = sub.add_parser(
        "evaluate",
        help="Benchmark ranking on real commit history, or score "
             "labelled predictions")
    evaluate.add_argument("--repo",
                          help="Local Git checkout path or public "
                               "GitHub URL to benchmark")
    evaluate.add_argument("--commits", type=int, default=40,
                          help="Maximum evaluated cases (default 40)")
    evaluate.add_argument("--out",
                          help="Write JSON evaluation results to this file")
    evaluate.add_argument("--markdown",
                          help="Write Markdown evaluation summary to "
                               "this file")
    evaluate.add_argument("--labels",
                          help="Labelled JSON file (see README format)")
    evaluate.add_argument("--semantic", choices=["tfidf", "both"],
                          default="tfidf",
                          help="Also benchmark CodeBERT embeddings "
                               "(needs the optional dependencies)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "analyze":
            weights = {}
            if args.weight_structural is not None:
                weights["structural"] = args.weight_structural
            if args.weight_semantic is not None:
                weights["semantic"] = args.weight_semantic
            if args.weight_history is not None:
                weights["history"] = args.weight_history
            from .config import load_settings
            settings = load_settings()
            report = analyze_project(
                args.project, changed_files=args.changed, weights=weights,
                top=args.top, diff_range=args.diff, commit=args.commit,
                semantic_backend=(args.semantic
                                  or settings.semantic_backend),
                semantic_model=settings.semantic_model or None,
                embedding_cache_dir=settings.embedding_cache_dir)
            if args.pdf:
                from .pdf_report import build_pdf_report
                Path(args.pdf).write_bytes(build_pdf_report(report))
                print("PDF report written.")
            if args.output:
                Path(args.output).write_text(
                    json.dumps(report, indent=2), encoding="utf-8")
                print("Report written.")
            if args.format == "json":
                print(json.dumps(report, indent=2))
            else:
                _print_text(report)
        elif args.command == "graph":
            report = graph_report(args.project)
            text = json.dumps(report, indent=2)
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
                print(f"Graph written ({report['node_count']} nodes, "
                      f"{report['edge_count']} edges).")
            else:
                print(text)
        elif args.command == "evaluate":
            if args.repo:
                from .evaluation import run_evaluation_cli
                run_evaluation_cli(args.repo, commits=args.commits,
                                   out=args.out, markdown=args.markdown,
                                   semantic=args.semantic)
            elif args.labels:
                try:
                    result = evaluate_file(args.labels)
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise ValueError(
                        "That labels file is not valid JSON. "
                        "Check the file and try again.") from exc
                print(json.dumps(result, indent=2))
            else:
                raise ValueError(
                    "Choose a repository to benchmark with --repo, or a "
                    "labels file with --labels.")
    except (FileNotFoundError, ValueError, GitError, RepoError) as exc:
        print("Error: " + user_message_for_exception(
            exc, ANALYSIS_FAILED_MESSAGE), file=sys.stderr)
        return 2
    except OSError:
        print("Error: The selected file could not be read or written. "
              "Check the path and try again.", file=sys.stderr)
        return 2
    except Exception:  # never show a traceback or internal detail
        print("Error: " + GENERIC_FAILED_MESSAGE, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
