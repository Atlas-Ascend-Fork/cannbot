# 生成与接收编译报告

执行阶段使用支持 agent-report 的设备编译器，在真正的 bisheng、clang 设备编译命令上增加 `-agent-report=/abs/run/<kernel>.jsonl`。每个目标使用独立的可写路径，保留构建日志或 compile database、对应设备对象和源文件。

## 加在哪个目标上

选项必须落在产生设备对象的那个编译命令上，不要加在 host target 或全局 `CXX_FLAGS`。

- CMake 工程：给对应的 device object target 追加编译选项。

```cmake
set_property(TARGET <device_object_target> APPEND PROPERTY
             COMPILE_OPTIONS "-agent-report=/abs/run/<kernel>.jsonl")
```

- 支持透传编译选项的工程（如 TTK 的 `--compile-opts`）：把 `agent-report=/abs/run/<kernel>.jsonl` 加进已有选项串。

无论哪种方式，构建日志或 compile database 里最终出现的设备编译命令必须是 `-agent-report=<路径>` 或 `-agent-report <路径>`。证据校验按这两种形态匹配；命令里只有不带前导 `-` 的写法时，会被判成"未带报告选项"，专项报告中的 `device_command` 引用随之失败。

来源资料没有给出支持该选项的最低编译器版本。以实际编译器是否接受为准；报告首行的 `version` 决定该版本是否被接受，出现 `unsupported agent-report header/version` 表示版本不在支持范围，此时仍保留可读记录供人工检查。

## 产物

每个目标生成基文件与 cube、vec 兄弟文件。测试与示例使用 `<kernel>-cube.jsonl`、`<kernel>-vec.jsonl` 这一命名惯例，实际文件名以构建产物为准。基文件可能只有 header；覆盖范围以各文件实际数据为准。

编译结束后先确认文件存在，再进入查询：

```bash
ls -l /abs/run/<kernel>*.jsonl
python "$TOOL_DIR/scripts/report_query.py" index /abs/run/<kernel>-vec.jsonl --context "$TASK_CONTEXT"
```

`index` 返回 `records=0` 且没有 issue，表示只有文件头，属于空覆盖，不是解析失败。

## 任务 context

准备、查询、汇总使用同一任务 context，例如：

```json
{"user_requested_tools":["compiler-report"],"tools":["compiler-report"],"compiler_reports":["/abs/run/kernel-vec.jsonl"]}
```

`user_requested_tools` 不能省：它决定 `compiler-report` 对本次任务是否启用，缺了会让查询以退出码 2 拒绝且不输出 JSON。`report_contract.py --prepare` 只选 `compiler-report` 时可正常返回绑定（不依赖设备），但绑定不含 `user_requested_tools`，不能当任务 context 用；直接手写这个文件即可，见 [TOOL.md](../TOOL.md) 的离线最小用法。

多工具可用 `per_tool["compiler-report"]` 单独传入材料。缺报告时仍可分析设备编译器的报错与源码、已有 IR、反汇编或两版文本；工程配置和链接故障交回构建阶段。
