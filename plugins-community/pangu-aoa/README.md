# openPangu-aoa

**openPangu-aoa = openPangu + AOA（Ascend Optimization Agent）**，是 openPangu 模型亲和的 AscendC 算子生成与调优插件。安装器中的插件标识仍为 `pangu-aoa`。

插件包含两个技能：执行侧 `ascendc-op-develop` 与训练侧 `pangu-rsi`。单算子策略卡 RSI 控制器位于 `pangu-rsi/references/strategy-loop/`。

## 分发范围

本插件只分发核心框架；知识、示例与配套数据不随插件分发。

| 内容 | 状态 | 说明 |
| --- | --- | --- |
| 插件清单、安装入口与说明 | 包含 | `plugin.json`、`plugin-sources.json`、`init.sh`、README、quickstart、AGENTS |
| `ascendc-op-develop` 技能入口与核心脚本 | 包含 | 算子分析、PMU 诊断、流水/同步检查、结果绑定、设备检查等脚本 |
| `pangu-rsi` 技能入口 | 包含 | 训练方法入口与公共边界 |
| 策略卡 RSI 控制器 | 包含 | `pangu-rsi/references/strategy-loop/` 的状态机、脚本与模板 |
| 知识正文与策略卡 | 不含 | 需由知识内容包提供 |
| 示例、契约探针与测试夹具 | 不含 | 需由示例内容包提供 |
| 工作流 references | 不含 | 除策略 RSI 控制器外的分析/优化文档需由内容包提供 |
| 成本模型脚本与数据 | 不含 | 成本模型运行时代码、profiles 与配套脚本需由内容包提供 |
| 敏感配置 | 不分发 | 凭据与内网配置不入库 |

核心脚本可独立安装和执行；未提供知识内容包时，知识检索返回空结果。

## 技能

| Skill | 用途 |
| --- | --- |
| `ascendc-op-develop` | 开发、验证、调试和优化原生 AscendC 算子，包括 Cube–Vector 融合 |
| `pangu-rsi` | 以 Pangu 为学生的 RSI 训练闭环；单算子策略卡 RSI 见 [控制器说明](skills/pangu-rsi/references/strategy-loop/README.md) |

## 安装

### npm 统一安装器

```bash
cd /path/to/your/ascendc-project
npx @cannbot-plugin/cannbot@latest install pangu-aoa --tool claude --target .
```

`--tool` 支持 `opencode` / `codex` / `claude` / `trae` / `dsh` / `codearts`。

### 源码 init.sh

```bash
git clone --recurse-submodules --shallow-submodules https://gitcode.com/cann/cannbot.git
cd cannbot/plugins-community/pangu-aoa
bash init.sh project claude /path/to/your/ascendc-project
```

技能自包含在插件 `skills/` 目录；`plugin-sources.json` 不引入共享技能。

## 使用

直接交付算子：

```text
使用 ascendc-op-develop 分析当前 AscendC 算子：先建立正确基线和配对计时，再定位主瓶颈并给出可验证的优化实验。
```

训练 / 策略卡 RSI：

```text
使用 pangu-rsi 为当前算子规划一轮策略卡 RSI：先查公共策略卡，再冻结英文卡并在盘古父版上做同父版预验。
```

## 目录

```text
pangu-aoa/
├── .claude-plugin/plugin.json
├── .codex-plugin/plugin.json
├── AGENTS.md
├── README.md
├── quickstart.md
├── init.sh
├── plugin-sources.json
├── LICENSE
├── tests/check_links.mjs
└── skills/
    ├── ascendc-op-develop/
    │   ├── SKILL.md
    │   └── scripts/
    └── pangu-rsi/
        ├── SKILL.md
        └── references/strategy-loop/
```

## 校验

```bash
# 文件与锚点检查应返回 {"checked":N,"missing":0}
node tests/check_links.mjs

# 安装后查看技能
ls .claude/skills | grep -E 'ascendc-op-develop|pangu-rsi'
```

安装知识内容包后，可用 `node .claude/skills/ascendc-op-develop/scripts/query.mjs "DataCopyPad"` 检索知识。

## 来源与同步

核心技能来自 [aoa_train](https://gitcode.com/xiaoleixin/aoa_train)。上游若继续演进，建议按技能目录同步，并在同步后重新运行链接检查与安装测试；未随插件分发的知识、示例、策略语料与成本模型数据不要直接拷入插件而不恢复引用。

## 许可证

本插件随 CANNBot 仓库使用 CANN Open Software License Agreement Version 2.0，见 [LICENSE](LICENSE)。
