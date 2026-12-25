"""开源硬件发布前审查 Agent 自动化测试（unittest，仅标准库）。

运行：python3 -m unittest discover -s tests -v
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from hw_audit import audit_project, render_markdown  # noqa: E402

GOOD = REPO_ROOT / "samples" / "good-project"
FLAWED = REPO_ROOT / "samples" / "flawed-project"


def codes(result) -> set[str]:
    return {f.code for f in result.findings}


class TestGoodProject(unittest.TestCase):
    def test_good_project_passes_with_full_score(self):
        result = audit_project(GOOD)
        self.assertEqual(result.status, "PASS")
        self.assertEqual(result.summary["error"], 0)
        self.assertEqual(result.summary["warning"], 0)
        self.assertEqual(result.score, 100)
        self.assertEqual(result.bom_rows, 5)
        self.assertIn("LICENSE_OK", codes(result))


class TestFlawedProject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = audit_project(FLAWED)
        cls.codes = codes(cls.result)

    def test_flawed_project_fails(self):
        self.assertEqual(self.result.status, "FAIL")
        self.assertGreaterEqual(self.result.summary["error"], 5)
        self.assertLess(self.result.score, 60)

    def test_bom_completeness_findings(self):
        for expected in ("MPN_MISSING", "FOOTPRINT_MISSING", "QTY_MISSING",
                         "QTY_INVALID", "DESIGNATOR_MISSING"):
            self.assertIn(expected, self.codes)

    def test_duplicate_designator_and_qty_mismatch(self):
        self.assertIn("DESIGNATOR_DUPLICATE", self.codes)
        self.assertIn("QTY_MISMATCH", self.codes)
        dup = next(f for f in self.result.findings if f.code == "DESIGNATOR_DUPLICATE")
        self.assertIn("R1", dup.message)
        self.assertEqual(dup.severity, "error")

    def test_model3d_and_license_and_docs(self):
        self.assertIn("MODEL3D_MISSING", self.codes)
        self.assertIn("MODEL3D_FILE_NOT_FOUND", self.codes)
        self.assertIn("LICENSE_MISSING", self.codes)
        self.assertIn("README_TOO_SHORT", self.codes)
        self.assertIn("RELEASE_DOC_MISSING", self.codes)

    def test_obsolete_risk_flagged_with_severity(self):
        obsolete = [f for f in self.result.findings if f.code == "OBSOLETE_RISK"]
        self.assertGreaterEqual(len(obsolete), 2)
        severities = {f.severity for f in obsolete}
        self.assertIn("error", severities)    # 已停产 / obsolete
        self.assertIn("warning", severities)  # not recommended


class TestReportsAndCli(unittest.TestCase):
    def test_markdown_and_json_report_content(self):
        result = audit_project(FLAWED)
        md = render_markdown(result)
        self.assertIn("硬件发布前审查报告", md)
        self.assertIn("DESIGNATOR_DUPLICATE", md)
        data = json.loads(json.dumps(result.to_dict(), ensure_ascii=False))
        self.assertEqual(data["status"], "FAIL")
        self.assertTrue(all(f["severity"] in ("error", "warning", "info")
                            for f in data["findings"]))

    def test_cli_exit_codes_and_output_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = subprocess.run(
                [sys.executable, str(REPO_ROOT / "hw_audit.py"), str(GOOD),
                 "--out-dir", f"{tmp}/good"],
                capture_output=True, text=True)
            self.assertEqual(good.returncode, 0, good.stderr)
            self.assertTrue(Path(tmp, "good", "audit-report.md").exists())
            payload = json.loads(Path(tmp, "good", "audit-report.json")
                                 .read_text(encoding="utf-8"))
            self.assertEqual(payload["status"], "PASS")

            flawed = subprocess.run(
                [sys.executable, str(REPO_ROOT / "hw_audit.py"), str(FLAWED),
                 "--out-dir", f"{tmp}/flawed"],
                capture_output=True, text=True)
            self.assertEqual(flawed.returncode, 1)  # 有 error → 退出码 1

            missing = subprocess.run(
                [sys.executable, str(REPO_ROOT / "hw_audit.py"), f"{tmp}/不存在"],
                capture_output=True, text=True)
            self.assertEqual(missing.returncode, 2)  # 路径错误 → 退出码 2

    def test_missing_bom_is_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "README.md").write_text("# 空项目\n", encoding="utf-8")
            result = audit_project(tmp)
            self.assertIn("BOM_MISSING", codes(result))
            self.assertEqual(result.status, "FAIL")


if __name__ == "__main__":
    unittest.main()
