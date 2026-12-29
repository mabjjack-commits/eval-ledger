"""Audit offline per-attempt usage against an explicit resource budget."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

KINDS = ("model", "tool")
COUNTERS = ("bytes", "cpu_us", "ticks")
UNITS = COUNTERS + ("tokens",)
MAX_LINE, MAX_BYTES, MAX_ROWS = 16_384, 4 * 1024 * 1024, 20_000
MAX_CALLS, MAX_CASES, MAX_VALUE = 8_000, 256, 10**12
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}")


class Invalid(ValueError):
    """The supplied records are malformed or contradict one another."""


def require(ok, message):
    if not ok:
        raise Invalid(message)


def fields(obj, *names):
    require(isinstance(obj, dict) and obj.keys() == set(names), "missing or unexpected fields")


def label(value):
    require(isinstance(value, str) and LABEL.fullmatch(value), "invalid identifier")


def number(value, maximum=MAX_VALUE):
    require(type(value) is int and 0 <= value <= maximum, f"expected integer in [0, {maximum}]")


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON field")
    return result


def not_integer(_):
    raise Invalid("only integer numbers are allowed")


def header(row):
    fields(row, "type", "schema", "run", "workload", "cases", "limits")
    require(row["type"] == "budget" and row["schema"] == "eval-ledger/v1",
            "expected eval-ledger/v1 budget first")
    label(row["run"])
    label(row["workload"])
    cases = row["cases"]
    require(isinstance(cases, list) and 1 <= len(cases) <= MAX_CASES, "invalid case list")
    for case in cases:
        label(case)
    require(len(cases) == len(set(cases)), "duplicate case")
    fields(row["limits"], *KINDS)
    for spec in row["limits"].values():
        fields(spec, "unit", "calls", "usage")
        require(spec["unit"] in UNITS, "unsupported unit")
        for key in ("calls", "usage"):
            bounds = spec[key]
            require(isinstance(bounds, list) and len(bounds) == 2, "expected [lower, upper]")
            for value in bounds:
                number(value, MAX_CALLS if key == "calls" else MAX_VALUE)
            require(bounds[0] <= bounds[1], "reversed limits")


def validate_call(row, calls, cases):
    fields(row, "type", "run", "id", "case", "kind", "retry_of")
    require(row["kind"] in KINDS and row["case"] in cases, "unknown kind or case")
    parent = row["retry_of"]
    if parent is not None:
        label(parent)
        require(parent != row["id"] and parent in calls, "retry needs a distinct earlier attempt")
        previous = calls[parent]
        require((previous["kind"], previous["case"]) == (row["kind"], row["case"]),
                "retry changed case or resource")


def validate_usage(row, unit):
    source = row.get("source")
    keys = ("type", "run", "id", "source", "unit", "value")
    if source == "counter":
        fields(row, *keys, "start", "stop")
        require(unit in COUNTERS, "tokens cannot be counter evidence")
        number(row["start"])
        number(row["stop"])
        number(row["value"])
        require(row["stop"] - row["start"] == row["value"], "counter difference disagrees")
    else:
        fields(row, *keys)
        require(source in ("reported", "unknown"), "unknown usage source")
        if source == "reported":
            number(row["value"])
        else:
            require(row["value"] is None, "unknown usage needs null")
    require(row["unit"] == unit, "receipt unit differs from budget")


def read(stream):
    budget = end = None
    calls, receipts = {}, {}
    duplicates = {"call": 0, "usage": 0}
    total = 0
    digest = hashlib.sha256()
    for line in range(1, MAX_ROWS + 2):
        raw = stream.readline(MAX_LINE + 1)
        if not raw:
            break
        total += len(raw)
        digest.update(raw)
        try:
            require(line <= MAX_ROWS and total <= MAX_BYTES and len(raw) <= MAX_LINE,
                    "input exceeds size limit")
            row = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                             parse_float=not_integer, parse_constant=not_integer)
            if budget is None:
                header(row)
                budget = row
                continue
            require(end is None, "record after end")
            require(isinstance(row, dict) and row.get("run") == budget["run"], "wrong run")
            kind = row.get("type")
            if kind == "end":
                fields(row, "type", "run", "calls")
                number(row["calls"], MAX_CALLS)
                require(row["calls"] >= len(calls), "end undercounts distinct attempts")
                end = row["calls"]
                continue
            key = row.get("id")
            label(key)
            if kind == "call":
                validate_call(row, calls, budget["cases"])
                records = calls
            else:
                require(kind == "usage" and key in calls, "usage needs a preceding call")
                validate_usage(row, budget["limits"][calls[key]["kind"]]["unit"])
                records = receipts
            # Validate every copy before equality (True compares equal to 1 in Python).
            if key in records:
                require(records[key] == row, "conflicting records for one attempt")
                duplicates[kind] += 1
            else:
                records[key] = row
                require(len(calls) <= MAX_CALLS, "too many attempts")
        except Invalid as exc:
            raise Invalid(f"line {line}: {exc}") from None
        except (ValueError, RecursionError):
            raise Invalid(f"line {line}: invalid UTF-8 JSON") from None
    require(budget is not None, "empty ledger")
    return {"input_sha256": digest.hexdigest(),
            **reconcile(budget, end, calls, receipts, duplicates)}


def measure(known, exact, bounds):
    low, high = bounds
    if known > high or (exact and known < low):
        state = "fail"
    else:
        state = "pass" if exact else "unknown"
    return {"limits": bounds, "observed": [known, known if exact else None], "status": state}


def combine(states):
    return "fail" if "fail" in states else "unknown" if "unknown" in states else "pass"


def feasible_calls(resources, gaps, end):
    """Check evidence first, then intersect possible call counts with the budgets."""
    minima = {k: resources[k]["calls"]["observed"][0] + gaps[k] for k in KINDS}
    require(end is None or sum(minima.values()) <= end,
            "counter gaps exceed the number of missing calls")
    lower = upper = 0
    for kind, minimum in minima.items():
        low, high = resources[kind]["calls"]["limits"]
        if minimum > high:
            return False
        lower += max(minimum, low)
        upper += high
    # Every integer between the sums of the interval endpoints is attainable.
    return end is None or lower <= end <= upper


def reconcile(budget, end, calls, receipts, duplicates):
    cases = sorted(budget["cases"])
    missing = sorted(set(cases) - {call["case"] for call in calls.values()})
    complete = end == len(calls) and not missing
    resources, attempts = {}, []
    gaps = dict.fromkeys(KINDS, 0)
    for kind in KINDS:
        spec = budget["limits"][kind]
        count = retries = reported = known = last = 0
        uncertain = []
        previous_unknown = False
        for key, call in calls.items():
            if call["kind"] != kind:
                continue
            receipt = receipts.get(key, {})
            source = receipt.get("source", "missing")
            attempts.append({**call, "receipt": receipt or None})
            count += 1
            retries += int(call["retry_of"] is not None)
            if source == "counter":
                # One serialized counter per kind, starting at zero. A missing
                # receipt can explain a gap but never overlapping intervals.
                start = receipt["start"]
                require(start >= last, f"overlapping counter at {key}")
                # An intervening unmetered call can account for this jump.
                # Otherwise it needs at least one omitted attempt of this kind.
                if start > last and not previous_unknown:
                    gaps[kind] += 1
                last = receipt["stop"]
                known += receipt["value"]
            else:
                uncertain.append({"id": key, "reason": source})
                if source == "reported":
                    reported += receipt["value"]
            previous_unknown = source != "counter"
        resources[kind] = {
            "unit": spec["unit"], "retries": retries, "reported_only": reported,
            "unverified": uncertain, "calls": measure(count, complete, spec["calls"]),
            "matched_usage": known, "usage": measure(last, complete and not uncertain, spec["usage"]),
        }
    states = [r[k]["status"] for r in resources.values() for k in ("calls", "usage")]
    possible = feasible_calls(resources, gaps, end)
    details = {"counter_gaps": gaps} if any(gaps.values()) else {}
    if not complete and not possible:
        states.append("fail")
        details["call_total_conflict"] = True
    return {**details, "run": budget["run"], "workload": budget["workload"], "cases": cases,
            "status": combine(states), "calls_complete": complete, "missing_cases": missing,
            "end_calls": end, "distinct_calls": len(calls), "duplicates": duplicates,
            "resources": resources, "attempts": attempts}


def compare(base, trial):
    require(base["run"] != trial["run"], "comparison needs distinct run IDs")
    differences = [k for k in ("workload", "cases") if base[k] != trial[k]]
    for kind in KINDS:
        a, b = base["resources"][kind], trial["resources"][kind]
        if a["unit"] != b["unit"]:
            differences.append(kind + ".unit")
        for k in ("calls", "usage"):
            if a[k]["limits"] != b[k]["limits"]:
                differences.append(kind + "." + k)
    deltas = {}
    if not differences:
        for kind in KINDS:
            for k in ("calls", "usage"):
                first, second = (r["resources"][kind][k]["observed"][1] for r in (base, trial))
                deltas[kind + "." + k] = None if None in (first, second) else second - first
    pair = "eval-ledger/v1:" + base["input_sha256"] + ":" + trial["input_sha256"]
    return {"pair_sha256": hashlib.sha256(pair.encode("ascii")).hexdigest(),
            "status": "fail" if differences else combine([base["status"], trial["status"]]),
            "mismatches": differences, "trial_minus_base": deltas, "base": base, "trial": trial}


def describe(run):
    end = run["end_calls"] if run["end_calls"] is not None else "missing"
    lines = [f'{run["run"]} [{run["status"]}] workload={run["workload"]} '
             f'calls={run["distinct_calls"]} end={end} duplicates={run["duplicates"]["call"]} calls, '
             f'{run["duplicates"]["usage"]} receipts']
    lines.append(f'  SHA-256 {run["input_sha256"]}')
    if "counter_gaps" in run:
        lines.append("  Minimum omitted calls from counter gaps: " +
                     ", ".join(f"{k}={v}" for k, v in run["counter_gaps"].items()))
    if run.get("call_total_conflict"):
        lines.append("  No allocation of missing calls satisfies both call budgets.")
    if run["missing_cases"]:
        lines.append("  No calls for " + ", ".join(run["missing_cases"]))
    for name, resource in run["resources"].items():
        lines.append(f'  {name} ({resource["unit"]}) retries={resource["retries"]} '
                     f'matched={resource["matched_usage"]} reported-only={resource["reported_only"]}')
        for key in ("calls", "usage"):
            item = resource[key]
            low, high = item["observed"]
            quantity = str(low) if high is not None else f">={low} (upper unknown)"
            lines.append(f'    {key} {quantity} allowed {item["limits"]} [{item["status"]}]')
        for issue in resource["unverified"]:
            lines.append(f'    {issue["id"]} usage {issue["reason"]}')
    return lines


def explain(result):
    lines = [f'Gate: {result["status"]}. Counter consistency only. No billing verification.']
    if "base" in result:
        lines.append(f'Pair SHA-256 {result["pair_sha256"]}')
        lines.extend(describe(result["base"]))
        lines.extend(describe(result["trial"]))
        if result["mismatches"]:
            lines.append("Mismatched declarations: " + ", ".join(result["mismatches"]))
        else:
            lines.append("Trial minus base (usage in the units above)")
            for name, value in result["trial_minus_base"].items():
                lines.append(f"  {name} {value if value is not None else 'unknown'}")
    else:
        lines.extend(describe(result))
    return "\n".join(lines)


def export_rows(run, kind, pair):
    """Project one resource onto Paired Eval Stats' per-case continuous input."""
    amounts = dict.fromkeys(run["cases"], 0)
    for attempt in run["attempts"]:
        if attempt["kind"] == kind:
            amounts[attempt["case"]] += attempt["receipt"]["value"]
    require(max(amounts.values()) <= 10**9, "per-case value exceeds paired input limit")
    return "\n".join(json.dumps({"id": case, "metric": kind + "_usage:" + pair,
                                 "unit": run["resources"][kind]["unit"], "value": value})
                     for case, value in amounts.items())


def load(path, side):
    try:
        if path == "-":
            return read(sys.stdin.buffer)
        require(Path(path).is_file(), "expected a regular file")
        with open(path, "rb") as stream:
            return read(stream)
    except Invalid as exc:
        raise Invalid(f"{side}: {exc}") from None
    except (OSError, ValueError):
        raise Invalid(f"{side}: cannot read ledger") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("base", help="ledger JSONL file or - for stdin")
    parser.add_argument("trial", nargs="?", help="second ledger to check under equal limits")
    formats = ["text", "json", "base.model", "trial.model", "base.tool", "trial.tool"]
    parser.add_argument("--format", action="append", choices=formats,
                        help="default text. Side.resource exports paired JSONL only after a pass")
    args = parser.parse_args(argv)
    try:
        require(len(args.format or []) <= 1, "supply --format only once")
        output = (args.format or ["text"])[0]
        require(args.base != "-" or args.trial != "-", "stdin can supply only one ledger")
        require("." not in output or args.trial is not None, "paired output needs two ledgers")
        base = load(args.base, "base")
        result = base if args.trial is None else compare(base, load(args.trial, "trial"))
        passed = result["status"] == "pass"
        if output == "json":
            print(json.dumps({"schema": "eval-ledger/report-v1", **result}, sort_keys=True))
        elif output == "text":
            print(explain(result))
        elif passed:
            side, resource = output.split(".")
            # Check both sides before emitting either projection.
            projections = {k: export_rows(result[k], resource, result["pair_sha256"])
                           for k in ("base", "trial")}
            print(projections[side])
        else:
            print("Paired export blocked. Inspect the comparison without --format.", file=sys.stderr)
        return 0 if passed else 1
    except Invalid as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
