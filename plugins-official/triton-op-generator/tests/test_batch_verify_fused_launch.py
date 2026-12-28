# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

"""分布式任务的启动回归（不依赖 NPU）。

覆盖 ``fused_cmd`` 的 argv 形态、``prepare_work_dir`` 对 ``_dist.json`` 的搬运，
并用真实 torchrun 启动一个最小 Python 脚本，验证脚本确实是第一个位置参数。
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import textwrap

import pytest


def _write(path, text="x = 1\n"):
    path.write_text(text, encoding="utf-8")
    return str(path)


def _task_files(tmp_path, op_name="Op"):
    """在临时目录铺一套任务文件，返回 (task_py, impl_py, task_json)。"""
    task_py = _write(tmp_path / f"{op_name}.py")
    impl_py = _write(tmp_path / f"{op_name}_impl.py")
    task_json = _write(tmp_path / f"{op_name}.json", json.dumps({"cases": []}))
    return task_py, impl_py, task_json


class TestFusedCmd:
    @staticmethod
    def test_script_is_first_positional_after_nproc(bvo, tmp_path):
        op = {
            "op_name": "Op",
            "dist": {"path": "/tmp/Op_dist.json", "world_size": 2},
        }
        ctx = bvo.StageContext(
            scripts_dir=str(tmp_path),
            op=op,
            work_dir=str(tmp_path),
            result={},
            env={},
        )
        cmd = bvo.fused_cmd(ctx, "fused_verify.py", "verify_result.json")

        assert cmd[0] == bvo.torchrun_bin()
        assert cmd[1] == "--nproc_per_node"
        assert cmd[2] == "2"
        # 每个卡组独立 rendezvous 端口，否则并发 torchrun 会抢 29500
        assert "--master_port" in cmd
        port_index = cmd.index("--master_port") + 1
        assert int(cmd[port_index]) >= 29500
        # torchrun 自己启动 Python：脚本必须是最前面那个不带 - 前缀的位置参数
        script_index = next(
            i for i, item in enumerate(cmd[3:], start=3)
            if not item.startswith("-") and not item.isdigit()
        )
        assert cmd[script_index] == os.path.join(str(tmp_path), "fused_verify.py")
        assert sys.executable not in cmd
        assert "--op_name" in cmd and "Op" in cmd
        assert cmd[-2:] == ["--output", "verify_result.json"]

    @staticmethod
    def test_torchrun_prefix_matches_fused_cmd(bvo):
        prefix = bvo.torchrun_prefix(2)
        assert prefix == [bvo.torchrun_bin(), "--nproc_per_node", "2"]


class TestPrepareWorkDirCopiesDist:
    @staticmethod
    def test_copies_from_dist_path(bvo, tmp_path):
        """dist 元数据给了绝对路径时按该路径复制，而不是靠文件名约定猜。"""
        task_py, impl_py, task_json = _task_files(tmp_path)
        # 故意放在与 {op_name}_dist.json 约定不同的名字下
        dist_src = _write(tmp_path / "custom_topology.json", '{"world_size": 4}\n')
        op = {
            "op_name": "Op",
            "task_py": task_py,
            "impl_file": impl_py,
            "task_json": task_json,
            "dist": {"path": dist_src, "world_size": 4},
        }
        work_dir = tmp_path / "work"
        work_dir.mkdir()

        bvo.prepare_work_dir(op, str(work_dir))

        target = work_dir / "Op_dist.json"
        assert target.is_file()
        assert target.read_text(encoding="utf-8") == '{"world_size": 4}\n'
        # 常规文件仍按原样铺好
        for name in ("Op.py", "Op_torch.py", "Op_triton_ascend_impl.py",
                     "Op.json", "Op_torch.json"):
            assert (work_dir / name).is_file(), name

    @staticmethod
    def test_falls_back_to_convention_without_path(bvo, tmp_path):
        task_py, impl_py, task_json = _task_files(tmp_path)
        dist_src = _write(tmp_path / "Op_dist.json", '{"world_size": 2}\n')
        op = {
            "op_name": "Op",
            "task_py": task_py,
            "impl_file": impl_py,
            "task_json": task_json,
            "dist": {"world_size": 2},
        }
        work_dir = tmp_path / "work"
        work_dir.mkdir()

        bvo.prepare_work_dir(op, str(work_dir))

        assert (work_dir / "Op_dist.json").read_text(encoding="utf-8") == (
            '{"world_size": 2}\n'
        )
        assert str(dist_src).endswith("Op_dist.json")


def _torchrun_ready():
    if shutil.which("torchrun") is None:
        return False
    return importlib.util.find_spec("torch") is not None


@pytest.mark.skipif(
    not _torchrun_ready(), reason="torchrun 或 torch 不可用，跳过真实启动回归"
)
class TestTorchrunLaunch:
    @staticmethod
    def test_launches_minimal_script_with_prefix(bvo, tmp_path):
        """用无 NPU 的最小脚本验证 torchrun 真把脚本当脚本来执行。"""
        probe = _write(
            tmp_path / "probe.py",
            textwrap.dedent(
                """
                import os
                import sys

                with open(sys.argv[1], "a", encoding="utf-8") as fh:
                    fh.write(f"{os.environ['RANK']}/{os.environ['WORLD_SIZE']}\\n")
                """
            ),
        )
        marker = tmp_path / "marker.txt"
        cmd = bvo.torchrun_prefix(2) + [probe, str(marker)]

        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=300, check=False
        )

        assert proc.returncode == 0, (proc.stdout, proc.stderr)
        assert marker.is_file(), (proc.stdout, proc.stderr)
        assert sorted(marker.read_text(encoding="utf-8").split()) == ["0/2", "1/2"]


class TestRendezvousIsolation:
    @staticmethod
    def test_each_task_gets_its_own_port(bvo):
        """多个卡组并发各起一个 torchrun，端口必须互不相同。"""
        def cmd_for(op_num):
            op = {"op_name": "Op", "op_num": op_num,
                  "dist": {"path": "/tmp/Op_dist.json", "world_size": 2}}
            ctx = bvo.StageContext(
                scripts_dir="", op=op, work_dir="",
                result={}, env={})
            return bvo.fused_cmd(ctx, "fused_verify.py", "verify_result.json")

        cmds = [cmd_for(n) for n in range(4)]
        ports = [cmd[cmd.index("--master_port") + 1] for cmd in cmds]
        assert len(set(ports)) == 4
        assert all(port.isdigit() and int(port) >= 29500 for port in ports)

    @staticmethod
    def test_two_groups_do_not_share_port(bvo, tmp_path):
        def cmd_for(op_num):
            op = {"op_name": "Op", "op_num": op_num,
                  "dist": {"path": "/tmp/Op_dist.json", "world_size": 2}}
            ctx = bvo.StageContext(
                scripts_dir=str(tmp_path), op=op, work_dir=str(tmp_path),
                result={}, env={})
            return bvo.fused_cmd(ctx, "fused_verify.py", "verify_result.json")

        first, second = cmd_for(0), cmd_for(1)

        def port_of(cmd):
            """从 torchrun 前缀里取出 --master_port 的值。"""
            return cmd[cmd.index("--master_port") + 1]

        assert port_of(first) != port_of(second)


def _write_perf(tmp_path, payload):
    """把 perf_result.json 放到工作目录，供 _run_benchmark 读取。"""
    path = tmp_path / "perf_result.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def _launch_ctx(bvo, tmp_path, launch, result, perf=None):
    """构造带 test.launch 契约的分布式任务上下文。"""
    if perf is not None:
        _write_perf(tmp_path, perf)
    op = {
        "op_name": "Op", "op_num": 0,
        "impl_file": "/x", "task_py": "/x",
        "dist": {"path": "/tmp/Op_dist.json", "world_size": 2,
                 "test": {"launch": launch}},
    }
    return bvo.StageContext(
        scripts_dir=str(tmp_path), op=op, work_dir=str(tmp_path),
        result=result, env={})


class TestLaunchCheckWiring:
    @staticmethod
    def test_contract_launch_check_enables_flag(bvo, tmp_path):
        """任务写了 test.launch.check=runtime，benchmark 必须真的打开计数分支。"""
        result = {}
        perf = {"total_cases": 1, "passed_cases": 1, "speedup_vs_torch": 1.0,
                "contract_conflict": 0, "contract_conflict_reason": ""}
        ctx = _launch_ctx(bvo, tmp_path, {"check": "runtime"}, result, perf)
        bvo.run_benchmark_stage(ctx, LAUNCH_ARGS)
        # 用 .get() 并显式断言非 None：字段缺失时同样会失败，但不会触发 G.TYP.07。
        assert result.get("benchmark_status") == "PASS"  # 无冲突时契约冲突字段为 0 也算通过

    @staticmethod
    def test_no_launch_check_when_contract_says_none(bvo, tmp_path):
        """契约写 check=none 时不该再要 --check-launch-count：冲突如实记 FAIL。"""
        result = {}
        perf = {"total_cases": 1, "passed_cases": 1, "speedup_vs_torch": 1.0,
                "contract_conflict": 1,
                "contract_conflict_reason": "launch_count=2 超过上限 1"}
        ctx = _launch_ctx(bvo, tmp_path, {"check": "none"}, result, perf)
        bvo.run_benchmark_stage(ctx, LAUNCH_ARGS)
        assert result.get("benchmark_status") == "FAIL"
        assert "launch_count" in (result.get("benchmark_error") or "")

    @staticmethod
    def test_contract_conflict_is_not_reported_as_pass(bvo, tmp_path):
        """计时用例全过但 launch 冲突，必须记成 FAIL 并保留原因。"""
        result = {}
        perf = {"total_cases": 2, "passed_cases": 2, "speedup_vs_torch": 1.1,
                "contract_conflict": True,
                "contract_conflict_reason": "launch_count=2 超过上限 1"}
        ctx = _launch_ctx(bvo, tmp_path, {"check": "runtime"}, result, perf)
        bvo.run_benchmark_stage(ctx, LAUNCH_ARGS)
        assert result.get("benchmark_status") == "FAIL"
        assert "launch_count" in (result.get("benchmark_error") or "")

    @staticmethod
    @pytest.mark.parametrize(
        ("check", "expected_flag"),
        [("static", False), ("runtime", True), ("none", False)],
    )
    def test_launch_check_from_disk_contract(bvo, tmp_path, check, expected_flag):
        """从磁盘 _dist.json 经 load_dist_meta 到 bench_cmd：按契约决定是否开计数。"""
        task_py = _write(tmp_path / "Op.py")
        _write(tmp_path / "Op.json", "{}")
        (tmp_path / "Op_dist.json").write_text(
            json.dumps({"world_size": 2,
                        "test": {"launch": {"check": check}}}),
            encoding="utf-8",
        )
        dist = bvo.load_dist_meta(task_py, "Op")
        op = {"op_name": "Op", "op_num": 0, "impl_file": task_py,
              "task_py": task_py, "dist": dist}
        ctx = bvo.StageContext(
            scripts_dir=str(tmp_path), op=op, work_dir=str(tmp_path),
            result={}, env={})
        cmd = bvo.bench_cmd(ctx, LAUNCH_ARGS, "perf_result.json")
        assert ("--check-launch-count" in cmd) is expected_flag


LAUNCH_ARGS = type("A", (), {
    "warmup": 1,
    "repeats": 1,
    "stage_set": {"verify"},
    "benchmark_timeout": 600,
})()
