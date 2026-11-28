# 内置执行框架

本目录是 `model-recommend-infer-optimize` 自带的执行框架集合，按输入格式二分：

- **GE_SESSION_DEMO**：推荐场景 GE 图模式在线推理框架，**只服务 onnx 输入路径**；
- **delegate_deploy_demo**：pytorch 模型 GE 部署路径执行框架（torch_delegate 转 epair → C++ 推理验证），**只服务 pytorch 输入路径**。

代码与文档在本插件内维护并随插件提交，**工作流不引用任何外部链接**。

## 目录

| 路径 | 内容 |
| --- | --- |
| `GE_SESSION_DEMO/` | 框架本体：`prepare.sh` / `compile.sh` / `run.sh` / `test.sh` 入口、`src/` C++ 运行层、`tools/` Python 工具链、`models/M001_sample` 样例 |
| `delegate_deploy_demo/` | 框架本体：`templates/`（`main.cpp` / `run.sh` / `CMakeLists.txt` / `implmode.ini`）+ `compile.sh` + `tools/` 转换流水线与验证工具链（9 脚本），详见其 `README.md` |
| `推荐推理GE方案部署指南.md` | 方案总述、图模式接入、精度验证与基准测试方法 |
| `LICENSE` / `NOTICE` | Apache License 2.0（版权归 Huawei Technologies Co., Ltd.） |

## 使用方式

安装时（`bash init.sh <level> <tool>`）自动复制到工程根（GE_SESSION_DEMO 与 delegate_deploy_demo 各一份），也可手工复制：

```bash
# onnx 路径
cp -r <插件目录>/framework/GE_SESSION_DEMO <工程根>/GE_SESSION_DEMO
cd <工程根>/GE_SESSION_DEMO && bash compile.sh   # 产出 ./GEsession_test_acl

# pytorch 部署路径（前置：CANN ≥ 9.2.0 + torch_delegate + torch/torch_npu）
cp -r <插件目录>/framework/delegate_deploy_demo <工程根>/delegate_deploy_demo
cd <工程根>/delegate_deploy_demo && bash compile.sh   # 产出 templates/build/epair_cpp_demo
```

框架必须位于工程根，与 `docs/`、`data/`、`prof/`、`ops/`、`tmp/` 同级。

## 维护约定

- **唯一真源在本目录**：框架代码在此维护、随插件提交；工程内的是安装副本，不得在工程内修改框架。
- **对 Agent 只读**：不得修改框架的任何文件，包括 `run.sh`、`test.sh`、`compile.sh`、`src/`、`templates/`、`tools/`、配置及其他源码/脚本，也不得向源码目录新增文件。**驱动方式仅限脚本传入参数与环境变量**，不得编辑脚本本身。图融合 pass、算子接入等自定义优化一律以**独立交付件**实现（Pass `.so` → `custom_fusion_passes/`、插件 `.so`、算子 `.run`）；pt2 层优化以图手术等价改写实施（见部署流程门禁）；确需框架变更时记录为「框架需求移交」，由用户本人确认后由维护者处理。
- **不得改写**：框架既有运行逻辑与脚本入口（会破坏跨模型可比性）。
- **运行期产物**：`models/M<id>/{output,report,.cache,sweep}`（GE_SESSION_DEMO）与 `build/`、`profiling_output/`、`dump_graph/`（delegate_deploy_demo）由框架写入，不入库、不跨版本保留。
