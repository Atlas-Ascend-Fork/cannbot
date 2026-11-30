# 仓库指南

| 目录 | 支持 | 不支持 |
|---|---|---|
| cannbench/ | Ascend 平台的 CANN Bench 接口、编码与评测知识 | Kirin 或把其工程规则强加给其他仓 |
| kirin-common/ | Kirin AscendC 直调工程的编码、测试框架与交付约定 | CANN Bench 布局、DSL |
| common/ | 识别目标仓自己的规范、测试和交付入口 | 保证任意仓开箱可用 |

按仓选择一个实现，不自动叠加。具体工程与测试脚本接入由已选 engineering 提供。
