# Workflow Controller

Workflow Controller 内核与内置插件的自包含 uv workspace 模块。

## 内容

- `workflow-controller-kernel`：内核全量源码与必要档测试（claude_sdk /
  claude_cli / opencode / codex_cli / dsh 五 runtime driver、多 provider 轮换、
  run 编排、事件库与转录层、节点级回滚的工作区隔离与检查点、HTTP API 服务）
- `workflow-controller-plugin-fake-driver`（headless 验收驱动，测试依赖强制随附）
- `workflow-controller-plugin-graph`
- `workflow-controller-web`（graph 控制台：内核 HTTP API + 插件路由 + 前端 SPA）
- `docs/api-contract.md`（内核 HTTP API 契约：路由分类、登记状态码与错误体）
- 交付插件测试全量随包；内核测试取必要档（开发门禁与逐 runtime 深度单测
  不随模块交付）

## HTTP API 服务

`uv run workflow-controller serve` 启动内核 HTTP/SSE 后端（默认监听
`127.0.0.1:18600`，可用 `--host` 与 `--port` 调整），前端与自定义客户端一律通过
它接入内核。路由分类、登记状态码与错误体见 `docs/api-contract.md`。

## Graph 控制台

`uv run workflow-controller-web` 在内核 HTTP API 之上挂载插件路由与前端 SPA，
提供以 graph 运行为主的管理界面（运行记录、DAG 视图、暂停 / 续跑 / 停止、成员
会话详情）。它复用 `serve` 的全部接口（默认 `127.0.0.1:18600`），只多出一个
启动诊断端点 `GET /api/v1/boot/status`；控制台是独立命令，内核 CLI 不依赖它。

`packages/web` 的结构：

- `src/workflow_controller/web/`：后端。`app.py`（组合根与生命周期）、
  `console.py`（插件路由挂载，须排在 SPA catch-all 之前）、`boot.py`（启动诊断）、
  `spa.py`（静态资源）、`cli.py`（命令）、`devserver.py`（`--dev` 模式的 Vite
  子进程）
- `src/workflow_controller/web/frontend/`：Vue 3 前端源码；构建产物 `dist/` 随
  Python 包分发，不提交到仓库
- `web_tests/`：后端单测

前端改动后需重新构建才能被控制台加载：

```bash
cd packages/web/src/workflow_controller/web/frontend
npm install && npm run build      # 构建产物落到 dist/
npm test                          # 前端单测（Vitest）
```

日常前端开发用 `uv run workflow-controller-web --dev`：它同时启动 Vite 开发服务器
（后端端口 +1，带热更新）和后端代码重载。

## DSH 驱动设计

选择 `runtime: dsh` 时，驱动为每次查询启动一个 `dsh --profile headless --json` 子进程，将 NDJSON 输出转换成内核事件。首次查询从会话事件记录会话 ID，后续查询或恢复时通过 `--session-id` 继续该会话。

驱动依次查找 `DSH_BIN`、`WFC_DSH_BIN` 和 PATH 中的 `dsh`。如需在当前工作区安装可选运行时，执行 `uv sync --package workflow-controller-kernel --extra dsh`。默认安装不包含该运行时，其他驱动可独立使用。

## 本地验证

```bash
uv sync
uv run pytest -q
```
