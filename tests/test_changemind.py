"""ChangeMind MVP tests — standard library unittest only.

Run from the project root:  python -m unittest discover -s tests -v
"""
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from changemind.analyzer import analyze_project, graph_report, safe_extract_zip
from changemind.cli import main as cli_main
from changemind.evaluate import (evaluate_cases, f1_at_k, precision_at_k,
                                 recall_at_k, reciprocal_rank)
from changemind.java_parser import parse_java
from changemind.xml_parser import parse_xml

SAMPLE = ROOT / "sample_project" / "CampusHub"


class JavaParserTest(unittest.TestCase):
    def test_login_activity_signals(self):
        content = (SAMPLE / "app/src/main/java/com/campushub/ui/LoginActivity.java"
                   ).read_text(encoding="utf-8")
        node = parse_java("ui/LoginActivity.java", content)
        self.assertEqual(node.kind, "activity")
        self.assertEqual(node.package, "com.campushub.ui")
        self.assertIn("LoginActivity", node.class_names)
        self.assertIn("AppCompatActivity", node.extends)
        self.assertIn("AuthRepository", node.referenced_types)
        self.assertIn("SessionManager", node.referenced_types)
        self.assertIn("activity_login", node.layout_refs)
        self.assertIn("MainActivity", node.intent_targets)
        self.assertIn("attemptLogin", node.methods)


class XmlParserTest(unittest.TestCase):
    def test_layout_ids_and_refs(self):
        content = (SAMPLE / "app/src/main/res/layout/activity_login.xml"
                   ).read_text(encoding="utf-8")
        node = parse_xml("res/layout/activity_login.xml", content)
        self.assertEqual(node.kind, "layout")
        self.assertIn("email_input", node.view_ids)
        self.assertIn("login_button", node.view_ids)
        self.assertIn("string/login_title", node.resource_refs)

    def test_manifest_activities(self):
        content = (SAMPLE / "app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
        node = parse_xml("AndroidManifest.xml", content)
        self.assertEqual(node.kind, "manifest")
        self.assertIn("LoginActivity", node.manifest_activities)
        self.assertIn("MainActivity", node.manifest_activities)


class GraphAndScoringTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = analyze_project(SAMPLE, changed_files=["LoginActivity.java"])
        cls.by_name = {a["name"]: a for a in cls.report["affected"]}

    def test_graph_has_edges(self):
        graph = graph_report(SAMPLE)
        self.assertEqual(graph["node_count"], 16)
        self.assertGreaterEqual(graph["edge_count"], 25)
        types = {e["type"] for e in graph["edges"]}
        self.assertTrue({"layout_binding", "test_targets", "intent_target"} <= types)

    def test_changed_file_excluded(self):
        self.assertNotIn("LoginActivity.java", self.by_name)
        self.assertEqual(len(self.report["changed_files"]), 1)

    def test_blast_radius_order(self):
        for name in ("AuthRepository.java", "SessionManager.java",
                     "activity_login.xml", "LoginActivityTest.java"):
            self.assertIn(name, self.by_name)
            self.assertEqual(self.by_name[name]["band"], "High", name)
        # Direct neighbours outrank second-hop files.
        self.assertGreater(self.by_name["AuthRepository.java"]["risk"],
                           self.by_name["AppDatabase.java"]["risk"])
        self.assertGreater(self.by_name["SessionManager.java"]["risk"],
                           self.by_name["ApiService.java"]["risk"])

    def test_every_affected_has_breakdown_and_reason(self):
        for item in self.report["affected"]:
            self.assertTrue(item["reasons"])
            for key in ("structural", "semantic", "history", "risk"):
                self.assertGreaterEqual(item[key], 0.0)
                self.assertLessEqual(item[key], 1.0)

    def test_tests_prioritized(self):
        tests = self.report["prioritized_tests"]
        self.assertEqual(tests[0]["name"], "LoginActivityTest.java")
        self.assertEqual([t["run_order"] for t in tests],
                         list(range(1, len(tests) + 1)))
        self.assertEqual(self.report["summary"]["tests_to_run_first"], len(tests))

    def test_summary_counts_consistent(self):
        s = self.report["summary"]
        self.assertEqual(s["affected_files"],
                         s["high_risk"] + s["medium_risk"] + s["low_risk"])


class CliTest(unittest.TestCase):
    def test_cli_analyze_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report.json"
            code = cli_main(["analyze", "--project", str(SAMPLE),
                             "--changed", "LoginActivity.java",
                             "--format", "json", "--output", str(out)])
            self.assertEqual(code, 0)
            report = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(report["tool"], "ChangeMind AI")
            self.assertGreater(report["summary"]["affected_files"], 5)


class ZipSafetyTest(unittest.TestCase):
    def test_zip_slip_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            evil = Path(tmp) / "evil.zip"
            with zipfile.ZipFile(evil, "w") as archive:
                archive.writestr("../escape.java", "class Escape {}")
            with self.assertRaises(ValueError):
                safe_extract_zip(evil, Path(tmp) / "out")
            self.assertFalse((Path(tmp) / "escape.java").exists())

    def test_zip_project_analyzes(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for path in SAMPLE.rglob("*"):
                if path.is_file():
                    archive.write(path, Path("CampusHub") / path.relative_to(SAMPLE))
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "campushub.zip"
            zip_path.write_bytes(buffer.getvalue())
            report = analyze_project(zip_path, changed_files=["LoginActivity.java"])
            self.assertGreater(report["summary"]["affected_files"], 5)


class EvaluateTest(unittest.TestCase):
    def test_metric_math(self):
        predicted = ["AuthRepository.java", "User.java", "SessionManager.java"]
        expected = ["AuthRepository.java", "SessionManager.java", "ApiService.java"]
        self.assertAlmostEqual(precision_at_k(predicted, expected, 2), 0.5)
        self.assertAlmostEqual(recall_at_k(predicted, expected, 3), 2 / 3)
        self.assertAlmostEqual(reciprocal_rank(predicted, expected), 1.0)
        self.assertGreater(f1_at_k(predicted, expected, 3), 0.5)

    def test_evaluate_cases_averages(self):
        result = evaluate_cases([{
            "changed": ["LoginActivity.java"],
            "expected_affected": ["AuthRepository.java"],
            "predicted": ["AuthRepository.java", "User.java"],
        }])
        self.assertEqual(result["cases"], 1)
        self.assertEqual(result["averages"]["mrr"], 1.0)
        self.assertEqual(result["averages"]["recall_at_10"], 1.0)


if __name__ == "__main__":
    unittest.main()
