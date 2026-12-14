# 执行位置与根因证据

建议的 `location` 是拟修改或调查的位置。用 `route` 单独标明证据支持的范围。陈述某个内部路径已运行的观察，也填写 `case_ids/route/route_citation`。其他观察可直接引用原件。

| route | 何时使用 |
|---|---|
| `entry_sampled` | 启动日志或按 kernel 统计的 PMU 只确认了该用例的内核入口。引用使用 `device_entry`，`kernel` 填所引日志或采样行里的完整内核名。JSON 选择该名字的字段。 |
| `source_reachable` | 用实际输入、模板和源码分支条件推得内部路径可达。引用条件所在的 `source`，并附该用例的条件依据。 |
| `pc_sampled` | 在该用例的设备事件或故障日志中采到具体 PC，已对齐同一实际加载镜像的反汇编指令。 |
| `compiled_only` / `unknown` | 分别表示已有静态产物、执行路径仍待确认。 |

前三种在 `route_citation` 引用对应原件 ID，并纳入该项的 `citations`。设备引用填写 `case_id`。合写多个已采样用例时，分别给出事件，如 `"route_citation":{"c1":"event1","c2":"event2"}`。同一建议涉及入口和推断的内部分支时，明确写出各自的依据；需要分别强调时拆成两项观察。

`pc_sampled` 的引用组成如下。所有路径均有原件收据，`image` 分别指向采样镜像和反汇编使用的 ELF，两者的 SHA256 必须相同。JSON 使用指向 PC 字段的 Pointer 和原值，文本使用行号及含 `PC=0x…`、`pc start: …, current: …` 等标记的原文。若采样已给出 ELF 相对地址，可省略 `load_base`。下例的观察或建议引用 `["sample","base","insn"]`。脚本核对采到的 PC 等于镜像基址加反汇编地址。

```json
{
  "sample": {"kind":"device_pc","case_id":"c1","path":"/run/trace.json","pointer":"/events/0/pc","value":"0x1120","image":"/run/dump.o","instruction":"insn","load_base":"base"},
  "base": {"kind":"load_base","path":"/run/pc_start_addr.txt","line":1,"text":"0x1000"},
  "insn": {"kind":"instruction","image":"/run/device.elf","path":"/run/device.asm","line":9,"text":"120:  abcd  VF X1, #20"}
}
```

## 已验证故障根因

若本轮调试已有对照验证，由分析或实施 Agent 在本轮 context 的 `per_tool["compiler-report"].verified_fault_audits` 数组中登记原始审计的 `{path, sha256}`。把每个已确认根因写入专项的 `verified_root_causes`。`audit_citation` 指向审计结论的行或 JSON Pointer，`control_citation` 指向支持结论的对照结果。两者均列入 `citations` 并按原件校验。

```json
{"symptom":"记录故障阶段和症状","cause":"经对照确认的原因","fix":"实际采用的修复",
 "verification":"描述改变了哪个因素以及修复前后的结果","audit_citation":"audit_conclusion",
 "control_citation":"probe_result","citations":["audit_conclusion","probe_result"]}
```

没有已验证根因时可省略这两项。尚待验证的假设写入 `limitations` 或待验证建议。专项与母报告均检查已登记审计是否交付，并展示根因、修复、对照和可点击的原件。专项生成后新增审计时，用更新后的 context 重新渲染专项并汇总。兼容 v2 归档；重新展示旧 `sampled` 时标注“位置粒度未注明”。
