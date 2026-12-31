# 共享机资源与进程执行纪律

主 Agent 和子代理执行构建、TTK 回归、profiling 与 golden 校验时遵循相同资源约束。由主 Agent 分配设备和时段，子任务只使用已分配的资源。

1. **进程优先级与构建并发上限**
   - 批量测试、构建与采样命令统一加 `nice -n 19` 降低调度抢占。
   - 编译并行度 `-j` 须有显式上限（默认不超过 `min(8, 核数/4)` 或请求/环境给定值），禁止在多核共享机上无上限使用 `$(nproc)`。
2. **CPU 线程池上限（TTK / Golden / 参考框架比对）**
   - 执行 TTK 或 Python/PyTorch/NumPy golden 计算前，默认显式导出：
     ```bash
     export OMP_NUM_THREADS=1
     export OPENBLAS_NUM_THREADS=1
     export MKL_NUM_THREADS=1
     export NUMEXPR_NUM_THREADS=1
     export TORCH_NUM_THREADS=1
     ```
   - 避免毫秒级 CPU golden 继承宿主机全核线程池，引发 OMP 自旋放大与多 worker 线性烧核。
3. **单卡默认与设备隔离**
   - 共享环境默认只使用已分配的单卡。通过 `ASCEND_RT_VISIBLE_DEVICES` 或工具选项指定设备。同卡实验与正式采集串行，作业退出并释放设备后再运行下一项。多卡并行需用户明确授权。
4. **独立进程组与中止清扫**
   - 长时间运行的 TTK、构建或采样作业必须在独立进程组中启动（如 `setsid` 或显式记录 PGID），任务正常结束或异常中止时按进程组清理全部子进程，防止 `multiprocessing.forkserver` 等通用命令行子进程成为孤儿并长期占用设备锁。
5. **记录实际资源使用**
   - 在已有运行日志中保留实际优先级、并发限制、设备和进程清理结果。委派时引用该日志，异常占用及时报告。
