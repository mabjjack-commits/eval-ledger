"""Keep the documented blocked examples executable from a clean checkout."""
import json
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]


class BlockedExamples(unittest.TestCase):
    def test_quickstart(self):
        for name, verdict in [
            ("missing", "unknown"), ("reported", "unknown"),
            ("over", "fail"), ("closed-over", "fail"), ("gap-conflict", "invalid"),
        ]:
            with self.subTest(example=name):
                p = subprocess.run(
                    [sys.executable, "-ISB", "eval_ledger.py", f"examples/{name}.jsonl",
                     "--format", "json"], cwd=ROOT, capture_output=True, timeout=10)
                if verdict == "invalid":
                    self.assertEqual(p.returncode, 2)
                    self.assertFalse(p.stdout)
                    self.assertIn(b"counter gaps", p.stderr)
                else:
                    self.assertEqual(p.returncode, 1)
                    self.assertFalse(p.stderr)
                    report = json.loads(p.stdout)
                    self.assertEqual(report["status"], verdict)
                    if name == "closed-over":
                        self.assertIs(report["call_total_conflict"], True)
