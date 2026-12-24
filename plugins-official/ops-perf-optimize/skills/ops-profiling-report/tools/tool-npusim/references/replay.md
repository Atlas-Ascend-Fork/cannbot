# 解析 NPUSim 已有录制

`CAP` 为录制目录，`RESULT` 是目录外的新输出位置。

```bash
TOOL=tools/tool-npusim/scripts/npusim_tools.py
python "$TOOL" inspect --record "$CAP"
python "$TOOL" report --record "$CAP" --select "$DB_NAME" --basis "$MATCH" \
  --cores 0 --out "$RESULT"
```

`DB_NAME` 取 `launches[].file`，`MATCH` 说明与目标的对应关系，如调用顺序、KernelInfo、符号或 PC。准备核也可能有指令。多个目标可重复传 `--select`。原生 report 会写数据库，封装在副本上解析。`--cores` 只选已录制的核，启动核数不变。

原生归档可补 `--case-id`、`--soc`、`--model`，已有报告可用 `--existing-report`。另见[录制及排障](usage.md)和[指标](metrics.md)。
