# ops-registry-invoke

CANNBot 的算子开发插件。你给出一条算子需求，它自动完成需求分析、方案设计、代码
实现、测试验证与文档编写，交付一个可编译安装、在框架中以标准算子形式调用的完整
工程。

## 它能做什么

面向昇腾（Ascend）平台与麒麟（Kirin）端侧平台的算子工程师：

- **从一句话到完整交付。** 输入算子名称与功能描述，得到算子源码工程、配套测试
  与说明文档。
- **全程自动，关键处确认。** 分析、设计、编码、测试逐阶段推进，需要你拍板的
  地方会明确提示；测试全部通过才算交付。
- **自动适配硬件。** 昇腾平台支持 Ascend 910B 及之后的处理器，自动识别当前
  机器型号并选择对应的开发流程。
- **支持 Kirin 端侧平台开发。** 本插件支持 Kirin9030 等端侧芯片入图算子开发；
  需求提到 kirin/麒麟/端侧/鸿蒙时自动进入 kirin 平台分支。
- **支持 CANNBot-DSL 算子开发。** 在需求中明确指定 CANNBot-DSL 即可启用。
  插件使用 DSL 编写设备侧 Kernel，通过 OpKit 生成 ACLNN 直调接口，自动完成
  编译、安装和测试，交付源码、`.run` 安装包和测试记录。该流程面向 Ascend 950
  及后续平台，具体机型支持情况以环境预检结果为准。
  在登记实现分支前，工作流按[设计验收规则](skills/ops-registry-invoke/references/dsl-api-review.md)
  核对 API 和资源预算。只有影响选型的能力缺少证据时，才在目标设备上做最小验证。

## 安装

前置条件：

- Node.js 22.20 及以上（`skills` CLI 要求，需要 npx 命令）
- Git
- 已安装 CANN 环境（昇腾平台需要 `asys` 命令可用；麒麟平台需要具备
  atc→omc 与 camodel sim 直调能力的 CANN 包，以及经 hdc 连接的鸿蒙设备）
- 使用 CANNBot-DSL 开发时，需安装版本一致的 `cannbotdsl` 和 `opkit`。
  OpKit 随 CANN Toolkit 提供。
- 一个受支持的 AI 编程工具：Claude Code、Codex、OpenCode 或 Pi

在你的工程目录执行，按提示选择你使用的工具：

```bash
npx skills add https://gitcode.com/cann/cannbot.git --skill ops-registry-invoke
```

这条命令只安装本插件入口；首次使用时会自动检测并补齐 `skills.json` 中声明的依赖
Skills（需要联网，执行前会征求你的同意）。若开发麒麟（Kirin）平台算子，首次使用
或进入麒麟工作流时还会按需联动安装 `ops-direct-invoke` 插件（支持 Claude Code、
Codex、OpenCode，暂不支持 Pi；项目中已独立安装时自动复用不覆写）。之后随时可以
更新到最新版本：

```bash
npx skills update
```

若项目已安装联动插件（`ops-direct-invoke`），可在对话中要求刷新依赖，或在项目
根目录执行下方命令（未安装过会自动跳过；Claude Code 若按复制模式安装，请将
`.agents/skills` 替换为 `.claude/skills`）：

```bash
node .agents/skills/ops-registry-invoke/scripts/bootstrap_plugins.mjs update --agent <agent-id>
```

## 使用

1. 在装好的目录启动你的 AI 编程工具。
2. 说出算子需求，并点名使用本插件，例如："使用 ops-registry-invoke：开发算子
   AddExample：两个 float16 类型的 8×2048 张量逐元素相加，输出同形状同类型。"
3. 插件先与你确认两件事：成果放在哪个目录（默认在当前目录下新建）、用哪个工具
   执行（一般直接确认默认值即可）。
4. 之后自动开工。进度随时可查，需要决策时会来问你；全部测试通过后结束。

完成后在工作目录可以找到：算子源码工程、全部测试用例及其通过记录、算子说明
文档。

## 快速体验

安装后，把下面任意一段话直接发给你的 AI 编程工具。

**AscendC 算子开发**

> 使用 ops-registry-invoke：在当前机器上开发算子 AddExample——两个 float16
> 类型的 8×2048 张量逐元素相加，输出同形状同类型；要求测试全部通过，并提供能在
> PyTorch 中调用的用法。

**CANNBot-DSL 算子开发**

> 使用 ops-registry-invoke，在 Ascend 950 上用 CANNBot-DSL 开发 MyAdd 算子，
> 实现两个同形状张量逐元素相加，支持 float16 和 float32，完成 ACLNN 直调和精度验证。

首次运行会先自动补齐组件（需要联网与你的确认），随后开始开发。整个过程可以
旁观，也可以随时介入；结束后在工作目录查看交付的算子工程与文档。
