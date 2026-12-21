# msprof SQLite

`PROF_*/msprof_*.db` 的[官方表结构](https://gitcode.com/Ascend/msprof/blob/master/docs/zh/user_guide/profile_data_file_references_db.md)及[导出实现](https://gitcode.com/Ascend/msprof/blob/master/analysis/csrc/application/database/msprof_db.cpp)。表随采集开关、平台和版本出现，实际列可用 `sqlite3 -readonly "$DB" '.schema'` 查询。主库时间默认 Unix ns，大小 B，带宽 B/s，频率 MHz，usage 为 %。`META_DATA` 的 `SCHEMA_VERSION*` 识别结构版本。

## 下发与核

`globalTaskId` 关联任务明细，`connectionId` 连接 API、打点、设备事件。`COMPUTE_TASK_INFO` 的 name、taskType、opType、输入输出描述、attrInfo、opState、hf32Eligible 以及 950 SIMT 的 gridDim/blockDim 等为 `STRING_IDS.id`，读 `value` 取原值。

```sql
SELECT t.deviceId,t.streamId,t.taskId,t.startNs,
       (t.endNs-t.startNs)/1000.0 AS duration_us,n.value AS op
FROM TASK AS t
LEFT JOIN COMPUTE_TASK_INFO AS c USING(globalTaskId)
LEFT JOIN STRING_IDS AS n ON n.id=c.name
ORDER BY t.startNs LIMIT 50;
```

```text
STRING_IDS  id value
META_DATA  name value
SESSION_TIME_INFO  startTimeNs endTimeNs
HOST_INFO  hostUid hostName
NPU_INFO  id name
RANK_DEVICE_MAP  rankId deviceId
CANN_API  startNs endNs type globalTid connectionId name
MSTX_EVENTS  startNs endNs eventType rangeId category message globalTid endGlobalTid domainId connectionId
TASK  startNs endNs deviceId connectionId globalTaskId globalPid taskType contextId streamId taskId modelId
COMPUTE_TASK_INFO  name globalTaskId blockNum mixBlockNum taskType opType inputFormats inputDataTypes inputShapes outputFormats outputDataTypes outputShapes attrInfo opState hf32Eligible gridDim blockDim
MEMCPY_INFO  globalTaskId size memcpyOperation
AICORE_FREQ  deviceId timestampNs freq dieId
TASK_PMU_INFO  timestampNs globalTaskId name value
SAMPLE_PMU_TIMELINE  deviceId timestampNs totalCycle usage freq coreId coreType
SAMPLE_PMU_SUMMARY  deviceId metric value coreId coreType
```

`TASK_PMU_INFO` 按任务、指标名读 value，支持范围随芯片和解析器，缺表时可看 [op_summary](data.md#核指标)。按时间采样的 PMU 区分每核时间片和每核指标汇总。PMU name、metric、coreType 均用字符串表解码。

## 通信、内存与带宽

通信大算子和小任务用 `opId` 关联，`OVERLAP_ANALYSIS` 按设备和类型给出区间。`COMMUNICATION_OP.rankSize` 和 DVPP 等列/表依解析器。`UB` 为互连端口，PCIe 的 NonpostLatency 单位 ns。ACC、SOC 的 Level 表示等级。

```text
COMMUNICATION_OP  opName startNs endNs connectionId groupName opId relay retry dataType algType count opType deviceId rankSize
COMMUNICATION_SCHEDULE_TASK_INFO  name globalTaskId taskType opType
COMMUNICATION_TASK_INFO  timestampNs name globalTaskId taskType planeId groupName notifyId rdmaType srcRank dstRank transportType size dataType linkType opId isMaster bandwidth
OVERLAP_ANALYSIS  id deviceId startNs endNs type
CCU  deviceId globalTaskId name startNs endNs args
DPU_TASK  dpuDeviceId globalTid startNs endNs globalTaskId streamId taskId opName args
NPU_MEM  type ddr hbm timestampNs deviceId
NPU_MODULE_MEM  moduleId timestampNs totalReserved deviceId
NPU_OP_MEM  operatorName addr type size timestampNs globalTid totalAllocate totalReserve component deviceId
HBM  deviceId timestampNs bandwidth hbmId type
DDR  deviceId timestampNs read write
LLC  deviceId llcId timestampNs hitRate throughput mode
QOS  deviceId eventName bandwidth timestampNs dieId
ACC_PMU  accId readBwLevel writeBwLevel readOstLevel writeOstLevel timestampNs deviceId
SOC_BANDWIDTH_LEVEL  l2BufferBwLevel mataBwLevel timestampNs deviceId
UB  deviceId portId timestampNs rxUdmaBind txUdmaBind
HCCS  deviceId timestampNs txThroughput rxThroughput
SIO  deviceId name timestampNs rxReq rxRsp rxSnp rxDat txReq txRsp txSnp txDat
NIC  deviceId timestampNs bandwidth rxPacketRate rxByteRate rxPackets rxBytes rxErrors rxDropped txPacketRate txByteRate txPackets txBytes txErrors txDropped funcId
ROCE  deviceId timestampNs bandwidth rxPacketRate rxByteRate rxPackets rxBytes rxErrors rxDropped txPacketRate txByteRate txPackets txBytes txErrors txDropped funcId
NETDEV_STATS  deviceId timestampNs macTxPfcPkt macRxPfcPkt macTxByte macTxBandwidth macRxByte macRxBandwidth macTxBadByte macRxBadByte roceTxPkt roceRxPkt roceTxErrPkt roceRxErrPkt roceTxCnpPkt roceRxCnpPkt roceNewPktRty nicTxByte nicTxBandwidth nicRxByte nicRxBandwidth
PCIE  deviceId timestampNs txPostMin txPostMax txPostAvg txNonpostMin txNonpostMax txNonpostAvg txCplMin txCplMax txCplAvg txNonpostLatencyMin txNonpostLatencyMax txNonpostLatencyAvg rxPostMin rxPostMax rxPostAvg rxNonpostMin rxNonpostMax rxNonpostAvg rxCplMin rxCplMax rxCplAvg
DVPP  device_id timestamp dvppid enginetype engineid proctime lasttime procframe lastframe procutilization allutilization
```

## Host

`globalTid` 高 32 位为进程、低 32 位为线程。Host 计数器按 `counterId → eventId` 关联核、采样间隔和事件（单位 count 或 ns），`valid=0` 无有效计数，`countValue` 已按 timeEnabled/timeRunning 缩放，累计量对同核同事件取区间差。ftrace 的 rawTimestamp 是 MONOTONIC_RAW，timestamp 是换算后的 Unix ns。`genericEventId` 连到数据，`typeId + fieldIdx` 解码字段，`META_DATA.ftrace_events_complete` 表示事件完整性。

```text
CPU_USAGE  timestampNs cpuId usage
CPU_FREQ  timestampNs cpuId freq
HOST_MEM_USAGE  timestampNs usage
HOST_DISK_USAGE  timestampNs readRate writeRate usage
HOST_NETWORK_USAGE  timestampNs usage speed
OSRT_API  name globalTid startNs endNs
HOST_PMU_EVENTS  eventId name source unit
HOST_PMU_COUNTER_INFO  counterId eventId pid cpu intervalNs
HOST_PMU_COUNTER_DATA  counterId timestamp countValue valid rawValue timeEnabled timeRunning
GENERIC_EVENT_SOURCES  sourceId nameId timeSourceId sourceGroupId data
GENERIC_EVENT_TYPES  typeId sourceId nameId ftraceFormat data
GENERIC_EVENT_TYPE_FIELDS  typeId fieldIdx fieldNameId offset size type ftracePrefix ftraceSuffix
GENERIC_EVENTS  genericEventId rawTimestamp timestamp typeId globalTid cpuId
GENERIC_EVENT_DATA  genericEventId fieldIdx intVal uintVal floatVal doubleVal strId
```

部分构建还提供按进程、线程、CPU 的指标与 NUMA 层级，单位见各自 measurementUnit。

```text
HOST_CORE_THREAD  id tid name processId parentId startTs endTs
HOST_CORE_PROCESS  id pid name startTs endTs
HOST_CORE_METRIC  id ts value descId tidId cpuId
HOST_CORE_METRIC_DESC  id name description measurementUnit
NUMA_LEVELS_HIERARCHY_NAMES  id title0Id title1Id title2Id
NUMA_TITLES_NAMES  id name description summaryFlag measurementUnit uniqueId
NUMA_METRICS  id ts value levelsId
NUMA_SCALING_VALUES  id levelId maxValue
```

枚举值用 `id` 查 `name`，通用事件枚举另带 `label`。

```text
ENUM_API_TYPE  id name
ENUM_MODULE  id name
ENUM_HCCL_DATA_TYPE  id name
ENUM_HCCL_LINK_TYPE  id name
ENUM_HCCL_TRANSPORT_TYPE  id name
ENUM_GENERIC_EVENT_SOURCE  id name label
ENUM_GENERIC_EVENT_GROUP  id name label
ENUM_GENERIC_EVENT_FIELD_TYPE  id name label
ENUM_HCCL_RDMA_TYPE  id name
ENUM_MSTX_EVENT_TYPE  id name
ENUM_MEMCPY_OPERATION  id name
ENUM_OVERLAP_ANALYSIS_TYPE  id name
ENUM_DVPP_ENGINE_TYPE  id name
```

## 通信分析

[`--analyze=on`](https://gitcode.com/Ascend/msprof/blob/master/docs/zh/user_guide/msprof_parsing_instruct.md) 另产 `PROF_*/analyze/communication_analyzer.db`。表中耗时为 ms，传输量、包大小为 MB，带宽为 GB/s。按通信域与算子名关联，矩阵按 src_rank → dst_rank 读。`idle_time = elapse_time - transit_time - wait_time`。

```text
CommAnalyzerTime  hccl_op_name group_name start_timestamp elapse_time transit_time wait_time synchronization_time idle_time
CommAnalyzerBandwidth  hccl_op_name group_name transport_type transit_size transit_time bandwidth large_packet_ratio package_size count total_duration
CommAnalyzerMatrix  hccl_op_name group_name src_rank dst_rank transport_type transit_size transit_time bandwidth
```
