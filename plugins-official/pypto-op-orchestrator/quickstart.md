# PyPTO 算子开发与调优快速入门

## 准备环境

- 安装需要 Git 和 Node.js 20.11+。通过 npm 安装时还需要 npm 和 npx。
- 安装所选客户端并配置好模型服务。下文的 OpenCode 示例使用 1.x。
- Linux 执行机需要 Python 3.10+ 和任务所需的测试依赖。上板需要昇腾 NPU 与配套的驱动、固件、CANN、PyPTO、PyTorch 和 `torch_npu`。[各模式的环境要求](README.md#工作流模式)

默认模式可在 Linux 本地执行，也可从 Linux Bash、Windows PowerShell 或 Windows Git Bash 使用 OpenSSH 连接 Linux 执行机。使用 SSH 时，准备连接目标、远端可写目录、项目环境入口和设备配置。[环境交接](workflows/references/environment-handoff.md)

## 安装与启动

在目标项目目录安装并启动客户端。Linux 本地执行时，在同一个终端激活开发环境。Windows PowerShell 使用对应客户端的 npm 安装命令。

### OpenCode

通过 npm 安装。

```bash
npx @cannbot-plugin/cannbot@latest install pypto-op-orchestrator --tool opencode
```

<details>
<summary>从源码安装</summary>

首次安装时，将 CANNBot 和子模块克隆到 `../cannbot`。已有检出目录时，直接使用其中的 `init.sh`。

```bash
git clone --recurse-submodules --shallow-submodules https://gitcode.com/cann/cannbot.git ../cannbot
bash ../cannbot/plugins-official/pypto-op-orchestrator/init.sh project opencode "$PWD"
```

</details>

在安装菜单中按回车确认默认项，或用方向键切换模式后确认。按 `Ctrl+C` 取消。无交互终端时自动安装默认模式，也可通过 `--mode <模式名>` 指定模式。可选值见[工作流模式](README.md#工作流模式)。

启动 OpenCode。

```bash
opencode
```

### 其他客户端

使用下列客户端时，在安装菜单中按回车确认默认项。

<details>
<summary>Claude Code</summary>

```bash
npx @cannbot-plugin/cannbot@latest install pypto-op-orchestrator --tool claude
```

安装完成后运行 `claude`。Windows Git Bash 用户在 Git Bash 中启动。若 Claude Code 找不到 Git Bash，将 `CLAUDE_CODE_GIT_BASH_PATH` 设为 Git for Windows 的 `bash.exe` 完整路径后再启动。

</details>

<details>
<summary>Codex</summary>

```bash
npx @cannbot-plugin/cannbot@latest install pypto-op-orchestrator --tool codex
```

安装完成后运行 `codex`，按客户端提示确认工作区。

</details>

<details>
<summary>CodeArts</summary>

```bash
git clone --recurse-submodules --shallow-submodules https://gitcode.com/cann/cannbot.git ../cannbot
bash ../cannbot/plugins-official/pypto-op-orchestrator/init.sh project codearts "$PWD"
```

安装完成后运行 `codearts`，或用 CodeArts IDE 打开项目目录并进入智能体对话。

</details>

## 算子开发与调优

### 开发第一个算子

在所选客户端的会话中发送以下需求。

```text
请用 PyPTO 实现 ReLU。

功能为逐元素计算 y = max(x, 0)。
输入为形状 [16, 16384] 的 float32 张量，元素按 -2、0、3 循环填充。
输出的形状和数据类型与输入一致。
在 NPU 上运行算子，与相同输入的 torch.relu 结果逐元素比较，报告最大绝对误差。
将算子实现和测试放入 ./custom/relu/。
```

### 调优已有算子

提供已有算子的目录和已通过的精度测试。

```text
请调优 ./custom/relu/ 中的算子，沿用现有精度测试。
在同一设备上使用相同输入和计时方法，对比调优前后的实测耗时，并报告精度回归结果。
```

## 交付产物

- 核对 `custom/relu/` 中的算子实现和测试文件。
- 查看 NPU 上的运行结果。首个用例的输出应循环出现 `0, 0, 3`，最大绝对误差应为 `0`。
- 调优任务还需核对精度回归结果和相同测量条件下的前后实测耗时。

默认工作流的动态形状用例见 [Softmax 开发与调优示例](workflows/references/softmax-example.md)。
