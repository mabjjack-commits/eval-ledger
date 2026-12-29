"""Small exhaustive oracle: insert hidden attempts into explicit timeline slots."""

from io import BytesIO
from itertools import product
import json
from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parents[1]
ledger = runpy.run_path(str(ROOT / "eval_ledger.py"))
BOUNDS = ((0, 0), (0, 1), (1, 2), (2, 2), (0, 4), (2, 4), (3, 3), (4, 5))


def completions(jumps, absent):
    # Two visible model calls and one tool call. Each absent call occupies
    # exactly one slot. It can pay for a jump there or consume zero units.
    slots = ("before-a", "before-b", "before-c", "model-tail", "tool-tail")
    models = {"before-a", "before-c", "model-tail"}
    for placement in product(slots, repeat=absent):
        if not jumps.issubset(placement):
            continue
        yield (2 + sum(p in models for p in placement),
               1 + sum(p not in models for p in placement))


class AllocationOracleTests(unittest.TestCase):
    def test_all_jump_patterns_and_small_budgets(self):
        template = (ROOT / "examples/base.jsonl").read_bytes().splitlines()
        for mask in product((0, 1), repeat=3):
            records = list(map(json.loads, template))
            jumps = {"before-" + key for key, bit in zip("abc", mask) if bit}
            offsets = {"model": 0, "tool": 0}
            for index in (2, 4, 6):
                row = records[index]
                kind = records[index - 1]["kind"]
                offsets[kind] += int("before-" + row["id"] in jumps)
                row["start"] += offsets[kind]
                row["stop"] += offsets[kind]
            for absent in range(5):
                records[-1]["calls"] = 3 + absent
                allocations = set(completions(jumps, absent))
                for model, tool in product(BOUNDS, repeat=2):
                    limits = records[0]["limits"]
                    limits["model"]["calls"], limits["tool"]["calls"] = model, tool
                    stream = BytesIO(b"\n".join(json.dumps(r).encode() for r in records))
                    case = (mask, absent, model, tool)
                    if not allocations:
                        with self.assertRaises(ledger["Invalid"], msg=case):
                            ledger["read"](stream)
                        continue
                    possible = any(model[0] <= m <= model[1] and tool[0] <= t <= tool[1]
                                   for m, t in allocations)
                    expected = ("unknown" if absent else "pass") if possible else "fail"
                    self.assertEqual(ledger["read"](stream)["status"], expected, case)
