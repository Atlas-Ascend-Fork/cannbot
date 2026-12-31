# 单候选批量短测

已有可复用的单卡 Python runner 时，用 `$WORKFLOW_SCRIPTS/fast_screen.py` 在一个新进程中加载一个候选。所有代表例先通过原 golden，再在该进程内交替短测。保留原入口、输入、比较器、精度阈值和授权范围。结果只供探索，正式选版仍走[统一采集](../../ops-perf-acceptance-criteria/references/performance-collection.md)。

## 用法

用预检登记的 Python，缓存和输出放在隔离工作区内、源码及依赖树外。不同候选可并行准备。同卡与正式采集共用物理设备锁。每次调用使用新的输出目录。

```bash
# 可选。只做离线构建，不探测设备
"$PYTHON" -B "$WORKFLOW_SCRIPTS/fast_screen.py" --plan "$RUN/plan.json" \
  --cache "$RUN/build-cache" --out "$RUN/prebuild" --prepare-only

# 自动检查并复用构建。等待设备最多 300 秒，超时保留失败记录
"$PYTHON" -B "$WORKFLOW_SCRIPTS/fast_screen.py" --plan "$RUN/plan.json" \
  --cache "$RUN/build-cache" --out "$RUN/screen-01" --repeat 3 --wait-seconds 300
```

计划示例中的路径、硬件规格、设备号和用例须替换为本次实际值。`application_device` 是应用可见编号，`physical_device` 是获授权的物理卡号，二者的对应关系由[运行时探测](../../ops-profiling-report/references/device-context.md)核实。

```json
{
  "backend": "cannbot_dsl",
  "dsl": {"repo_root": "/reference/dsl", "execution_mode": "jit", "entrypoint": "op:run"},
  "runner": "/run/harness/screen.py",
  "sources": ["/run/candidate/src"],
  "dependencies": ["/run/harness/harness.py", "/run/harness/checker.py", "/run/cases.csv", "/run/inputs.json"],
  "toolchain": ["/sdk/bin/bisheng", "/sdk/version.info"],
  "hardware": {"soc": "Ascend950DT", "arch": "dav-3510", "cube": 32, "vector": 64},
  "parameters": {"dtype": "float16", "tile": 128},
  "application_device": 0,
  "physical_device": 4,
  "cases": ["aligned", "tail"]
}
```

AscendC 用 `"backend": "ascendc"` 并去掉 `dsl`。列齐实际源码、传递依赖、测试资产、工具链文件及影响构建的参数和自定义环境值。文件或目录均用绝对路径，目录内的软链接请展开成显式输入。没有额外依赖时传 `"dependencies": []`。计划、文件内容、runner、解释器、常用编译环境和 DSL 安装快照共同决定缓存键。缓存命中仍核验产物内容。无法确认依赖闭包、怀疑外部缓存污染或校验失败时加 `--clean`，用空目录重建，保留其他进程正在使用的旧目录。

## 接入现有 runner

`runner` 是可信的 Python 适配器文件。脚本只负责调度，实际编译、加载、设备身份观测、比较与同步计时由原 harness 提供。下面的 `harness` 函数代表项目已有入口，按实际签名接线。

```python
import harness

def build(plan, root, *, clean):
    # 仅离线构建。每例列出全部将加载的目标文件，相对 root，可跨例共享
    harness.compile_offline(plan, root, clean=clean)
    return {case: ["op.so"] for case in plan["cases"]}

def prepare(plan, root):  # 可选
    return harness.read_host_inputs_and_golden(plan["cases"])

def load(plan, root, prepared):
    return harness.open_session(plan["application_device"], root, prepared)
```

- 模块导入、`build` 和 `prepare` 都在锁外，禁止接触设备。只在新建的 `root` 构建，限制单算子范围并给构建命令设置超时。`clean=True` 时适配器还需禁用或隔离编译器自己的缓存。DSL 可离线编译时优先预编译，按专门化变体返回每例的实际文件。运行期保持产物只读。
- `load` 在取得设备锁并复核映射后执行一次。返回的会话提供 `identity(case)`，从当前设备、实际硬件和加载器或进程映射取得 `{"application_device": 0, "hardware": {...}, "loaded_artifacts": [{"path": "/绝对路径/op.so", "sha256": "..."}]}`。逐例按构建清单的顺序核对实际加载的路径和 SHA。禁止直接回填计划或构建清单。无法核实加载身份、必须在测量中重编译或需多卡时，沿用原验证入口。
- `check(case)` 运行原测试，只有显式返回布尔值 `True` 才通过。`measure(case)` 返回本次同步短测的有限正数，单位为微秒。`close()` 同步并释放设备资源。不要启动后台设备任务、切卡或在 runner 中重复取锁。
- 每次校验、短测前后复核身份。改版、运行条件或加载身份变化、任一异常都会终止本批，不发布部分耗时。修复后换新输出目录、重新启动进程。

## 结果

`screening.json` 记录计划收据、缓存键、命中状态、构建和加载约束、设备绑定、已检用例与耗时。正常短测含逐例 `samples_us` 和 `median_us`。查看 `timing`，其中 `offline_seconds` 包含缓存等待和构建，`device_wait_seconds` 单列设备等待，`device_seconds` 包含加载、校验、短测与释放，`wall_seconds` 为实际总时长。检查 `device.jsonl` 中的干扰记录。

所有输出都带 `screening_only=true`、`performance_eligible=false`。只将结果路径作为探索证据保留，不写正式账本，不复用为独立进程样本、正式精度收据或报告入口的诊断报告。
