# Ascend Mega Kernel Orchestrator

Ascend Mega Kernel Orchestrator 是面向昇腾 NPU 的融合算子开发编排器。当前版本提供算子生成流程，涵盖规格分析、方案设计、实现和独立验收。输入可以是数学公式、参考实现或已有工程。当前开发语言为 CANNBot DSL，协调者（Coordinator）通过宿主的原生子代理安排工作。

如果你正在评审方案，可以只要求设计说明和交互图，查看不同输入如何选择计算模板、搬运与计算怎样重叠。如果需要完整实现，插件还会组织编码、设备调试和独立复测。

## 交付内容

默认情况下，每个算子使用独立目录。阅读方案时先打开 `DESIGN.html`，复现算子时从 `kernel/` 中的运行说明开始。

```text
ops/<算子名>/
├── docs/
│   ├── SPEC.md           数学定义、接口、精度与验收要求
│   ├── DESIGN.md         算法、数据流、设计依据与性能估算
│   ├── DESIGN.html       交互式计算图和执行泳道
│   ├── REPORT.md         实测结果、复现步骤与已知限制
│   └── assets/           执行计划及图表附件
├── kernel/               可独立运行的工程
├── work/                 实验、开发记录与独立验收证据
└── audit/<运行ID>/       使用 /audit 时自动生成的本地复盘记录
```

文档和运行工程可单独从工作记录中取出。请保留与本次报告对应的验收记录和原始证据，以便复核。

## 开发流程与角色分工

[昇腾融合算子开发指南](AGENTS.md)介绍协调者如何转交需求和实验原件、分配任务和恢复会话。技术选择由设计工程师负责。设计技能提供决策树、推导方法和案例，设计工程师根据性能差距决定展开、排除和回溯哪些分支。先用工作量、算力、带宽与依赖估算性能边界，再按实际分块使用成本模型和泳道查询分析瓶颈。正式方案确定后从同一份计划生成交互图。

只有未决因素可能改变选择时才安排有针对性的实验。独立实验可以并行，结果随到随交。默认实验完成即返回。完整实现须有设计工程师的明确授权。实现偏离设计或设备表现与预期不符时，先核对实际配置和证据，再由设计工程师确定需要重新评估的范围。

| 角色 | 注册名 | 专业职责 |
| --- | --- | --- |
| [算子规格工程师](agents/mega-kernel-specifier.md) | `mega-kernel-specifier` | 明确接口、状态语义、可信参考与验收标准 |
| [算子设计工程师](agents/mega-kernel-designer.md) | `mega-kernel-designer` | 选择算法、分块和流水方案，评估实测结果 |
| [算子开发工程师](agents/mega-kernel-developer.md) | `mega-kernel-developer` | 验证假设、实现算子、编译并自测 |
| [独立验证工程师](agents/mega-kernel-validator.md) | `mega-kernel-validator` | 独立核验实现版本、设备执行、正确性与性能 |

开发时按需查阅[协作与验收规范](workflows/orchestration.md)、[工程交付规范](workflows/delivery.md)和 [CANNBot DSL 工程规范](workflows/languages/cannbot-dsl.md)。通用格式见[文档和工作记录模板](templates/)。

## 如何测量性能

方案比较和独立验收都采用目标内核在 NPU 上的执行时间，排除编译、主机调度与主机同步开销。常规测量无需采集流水图。

若需要验证双缓冲是否掩盖了搬运，设计工程师可提出定向实验。开发工程师使用 `ops-profiling` 采集一次代表性调用，分析计算与搬运实际重叠的区间。实测轨迹保存在工作记录中，`DESIGN.html` 展示设计计划。独立验收仍在完整交付版本上重新计时。详见[真机计时与流水分析](workflows/profiling.md)。

## 安装到 OpenCode

准备 Node.js 20+、Git 和支持自定义子代理的 OpenCode。离线设计与校验需要 Python 3.9+ 和 PyYAML，无需 NPU。完整开发还需要 CANNBot DSL、CANN 及可用的昇腾设备。

插件自带[融合算子设计](skills/ascend-mega-kernel-design/SKILL.md)和[执行计划与泳道图](skills/kernel-swimlane/SKILL.md)两项技能。环境检查、CANNBot DSL 开发和性能分析分别复用社区的 `cannbot-dsl-env-check`、`cannbot-dsl-best-practice` 和 `ops-profiling`。

在 cannbot 仓库根目录执行以下命令。安装器默认获取社区技能。使用已有的 cannbot-skills 仓库时，可在安装命令末尾追加 `--skills /path/to/cannbot-skills`。

```bash
plugin="$PWD/plugins-community/ascend-mega-kernel-orchestrator"
project="$(mktemp -d)"
"$plugin/init.sh" project opencode "$project"
cd "$project"
opencode
```

源码安装会合并项目指令、注册四个角色，并将技能链接到项目。请保留插件源码和链接指向的社区技能目录。在 OpenCode 2.4.5 中，重装后已有服务可能仍使用旧的角色说明。可用 `opencode --standalone debug agents` 核对新进程加载的四个角色。安装器将规范和模板随插件资源安装，角色按名称加载技能。

### 检查设计工具

安装器通过已安装的设计技能离线检查 `vector`、`physical`、`vf_stream` 三项能力，报告缺失、版本不符或平台不兼容等原因。仅检查技能管理的模型缓存和当前解释器。默认使用 `python3`。如需复用已有 OpModel 环境，请用 `CANNBOT_PYTHON` 指定该环境的 Python 路径。实际执行与安装时的解释器、用户或主目录发生变化后，在项目根目录重新检查。

```bash
"${CANNBOT_PYTHON:-python3}" -B .agents/skills/ascend-mega-kernel-design/scripts/estimate.py --offline doctor
```

允许联网准备依赖时，给上面的安装命令设置环境变量 `CANNBOT_MEGA_KERNEL_PREPARE=1`。技能会尝试将缺失且兼容的工具准备到用户缓存，安装器随后再次离线检查。离线环境或明确禁止获取依赖时不会尝试下载。平台不兼容时使用匹配的运行环境，不替换系统 glibc。可选模型缺失时仍可依据硬件规格分析，在设计中注明缺少依据的指令或通路。

在 OpenCode 2.4.5 中，可用下面的命令列出当前项目可发现的技能。请确认设计、泳道、环境、编程和性能分析五项技能都来自预期的安装版本。若新服务第一次返回空列表，稍候在同一服务中重试。每次使用 `--standalone` 都会启动新服务，无法复用前一次的加载结果。

```bash
opencode api skill.list -H "x-opencode-directory:$PWD" | python3 -c 'import json, sys; print(*(s["id"] for s in json.load(sys.stdin)["data"]), sep="\n")'
```

### 用 /audit 记录一次生成

在 Linux 或 WSL 安装到 OpenCode 2 后，照常启动 OpenCode。普通请求不采集会话。需要复盘时，在请求开头输入 `/audit` 和任务，例如

```text
/audit 请使用 CANNBot DSL 开发 fused_add_mul，完成设计、实现和独立验证。
```

也可把同一段文本直接交给 `opencode run`。审计只覆盖这次用户请求及其引发的子代理工作，下一条用户消息默认不记录。需要追踪另一轮时，再使用 `/audit`。每轮使用独立的原生消息 ID，不要求填写算子路径、会话 ID 或运行编号。

打开 `ops/<算子名>/audit/<运行ID>/REVIEW.md` 查看委派、工具统计、设计修订和交接时间线。监听器在执行间隙和退出时自动更新。子代理仍在执行时，先前的记录可能继续更新。查看 `coverage.json` 确认范围。只有在程序确认本次写入了算子工程的进度或规格、设计文档后才会建立归档。纯咨询、无法唯一确认工程、宿主未加载监听器或已有同名命令时，不保证产生归档。

| 文件 | 内容 |
| --- | --- |
| `manifest.json` | 宿主、技能版本、任务范围、会话索引与摘要 |
| `events.jsonl` | 现场事件、结构化委派和实际观测到的文件变化 |
| `sessions/*.jsonl` | 本次可获得的公开消息、工具输入和返回 |
| `snapshots/` | 按内容摘要去重的设计、计划、交接记录和候选文件 |
| `coverage.json` | 会话覆盖、缺口、截断、归属冲突和跳过的快照 |

`complete` 表示已对账的可观测范围内没有已知缺口，`partial` 表示有缺口，`unknown` 表示未收尾或证据不足。宿主已删除、压缩或截断的内容、外部未登记的操作与两次观察之间被覆盖的版本可能无法恢复。记录不替代独立验收。

如果异常中止后已有归档，确认宿主退出后可在原项目根目录按原始请求补录。将变量替换为已有算子路径和运行目录名。

```bash
python3 -B .cannbot/plugins/ascend-mega-kernel-orchestrator/scripts/audit.py reconcile \
  --operator "$operator" --run "$run_id"
```

异常中止后自动恢复和手动补录都只读取原请求的历史，保留当时记录的文件快照。自动恢复无法确认中止时的文件状态，会在覆盖报告中标记 `snapshot_gap`。退出码 0 表示可观测范围完整，3 表示存在缺口或无法确认，1 表示补录失败。若无绑定或原始证据已丢失，请保留已知缺口。

**仅在可信项目使用。** 会话排除隐藏推理并尽力遮蔽常见凭据。文件快照保留原始字节，跳过链接、常见密钥文件及超过 32 MiB 的单文件。审计和项目内绑定状态目录使用私有权限并设置 Git 忽略规则，仍可能含有敏感信息。请勿上传或随算子打包。按需清理本地历史。

### 升级已有项目

首个社区版本的插件 ID 为 `ascend-mega-kernel-orchestrator`。旧开发版本使用过 `ascend-mega-kernel-harness` 和 `ascend-mega-kernel-generator`。安装器按 ID 识别插件。建议在空项目安装新版，再复制原 `ops/`（含历史验收、审计记录）和用户文件。保留旧项目作为备份，不要复制旧插件的注册信息。

需要原地升级 OpenCode 项目时，先结束旧会话，在项目外备份工程，再按以下步骤操作。正式安装发现旧注册记录或旧指令区块时，会在写入项目前停止，避免覆盖同名角色。安装预览不执行这项检查。

1. 将下文的 `OLD_ID` 替换为项目实际使用的旧插件 ID。从 `AGENTS.md` 中移出 `<!-- cannbot:OLD_ID:start -->` 到 `<!-- cannbot:OLD_ID:end -->` 整段，保留其他指令。只移除 `.opencode/cannbot-plugin.json` 中 `plugins` 数组里 `plugin` 等于旧 ID 的记录。
2. 将 `.cannbot/plugins/OLD_ID/` 移到备份中。先保存对四个同名角色和五项技能的本地修改，重装会更新这些文件。保留 `.cannbot/mega-kernel-audit/` 和 `.opencode/plugins/ascend-mega-kernel-audit.ts`，安装器会核对原监听器的摘要。不要删除算子目录或审计历史。
3. 按上文安装命令将 `project` 指向原项目，重新安装并重启 OpenCode。确认只有一份新插件指令和一条新注册记录，`/audit` 使用新插件目录。若安装器提示监听器已被修改，先比对备份再手工合并。核对自定义内容后再恢复工作。

## 小型生成试验

在安装了插件的项目中启动 OpenCode，输入以下请求。设备环境不完整时，也可以只要求设计评审。

> 使用 ascend-mega-kernel-orchestrator 在当前项目的 ops/fused_add_mul 中实现融合算子 `out = (x + y) * z`。三个输入均为长度 4096 的连续 float32 向量，取值在 [-4, 4]。按 float32 先加再乘，返回同设备的新张量，保持输入不变。使用 CANNBot DSL 在昇腾设备上执行，热调用只下发一次融合 Kernel。请独立验证精度（atol 和 rtol 均为 1e-6）与实际下发次数，仅测量目标 Kernel 的设备执行时间，并交付可运行工程、设计说明、泳道图和实测报告。缺少设备证据时请标明未验证项。

检查 `ops/fused_add_mul/docs/` 中的规格、设计、交互图和报告。审阅实现及其依赖后，将 `kernel/` 单独复制到空目录，运行 `./run.sh`。对照独立参考核验结果，结合设备记录确认实际执行路径和下发次数。

## 安装回归

在 cannbot 仓库根目录初始化社区技能子模块并运行安装回归。若复用本地技能仓库，可跳过初始化并通过环境变量 `CANNBOT_SKILLS_PATH` 指定其路径。

```bash
git submodule update --init --recursive -- vendor/cannbot-skills
node --test script/test/ascend-mega-kernel-orchestrator-install.test.js
```

回归覆盖源码与打包安装、重复安装、角色注册、技能调用和多模板页面导出。实际算子生成与设备验收需要另行验证。

插件采用 [CANN Open Software License Agreement 2.0](LICENSE)，外部技能依其所属仓库许可。
