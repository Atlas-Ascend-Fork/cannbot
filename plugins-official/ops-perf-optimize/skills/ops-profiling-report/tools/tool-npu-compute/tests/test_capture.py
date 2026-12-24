# -----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# -----------------------------------------------------------------------------------------------------------

"""Acquisition tests use only the public CLI contract, without a board or SDK."""

import importlib.util
import json
from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
spec = importlib.util.spec_from_file_location(
    "collect_npu_compute", SCRIPTS / "capture.py"
)
capture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(capture)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    tool = tmp_path / "tool with spaces"
    tool.write_text("""#!/usr/bin/env python3
from pathlib import Path
import os,sys
args=sys.argv[1:]
if args == ['--help']:
    print('npu-compute --section --import')
elif args == ['--list-sections']:
    print('SourceCounter\\nPmSampling\\nArithmeticUtilization')
elif '--import' in args:
    root=Path(args[args.index('--export')+1])/'unique-import'
    root.mkdir()
    if os.environ.get('PARTIAL')=='1':
        (root/'collection-status.json').write_text('{"complete":false,"issues":["missing data"]}')
    print('npu-compute: unpacked= '+str(root))
else:
    out=Path(args[args.index('--export')+1])
    out.write_bytes(b'archive')
    print('npu-compute: report= '+str(out))
    sys.exit(int(os.environ.get('CAPTURE_RC','0')))
""")
    tool.chmod(0o755)
    monkeypatch.setattr(
        capture.device_context, "probe", lambda app, env: {"application_device": app}
    )
    cfg = tmp_path / "context.json"
    cfg.write_text(
        json.dumps(
            dict(
                case_id="case",
                cwd=str(tmp_path),
                runner=[sys.executable, "runner with spaces.py"],
                application_device=0,
                sections=["SourceCounter"],
            )
        )
    )
    return tool, cfg, tmp_path


def invoke(setup, name, action, *args):
    tool, _, root = setup
    out = root / name
    rc = capture.main([action, "--tool", str(tool), "--out", str(out), *map(str, args)])
    return rc, json.loads((out / "capture-receipt.json").read_text())


def test_capture_and_verified_import(setup):
    _, cfg, root = setup
    rc, result = invoke(setup, "run", "capture", "--context", cfg)
    assert rc == 0 and result["source"] == "Board"
    assert result["sections"] == ["SourceCounter"]
    assert result["actions"][1]["argv"][-2:] == [
        sys.executable,
        "runner with spaces.py",
    ]
    assert (
        result["actions"][1]["cwd"] == str(root)
        and result["actions"][1]["returncode"] == 0
    )
    command = result["actions"][1]["argv"]
    assert command[command.index("--cache-control") + 1] == "none"
    assert command[command.index("--section") + 1] == "SourceCounter"
    assert (
        result["tool_elapsed_seconds"]
        == sum(a["elapsed_s"] for a in result["actions"])
        > 0
    )
    assert Path(result["collection_root"]).parent == root / "run/raw"
    moved_archive = Path(result["archive"]["path"]).rename(root / "moved.npu-rep")
    rc, imported = invoke(
        setup,
        "unpacked",
        "import",
        "--archive",
        moved_archive,
        "--capture-receipt",
        root / "run/capture-receipt.json",
    )
    assert rc == 0 and imported["source"] == "Board" and imported["case_id"] == "case"
    moved_archive.write_bytes(b"post-capture change")
    rc, invalid = invoke(
        setup,
        "tampered",
        "import",
        "--archive",
        moved_archive,
        "--capture-receipt",
        root / "run/capture-receipt.json",
    )
    assert rc and invalid["status"] == "failed"


def test_partial_capture_retains_original_and_returncode(setup, monkeypatch):
    _, cfg, _ = setup
    monkeypatch.setenv("CAPTURE_RC", "3")
    monkeypatch.setenv("PARTIAL", "1")
    rc, result = invoke(setup, "run", "capture", "--context", cfg)
    assert rc and result["status"] == "partial"
    assert result["actions"][1]["returncode"] == 3
    assert (
        Path(result["archive"]["path"]).exists()
        and Path(result["collection_root"]).is_dir()
    )
    rc, imported = invoke(
        setup, "ambiguous", "import", "--archive", result["archive"]["path"]
    )
    assert rc and imported["source"] == "Unknown" and imported["status"] == "partial"


def test_unsupported_section_not_launched(setup):
    _, cfg, root = setup
    data = json.loads(cfg.read_text())
    data["sections"] = ["Occupancy"]
    cfg.write_text(json.dumps(data))
    rc, result = invoke(setup, "run", "capture", "--context", cfg)
    assert rc and result["status"] == "failed" and "Occupancy" in result["reason"]
    assert len(result["actions"]) == 1 and not (root / "run/capture.npu-rep").exists()
    assert (
        capture.main(["capture", "--out", str(root / "run"), "--context", str(cfg)])
        != 0
    )


@pytest.mark.parametrize(
    "override",
    [
        {"cache_control": "all"},
        {"sections": []},
        {"sections": ["L2Cache"]},
        {"set": "full"},
        {"sections": ["SourceCounter", "PmSampling"]},
        {"sections": ["ArithmeticUtilization"]},
        {"extra_options": ["--cache-control", "all"]},
        {"sections": ["Pipeline"]},
    ],
)
def test_capture_rejects_non_delta_before_launch(setup, override):
    _, cfg, _ = setup
    cfg.write_text(json.dumps(json.loads(cfg.read_text()) | override))
    rc, result = invoke(setup, "run", "capture", "--context", cfg)
    assert rc == 2 and not result["actions"]


def test_native_sections_without_context(setup):
    """Native acquisition is independent of the existing supplemental report scope."""
    rc, run = invoke(
        setup,
        "native",
        "native",
        "--section",
        "PmSampling",
        "--section",
        "ArithmeticUtilization",
        "--section",
        "PmSampling",
        "--",
        "runner",
        "--section",
        "application-flag",
    )
    assert rc == 0
    assert run["sections"] == ["PmSampling", "ArithmeticUtilization"]
    assert run["conditions"]["device_binding"]["application_device"] == 0
    args = run["actions"][1]["argv"]
    assert args[-4:] == ["--", "runner", "--section", "application-flag"]
    assert args[1:5] == [
        "--section",
        "PmSampling",
        "--section",
        "ArithmeticUtilization",
    ]
    rc, missing = invoke(
        setup, "unavailable", "native", "--section", "Missing", "--", "runner"
    )
    assert rc and len(missing["actions"]) == 1 and "PmSampling" in missing["reason"]
    rc, empty = invoke(setup, "empty", "native", "--section", "PmSampling", "--")
    assert rc and not empty["actions"]


def test_native_application_replay(setup):
    tool, _, _ = setup
    tool.write_text(tool.read_text().replace("ArithmeticUtilization", "Communication"))
    rc, result = invoke(
        setup,
        "comm",
        "native",
        "--section",
        "Communication",
        "--application-device",
        "1",
        "--",
        "./run",
    )
    assert rc == 0 and result["protocol"]["replay_mode"] == "application"
    assert "--cache-control" not in result["actions"][1]["argv"]
    assert result["conditions"]["device_binding"]["application_device"] == 1
    rc, mixed = invoke(
        setup,
        "mixed",
        "native",
        "--section",
        "Communication",
        "--section",
        "PmSampling",
        "--",
        "runner",
    )
    assert rc == 2 and len(mixed["actions"]) == 1
