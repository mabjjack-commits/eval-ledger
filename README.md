# Eval Ledger

[Offline examples / 离线复验](QUICKSTART.md) · [中文说明](#中文说明) · Python 3.9+ · [MIT](LICENSE) · Offline standard-library CLI

A second delivery of the same receipt should cost nothing extra. A retry that
ran twice should count twice. A lost receipt can make an expensive run look
cheap. Eval Ledger checks these cases before you compare two agent evaluations.

Use synthetic ledgers only. This tool reads no account data, calls no model
and predicts no bills. It checks internal consistency under a declared
measurement convention. It cannot authenticate a counter or spot a call
omitted from both the trace and the closing count.

## Try two runs

From the source directory, run each command separately. No install is required.

```sh
python3 -IS eval_ledger.py examples/base.jsonl examples/retry.jsonl
python3 -IS eval_ledger.py examples/base.jsonl examples/missing.jsonl --format json
python3 -IS eval_ledger.py examples/over.jsonl
python3 -IS eval_ledger.py - < examples/reported.jsonl
```

| Command | Exit | What happened |
|---|---:|---|
| Base vs retry | 0 | Same cases and limits. Model output drops from 90 to 85 bytes. Tool use rises from 12 to 15 ticks. |
| Base vs missing | 1 | The last model receipt is absent. Only 30 bytes are accounted for under a cap of 100. The upper bound and usage difference are unknown. |
| Over | 1 | The two tool attempts cost 5 + 11 ticks. The cap is 15. |
| Reported | 1 | The supplier reports 90 tokens. The CLI shows 90 separately and leaves usage unknown. |

In [retry.jsonl](examples/retry.jsonl), the first model receipt appears twice.
The retry of tool request `b` has a new attempt ID `b2`. The final model
counter spans [30, 85), so that attempt adds 55 bytes. The example counters
are invented. A tick is a synthetic integer cost unit.

## Gate and audit trail

`python3 eval_ledger.py BASE [TRIAL] [--format text|json|base.model|trial.model|base.tool|trial.tool]`

One file checks a single run. Two files additionally require distinct run
IDs and equality of the workload identifier, case set, units, and inclusive
lower and upper bounds for both kinds of calls and usage. This checks equal
**declared budgets**. Actual consumption can differ. The caller must pin the
same workload, counter definitions and collection window independently.

**Before using this as a CI gate**, pin both lower and upper bounds for each
kind in protected configuration outside the ledgers. Check each header against
it. Have a trusted collector count attempts independently of receipt delivery,
including failed calls and every retry. Protect this count separately and
check it against `end.calls`. The CLI sees only the submitted files. A writer
could raise both budgets, or drop a call and lower the closing count to match.
A pass cannot authenticate the original events, workload or evaluation result.

| Exit | Meaning |
|---|---|
| 0 | All checks pass, with complete counter evidence. |
| 1 | A known violation, a mismatch, or insufficient evidence. Inspect the report's `status`. |
| 2 | Invalid data, arguments or input path. Diagnostics go to stderr, stdout stays empty. |

When a known violation and a gap coexist, the overall verdict is `fail`.
Other incomplete runs are `unknown`. Both block the gate. A malformed ledger
takes precedence over any finding. Avoid shell pipelines that hide exit codes.

The default text highlights unresolved attempt IDs. JSON
(`eval-ledger/report-v1`) includes raw input SHA-256 digests, the declarations,
unique attempts and receipts grouped by kind, retry and duplicate counts,
and all per-resource verdicts. A digest binds the exact bytes, including
line endings. It does not sign them.

* `calls_complete` checks for a closing count that equals the distinct attempt
  count and at least one attempt per declared case. A complete call list can
  still lack usage.
* `observed` is [lower, upper]. A null upper bound means unknown.
  For usage, the lower bound is the last checked cumulative counter stop.
  `matched_usage` sums verified differences only. A later reading may give
  a higher lower bound without identifying the missing cost by attempt.
  `reported_only` sums supplier statements separately. Never add it to a counter.
* A known lower bound above a cap fails even with missing data. An unknown
  usage total cannot by itself establish a shortfall. `trial_minus_base`
  contains signed integer deltas only for known totals, null for unknowns,
  and no entries when the declarations differ. No unit conversion occurs.

### Can the closing count fit both budgets?

A positive jump before the first counter interval or between intervals
requires at least one omitted call of that kind, unless an intervening call
of the same kind lacks counter evidence. Count separate jumps separately.
The size of a jump is an amount, never a count of calls. The optional
`counter_gaps` field reports these minimum omitted counts by kind.

1. Add each gap count to the distinct calls of its kind. If the sum of these
   minima exceeds the closing count, the records contradict one another.
   For example, two recorded attempts with one independent jump each need
   at least four attempts. Closing at three exits 2 even if a budget fails.
2. For each kind, raise its allowed minimum to at least that inferred count.
   An empty range means failure. Otherwise the closing count must lie between
   the sum of the two lower bounds and the sum of the two upper bounds,
   inclusive. Without a closing count, only the per-kind constraints apply.
3. Incomplete runs get `call_total_conflict: true` and `fail` when no assignment
   satisfies both call budgets. One model call on record, a closing count of
   two and caps of one model and zero tool calls already prove a breach.
   A tool cap of one makes a completion possible, but the missing evidence
   still blocks the gate with `unknown` unless another violation is known.

These checks never invent a receipt or assign an unobserved call to a case.
The per-kind observations and deltas remain based on recorded evidence.

## Record a synthetic workload

Use one UTF-8 JSON object per line. Here is a complete minimal file.

```jsonl
{"type":"budget","schema":"eval-ledger/v1","run":"A","workload":"tile-v1","cases":["tile"],"limits":{"model":{"unit":"bytes","calls":[1,1],"usage":[0,24]},"tool":{"unit":"ticks","calls":[0,0],"usage":[0,0]}}}
{"type":"call","run":"A","id":"m1","case":"tile","kind":"model","retry_of":null}
{"type":"usage","run":"A","id":"m1","unit":"bytes","source":"counter","start":0,"stop":16,"value":16}
{"type":"end","run":"A","calls":1}
```

1. Declare the run first. The nonempty case list contains unique IDs.
   For each resource declare the unit, call range and usage range for the
   whole run. These limits are independent. Calls count actual attempts,
   including failures and retries. If some cases can legitimately do no work,
   this schema cannot establish their completion.
2. Write each `call` once in execution order. Use the same run ID throughout.
   The attempt ID is unique across model and tool calls in that run.
   Set `retry_of` to null or an earlier attempt ID of the same case and kind.
   Retransmission with the same ID and identical fields is deduplicated.
   Reusing an ID with different fields is invalid, including for a receipt.
   Give each actual retry a fresh ID even when an operation is idempotent.
3. A `usage` receipt must follow its call and precede the end. Receipts can
   arrive out of order. The unit must match the declaration.
   * `counter` uses one run-local zero-based cumulative integer counter per
     kind. Use `bytes`, `cpu_us` or `ticks`. Record start, stop and
     `value = stop - start` for every attempt, including zero. In call order
     intervals must be contiguous. Missing evidence can explain gaps but
     never overlap. This convention requires serialized accounting per kind.
   * `reported` takes just an integer value. Omit start and stop. Supplier
     `tokens` can only be reported or unknown, even if a supplier gives
     start and stop values. See [reported.jsonl](examples/reported.jsonl).
   * `unknown` takes `"value":null` with no endpoints. Omitting the receipt
     also blocks the gate. No zero is imputed.
4. Close with `end.calls`, an independently maintained count of distinct
   attempts. No records may follow. An absent end or a larger count leaves
   coverage incomplete. A smaller count contradicts the ledger and exits 2.
   See [closing-count checks](#can-the-closing-count-fit-both-budgets).

Identifiers match `[A-Za-z0-9][A-Za-z0-9_.-]{0,47}`. Fields are exact.
Only nonnegative JSON integers are accepted for quantities, up to 10¹² for
readings or usage bounds and 8,000 for call bounds and the closing count.
No duplicate keys, floats, blank lines or extra fields. Maximum per input:
256 cases, 8,000 attempts, 20,000 lines, 16,384 bytes per line and 4 MiB
total, including line endings. Use one regular file per run or `-` for
one stdin stream. Filenames are never interpreted as commands.

## Reuse paired statistics

[Paired Eval Stats](https://github.com/mabjjack-commits/paired-eval-stats/tree/25794745a3834f624217eb7b2f98fc61199071ab)
already compares continuous measurements. Export per-case rows after both
ledgers pass. If that CLI is installed, run the following from here.

```sh
python3 -IS eval_ledger.py examples/base.jsonl examples/retry.jsonl --format base.model > before.jsonl &&
python3 -IS eval_ledger.py examples/base.jsonl examples/retry.jsonl --format trial.model > after.jsonl &&
paired-eval-stats before.jsonl after.jsonl --kind continuous --direction lower --format json
```

Expect a total model change of −5 bytes. For tool usage replace both `.model`
suffixes with `.tool` to obtain +3 ticks. Each declared case gets one row.
A zero requires a complete ledger. A missing receipt blocks both exports
with exit 1 and empty stdout. Values above 10⁹ per case on either side exceed
the downstream limit and exit 2. The metric includes an ordered hash of both
inputs so projections from unrelated comparisons fail the downstream metric
check. Keep the input files unchanged between the commands.

Run `python3 -IS -m unittest discover -s tests -v` for the offline CLI tests.
No external statistics package is needed for the tests.

## 中文说明

用合成账本核对两次评测是否声明了相同任务、样本、计量单位和资源上下限。
运行 `python3 -IS eval_ledger.py examples/base.jsonl examples/retry.jsonl`。
模型输出由 90 降至 85 字节，工具调用从 1 次增至 2 次，共消耗 15 个虚构单位。
相同 ID 的相同回执只计一次，真正重试使用新 ID 并填写 `retry_of`。

将第二份文件换成 `examples/missing.jsonl`，已知至少消耗 30 字节，
低于预算上限 100，但最后一张回执缺失，结果为未知，退出 1。
已知违规同样退出 1。输入矛盾或格式非法退出 2。完整且通过才退出 0。
用 `--format json` 审查每笔记录。供应商自报 token 单独列示，不计为实测。
计数器核验只检查算术和记录连续性，无法证明日志真实完整，也不推算费用或模型表现。

正式使用时，要在账本以外受保护的配置中固定每类调用次数和用量上下限，并逐份核对。
可信采集器应独立记录闭账总数，把失败调用和每次重试全部计入。工具只能检查提交的文件。
如果同时放宽两份预算，或删掉调用并同步调低闭账数，工具无法鉴别原记录或评测结果的真伪。

若两类计数器各出现一个无法由已知调用解释的缺口，至少需要两次遗漏。
闭账总数只能容纳一次遗漏时，记录矛盾，退出 2。
若遗漏数量足够，但无论如何分配都不满足两类调用上下限，判定失败，退出 1。
存在可行分配仍缺证据时保留未知，不能据此通过。计数跳变的大小不代表遗漏次数，
供应商自报值无论多大都不会自动成为实测消耗。
