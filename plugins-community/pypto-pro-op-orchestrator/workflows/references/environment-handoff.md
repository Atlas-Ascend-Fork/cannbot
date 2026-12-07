# 执行环境交接

环境准备使用项目当前配置，在实际执行机核对任务所需能力。同一台机器的历史记录可补充线索，采用前先核对路径和实际导入。PyPTO Pro 的环境、设备、源码同步和诊断遵循 `pypto-pro-kernel` 的上板指南。

| 使用方式 | 执行位置 |
| --- | --- |
| Linux 本地 | 当前 Linux 主机，清单使用 `local` |
| Linux Bash SSH | 目标 Linux 主机，清单使用 `ssh`，客户端调用 OpenSSH |
| Windows PowerShell SSH | 目标 Linux 主机，清单使用 `ssh`，客户端调用 Windows OpenSSH |
| Windows Git Bash SSH | 目标 Linux 主机，清单使用 `ssh`，客户端使用 Bash 执行器入口 |

## 准备和发布

1. 在客户端选择一个任务专属临时目录。SSH 模式还要在项目允许的范围内准备远端工作目录。派给 tool 的输入包括当前项目环境资料、可写范围、执行模式及本任务需要的能力。
2. 在执行机用选定入口核对实际 Python、PyPTO 和 CANN 路径及版本。按任务需要确认编译工具、设备映射、IR 预检或 profiler 能力。把完整探测记录在任务目录。项目入口需要任务级设备选择或其他变量时，将实际值写入清单 `execution.profile.env`。需要执行额外初始化时，可使用任务级环境脚本或项目 launcher。
3. 将 UTF-8 JSON 写入临时文件，用下文当前 shell 的执行器入口调用 `inspect` 校验并取得 SHA256。使用该文件和哈希调用 `run`，以全新执行进程核对实际导入和设备映射。任务需要 NPU 时，用同一次重放完成一个小张量运算和同步，检查可见物理设备与逻辑设备。将实际退出码和输出记录到证据。重放通过后，在同目录改名为 `.environment`，返回客户端绝对路径、文件 SHA256 和一行就绪摘要。环境改变时，重新核对并发布清单。

SSH 认证使用客户端现有配置。日志和原始机器资料按需供环境诊断读取。派给 kernel worker 的运行信息以清单引用为准。

项目提供共享环境锁或设备锁时，用项目已有的非阻塞检查或按锁文件的 inode 查询持有情况。探测范围以当前环境入口和候选设备为准。在清单 `execution.locks` 中按项目约定的顺序记录已存在的锁文件与模式，由执行器持锁运行。

### PowerShell SSH 准备步骤

部署完整 Skill 时，用 `tar.exe -czf $archive -C $skillRoot .` 从安装目录内生成单个归档，`$archive` 使用客户端任务目录内的绝对路径。通过 `scp.exe` 一次传输，与执行机 `sha256sum` 的结果一致后，在远端任务目录下的 Skill 子目录解包。这个方式也适用于安装目录为 Windows 目录联接的情况。

客户端用 `Get-FileHash -LiteralPath $archive -Algorithm SHA256` 计算哈希。Claude Code 的 PowerShell 工具无法加载该命令时，用 .NET 计算同一份归档的哈希。

```powershell
$stream = [IO.File]::OpenRead($archive)
$sha256 = [Security.Cryptography.SHA256]::Create()
try {
    $hash = [BitConverter]::ToString($sha256.ComputeHash($stream)).Replace('-', '').ToLowerInvariant()
} finally {
    $sha256.Dispose()
    $stream.Dispose()
}
```

在发布清单前，包含多条命令或 Bash 变量的探针写成 LF 结尾的 Bash 脚本并通过 `scp.exe` 上传。一次 `ssh.exe -T` 调用只启动该脚本，例如 `"bash '$remoteTaskDir/probe.sh'"`。每次传输和执行后立即记录 PowerShell 的 `$LASTEXITCODE`，随后单独读取或取回日志。发布清单后，由 `environment.mjs run` 执行后续命令。

### Git Bash SSH 准备步骤

在实际工具 shell 中运行 `uname -s`。返回 `MINGW*` 或 `MSYS*` 时按 Windows Git Bash 处理。部署完整 Skill 时，用 `tar -czf "$archive" -C "$skill_root" .` 归档目录内容，再用 Git Bash 的 `scp` 传输。两端以 `sha256sum` 核对归档。多命令探针写成 LF 脚本，由远端 Bash 执行。将清单写到客户端任务目录，清单内执行路径使用目标 Linux 的绝对路径。

执行机已有 Skill 时，可校验本次执行所需的文件 SHA256 后复用。若 Bash 工具在传输中超时，先核对远端文件大小和 SHA256。哈希一致时继续解包，否则按实际传输耗时调整工具超时后重传。连接反复中断时可分块传输，按顺序合并并核对整包 SHA256 后再解包。

## 清单格式

```json
{
  "schema": "pypto-pro-environment/1",
  "run_id": "example-run",
  "status": "ready",
  "execution": {
    "mode": "ssh",
    "ssh": { "target": "ascend-dev", "port": 22 },
    "cwd": "/path/to/task",
    "profile": {
      "kind": "source",
      "path": "/path/to/project-env.sh",
      "sha256": "0000000000000000000000000000000000000000000000000000000000000000",
      "env": { "PROJECT_NPU": "4" }
    },
    "python": "/path/to/venv/bin/python",
    "skill_root": "/path/to/pypto-pro-kernel",
    "pypto_source": "/path/to/pypto-source",
    "device": {
      "physical_id": 4,
      "logical": "npu:0",
      "board_model": "Ascend950PR",
      "runtime_name": "Ascend950PR"
    },
    "locks": [
      { "path": "/path/to/project/environment.lock", "mode": "shared" },
      { "path": "/path/to/project/npu4.lock", "mode": "exclusive" }
    ]
  },
  "runtime": { "pypto": "0.3.0", "cann": "9.2.0" },
  "capabilities": { "npu": "available", "native_ir": "unavailable", "profiler": "not_checked" },
  "evidence": "logs/environment.log"
}
```

- `execution` 中的路径都是执行机的 Linux 绝对路径。`ssh.port` 可由客户端 SSH 配置提供。使用 `local` 时省略 `ssh`。
- `profile.kind` 为 `source` 时，在 Bash 中加载该文件。为 `launcher` 时，入口是一个接收命令及参数的 Linux 可执行文件。记录实际入口的 SHA256。环境无需初始化时可以省略 `profile`。
- `profile.env` 可选，记录项目入口需要的非敏感变量。用字符串保存值，例如 `"PROJECT_NPU": "4"`。执行器先校验入口的 SHA256，再在 Linux 执行进程中设置这些变量并加载入口。
- `execution.locks` 可选，按项目约定声明执行机已存在的锁。执行器在核对和加载环境入口前通过 `flock` 获取锁，执行进程持有这些锁直至退出。锁竞争返回退出码 `75`。声明了锁的任务直接调用执行器，避免调用脚本对同一文件再次加锁。
- `pypto_source`、`device`、`runtime`、`capabilities` 和 `evidence` 按本次任务填写。设备身份以实测的物理卡与逻辑设备映射为准。板卡工具识别的型号填入 `board_model`，运行时报告的名称填入 `runtime_name`，两项均可按证据填写。SSH 两端使用各自的工作目录，`evidence` 可指向客户端任务目录内的日志。
- 就绪状态表示任务所需的环境前提已核对。能力用 `available`、`unavailable` 或 `not_checked` 描述。独立 IR 预检可用性和真机数值结果按 Skill 各自判定。
- 无法准备环境时，可用同一 schema 发布 `status: blocked`、`run_id`、简短的 `reason` 和证据位置。这样的清单供审核和重新派工。

## 执行角色如何使用

在项目目录调用已安装的执行器。示例中替换清单路径、SHA256 和执行命令。源码由任务按 Skill 的规则同步并核对。`--` 后的命令及参数使用执行机的路径。

`run` 和 `job-start` 将已验证的清单 SHA256 放到执行进程的 `PYPTO_ENVIRONMENT_SHA256`，供作业回执和 Golden 缓存绑定环境身份。在 SSH 模式下，测试进程可直接用这个值，`.environment` 保留在客户端。

Linux 和 PowerShell 调用 Node 入口。

```text
node .cannbot/plugins/pypto-pro-op-orchestrator/scripts/environment.mjs inspect <.environment> --sha256 <sha256>
node .cannbot/plugins/pypto-pro-op-orchestrator/scripts/environment.mjs run <.environment> --sha256 <sha256> -- /path/to/venv/bin/python /path/to/pypto-pro-kernel/scripts/check.py rules /path/to/task/kernel.py
```

Windows Git Bash 对 `inspect`、`run`、`job-start` 和 `job-status` 都使用 Bash 入口。它转换客户端的清单路径，并关闭这次 Node 调用的 MSYS 参数转换，保留传给 Linux 的参数。

```bash
runner=.cannbot/plugins/pypto-pro-op-orchestrator/scripts/environment.sh
bash "$runner" inspect "$manifest"
bash "$runner" run "$manifest" --sha256 "$sha" -- \
  /path/to/venv/bin/python /path/to/pypto-pro-kernel/scripts/check.py rules /path/to/task/kernel.py
```

执行器核对清单 SHA256，启动 Linux Bash，并在该进程核对环境入口 SHA256 后加载环境和运行命令。每个 worker 从同一份清单重新建立执行进程，保留实际输出和退出码。将本次环境清单 SHA256 和源码身份附在执行证据中。

共享执行机上的 Python、框架和项目入口按项目授予的范围使用。测试使用已具备的依赖。Python 环境缺少 pytest 时，使用 `check.py run --source <candidate> -- <python> <assertion-driver.py>` 运行可独立执行的断言脚本，并保留相同的精度标准和失败退出码。任务确实需要的缺失依赖交 tool 按项目现有流程处理。

连接、执行机路径、环境入口、导入或设备映射有变化时，交主代理安排 tool 复查和重新发布环境。设备数值和性能验收继续使用 Skill 及用户指定的测试。

### 耗时任务和连接恢复

批量编译、上板和计时使用稳定的作业 ID。执行器负责在 Linux 执行机后台启动并保留回执，传入的测试或测量命令在该作业内前台执行。重复提交同一清单、命令和 ID 只返回该作业的状态。替换清单或命令时使用新的作业 ID。

Git Bash 将下面两条命令中的 `node …/environment.mjs` 换成 `bash "$runner"`，参数保持相同。

```text
node .cannbot/plugins/pypto-pro-op-orchestrator/scripts/environment.mjs job-start <.environment> --sha256 <sha256> --job baseline-precision -- /path/to/python /path/to/driver.py
node .cannbot/plugins/pypto-pro-op-orchestrator/scripts/environment.mjs job-status <.environment> --sha256 <sha256> --job baseline-precision
```

作业状态、退出码和合并输出保存在执行目录的 `.pypto-jobs/<id>/` 下。启动调用返回的状态是接单回执。继续查询至 `finished`，核对 `exit_code` 与 `output.log` 后再推进依赖阶段。遇到 SSH 断线或超时先用原 ID 查询，读取完成记录或确认进程状态后再重试。遇到 `interrupted` 时先确认该作业的执行进程已经退出，再用新 ID 启动需要重做的检查。
