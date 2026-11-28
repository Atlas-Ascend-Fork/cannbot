# pytorch 模型 GE 部署执行框架（delegate_deploy_demo）

本目录是 `model-recommend-infer-optimize` 自带的 **pytorch 模型 GE 部署路径执行框架**：承接 `model.pt2` 经 torch_delegate 转换为 `.epair` 后的 C++ 加载、编译与 NPU 推理执行，配套转换流水线与验证工具链。只服务 pytorch 输入路径；onnx 输入路径使用 `GE_SESSION_DEMO`。代码与文档在本插件内维护并随插件提交，工作流不引用任何外部链接。

## 目录

| 路径 | 内容 |
| --- | --- |
| `templates/` | 框架本体：`main.cpp`（EpairModelLoader 加载/编译/执行入口）、`CMakeLists.txt`、`run.sh`（一键构建+运行）、`implmode.ini`（op precision mode 配置） |
| `tools/` | 转换流水线与验证工具链（9 个脚本，见下表） |

编译产出 `templates/build/epair_cpp_demo`。

## 环境要求

- CANN Toolkit（先 `source set_env.sh`，`ASCEND_HOME_PATH` 非空）
- torch_delegate：`TORCH_DELEGATE_ROOT=$(torch-delegate-config --cmake-prefix)`，`$TORCH_DELEGATE_ROOT/lib/libtorch_delegate_backend.so` 存在
- `autofuse` 现场编译融合算子需 `which bisheng ccec` 可用
- Python 侧 `torch` + `torch_npu`（pytorch 路径对拍与 benchmark 需要）

## 使用方式

安装时（`bash init.sh <level> <tool>`）自动复制到工程根的 `delegate_deploy_demo/`，也可手工复制：

```bash
cp -r <插件目录>/framework/delegate_deploy_demo <工程根>/delegate_deploy_demo
cd <工程根>/delegate_deploy_demo && bash compile.sh   # 产出 templates/build/epair_cpp_demo
# 运行（compile.sh 只构建；run.sh 会先构建再运行，二选一即可）
cd templates && ./run.sh ../model.epair --device 0 --profiling
```

框架目录与工程内副本必须位于工程根，与 `docs/`、`data/`、`prof/` 同级。常用参数（`run.sh`）：

| 参数 | 说明 |
| --- | --- |
| `--device N` | NPU 卡号（默认 0） |
| `--input_dir FILE` | 真实输入二进制单文件包（`export_inputs_bin.py` 导出）；data-dependent 动态 shape 模型必须用，不指定则固定种子随机输入 |
| `--autofuse` | 开启 GE 自动融合；**开启后必须重新做 GE 输出与 pt2 eager 数值对拍**，通过才可作为有效基线 |
| `--profiling` | 采集并在结束后自动 `msprof --export=on` 解析 |
| `--dump_graph [DIR]` | 导出 GE 图（dump 文件固定落进程工作目录，脚本会 cd 到目标目录运行） |

## tools/ 工具链

按流水线阶段分组（路径相对本目录 `tools/`）：

| 阶段 | 脚本 | 用途 |
| --- | --- | --- |
| 转换流水线 | `normalize_pt2.py` | 图规范化：删 guard / 修 dtype |
| | `diagnose_missing_converter.py` | 预检：缺失/STUB converter + 守卫链 |
| | `convert_pt2_to_epair.py` | torch_delegate 转换（核心步骤） |
| | `patch_epair_trim.py` | epair 产物裁剪 |
| | `compare_pt2_parity.py` | pt2 层图改写前后逐位对拍 |
| 推理准备 | `extract_specs.py` | 从 pt2 提取输入规格（生成 kInputSpecs） |
| | `export_inputs_bin.py` | 真实输入包导出为单文件二进制 |
| 验证与调优 | `compare_ge_eager.py` | GE 输出与 pt2 eager 对拍（精度门禁） |
| | `agg_prof.py` | profiling 结果聚合分析 |

转换流水线顺序：`normalize_pt2` → `diagnose_missing_converter` →（可选图手术，见 `model-recommend-delegate-graph-surgery` skill）→ `convert_pt2_to_epair` → `patch_epair_trim` → `extract_specs` / `export_inputs_bin` → 运行 → `compare_ge_eager` 对拍。

## 维护约定

- **唯一真源在本目录**：框架代码在此维护、随插件提交；工程内的是安装副本，不得在工程内修改框架。
- **对 Agent 只读**：不得修改本目录任何文件，包括 `run.sh`、`main.cpp`、`tools/`、配置及其他源码/脚本。驱动方式仅限脚本传入参数与环境变量；需要框架侧能力时记录为「框架需求移交」，由用户本人确认后由维护者处理。图手术类优化一律在 pt2 层实施（见 `model-recommend-delegate-graph-surgery` skill），不改框架。
- **不得改写**：框架既有运行逻辑与脚本入口（会破坏跨模型可比性）。
- **CANN 版本变更后须清空 `templates/build/` 重新 cmake**：CMakeCache 会缓存旧 CANN 库路径，新旧版本库混链引发链接失败。
- **运行期产物**：`build/`、`profiling_output/`、`dump_graph/` 由脚本写入，不入库、不跨版本保留。
