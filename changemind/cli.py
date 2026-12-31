"""Command-line interface: python -m changemind analyze|graph|evaluate"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .analyzer import analyze_project, graph_report
from .evaluate import evaluate_file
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

    graph = sub.add_parser("graph", help="Dump dependency graph as JSON")
    graph.add_argument("--project", required=True)
    graph.add_argument("--output", help="Write JSON to this file instead of stdout")

    evaluate = sub.add_parser("evaluate", help="Score labelled predictions")
    evaluate.add_argument("--labels", required=True,
                          help="Labelled JSON file (see README format)")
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
            report = analyze_project(
                args.project, changed_files=args.changed, weights=weights,
                top=args.top, diff_range=args.diff, commit=args.commit)
            if args.output:
                Path(args.output).write_text(
                    json.dumps(report, indent=2), encoding="utf-8")
                print(f"Report written to {args.output}")
            if args.format == "json":
                print(json.dumps(report, indent=2))
            else:
                _print_text(report)
        elif args.command == "graph":
            report = graph_report(args.project)
            text = json.dumps(report, indent=2)
            if args.output:
                Path(args.output).write_text(text, encoding="utf-8")
                print(f"Graph written to {args.output} "
                      f"({report['node_count']} nodes, {report['edge_count']} edges)")
            else:
                print(text)
        elif args.command == "evaluate":
            print(json.dumps(evaluate_file(args.labels), indent=2))
    except (FileNotFoundError, ValueError, GitError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
