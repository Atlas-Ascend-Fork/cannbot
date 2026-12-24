# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Offline simulator fixtures for per-launch selection and tick accounting."""

import json
import sqlite3
from contextlib import closing

import prof_hotspots


def test_core_filter_and_source_rows(tmp_path):
    (tmp_path / "ExecutedInstructions.csv").write_text(
        "ExecInstrCoreId,CoreTypeId,InstrTypeId,ExecInstrName,SourceInstrAddr,"
        "ExecInstrTickStart,ExecInstrTickEnd,ExecInstrId,ExecInstrIsDurationExcluded\n"
        "0,0,0,MOV,0,10,15,9007199254740992,0\n"
        "0,1,0,MOV,0,11,17,9007199254740993,0\n"
        "1,1,0,MOV,0,10,12,4,0\n"
        "0,1,1,SYNC,4,11,12,6,1\n"
    )
    (tmp_path / "KernelInfo.csv").write_text(
        "KernelInfoAttr,KernelInfoVal\nexec_time_ticks,7\nname,test\n"
    )
    (tmp_path / "CoreTypes.csv").write_text("CoreTypeId,CoreTypeName\n0,AIV0\n1,AIV1\n")
    (tmp_path / "InstrTypes.csv").write_text(
        "InstrTypeId,InstrTypeName\n0,MTE2\n1,SYNC\n"
    )
    (tmp_path / "AsmMetrics.csv").write_text(
        "PC,InstrName,FileId,LineNum,TickCount,ExecutionCount\n"
        "0,MOV,1,2,13,3\n4,SYNC,1,2,1,1\n8,ADD,1,3,,0\n"
    )
    (tmp_path / "SourceLineMetrics.csv").write_text(
        "FileId,LineNum,TickCount,ExecutionCount\n1,2,14,4\n"
    )
    (tmp_path / "PipeDependency.csv").write_text(
        "ExecInstrId,FlowEnd\n9007199254740992,0\n9007199254740993,1\n6,1\n"
    )
    (tmp_path / "DispatchTime.csv").write_text(
        "ExecInstrId,DispatchTimeTick\n9007199254740993,9\n"
    )
    data = prof_hotspots.query(tmp_path, limit=1)
    assert data["status"] == "available"
    ins = data["instructions"]
    assert ins["ticks"] == 14 and data["kernel"]["exec_time_ticks"] == "7"
    assert ins["duration_excluded_rows_in_sum"] == 1
    assert ins["dependencies"]["wait_ids"] == 2
    assert ins["dependencies"]["with_dispatch"] == 1
    assert ins["dependencies"]["max_delay_ticks"] == 2
    assert ins["asm_comparison"] == {"matched": 2, "compared": 2}
    assert len(ins["top"]) == 1
    assert ins["top"][0]["pc"] == "0x0"
    assert ins["top"][0]["by_core"] == {"0/AIV0": 5, "0/AIV1": 6, "1/AIV1": 2}
    assert ins["top"][0]["by_pipe"] == {"MTE2": 13}
    assert data["source_lines"]["top"][0]["ticks"] == 14
    scoped = prof_hotspots.query(tmp_path, core=0)
    assert scoped["instructions"]["ticks"] == 12
    assert scoped["source_lines"]["top"][0]["ticks"] == 12
    assert "asm_comparison" not in scoped["instructions"]
    assert "extras" not in scoped
    assert prof_hotspots.query(tmp_path, core=2)["status"] == "missing"


def test_read_sqlite_launch_boundaries(tmp_path):
    for i in (1, 2):
        with closing(sqlite3.connect(tmp_path / f"{i}.db")) as db:
            db.execute(
                "CREATE TABLE ExecutedInstructions (ExecInstrCoreId,SourceInstrAddr,"
                "ExecInstrTickStart,ExecInstrTickEnd)"
            )
            db.execute("INSERT INTO ExecutedInstructions VALUES (0,8,1,?)", (i + 1,))
            db.commit()
    original = (tmp_path / "1.db").read_bytes()
    assert prof_hotspots.query(tmp_path)["status"] == "ambiguous"
    assert prof_hotspots.query(tmp_path, member="1.db")["instructions"]["ticks"] == 1
    assert prof_hotspots.query(tmp_path / "2.db")["instructions"]["ticks"] == 2
    assert prof_hotspots.query(tmp_path, member="9.db")["status"] == "missing"
    assert (tmp_path / "1.db").read_bytes() == original
    assert len(list(tmp_path.iterdir())) == 2
    (tmp_path / "1.db-wal").write_bytes(b"pending")
    assert prof_hotspots.query(tmp_path / "1.db")["status"] == "missing"


def test_aggregate_only_and_unknown_values(tmp_path):
    (tmp_path / "manifest.json").write_text(
        json.dumps({"objects": [{"name": "TraceBubbles", "row_count": 0}]})
    )
    (tmp_path / "AsmMetrics.csv").write_text(
        "PC,TickCount,ExecutionCount,LineNum,FileId\n0x10000000000001,4,2,0,4\n2,,0,2,3\n"
    )
    data = prof_hotspots.query(tmp_path)
    assert data["instructions"]["source"] == "AsmMetrics"
    assert data["instructions"]["top"][0]["pc"] == "0x10000000000001"
    assert not data["instructions"]["mapped_pcs"]
    assert data["extras"]["TraceBubbles"]["status"] == "declared_empty"
    assert prof_hotspots.query(tmp_path, core=0)["status"] == "missing"


def test_corrupt_rows_and_mismatching_export(tmp_path):
    (tmp_path / "ExecutedInstructions.csv").write_text(
        "SourceInstrAddr,ExecInstrTickStart,ExecInstrTickEnd\n0,4,7\n4,3,2\n5,2,\n"
    )
    (tmp_path / "AsmMetrics.csv").write_text("PC,TickCount,ExecutionCount\n0,4,1\n")
    data = prof_hotspots.query(tmp_path)
    assert data["status"] == "partial"
    assert data["instructions"]["ticks"] == 3
    assert data["instructions"]["asm_comparison"]["matched"] == 0
    assert "2 invalid" in data["issues"][0]


def test_debug_locations_require_unambiguous_pc(tmp_path):
    (tmp_path / "ExecutedInstructions.csv").write_text(
        "ExecInstrCoreId,SourceInstrAddr,ExecInstrTickStart,ExecInstrTickEnd\n0,4,0,5\n0,8,5,6\n"
    )
    (tmp_path / "DebugInfo.csv").write_text(
        "DebugInfoId,SourceFileId,DebugInfoLineNum\n0,1,7\n1,2,7\n"
    )
    (tmp_path / "SourceInstructions.csv").write_text(
        "SourceInstrAddr,DebugInfoId\n4,0\n4,1\n8,1\n"
    )
    result = prof_hotspots.query(tmp_path, core=0)
    assert result["status"] == "partial"
    assert result["instructions"]["mapped_pcs"] == 1
    assert result["instructions"]["ticks"] == 6
    assert result["source_lines"]["top"] == [
        {"line": 7, "file_id": "2", "path": None, "ticks": 1, "executions": 1}
    ]


def test_sqlite_signature_over_extension(tmp_path):
    path = tmp_path / "kernel"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE AsmMetrics (PC,TickCount,ExecutionCount)")
        db.execute("INSERT INTO AsmMetrics VALUES (4,8,1)")
        db.commit()
    assert prof_hotspots.query(path)["instructions"]["ticks"] == 8


def test_repeated_kernel_is_ambiguous(tmp_path):
    (tmp_path / "KernelInfo.csv").write_text(
        "KernelInfoAttr,KernelInfoVal\nlaunch_id,0\nname,x\nlaunch_id,1\nname,y\n"
    )
    (tmp_path / "AsmMetrics.csv").write_text(
        "PC,TickCount,ExecutionCount\n0,3,1\n4,5,1\n"
    )
    data = prof_hotspots.query(tmp_path)
    assert data["status"] == "ambiguous"
    assert data["kernel_candidates"]["launch_id"] == ["0", "1"]
    assert data["kernel_candidates"]["name"] == ["x", "y"]
    assert "AsmMetrics" in data["tables"]
    assert "instructions" not in data


def test_duplicate_aggregate_retains_distinct_rows(tmp_path):
    (tmp_path / "AsmMetrics.csv").write_text(
        "PC,TickCount,ExecutionCount\n4,3,1\n0x4,100,2\n8,2,1\n"
    )
    (tmp_path / "SourceLineMetrics.csv").write_text(
        "FileId,LineNum,TickCount,ExecutionCount\n1,2,3,1\n1,2,6,1\n2,2,2,1\n"
    )
    data = prof_hotspots.query(tmp_path)
    assert data["status"] == "partial"
    assert data["instructions"]["ticks"] == 2
    assert data["source_lines"]["lines"] == 1
    assert any(
        "AsmMetrics" in issue and "duplicate" in issue for issue in data["issues"]
    )
    assert any("SourceLineMetrics" in issue for issue in data["issues"])


def test_manifest_mismatch_and_strict_csv(tmp_path):
    (tmp_path / "manifest.json").write_text(
        json.dumps({"objects": [{"name": "ExecutedInstructions", "row_count": 2}]})
    )
    (tmp_path / "ExecutedInstructions.csv").write_text(
        "SourceInstrAddr,ExecInstrTickStart,ExecInstrTickEnd\n0,2,5\n"
    )
    data = prof_hotspots.query(tmp_path)
    assert data["status"] == "partial" and data["instructions"]["ticks"] == 3
    assert "manifest declares 2 rows, read 1" in data["issues"][0]
    (tmp_path / "AsmMetrics.csv").write_text(
        "PC,TickCount,ExecutionCount\n4,3,1,bad\n8,2\n"
    )
    data = prof_hotspots.query(tmp_path)
    assert any("incorrect column count" in issue for issue in data["issues"])
