# Eval Ledger · Offline check / 离线复验

Open a POSIX shell at the root of a trusted checkout or source archive.
Use Python 3.9+ with its standard library. No installation, account or network
is needed. Use synthetic data only. Windows has not been tested.

在可信的源码仓库或源码包根目录打开 POSIX 终端。只需 Python 3.9+ 标准库。
无需安装、账号或联网。仅使用合成数据。Windows 尚未实测。

## Run / 运行

Run each command separately. Expect exit 0 for both.
逐条运行，两条命令都应退出 0。

```sh
python3 -ISB -m unittest discover -s tests -v
python3 -ISB eval_ledger.py examples/base.jsonl examples/retry.jsonl
```

The pair uses equal declared limits. Measured differences in the synthetic
counters are −5 model bytes and +3 tool ticks. Identical receipts count once.
A retry has a new ID and counts again.
两份账本声明的预算一致。合成计数器中模型输出减少 5 字节，工具用量增加 3 个单位。
相同回执只算一次，每次重试另用新 ID 计数。

## Reproduce blocked runs / 复现拦截

Run the five examples below through the real CLI and check the status,
exit code and output stream. Invalid input must emit diagnostics on stderr only.

以下命令逐项核对五个反例的真实退出码、JSON 结论和输出流。
输入非法时，只有标准错误流会给出诊断。

```sh
python3 -ISB -m unittest discover -s tests -p test_examples.py -v
```

| Example / 样例 | Why it blocks / 拦截原因 |
|---|---|
| missing | Only 30 bytes verified under a cap of 100. No upper bound. 仅核实 30 字节，上限 100，缺回执无法判定。 |
| reported | 90 supplier tokens have no counter evidence. 自报 90 个 token，实测用量未知。 |
| over | Tool counter 16 exceeds 15. 工具实测 16，超出上限 15。 |
| closed-over | Four attempts cannot fit model and tool caps of two and one. 闭账 4 次，两类上限合计 3 次，必超限。 |
| gap-conflict | Two independent gaps need two omissions. Only one fits the closing count. 两个独立缺口至少漏记两次，闭账仅容一次，记录矛盾。 |

Only exit 0 passes. Both unknown and proven failure exit 1. Invalid input
exits 2. Keep the workload, units and both bounds in protected configuration
outside the ledger and compare each header against it. An independent trusted
collector must count all attempts, including failures and retries, and reconcile
that count with `end.calls`. The CLI cannot verify the collector, authenticate
the records or infer a bill or model quality.

只有退出 0 才通过。未知和确定违规都退出 1，数据矛盾或输入非法退出 2。
在账本之外受保护的配置中固定任务、单位、次数与用量上下限，逐份核对表头。
独立可信的采集器应记录全部尝试，包括失败和重试，并与 `end.calls` 核对。
工具不能验证采集器、鉴定原始记录真伪、预测账单或评估模型质量。

See [README](README.md) for the schema and optional public Paired Eval Stats
baseline. 详见 README 的数据格式与可选统计导出。包内不含外部统计工具。
