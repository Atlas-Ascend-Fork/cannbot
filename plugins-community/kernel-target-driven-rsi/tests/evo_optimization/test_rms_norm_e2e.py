# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Offline checks for the Ascend310P3 RMSNorm walkthrough."""

import json
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from campaign_foundation.staged import OptimizationConfig
from examples.ascend310p3 import evaluate_310p3 as evaluator
from examples.ascend310p3.rms_norm.e2e import run
from scripts import prepare_310p3_rms_norm as rms
from scripts import standalone_baseline


@pytest.mark.parametrize("custom", [True, False])
def test_preparation_and_prompt_share_inputs(tmp_path, monkeypatch, custom):
    work = tmp_path / "example run"
    config = run.EXAMPLE / "optimization.json" if custom else None
    expected = config or rms.PLUGIN_ROOT / "config/optimization.json"
    settings = OptimizationConfig.load(expected)
    monkeypatch.setattr(rms, "cann_version", lambda _: "9.2.0")
    monkeypatch.setattr(rms.subprocess, "check_output", lambda *a, **k: b'{"profile":"profile.json"}')

    def measure(folder, campaign, baseline, adapter, *, target_ratio):
        rows = []
        for case in campaign["cases"]:
            case.update(baseline_us=10, target_us=7 * target_ratio)
            rows.append(dict(case_id=case["case_id"], passed=True, elapsed_us=10))
        (folder / "report-2.json").write_text(json.dumps(dict(operator="rms_norm", cases=rows)))

    monkeypatch.setattr(standalone_baseline, "measure_anchors", measure)
    guidance = run.EXAMPLE / "guidance.md" if custom else None
    receipt = rms.prepare(work / "inputs", 1, config, guidance)
    campaign = json.loads(Path(receipt["campaign"]).read_bytes())
    assert campaign["device"] == "1"
    if guidance:
        assert campaign["description"].endswith(guidance.read_text(encoding="utf-8").strip())
    assert campaign["max_candidates"] == 1 + settings.max_cycles
    assert campaign["max_cycles"] == 3 + settings.max_cycles * (1 + 2 * settings.improvement_repeats)
    execute, verify = run.commands(rms.PLUGIN_ROOT, work, receipt)
    assert execute[execute.index("--config") + 1] == str(expected)
    assert verify == execute[:execute.index("--baseline-source")] + ["--verify"]
    prompt = (run.EXAMPLE / "prompt.md").read_text().format(
        execute=shlex.join(execute), verify=shlex.join(verify),
    )
    blocks = [part.split("```")[0] for part in prompt.split("```bash")[1:]]
    assert [shlex.split(block) for block in blocks] == [execute, verify]


def test_recompute_recorded_score():
    subprocess.run([sys.executable, run.EXAMPLE / "compare.py"], check=True)


def test_provider_failure_preserves_independent_check(tmp_path, monkeypatch):
    root = tmp_path / "crc-campaign"
    root.mkdir()
    (root / "optimization-result.json").write_text("{}")
    monkeypatch.setattr(run.subprocess, "check_output", lambda args, cwd: b'{"status":"succeeded"}')
    with pytest.raises(RuntimeError, match="CannBot exited 1"):
        run.finish(tmp_path, ["verify"], 1)
    assert json.loads((tmp_path / "verification.json").read_bytes())["status"] == "succeeded"


@pytest.mark.parametrize("operator", ["RsiAddMul310P", "rms_norm"])
def test_example_build_checks_both_harness_files(tmp_path, monkeypatch, operator):
    kernel, digest = evaluator.KERNELS[operator]
    example = Path(evaluator.__file__).parent
    harness = example / "rms_norm" if operator == "rms_norm" else example
    monkeypatch.setattr(evaluator, "HARNESS", harness / "harness.cpp")
    commands = []
    monkeypatch.setattr(evaluator.subprocess, "run", lambda args, **kwargs: commands.append(args))
    executable = tmp_path / kernel
    evaluator.build(tmp_path, kernel, digest, executable)
    assert f"{kernel}.asc" in commands[0]
    for name in ("COMMON", "HARNESS"):
        with monkeypatch.context() as patch:
            patch.setattr(evaluator, name, Path(__file__))
            with pytest.raises(ValueError, match="SHA256 mismatch"):
                evaluator.build(tmp_path, kernel, digest, executable)
    assert len(commands) == 1
