# Softmax 开发与调优示例

在已安装默认工作流的客户端会话中提交以下需求。

```text
请使用 PyPTO 开发一个 softmax 算子，完成精度验证和性能测试。

输入：连续存储的二维 float16 张量，行数为 1～32，列数为 128～4096。
功能：沿最后一维计算 softmax，支持尾块。
输出：形状、数据类型和布局与输入相同。
精度要求：与 CPU 上的 FP32 参考结果比较，rtol=1e-3，atol=1e-3。
交付目录：./custom/softmax/。

完成后列出交付文件，并说明测试结果、性能数据和使用方式。
```

可补充设备信息、参考实现、测试用例和性能目标。

**性能调优**

```text
请优化 ./custom/softmax/ 中的 PyPTO 算子，
沿用现有测试用例、精度标准和性能测量方式。

完成后说明优化前后的性能、精度回归结果和交付位置。
```

**可选模式**

- **多 agent 模式**：在提示词中加入“启用多 agent 模式”，由主 agent 协调子 agent 分工完成任务。
- **Coverage 模式**：在提示词中加入“启用 coverage 模式，使用内置性能知识卡片”，检查已知优化方向并报告覆盖结果和未完成项。

**交付产物**

以下为 `pypto-gym` 的 Python/JIT 源码交付目录，以 `softmax` 为例：

```text
custom/softmax/
├── README.md                    # 算子说明与调用方法
├── DESIGN.md                    # 实现设计
├── RESULTS.md                   # 用例、精度与性能结果
├── op_kernel/
│   └── softmax.py               # kernel 与公开调用入口
└── tests/
    ├── test_softmax.py          # 功能与精度测试
    └── assets/
        ├── gen_golden.py        # 参考数据生成
        └── softmax_precision.py # 精度比较
```

如需保留现有目录或采用项目交付规范，请在提示词中说明。
