# pytorch 部署路径门禁细则（delegate-deploy）

本文件是 `workflows/model-recommend-delegate-deploy-workflow.md` 的门禁展开，供 primary 裁决、implementer 自查、reviewer 复核共用。主工作流 `references/rules.md` §A 的框架（触发范围、落地四步、台账纪律、复核清单）在此沿用，本文件只写 pytorch/pt2 路径的**精度门禁替代判定**与**本路径专属纪律**。

---

# A. 精度门禁（pytorch 路径版）

## A1. 触发范围

**触发**：任何会改变模型执行结果的改动落地前——pt2 图手术、converter 补写/补丁、`normalize_pt2` 规则变更、autofuse / 编译选项、`implmode.ini` 精度模式、dtype 改写。

**不触发**：只读分析、profiling 采集、epair 裁剪（产物链标准步骤，仍须以最终 epair 的对拍结果兜底）。

## A2. 双层对拍判定（替代 golden verify）

pytorch 路径无独立 golden 标杆，精度门禁以 **pt2 eager 为标杆**，两层全过才算通过：

| 层 | 工具 | 判定 | 覆盖什么 |
| --- | --- | --- | --- |
| ① eager 层 | `tools/compare_pt2_parity.py orig.pt2 patched.pt2 --pack <真实输入包> --device npu:0` | **逐位一致**（bit-exact） | 图手术 / 规范化 / converter 补丁本身是否等价 |
| ② epair 层 | 运行 GE 后 `tools/compare_ge_eager.py <模型.pt2> output/output_<i>.bin --pack <真实输入包>` | 浮点 max\|abs\| 按基线指纹裁定（历史 PASS 指纹 < 1e-5），ids 类离散输出 Jaccard = 1.0 | 转换 / GE kernel 落点 / autofuse 的端到端数值 |

**红线**：

- 改写**换了 GE kernel**（如 bmm→2D matmul 使 BatchMatMulV2→MatMulV2，归约顺序可能变）时，eager 层对拍不够，**必须补 epair 层逐位对拍**：两份 epair 各跑一遍，比对 `output/output_<i>.bin` 的 md5。
- 对拍输入必须用**真实输入包**（`inputs.npz` + `input_name_mapping.json`），随机数不能替代；data-dependent 动态 shape 模型喂随机输入会 OOM / 出垃圾结果，对拍无效。
- 对拍通过后，改动经转换落 epair，**转换后再跑一次 ②** 作为端到端兜底（防止「eager 等价但转换路径分叉」）。
- 任一层不过 → **直接回退该改动，不进入性能测量**。

## A3. autofuse 特例（非逐位）

`--autofuse` 改变数值输出，**默认关闭**；启用须「用户人工确认 + 对拍记录指纹」双前置：

- 开启后必须重跑 ②（GE↔eager 对拍），**历史 PASS 指纹**：ids 类指标 Jaccard = 1.0、scores `max|abs| < 1e-5`、排序序列一致。
- 指纹超出历史范围（如 Jaccard 明显下降、分数整体偏移 ≈1.1 量级）→ 判 FAIL 回退；已知跨模型的 GE Elemwise/Broadcast 基础融合数值缺陷即呈现此指纹，不得放行。
- autofuse 收益纳入台账时，`note` 必须注明「非逐位等价 + 指纹数值」。

## A4. 复核清单增补（reviewer 用，叠加 rules.md §A7）

1. 对拍是否用了真实输入包？随机输入对拍不视为通过。
2. 换 kernel 的改写是否补了 epair 层 md5 对拍？
3. autofuse 是否有用户确认记录 + 指纹数值？无记录不得视为已验收。
4. 芯片型号是否核对过？窄整型（int8/int16/fp8）仅 Ascend950\* 系支持（`python3 -c "import acl; print(acl.get_soc_name())"`），910 上套用窄整型改写属无效动作。

---

# B. 性能测量纪律（pytorch 路径专属补充）

性能门禁判定（同口径、双口径、噪声带）沿用 `references/rules.md` §A3，以下为本路径专属：

| 项 | 要求 |
| --- | --- |
| 同窗口背靠背 | 共享机竞争会整体拉高墙钟（负载突增时延迟可翻 2 倍），对照实验必须在**同一负载窗口背靠背跑**；跨时段绝对值不可比；干净窗口判定 `uptime` load ≤ 28 左右 |
| 测量口径 | 端到端墙钟（`run.sh --warmup 3 --iters 20`，P50/均值）+ 算子级（`--profiling` 自动解析后 `tools/agg_prof.py` 聚合）；算子级改动除算子加速比外必须补端到端对比 |
| profiling 采集 | `--profiling` 运行结束自动 `msprof --export=on` 解析；结果目录所在卷须 ≥ 20MB 可用，否则采集被直接拒绝（空目录 + export 报错，与业务无关） |
| 收益归属 | 一轮一动作；组合改写在动作表登记为一条；图手术每步独立对拍独立测量 |
