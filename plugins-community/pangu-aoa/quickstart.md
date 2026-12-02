# openPangu-aoa 快速入门

## 概述

`openPangu-aoa` 是 **openPangu + AOA（Ascend Optimization Agent）** 的 AscendC 算子生成与调优插件。安装器中的插件标识仍为 `pangu-aoa`。它提供两个技能：

- `ascendc-op-develop`：直接交付算子，覆盖开发、调试、性能优化与验收。
- `pangu-rsi`：训练侧闭环，覆盖历史引导、前缀回放、策略卡 RSI 与公共 skill 改进。

本插件只分发核心框架：插件清单、两个技能入口、核心脚本和策略卡 RSI 控制器。知识正文、示例、契约探针、工作流 references、成本模型数据和测试夹具不随插件分发；敏感配置与凭据不入库。范围表见 [README.md](README.md#分发范围)。

## 一、前置条件

- 安装器：Node.js >= 20。
- 技能脚本：推荐 Node.js >= 22；策略 RSI 控制器需要 Python 3.11+。
- 编译与实测：任务授权的 CANN Toolkit、Ascend NPU 驱动/固件和可用设备。
- 仅做静态分析时可不接 NPU，但不得声称已获得性能结论。

## 二、安装

### 方式一：npm 统一安装器

```bash
cd /path/to/your/ascendc-project
npx @cannbot-plugin/cannbot@latest install pangu-aoa --tool claude --target .
```

`--tool` 支持 `opencode` / `codex` / `claude` / `trae` / `dsh` / `codearts`。

### 方式二：源码 init.sh

```bash
git clone --recurse-submodules --shallow-submodules https://gitcode.com/cann/cannbot.git
cd cannbot/plugins-community/pangu-aoa
bash init.sh project claude /path/to/your/ascendc-project
```

当前统一安装器仅支持 project 级安装。重复执行幂等。

## 三、安装内容

| 内容 | 来源 | 安装位置 |
| --- | --- | --- |
| `ascendc-op-develop` 入口与核心脚本 | 插件 `skills/` | 工具 Skills 目录（如 `.claude/skills/`、`.agents/skills/`） |
| `pangu-rsi` 入口与策略 RSI 控制器 | 插件 `skills/` | 同上 |
| 插件说明 | `AGENTS.md` | 项目根 `CLAUDE.md` / `AGENTS.md` 的 `cannbot:pangu-aoa` 标记块 |

本插件不含 `knowledge/`、`examples/`、`assets/` 和大部分 `references/`；这些内容需由相应内容包提供。未提供知识内容包时，知识检索返回空结果。

## 四、使用

### 直接交付算子

```text
使用 ascendc-op-develop 为当前算子建立正确基线与配对计时，定位主瓶颈，并给出可验证的优化实验。
```

### 策略卡 RSI 训练

```text
使用 pangu-rsi 为当前算子规划一轮策略卡 RSI：先查公共策略卡，再冻结英文卡并在盘古父版上做同父版预验。
```

单算子状态机与控制器的入口见 `skills/pangu-rsi/references/strategy-loop/README.md`。

## 五、验证安装

```bash
# 链接完整性（在插件目录运行）
node tests/check_links.mjs

# 查看已安装技能
ls .claude/skills | grep -E 'ascendc-op-develop|pangu-rsi'

# 内容包补入后，可检索知识
node .claude/skills/ascendc-op-develop/scripts/query.mjs "DataCopyPad" --limit 3
```

## 六、运行约定

- `ascendc-op-develop` 文档中的 `skill/...` 指任务工作区里的技能副本。执行任务时，把安装后的 `ascendc-op-develop` 目录复制或软链为任务根下的 `skill/`。
- `pangu-rsi` 中的 `<control-plane>` 是控制端工作区占位符，不是插件内目录；未部署控制端时只按方法说明阅读。
- 所有性能结论必须绑定实际源码、加载库、输入身份和同条件配对测量；禁止用 Torch、ATen、ACLNN、CPU 或预存输出替代自定义设备计算。

## 七、更新

```bash
cd cannbot
git pull
bash plugins-community/pangu-aoa/init.sh project claude /path/to/your/ascendc-project
```

或重新执行 npm 安装命令。
