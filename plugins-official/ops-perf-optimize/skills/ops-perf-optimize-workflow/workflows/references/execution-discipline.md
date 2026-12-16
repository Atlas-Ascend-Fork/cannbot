# 共享机资源与进程执行纪律

多租户共享开发机与多卡环境下，所有由 `ops-perf-optimize` 派发的子代理在执行构建、TTK 回归、profiling 与 golden 校验时必须遵守以下资源约束，防止整机 CPU 激增、内存 OOM、设备锁争抢与孤儿进程残留：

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
   - 共享卡环境默认仅使用单设备（`--dev 1` 或信封指定的 `ASCEND_RT_VISIBLE_DEVICES`），禁止子代理为加速回归擅自扩容到多设备并行（如 `--dev 6`），除非用户/请求显式授权多卡独占。
4. **独立进程组与中止清扫**
   - 长时间运行的 TTK、构建或采样作业必须在独立进程组中启动（如 `setsid` 或显式记录 PGID），任务正常结束或异常中止时按进程组清理全部子进程，防止 `multiprocessing.forkserver` 等通用命令行子进程成为孤儿并长期占用设备锁。
5. **交接自证**
   - 子代理在阶段交接报告中记录本次实际生效的 `RESOURCE_DISCIPLINE` 参数（`nice`、线程环境变量、设备卡数与进程组清理结果），作为验收核对依据。
