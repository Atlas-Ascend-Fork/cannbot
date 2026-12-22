# DSL 交付模式

新任务仅使用 `ascend/cannbot-dsl/op-dev.yaml`。PM 按需求 Skill 完成交付模式问卷，再复制模板为本轮引用图，保持主链与并发配置，在副本中填写：

```yaml
delivery:
  mode: quick        # quick / complete
  performance: false
  # review: true     # 可选；省略时 quick=false、complete=true
  # documentation: true
```

`performance` 与交付模式独立，只有确认多轮寻优、case/目标/预算齐备时设 true。两个交付开关只接受布尔值，明确 false 可裁剪完整交付预设，但需求记录必须有用户依据。所有选择在启动前冻结，恢复不重新组装。

节点、角色、预算和完整依赖声明在 `orchestrations/extensions/cannbot-dsl/delivery.yaml`；组装器按明确选择过滤节点，沿未启用节点回溯依赖，不在脚本中维护另一份角色和预算。

组装器连接主链 design-implementation → local-tuning → 可选 performance-optimize → 按需 delivery-baseline → 可选 delivery-review/delivery-fix → 可选 documentation。Review 与文档均未启用时不生成额外交付节点，快速开发直接使用 impl/DELIVERY.md 或性能优化 HANDOFF.md。基础完整精度、独立验收及已有性能用例的设备测量不受模式开关影响。

## 最终版本交接

开发输出 `impl/DELIVERY.md`；性能优化输出 `perf-optimize/HANDOFF.md`，其选定副本可能不在 impl/，必须消费实际路径。交付基线节点将该交接转成 `delivery/baseline.json`，Review 输出 `delivery/reviewed.json`。文档的输入由组装器明确绑定，未启用 Review 时直接使用 baseline，不能通过“某文件存在”猜测最终版本。

统一 JSON 的输入描述（路径均为实际绝对路径）：

```json
{
  "source_root": "/run/impl/my_op",
  "test_root": "/run/test",
  "import_root": "/run",
  "results_root": "/run/impl/runs/SHA",
  "module": "impl.my_op.my_op",
  "entry": "run",
  "device": "npu:0",
  "status": "validated",
  "limitations": "无",
  "inputs": ["/run/req-specs/spec.yaml", "/run/test/testcase.csv"],
  "evidence": ["/run/impl/DELIVERY.md", "/run/impl/runs/SHA/command.log"]
}
```

示例数组仅示意格式，实际 inputs 必须覆盖规格、最终设计说明、固定 runner、CSV 及实际环境配置；evidence 必须覆盖上游交接、完整设备执行命令与退出码、加载记录、各适用组原始逐例结果以及存在 active performance 时的测量记录。错误匹配器、激活约定及完整运行命令从原交接沿用，不因 manifest 未列专门字段而丢弃。

用本轮固定 `scripts/delivery_version.py --input <描述.json> --output <新版本.json>` 捕获源码、测试、输入和证据哈希；`--manifest <版本.json>` 只读复核。source_root 只指实际生产源码树，test_root 指冻结测试包，results_root 指已归档原始结果。源码和测试树不能包含指向原目录的软链接；缓存与测试输出不纳入源码身份，独立依赖应在交接中列清并纳入 inputs，不能藏在缓存中。工具不运行测试、不判定语义或功能通过，独立验收仍审查实际原始证据。

Review 前保存独立 baseline-source 副本。修改后重新执行完整设备正确性，已有性能用例还要重新测量；启用性能契约时核对最终版本采用条件。无修改且原证据仍有效时可复用。托底只允许在最后一次原生重试的完整功能失败后恢复已验证基线，并明确整改未通过，不把环境阻塞当作托底依据。

文档与交付生成说明、源码/测试/必要产物及证据包，在获准路径从独立副本实际复跑完整正确性。副本不依赖原工作区模块或缓存；性能证据只引用同一最终版本，未开启多轮优化不代表未测量。
