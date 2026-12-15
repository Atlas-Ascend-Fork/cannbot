#!/usr/bin/env python3
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Install the plugin, prepare RMSNorm, run CannBot and verify the publication."""

import argparse
import json
import logging
from pathlib import Path
import shlex
import shutil
import subprocess
import sys


EXAMPLE = Path(__file__).resolve().parent
REPO = EXAMPLE.parents[5]
NAME = "kernel-target-driven-rsi"


def commands(plugin, work, inputs):
    common = [
        sys.executable, str(plugin / "scripts/run_optimization.py"),
        "--campaign", inputs["campaign"], "--root", str(work / "crc-campaign"),
        "--agent-settings", inputs["agent_settings"],
    ]
    execute = [
        *common, "--baseline-source", inputs["baseline_source"],
        "--reference", inputs["reference"], "--profile", inputs["profile"],
        "--config", inputs["config"], "--agent-provider", "opencode",
    ]
    return execute, [*common, "--verify"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True, help="new project directory")
    parser.add_argument("--device", type=int, default=0, help="AscendCL logical device index")
    args = parser.parse_args()
    work = args.work_dir.resolve()
    installer = REPO / "script/bin/cannbot.js"
    orchestrator = REPO / "harness/workflow-orchestrator/scripts/orchestrator.py"
    if not installer.is_file() or not orchestrator.is_file():
        parser.error("run this example from the CannBot checkout")
    if work.exists() or work.is_relative_to(REPO):
        parser.error("choose a new --work-dir outside the checkout")
    if args.device < 0:
        parser.error("--device must be nonnegative")
    for tool in ("node", "opencode", "bisheng"):
        if not shutil.which(tool):
            parser.error(f"{tool} missing from PATH (source the CANN environment first)")

    work.mkdir(parents=True)
    subprocess.run([
        "node", installer, "install", NAME, "--source", REPO,
        "--tool", "opencode", "--target", work,
    ], check=True, cwd=REPO)
    plugin = work / ".cannbot/plugins" / NAME
    scripts = plugin / "scripts"
    example = plugin / EXAMPLE.relative_to(REPO / "plugins-community" / NAME)
    receipt = work / "preparation.json"
    with receipt.open("w") as output:
        subprocess.run([
            sys.executable, scripts / "prepare_310p3_rms_norm.py",
            "--output", work / "inputs", "--device", str(args.device),
            "--config", example / "optimization.json",
            "--guidance", example / "guidance.md",
        ], check=True, cwd=work, stdout=output)

    execute, verify = commands(plugin, work, json.loads(receipt.read_bytes()))
    prompt = (example / "prompt.md").read_text(encoding="utf-8").format(
        execute=shlex.join(execute), verify=shlex.join(verify),
    )
    (work / "prompt.md").write_text(prompt, encoding="utf-8")
    logging.info("Starting CannBot with %s", work / "prompt.md")
    workflow = subprocess.run([
        sys.executable, scripts / "run_workflow.py", "--orchestrator", orchestrator,
        "--yaml", plugin / "workflows" / f"{NAME}.yaml", "--work-dir", work,
        "--provider", "opencode", "--prompt", prompt,
    ], cwd=work)
    try:
        finish(work, verify, workflow.returncode)
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")


def finish(work, verify, returncode):
    # A provider may disconnect after CRC publishes but before the verdict.
    # Preserve the independent check without masking a failed workflow.
    published = (work / "crc-campaign/optimization-result.json").is_file()
    if published:
        result = subprocess.check_output(verify, cwd=work)
        (work / "verification.json").write_bytes(result)
        logging.info("%s", result.decode().rstrip())
    if returncode:
        raise RuntimeError(f"CannBot exited {returncode}. Inspect {work / '.workflow'}")
    status = json.loads((work / ".workflow/status.json").read_bytes())
    if status["tasks"][NAME]["status"] != "pass":
        raise RuntimeError("CannBot did not pass the RMSNorm workflow")
    if not published:
        raise RuntimeError("Missing verified publication")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    main()
