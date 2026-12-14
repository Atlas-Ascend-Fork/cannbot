# 文本 diff · compile-feedback

只比较两个已有 UTF-8 文本文件，输出 unified diff。不解析 JSON，不校验文件头，不计算指标，不编译，也不管理实验或产物。

## 使用

```shell
python -B tools/compile-feedback/compile_feedback.py before.jsonl after.jsonl
```

两个参数分别是修改前、修改后的文件路径。路径有空格时加引号。

输出中 `-` 表示删除的行，`+` 表示新增的行，`@@` 标出变化位置。内容相同时不输出。

退出码：`0` 内容相同，`1` 有差异，`2` 参数或文件读取错误。

需要比较两份已有文本时，Agent 在已有授权内直接传入两个文件，不要求为使用 diff 重新编译。有差异的退出码 `1` 不是执行失败。差异的含义由 Agent 解释，不由工具判断。

## 文档链接

[compile_feedback.py]: compile_feedback.py
