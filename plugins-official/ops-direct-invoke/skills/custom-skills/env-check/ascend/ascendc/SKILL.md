---
name: ops-direct-invoke-env-check
description: 为需求对齐提供 conda/Python 与 CANN 候选，检查用户选定的开发环境并记录授权与证据；按环境组合复用有效记录。
---

# Ascend / AscendC 环境检查

按本技能的 `references/environment-policy.md` 选择和复用环境。首次检查或缓存缺项时执行相应项目；结果及原始日志放在 `.cannbot/环境检查/`，按 `references/环境信息.md` 记录真实结论。

| 检查项 | 方法与通过依据 |
|--------|----------------|
| NPU | 执行 `ls /dev/davinci*`、`npu-smi info` 与所用 torch_npu 设备信息；记录实际型号、当前空闲设备 ID、显存占用进程及状态。若容器内设备直通存在间歇消失/恢复，如实标为「间歇可用」并记时间线，禁止把一次静态可见写成全程稳定；每轮上板前须重新自检 `ls /dev/davinci*` 与 `npu-smi info`，以当次空闲设备为准 |
| CANN/编译器 | 已生效的 `ASCEND_HOME_PATH`、CANN 版本、bisheng/g++ 路径；核对当前 checkout 的要求与所选 SoC 映射 |
| Python/依赖 | 记录 Python 环境和版本、torch/torch_npu 的版本与导入；校验新建或复用 venv 位于持久目录（避免落在容器重启即清空的 `/tmp` 临时区），扫描脚本/README 避免硬编码失效临时路径并记录重建命令；核对当前 pyproject/uv.lock/requirements 和示例依赖，不能盲目升级或重装 |
| 构建工具 | CMake、build/setuptools/wheel；直调示例要求 CMake ≥ 3.16，保留其新 CMake 链接兼容设置 |
| 仓库资产 | 记录候选源码目录、任务目录、已有 pytest/评测入口与算子文档线索；不把一次快照当作以后永久现状 |
| Blaze 源码依赖 | Blaze 路线能力调查依赖 ops-tensor 源码；检查依赖目录或缓存中是否可用，缺失时报告准备项，不在检查中静默拉取 |

仓库专用依赖按已选 `ops-direct-invoke-repo-guide` 和工程检查。
