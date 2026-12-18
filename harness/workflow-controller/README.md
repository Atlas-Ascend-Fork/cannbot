# Workflow Controller

Workflow Controller 内核与内置插件的自包含 uv workspace 模块。

## 内容

- `workflow-controller-kernel`：内核全量源码与必要档测试（claude_sdk /
  claude_cli / opencode / codex_cli / dsh 五 runtime driver、多 provider 轮换、
  run 编排、事件库与转录层、节点级回滚的工作区隔离与检查点、HTTP API 服务）
- `workflow-controller-plugin-fake-driver`（headless 验收驱动，测试依赖强制随附）
- `workflow-controller-plugin-graph`
- `docs/api-contract.md`（内核 HTTP API 契约：路由分类、登记状态码与错误体）
- 交付插件测试全量随包；内核测试取必要档（开发门禁与逐 runtime 深度单测
  不随模块交付）

## HTTP API 服务

`uv run workflow-controller serve` 启动内核 HTTP/SSE 后端（默认监听
`127.0.0.1:18600`，可用 `--host` 与 `--port` 调整），前端与自定义客户端一律通过
它接入内核。路由分类、登记状态码与错误体见 `docs/api-contract.md`。

## DSH 驱动设计

选择 `runtime: dsh` 时，驱动为每次查询启动一个 `dsh --profile headless --json` 子进程，将 NDJSON 输出转换成内核事件。首次查询从会话事件记录会话 ID，后续查询或恢复时通过 `--session-id` 继续该会话。

驱动依次查找 `DSH_BIN`、`WFC_DSH_BIN` 和 PATH 中的 `dsh`。如需在当前工作区安装可选运行时，执行 `uv sync --package workflow-controller-kernel --extra dsh`。默认安装不包含该运行时，其他驱动可独立使用。

## 本地验证

```bash
uv sync
uv run pytest -q
```
