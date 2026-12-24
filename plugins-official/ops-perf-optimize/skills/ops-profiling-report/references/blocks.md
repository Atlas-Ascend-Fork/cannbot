# 逐块指标、跨表筛选与分组

在 Skill 根目录运行。每个输入可指向一次执行的 msopprof 指标目录、解包后的 npu-compute 目录、数据库或 .npu-rep。单文件只查其中数据。多份候选可用 `--capture` 限定采集，或用 `--member` 指定叶目录或文件。

## 按指令计数看活动分布

```bash
python scripts/prof.py inspect "$A" "$B" --view activity --table
python scripts/prof.py compare "$A" "$B" --view activity
```

- Cube、SIMT、SIMD 分别查 `aic_cube_total_instr_number`、`aiv_simt_instructions`、`aiv_simd_instructions`。`positive/valid` 为正值行数 /（正值行数 + 零值行数），缺失、无效另计。`positive_blocks` 按子块列正值块号范围。某项为零的块仍可能执行其他工作。
- `--table` 首列是输入序号或 CSV 索引行号。`instr` 为正值行的指令数，`sum` 为总数（JSON 的 `positive_sum`），`us`、`zero_us` 分别为正值组、零值组的引擎耗时。三元组为最小值、均值、最大值，恒定时只列一个数。
- `positive_stats`、`zero_stats` 与 `columns` 对应，按 `stats_order` 列有效数、最小值、等权均值和最大值，无有效值为 `null`。比率沿用原表单位。`--brief` 保留两组行数与正值组统计，零值组只列 `zero_time` 中的 AIC 或 AIV 耗时。
- `pipe_stats` 对本次执行全部行的 MTE1/2/3 时间列给出有效行数、正值行数、最小值和最大值，沿用原表单位。

## 自选字段与条件

```bash
python scripts/prof.py inspect "$RUN" --view blocks --brief
python scripts/prof.py inspect "$RUN" --view blocks \
  --where 'aic_cube_total_instr_number>0' \
  --columns 'aic_cube_ratio,aic_mte2_ratio,GM_to_L1_datas(KB)' \
  --stats min,max,mean,median --brief
python scripts/prof.py inspect "$RUN" --view blocks \
  --group-by 'aiv_simt_instructions>0' --columns 'aiv_time(us),aiv_vec_ratio' \
  --sort='-aiv_time(us)' --limit 10
```

筛选示例只统计有矩阵指令的行。分组示例保留 SIMT 指令计数为正、为零及缺失的组。启动的 Block Dim、某通路的非零块数和实际物理核数含义不同。

| 选项 | 含义 |
|---|---|
| `--columns` | 逗号分隔的列名，`--columns '*'` 取全部列，省略时展示常用列 |
| `--where` | 比较符 `>`、`>=`、`<`、`<=`、`=`、`==`、`!=`、子串 `~`，缺值用 `NA`。可重复指定，条件同时满足的行入选 |
| `--group-by` | 逗号分隔字段或比较条件，如 `sub_block_id`、`aiv_simt_instructions>0` |
| `--stats` | count、sum、min、max、mean、median、std（样本标准差）、p0 至 p100（线性插值） |
| `--sort`、`--limit` | 排序字段前加减号为降序。统计涵盖入选行，限显不改变统计分母 |

`blocks` 的 `--brief` 省略逐行内容。去掉它可看每条记录的 `sources`，用表名关联 `tables` 中的文件。单次执行内的表按 `block_id`、`sub_block_id` 关联。缺项、重复键与未匹配记录看原件位置和 `issues`。不同表的同名列值不一致时，用 `表名.列名` 区分来源。`distribution` 展示指标的有效与非零分布，`groups` 展示分组结果。列名和单位以实际输出为准。空值与 0 分开。

- 比率列的均值按有效行等权计算。按累计流水时间与配对总时间求比值可用 `python scripts/prof.py inspect "$RUN" --view pipes`。并行块耗时相加可能超过设备经过时间。
- [npu-compute 的指标定义](../tools/tool-npu-compute/TOOL.md)可用 `python scripts/prof.py tools npu-compute --metric PipeUtilization.aic_mte2_ratio` 查。跨工具同名列的单位、分母和覆盖范围仍可能不同。
- [按组着色与跨用例绘图](intervals.md) · [设备计时和多次采集](samples.md)。
