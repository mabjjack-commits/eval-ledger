"""Black-box regression tests. No network, project imports or pip required."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / "examples"
BASE, RETRY = EX / "base.jsonl", EX / "retry.jsonl"


def rows(path=BASE):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def encode(events):
    return b"".join(json.dumps(e).encode() + b"\n" for e in events)


def cli(*args, code=0, data=b""):
    proc = subprocess.run([sys.executable, "-I", "-S", ROOT / "eval_ledger.py", *args],
                          cwd=EX, capture_output=True, timeout=10, input=data)
    if proc.returncode != code or b"Traceback" in proc.stderr:
        raise AssertionError((proc.returncode, proc.stdout[:200], proc.stderr[:300]))
    if code == 2 and (proc.stdout or not proc.stderr):
        raise AssertionError("invalid input must have only stderr")
    return proc.stdout


def audit(events, code=0):
    raw = cli("-", "--format=json", code=code, data=encode(events))
    return None if code == 2 else json.loads(raw)


class ReconciliationTests(unittest.TestCase):
    def test_closed_count_needs_one_joint_allocation(self):
        # Two recorded model attempts, one tool attempt, one unrecorded.
        for model, tool, expected in (
            ([0, 2], [0, 1], "fail"),       # combined ceiling is 3
            ([3, 5], [2, 3], "fail"),       # combined floor is 5
            ([0, 4], [3, 3], "fail"),       # two models are already known
            ([2, 2], [2, 2], "unknown"),    # equality at both boundaries
            ([0, 3], [1, 1], "unknown"),
        ):
            with self.subTest(model=model, tool=tool):
                data = rows()
                data[-1]["calls"] = 4
                data[0]["limits"]["model"]["calls"] = model
                data[0]["limits"]["tool"]["calls"] = tool
                result = audit(data, 1)
                self.assertEqual(result["status"], expected)
                self.assertEqual(result.get("call_total_conflict", False), expected == "fail")
                self.assertFalse(result["calls_complete"])
                self.assertEqual(result["resources"]["model"]["calls"]["observed"], [2, None])

    def test_multiple_gaps_need_distinct_attempts(self):
        # Disjoint jumps in one counter and jumps across counters cannot share a call.
        for positions in ((2, 6), (2, 4)):
            with self.subTest(positions=positions):
                data = rows()
                for i in positions:
                    for receipt in data[i:]:
                        if receipt.get("unit") == data[i]["unit"]:
                            receipt["start"] += 1
                            receipt["stop"] += 1
                data[-1]["calls"] = 4
                data[0]["limits"]["model"]["calls"] = [0, 0]
                audit(data, 2)  # invalid evidence takes precedence over a budget breach
                data[-1]["calls"] = 5
                data[0]["limits"]["model"]["calls"] = [0, 4]
                result = audit(data, 1)
                self.assertEqual(result["status"], "unknown")
                self.assertEqual(sum(result["counter_gaps"].values()), 2)
                data[0]["limits"]["model"]["calls"] = [0, 2]
                self.assertEqual(audit(data, 1)["status"], "fail")
                data.pop()  # no closing total, but the model ceiling is already impossible
                self.assertEqual(audit(data, 1)["status"], "fail")

    def test_uncertain_receipt_only_explains_its_own_gap(self):
        data = rows()
        data[2] = dict(type="usage", run="base", id="a", unit="bytes",
                       source="reported", value=10**12)
        report = audit(data, 1)
        self.assertEqual(report["status"], "unknown")
        self.assertEqual(report["resources"]["model"]["matched_usage"], 50)
        self.assertNotIn("counter_gaps", report)
        data[4].update(start=1, stop=13)
        audit(data, 2)  # tool gap cannot use an unverified model receipt
        data[-1]["calls"] = 4
        data[0]["limits"]["model"]["calls"] = [3, 3]
        self.assertEqual(audit(data, 1)["status"], "fail")
        data[0]["limits"]["model"]["calls"] = [2, 2]
        self.assertEqual(audit(data, 1)["status"], "unknown")

    def test_extreme_usage_gap_is_one_call_and_counts_are_exact(self):
        data = rows()
        data[6].update(start=10**12, stop=10**12, value=0)
        data[0]["limits"]["model"].update(usage=[0, 10**12], calls=[0, 7999])
        data[0]["limits"]["tool"]["calls"] = [1, 1]
        data[-1]["calls"] = 8000
        result = audit(data, 1)
        self.assertEqual(result["counter_gaps"], {"model": 1, "tool": 0})
        self.assertEqual(result["status"], "unknown")
        data[0]["limits"]["model"]["calls"][1] -= 1
        self.assertEqual(audit(data, 1)["status"], "fail")
        data[-1]["calls"] = 8001
        audit(data, 2)

    def test_equal_budgets_and_distinct_retry(self):
        out = json.loads(cli(BASE, RETRY, "--format", "json"))
        self.assertEqual(out["status"], "pass")
        self.assertEqual(out["trial_minus_base"], {
            "model.calls": 0, "tool.calls": 1, "model.usage": -5, "tool.usage": 3})
        self.assertEqual(out["trial"]["duplicates"], {"call": 0, "usage": 1})
        tool = out["trial"]["resources"]["tool"]
        self.assertEqual(tool["retries"], 1)
        self.assertEqual(tool["usage"]["observed"], [15, 15])
        self.assertIn(b"tool.usage 3", cli(BASE, RETRY))

    def test_same_call_and_usage_do_not_double_count(self):
        data = rows()
        data[-1:-1] = [dict(reversed(list(obj.items()))) for obj in data[1:-1]]
        report = audit(data)
        self.assertEqual(report["duplicates"], {"call": 3, "usage": 3})
        self.assertEqual(report["distinct_calls"], 3)
        self.assertEqual(report["resources"]["model"]["usage"]["observed"], [90, 90])

    def test_conflicting_copies_and_boolean_equal_to_one(self):
        for i, update in ((1, {"case": "label"}), (2, {"value": 41, "stop": 41}),
                          (2, {"start": False}), (2, {"value": 40.0})):
            data = rows()
            data.insert(-1, dict(data[i], **update))
            audit(data, 2)

    def test_usage_missing_under_cap(self):
        out = json.loads(cli(BASE, EX / "missing.jsonl", "--format=json", code=1))
        self.assertEqual(out["status"], "unknown")
        self.assertIsNone(out["trial_minus_base"]["model.usage"])
        resource = out["trial"]["resources"]["model"]
        self.assertEqual(resource["usage"]["observed"], [30, None])
        self.assertEqual(resource["unverified"], [{"id": "c", "reason": "missing"}])
        self.assertIn(b"upper unknown", cli(EX / "missing.jsonl", code=1))

    def test_explicit_unknown_and_reported_zero(self):
        for source, value in [("reported", 0), ("unknown", None)]:
            data = rows()
            data[6] = dict(type="usage", run="base", id="c", source=source, unit="bytes", value=value)
            result = audit(data, 1)
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(result["resources"]["model"]["usage"]["observed"], [40, None])

    def test_vendor_tokens_cannot_become_measured(self):
        data = rows(EX / "reported.jsonl")
        model = audit(data, 1)["resources"]["model"]
        self.assertEqual((model["reported_only"], model["matched_usage"]), (90, 0))
        self.assertEqual(model["usage"]["status"], "unknown")
        data[2].update(source="counter", start=0, stop=40)
        audit(data, 2)

    def test_absent_end_lost_attempt_or_missing_case(self):
        for change in ("absent", "lost", "case"):
            data = rows()
            if change == "absent":
                data.pop()
            elif change == "lost":
                data[-1]["calls"] += 1
            else:
                data[0]["cases"].append("tag")
            report = audit(data, 1)
            self.assertFalse(report["calls_complete"])
            self.assertEqual(report["status"], "unknown")
            self.assertEqual(report["resources"]["tool"]["calls"]["observed"], [1, None])

    def test_exact_integer_bounds_and_zero(self):
        data = rows()
        data[0]["limits"]["model"]["usage"] = [90, 90]
        audit(data)
        for bounds in ([91, 95], [1, 89]):
            data[0]["limits"]["model"]["usage"] = bounds
            self.assertEqual(audit(data, 1)["status"], "fail")
        data = rows()
        data[4].update(value=0, stop=0)
        data[0]["limits"]["tool"]["usage"] = [0, 0]
        self.assertEqual(audit(data)["resources"]["tool"]["usage"]["observed"], [0, 0])

    def test_retry_overage_and_known_breach_with_missing_usage(self):
        data = rows(EX / "over.jsonl")
        self.assertEqual(audit(data, 1)["resources"]["tool"]["usage"]["status"], "fail")
        data.pop(-2)
        report = audit(data, 1)
        self.assertEqual(report["resources"]["model"]["usage"]["status"], "unknown")
        self.assertEqual(report["status"], "fail")
        data = rows(RETRY)
        data[0]["limits"]["tool"]["calls"] = [0, 1]
        self.assertEqual(audit(data, 1)["resources"]["tool"]["calls"]["status"], "fail")

    def test_counter_discontinuity_or_bad_arithmetic(self):
        for start, stop, value in [(40, 88, 50), (39, 89, 50), (41, 91, 50), (40, 38, -2)]:
            data = rows()
            data[6].update(start=start, stop=stop, value=value)
            audit(data, 2)

    def test_later_counter_cannot_repair_missing_attribution(self):
        data = rows()
        del data[2]
        report = audit(data, 1)
        model = report["resources"]["model"]
        self.assertEqual(model["matched_usage"], 50)
        self.assertEqual(model["usage"]["observed"], [90, None])
        self.assertEqual(report["status"], "unknown")

    def test_receipts_can_arrive_late(self):
        data = rows()
        data[1:-1] = [data[i] for i in (1, 3, 5, 6, 4, 2)]
        first, second = audit(data), audit(rows())
        self.assertNotEqual(first.pop("input_sha256"), second.pop("input_sha256"))
        self.assertEqual(first, second)

    def test_orphan_receipts_bad_retry_or_foreign_run(self):
        for i, update in ((1, {"retry_of": "a"}), (1, {"retry_of": "c"}),
                          (3, {"retry_of": "a"}), (5, {"retry_of": "a"}),
                          (4, {"id": "ghost"}), (2, {"run": "trial"}),
                          (2, {"unit": "ticks"}), (3, {"case": "other"}),
                          (1, {"kind": "agent"}), (-1, {"calls": 2})):
            data = rows()
            data[i].update(update)
            audit(data, 2)
        audit(rows() + [rows()[2]], 2)

    def test_mismatched_declarations_and_run_identity(self):
        cli(BASE, BASE, code=2)
        for what in ("workload", "cases", "unit", "usage", "calls"):
            data = rows(RETRY)
            if what == "workload":
                data[0]["workload"] = "parcel-v2"
            elif what == "cases":
                data[0]["cases"].append("extra")
            elif what == "unit":
                data[0]["limits"]["model"]["unit"] = "cpu_us"
                for obj in data:
                    if obj.get("unit") == "bytes":
                        obj["unit"] = "cpu_us"
            else:
                data[0]["limits"]["model"][what][0] += 1
            out = json.loads(cli(BASE, "-", "--format=json", data=encode(data), code=1))
            self.assertTrue(out["mismatches"])
            self.assertEqual(out["status"], "fail")
            self.assertEqual(out["trial_minus_base"], {})

    def test_paired_projection_is_complete_or_silent(self):
        for side, model, tool in (("base", [50, 40], [0, 12]), ("trial", [55, 30], [0, 15])):
            for resource, expected in (("model", model), ("tool", tool)):
                opt = "--format=" + side + "." + resource
                records = list(map(json.loads, cli(BASE, RETRY, opt).splitlines()))
                self.assertEqual([r["id"] for r in records], ["label", "map"])
                self.assertEqual([r["value"] for r in records], expected)
                for bad in ("missing", "over"):
                    self.assertFalse(cli(BASE, EX / (bad + ".jsonl"), opt, code=1))

    def test_projection_binds_both_input_files_and_their_order(self):
        report = json.loads(cli(BASE, RETRY, "--format=json"))
        self.assertEqual(report["base"]["input_sha256"], hashlib.sha256(BASE.read_bytes()).hexdigest())
        def metric(first, second, side):
            blob = cli(first, second, "--format", side + ".model")
            return json.loads(blob.splitlines()[0])["metric"]
        name = metric(BASE, RETRY, "base")
        self.assertEqual(name, "model_usage:" + report["pair_sha256"])
        self.assertEqual(name, metric(BASE, RETRY, "trial"))
        self.assertNotEqual(name, metric(RETRY, BASE, "trial"))

    def test_projection_range_checked_on_both_sides(self):
        left, right = rows(), rows(RETRY)
        for events in (left, right):
            events[0]["limits"]["model"]["usage"][1] = 10**12
        right[-2].update(stop=10**12, value=10**12 - 30)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp, "big")
            base.write_bytes(encode(left))
            cli(base, "-", data=encode(right))
            cli(base, "-", "--format=base.model", code=2, data=encode(right))

    def test_malformed_schema(self):
        for update in ({"schema": "other"}, {"cases": ["map", "map"]}, {"cases": []},
                       {"cases": ["map", []]}, {"run": "x\n"}, {"extra": 0}):
            data = rows()
            data[0].update(update)
            audit(data, 2)
        for value in [None, [], True, -1, 1.0, "1", 10**12 + 1]:
            data = rows()
            data[0]["limits"]["tool"]["usage"][1] = value
            audit(data, 2)

    def test_json_limits_and_no_partial_or_echo(self):
        raw = encode(rows())
        for bad in [b"", b"\xff", b"{}\n", b" " * 16_385, raw + b"\n", raw + b"SECRET",
                    b"[" * 2000 + b"]" * 2000, raw.replace(b'"value": 40', b'"value": NaN'),
                    raw.replace(b'"value": 40', b'"value": 1, "value": 40')]:
            cli("-", data=bad, code=2)

    def test_invalid_cli(self):
        for args in (("-", "-"), (BASE, "--format=base.tool"), (BASE, "--fo=json"),
                     (BASE, "--format=text", "--format", "json"), (EX,), (EX / "none",)):
            cli(*args, code=2)


if __name__ == "__main__":
    unittest.main()
