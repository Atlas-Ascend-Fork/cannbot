# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------


"""Synthetic helper DBs and BiProf exports, entirely offline."""

import json
import sqlite3
from contextlib import closing

import prof_sim_coverage as sim
from test_prof_archive import pack


def database(path, launch=0, *, empty=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE KernelInfo(KernelInfoAttr,KernelInfoVal);
        INSERT INTO KernelInfo VALUES ('helper_version','0.8.0'),('contract_version',7),('name','test'),('chip_id',1);
        CREATE TABLE ExecutedInstructions(ExecInstrCoreId,CoreTypeId,ExecInstrId,ExecInstrName,
            ExecInstrTickStart,ExecInstrTickEnd,ExtendParams,InstrTypeId);
        CREATE TABLE DispatchTime(ExecInstrId,DispatchTimeTick);
        CREATE TABLE ICacheEvents(CoreId,CoreTypeId,EventTimeTick,HitStatus);
        """)
        db.execute("INSERT INTO KernelInfo VALUES ('launch_id',?)", (launch,))
        if not empty:
            db.executescript("""
            INSERT INTO ExecutedInstructions VALUES
            (1,2,9007199254740992,'VF',4,8,NULL,55),
            (1,2,9007199254740993,'WAIT_FLAG',5,5,'{"is_sync":1}',1),
            (3,3,9007199254740994,'SIMT_LDG',6,7,'{"exec_mask":7,"prdct_mask":1}',4),
            (3,3,9007199254740995,'SIMT_STS',6,7,'{"exec_mask":7}',4);
            INSERT INTO DispatchTime VALUES (9007199254740993,4),(77,2),(9007199254740994,10);
            CREATE TABLE SIMTRegisterRead(ExecInstrId,Bias,ProcessedAddress);
            INSERT INTO SIMTRegisterRead VALUES (9007199254740994,0,20),(9007199254740995,0,30);
            CREATE TABLE MemoryRWAccesses(ExecInstrId,AccessedAddress,AccessMode,AccessTime,MemoryType);
            INSERT INTO MemoryRWAccesses VALUES(2,0,'R',6,1);
            CREATE TABLE SIMDStallReasonTypes(StallReasonId,StallReasonName);
            INSERT INTO SIMDStallReasonTypes VALUES(6,'Memory');
            CREATE TABLE SIMDSamplingStats(ExecInstrId,StallReasonId,StallCount);
            INSERT INTO SIMDSamplingStats VALUES(9007199254740992,6,5);
            """)
        db.commit()
    return path


def run_sql(path, sql):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(sql)


def test_sibling_launches_and_exact_member_selection(tmp_path):
    base = tmp_path / "raw" / "npusim_02" / "record"
    first = database(base / "one.db", 4)
    database(base / "two.db", 5, empty=True)
    (base / ".soc-version").write_text('{"soc_version":"Ascend950DT"}')
    (tmp_path / "record.log").write_text(
        "[INFO] Collection categories: instr,ccu,mem,simt,simd\n"
    )
    original = first.read_bytes()
    data = sim.query(tmp_path)
    assert data["status"] == "partial"
    a, b = data["launches"]
    assert a["kernel_info"]["launch_id"] == "4" and b["kernel_info"]["launch_id"] == "5"
    assert a["capture"]["soc_version"] == "Ascend950DT"
    assert a["analyses"]["icache"]["status"] == "not_collected"
    assert a["tables"]["ICacheEvents"]["status"] == "empty"
    assert b["tables"]["ExecutedInstructions"]["valid_rows"] == 0
    assert b["analyses"]["vf"]["status"] == "empty"
    assert sim.query(tmp_path, limit=1)["omitted"] == 1
    assert sim.query(tmp_path, member="one.db")["status"] == "missing"
    selected = sim.query(tmp_path, member=a["member"])
    assert selected["status"] == "available" and selected["launch_count"] == 1
    assert first.read_bytes() == original
    assert sorted(p.name for p in base.iterdir()) == [
        ".soc-version",
        "one.db",
        "two.db",
    ]
    assert "launch=4" in sim.table(selected)
    assert len(json.dumps(sim.compact(data))) < len(json.dumps(data))


def test_actual_cores_links_and_masks(tmp_path):
    path = database(tmp_path / "capture.db")
    (item,) = sim.query(path)["launches"]
    assert item["cores"] == [1, 3]
    assert item["tables"]["DispatchTime"]["linked_rows"] == 2
    assert item["facts"]["dispatch_matches"] == item["facts"]["sync_dispatches"] == 1
    assert item["tables"]["MemoryRWAccesses"]["by_core"] == {"3": 1}
    assert item["analyses"]["icache"]["status"] == "empty"
    assert item["analyses"]["ddr"]["status"] == "missing"
    for name in (
        "vf",
        "queue",
        "sync",
        "sync_dispatch",
        "simt_masks",
        "simt_gm",
        "memory",
        "simd_stalls",
    ):
        assert item["analyses"][name]["status"] == "recomputable", name
    assert item["analyses"]["simt_shared"]["status"] == "unknown"
    one = sim.query(path, core=1)["launches"][0]
    assert one["analyses"]["simd_stalls"]["status"] == "recomputable"
    assert one["analyses"]["simt_gm"]["status"] == "unknown"
    three = sim.query(path, core=3)["launches"][0]
    assert three["analyses"]["vf"]["status"] == "unknown"
    assert three["analyses"]["queue"]["status"] == "unknown"
    assert three["tables"]["DispatchTime"]["selected_rows"] == 1
    assert sim.query(path, core=0)["status"] == "missing"


def test_pmu_dictionary_ddr_and_scope(tmp_path):
    path = database(tmp_path / "chip1.db")
    run_sql(
        path,
        """
    CREATE TABLE VfPMUMetrics(MetricId,MetricName);
    INSERT INTO VfPMUMetrics VALUES(3,'m');
    CREATE TABLE VfPMUSummary(CoreId,CoreTypeId,VfId,VfKernelTicks);
    INSERT INTO VfPMUSummary VALUES(1,2,4,99);
    CREATE TABLE VfPMUValues(CoreId,CoreTypeId,VfId,MetricId,MetricValue);
    INSERT INTO VfPMUValues VALUES (1,3,4,3,101);
    CREATE TABLE DdrStateSamples(IntervalStartTick,IntervalEndTick,DataTotalBytes);
    INSERT INTO DdrStateSamples VALUES(0,10,4096);
    """,
    )
    item = sim.query(path)["launches"][0]
    assert item["analyses"]["vf_pmu"]["status"] == "unknown"
    assert item["analyses"]["ddr"]["status"] == "unknown"
    run_sql(
        path,
        """
    UPDATE VfPMUValues SET CoreTypeId=2;
    INSERT INTO KernelInfo VALUES('ddr_state_sample_count',1);
    """,
    )
    item = sim.query(path)["launches"][0]
    assert item["analyses"]["vf_pmu"]["status"] == "recomputable"
    assert item["analyses"]["ddr"]["status"] == "recomputable"
    assert (
        sim.query(path, core=1)["launches"][0]["analyses"]["ddr"]["status"] == "unknown"
    )


def test_csv_actual_rows_win_over_manifest(tmp_path):
    (tmp_path / "ExecutedInstructions.csv").write_text(
        "ExecInstrCoreId,ExecInstrTickStart,ExecInstrTickEnd,ExecInstrName,ExecInstrId\n"
        "2,1,6,VFI,42\n2,9,4,VF,43\n2,,,VF,45\n"
    )
    (tmp_path / "KernelInfo.csv").write_text(
        "KernelInfoAttr,KernelInfoVal\nname,test\nlaunch_id,4\n"
    )
    (tmp_path / "SourceLineMetrics.csv").write_text(
        "FileId,LineNum,TickCount,ExecutionCount\n7,5,1,1\n"
    )
    (tmp_path / "manifest.json").write_text(
        json.dumps(
            {
                "objects": [
                    {"name": "ICacheEvents", "row_count": 0},
                    {"name": "VfPMUValues", "row_count": 0, "error": "export failed"},
                    {"name": "ExecutedInstructions", "row_count": 99},
                    {"name": "DispatchTime", "row_count": 13},
                ]
            }
        )
    )
    data = sim.query(tmp_path)
    assert data["status"] == "partial"
    (item,) = data["launches"]
    assert item["tables"]["ICacheEvents"]["status"] == "declared_empty"
    assert item["tables"]["VfPMUValues"]["status"] == "unknown"
    assert item["tables"]["DispatchTime"]["status"] == "unknown"
    assert item["tables"]["ExecutedInstructions"]["rows"] == 3
    assert item["tables"]["ExecutedInstructions"]["valid_rows"] == 1
    assert item["analyses"]["source"]["outputs"] == ["SourceLineMetrics"]
    assert item["analyses"]["vf"]["status"] == "events"
    assert any("manifest" in i for i in data["issues"])


def test_ambiguous_ids_bad_rows_and_active_sidecar(tmp_path):
    path = database(tmp_path / "raw.db")
    run_sql(
        path,
        """
      INSERT INTO ExecutedInstructions VALUES (1,2,2,'LD',5,8,NULL,1);
      INSERT INTO ExecutedInstructions VALUES (1,2,9007199254740994,'LD',5,8,NULL,1);
      INSERT INTO ICacheEvents VALUES (1,2,5,0),(1,2,5,NULL),(1,2,5,2);
      CREATE VIEW QueueFullEvents AS SELECT 1 FROM absent;
    """,
    )
    (item,) = sim.query(path)["launches"]
    assert item["tables"]["MemoryRWAccesses"]["linked_rows"] == 0
    assert item["analyses"]["simt_gm"]["status"] == "unknown"
    assert (
        item["facts"]["icache_misses"]
        == item["tables"]["ICacheEvents"]["valid_rows"]
        == 1
    )
    assert "QueueFullEvents" in item["missing"]
    run_sql(path, "INSERT INTO KernelInfo VALUES('launch_id',1);")
    assert sim.query(path)["status"] == "ambiguous"
    (tmp_path / "raw.db-wal").write_bytes(b"pending")
    assert sim.query(path)["status"] == "missing"


def test_nested_archive_and_board_same_extension(tmp_path):
    board = pack(
        ("OpBasicInfo.csv", 4, b"Name\nVF\n"),
        ("KernelInfo.csv", 4, b"KernelInfoAttr,KernelInfoVal\nname,test\n"),
    )
    sim_csv = pack(
        (
            "ExecutedInstructions.csv",
            4,
            b"ExecInstrCoreId,ExecInstrTickStart,ExecInstrTickEnd,ExecInstrName\n1,0,1,VF\n",
        )
    )
    path = tmp_path / "test.npu-rep"
    path.write_bytes(board)
    assert sim.query(path)["status"] == "missing"
    path.write_bytes(pack(("board", 1, board), ("sim", 1, sim_csv)))
    data = sim.query(path)
    assert data["launch_count"] == 1
    assert data["launches"][0]["member"] == "sim"
    assert data["launches"][0]["analyses"]["vf"]["status"] == "events"
    assert sim.query(path, member="board")["status"] == "missing"


def test_older_schema_unmatched_receipt_and_truncated_detail(tmp_path):
    record = tmp_path / "raw" / "npusim_demo" / "record"
    path = database(record / "launch.db")
    run_sql(
        path,
        """
        UPDATE KernelInfo SET KernelInfoVal='5' WHERE KernelInfoAttr='contract_version';
        CREATE TABLE QueueFullEvents(CoreId,CoreTypeId,EventBeginTick);
        INSERT INTO QueueFullEvents VALUES(3,1,10);
        CREATE TABLE UbRwStatistics(ExecInstrId,ProcessedBytes,UbAccessType);
        INSERT INTO UbRwStatistics VALUES(9007199254740994,32,'R');
    """,
    )
    log = tmp_path / "record.log"
    log.write_text("[INFO] Collection categories: instr\n")
    receipt = tmp_path / "record-receipt.json"
    receipt.write_text(
        json.dumps({"kind": "npusim_record", "collection_root": "unrelated/record"})
    )
    result = sim.query(tmp_path, limit=2)
    assert result["status"] == "partial"
    item = result["launches"][0]
    assert "collection" not in item["capture"]
    assert item["analyses"]["icache"]["status"] == "empty"
    assert item["analyses"]["ub_traffic"]["status"] == "events"
    assert item["tables"]["QueueFullEvents"]["rows"] == 1
    assert item["tables"]["QueueFullEvents"]["valid_rows"] == 0
    assert len(item["instruction_examples"]) == 2
    assert item["instruction_examples"][1]["id"] == 9007199254740993
    assert item["instruction_examples"][1]["dispatch"] == 4
    assert item["facts"]["dispatch_after_start"] == 1
    assert "instruction_examples" not in sim.compact(result)["launches"][0]
    receipt.write_text(
        json.dumps(
            {
                "kind": "npusim_record",
                "collection_root": str(record),
                "cores": "0-4",
                "features": "bubble",
            }
        )
    )
    capture = sim.query(tmp_path)["launches"][0]["capture"]
    assert capture["features"] == "bubble"
    assert capture["collection"] == ["instr"]
    assert capture["cores"] == "0-4"


def test_invalid_schema_and_log_do_not_prove_collection(tmp_path):
    path = database(tmp_path / "launch.db")
    (tmp_path / "record.log").write_text(
        "[INFO] Collection categories: instr\nCollection categories: \n"
    )
    run_sql(
        path,
        """
        INSERT INTO ExecutedInstructions VALUES (9,1,52,'invalid',33,4,NULL,1);
        INSERT INTO ExecutedInstructions VALUES (2,1,51,3,0,4,NULL,1);
        INSERT INTO ExecutedInstructions VALUES (0,2,60,'SIMT_STG',0,4,'{',1);
        INSERT INTO ExecutedInstructions VALUES (0,2,61,'SIMT_STG',0,4,'{"exec_mask":null,"prdct_mask":0}',1);
    """,
    )
    result = sim.query(tmp_path, core=0)
    assert result["status"] == "partial"
    item = result["launches"][0]
    assert item["facts"]["simt_masks"] == 0
    assert item["tables"]["ExecutedInstructions"]["rows"] == 8
    assert item["tables"]["ExecutedInstructions"]["valid_rows"] == 6
    assert item["analyses"]["icache"]["status"] == "empty"


def test_limit_does_not_hide_matching_core_or_change_status(tmp_path):
    database(tmp_path / "a.db", empty=True)
    database(tmp_path / "b.db", launch=1)
    small = sim.query(tmp_path, core=1, limit=1)
    full = sim.query(tmp_path, core=1, limit=2)
    assert small["status"] == full["status"] == "partial"
    assert small["launches"][0]["member"] == "b.db"
    assert small["launch_count"] == 2 and small["omitted"] == 1
    assert small["issues"] == full["issues"] == []
    assert sim.query(tmp_path, limit=1)["status"] == "partial"


def test_pmu_requires_instruction_on_same_core_and_subcore(tmp_path):
    path = database(tmp_path / "scope.db")
    run_sql(
        path,
        """
        CREATE TABLE VfPMUMetrics(MetricId,MetricName);
        INSERT INTO VfPMUMetrics VALUES(3,'m');
        CREATE TABLE VfPMUSummary(CoreId,CoreTypeId,VfId,VfKernelTicks);
        INSERT INTO VfPMUSummary VALUES(5,2,4,99),(1,3,4,99);
        CREATE TABLE VfPMUValues(CoreId,CoreTypeId,VfId,MetricId,MetricValue);
        INSERT INTO VfPMUValues VALUES (1,2,4,3,101),(5,2,4,3,101),(1,3,4,3,101);
    """,
    )
    for core in (None, 1, 3, 5):
        item = sim.query(path, core=core)["launches"][0]
        assert item["analyses"]["vf_pmu"]["status"] == "unknown"
        assert item["facts"].get("pmu_matches", 0) == 0
    run_sql(path, "INSERT INTO VfPMUSummary VALUES(1,2,4,99);")
    item = sim.query(path)["launches"][0]
    assert item["facts"]["pmu_matches"] == 1
    assert item["analyses"]["vf_pmu"]["status"] == "recomputable"


def test_multiple_dispatches_do_not_prove_queue_sync_or_flow_end(tmp_path):
    path = database(tmp_path / "timing.db")
    run_sql(
        path,
        """
        CREATE TABLE PipeDependency(ExecInstrId,FlowEnd);
        INSERT INTO PipeDependency VALUES (9007199254740993,1);
    """,
    )
    assert sim.query(path)["launches"][0]["facts"]["flow_end_dispatches"] == 1
    run_sql(path, "INSERT INTO DispatchTime VALUES(9007199254740993,1);")
    for core in (None, 1):
        item = sim.query(path, core=core)["launches"][0]
        assert item["instruction_examples"][1]["dispatch"] == "ambiguous"
        assert item["tables"]["DispatchTime"]["valid_rows"] == 4
        for fact in ("dispatch_matches", "sync_dispatches", "flow_end_dispatches"):
            assert item["facts"].get(fact, 0) == 0
        assert item["analyses"]["sync_dispatch"]["status"] == "unknown"
        assert item["analyses"]["queue"]["status"] == "unknown"


def test_subcore_mismatch_preserves_input_but_cannot_support_analysis(tmp_path):
    path = database(tmp_path / "mismatch.db")
    run_sql(
        path,
        """
        INSERT INTO ICacheEvents VALUES (1,3,5,0);
        CREATE TABLE QueueFullEvents(CoreId,CoreTypeId,EventBeginTick,EventEndTick);
        INSERT INTO QueueFullEvents VALUES (1,3,4,5);
        ALTER TABLE DispatchTime ADD COLUMN CoreTypeId;
        UPDATE DispatchTime SET CoreTypeId=3;
    """,
    )
    for core in (None, 1):
        item = sim.query(path, core=core)["launches"][0]
        for name in ("icache", "queue_full", "queue"):
            assert item["analyses"][name]["status"] == "unknown"
        assert item["tables"]["ICacheEvents"]["valid_rows"] == 1
        assert item["tables"]["QueueFullEvents"]["valid_rows"] == 1
    run_sql(
        path,
        """
        UPDATE QueueFullEvents SET CoreTypeId=2;
        UPDATE ICacheEvents SET CoreTypeId=2;
        UPDATE DispatchTime SET CoreTypeId=2;
    """,
    )
    item = sim.query(path, core=1)["launches"][0]
    for name in ("icache", "queue_full", "queue"):
        assert item["analyses"][name]["status"] == "recomputable"


def test_ambiguous_dictionaries_and_vf_ids_are_not_joined(tmp_path):
    path = database(tmp_path / "dictionaries.db")
    run_sql(
        path,
        """
        INSERT INTO SIMDStallReasonTypes VALUES (6,'Other');
        CREATE TABLE CoreTypes(CoreTypeId,CoreTypeName);
        INSERT INTO CoreTypes VALUES(2,'Vector'),(2,'Scalar'),(3,'AIV1');
        CREATE TABLE VfPMUMetrics(MetricId,MetricName);
        INSERT INTO VfPMUMetrics VALUES(3,'m'),(3,'n'),(4,'p');
        CREATE TABLE VfPMUSummary(CoreId,CoreTypeId,VfId,VfKernelTicks);
        INSERT INTO VfPMUSummary VALUES(1,2,4,99),(1,2,5,88),(1,2,5,77);
        CREATE TABLE VfPMUValues(CoreId,CoreTypeId,VfId,MetricId,MetricValue);
        INSERT INTO VfPMUValues VALUES (1,2,4,3,101),(1,2,5,4,10);
    """,
    )
    result = sim.query(path)
    assert result["status"] == "partial"
    assert len([i for i in result["issues"] if "duplicate keys" in i]) == 4
    item = result["launches"][0]
    assert item["core_types"] == {"3": "AIV1"}
    assert item["analyses"]["simd_stalls"]["status"] == "unknown"
    assert item["analyses"]["vf_pmu"]["status"] == "unknown"


def test_negative_keys_cannot_enable_replay(tmp_path):
    path = database(tmp_path / "negative.db", empty=True)
    run_sql(
        path,
        """
        INSERT INTO ExecutedInstructions VALUES
            (1,2,-7,'VF',0,5,NULL,1),
            (1,-2,8,'VF',0,5,NULL,1),
            (1,2,9,'VF',0,5,NULL,-3);
    """,
    )
    item = sim.query(path)["launches"][0]
    assert item["tables"]["ExecutedInstructions"]["valid_rows"] == 0
    assert item["analyses"]["vf"]["status"] == "unknown"
