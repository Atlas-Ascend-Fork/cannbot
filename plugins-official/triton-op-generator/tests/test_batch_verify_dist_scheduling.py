# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------

"""分布式任务调度辅助函数的单元测试（不依赖 NPU）。

覆盖 ``load_dist_meta`` / ``contiguous_groups`` / ``split_tasks_for_devices``
/ ``leftover_devices`` / ``record_unschedulable``。
"""

import json
import os
import threading

import pytest


def _op(name="Op", dist=None, op_num=0):
    """构造调度用的最小算子描述。"""
    return {
        "op_num": op_num,
        "op_name": name,
        "impl_file": f"/tmp/{name}_impl.py",
        "task_py": f"/tmp/{name}.py",
        "dist": dist,
    }


def _queue_items(task_queue):
    items = []
    while not task_queue.empty():
        items.append(task_queue.get_nowait())
    return items


class TestLoadDistMeta:
    @staticmethod
    def test_absent_returns_none(bvo, tmp_path):
        task_py = tmp_path / "0_Op.py"
        task_py.write_text("", encoding="utf-8")
        assert bvo.load_dist_meta(str(task_py), "0_Op") is None

    @staticmethod
    def test_reads_world_size_and_harness(bvo, tmp_path):
        task_py = tmp_path / "0_Op.py"
        task_py.write_text("", encoding="utf-8")
        (tmp_path / "0_Op_dist.json").write_text(
            json.dumps(
                {"world_size": 4, "test": {"harness": "host", "accuracy": {}}}
            ),
            encoding="utf-8",
        )
        meta = bvo.load_dist_meta(str(task_py), "0_Op")
        assert meta["world_size"] == 4
        assert meta["harness"] == "host"
        assert meta["path"] == str(tmp_path / "0_Op_dist.json")
        assert "error" not in meta

    @staticmethod
    def test_missing_world_size_is_an_error_not_a_default(bvo, tmp_path):
        task_py = tmp_path / "0_Op.py"
        task_py.write_text("", encoding="utf-8")
        (tmp_path / "0_Op_dist.json").write_text("{}", encoding="utf-8")
        meta = bvo.load_dist_meta(str(task_py), "0_Op")
        # 校验器把 world_size 当必填，批跑侧不能悄悄默认成 1
        assert meta["world_size"] == 0
        assert "world_size" in meta["error"]
        assert meta["harness"] == "fused"

    @staticmethod
    def test_malformed_json_is_reported_not_raised(bvo, tmp_path):
        task_py = tmp_path / "0_Op.py"
        task_py.write_text("", encoding="utf-8")
        (tmp_path / "0_Op_dist.json").write_text("{not json", encoding="utf-8")
        meta = bvo.load_dist_meta(str(task_py), "0_Op")
        assert meta["world_size"] == 0
        assert "error" in meta

    @staticmethod
    def test_non_numeric_world_size_is_zero(bvo, tmp_path):
        task_py = tmp_path / "0_Op.py"
        task_py.write_text("", encoding="utf-8")
        (tmp_path / "0_Op_dist.json").write_text(
            json.dumps({"world_size": "four"}), encoding="utf-8"
        )
        meta = bvo.load_dist_meta(str(task_py), "0_Op")
        assert meta["world_size"] == 0

    @staticmethod
    @pytest.mark.parametrize(
        ("content", "kind"),
        [
            ("1", "int"),
            ("1.5", "float"),
            ("true", "bool"),
            ('"abc"', "str"),
            ('[{"world_size": 2}]', "list"),
        ],
    )
    def test_non_object_top_level_is_reported_not_raised(bvo, tmp_path, content, kind):
        """合法但非对象的顶层 JSON 必须记成 error，不能抛异常中断整批配对。

        ``load_json`` 对这类输入会原样返回标量/列表，若在对象类型检查之前
        就先做 ``"键" in data``，标量上会抛 TypeError（int/bool is not iterable），
        整批配对直接中断，进不到错误记录分支。
        """
        task_py = tmp_path / "0_Op.py"
        task_py.write_text("", encoding="utf-8")
        (tmp_path / "0_Op_dist.json").write_text(content, encoding="utf-8")
        meta = bvo.load_dist_meta(str(task_py), "0_Op")
        assert meta is not None
        assert meta["world_size"] == 0
        assert kind in meta["error"]
        assert meta["harness"] == "fused"


class TestContiguousGroups:
    @staticmethod
    def test_exact_split(bvo):
        groups, remaining = bvo.contiguous_groups([0, 1, 2, 3], 2)
        assert groups == [[0, 1], [2, 3]]
        assert remaining == []

    @staticmethod
    def test_uneven_tail_is_left_over(bvo):
        groups, remaining = bvo.contiguous_groups([0, 1, 2, 3, 4], 3)
        assert groups == [[0, 1, 2]]
        assert remaining == [3, 4]

    @staticmethod
    def test_gaps_break_runs(bvo):
        groups, remaining = bvo.contiguous_groups([0, 2, 3], 2)
        assert groups == [[2, 3]]
        assert remaining == [0]

    @staticmethod
    def test_world_size_one_has_no_groups(bvo):
        groups, remaining = bvo.contiguous_groups([0, 1], 1)
        assert groups == []
        assert remaining == [0, 1]


class TestSplitTasksForDevices:
    @staticmethod
    def test_single_card_only(bvo):
        ops = [_op("A", op_num=1), _op("B", op_num=2)]
        single, dist, groups, unsched = bvo.split_tasks_for_devices(ops, [0])
        assert dist is None
        assert groups == []
        assert unsched == []
        assert [op["op_name"] for op in _queue_items(single)] == ["A", "B"]

    @staticmethod
    def test_world_size_one_dist_goes_to_single_queue(bvo):
        ops = [
            _op("A", op_num=1),
            _op("D", dist={"world_size": 1}, op_num=2),
        ]
        single, dist, groups, _unsched = bvo.split_tasks_for_devices(ops, [0])
        assert dist is None
        assert groups == []
        assert sorted(op["op_name"] for op in _queue_items(single)) == ["A", "D"]

    @staticmethod
    def test_dist_only_builds_groups(bvo):
        ops = [_op("D", dist={"world_size": 2}, op_num=1)]
        single, dist, groups, unsched = bvo.split_tasks_for_devices(
            ops, [0, 1, 2, 3]
        )
        # 卡组数由「可用卡能放几个最大任务」决定，不再跟着任务数走：
        # 4 张卡能放两个 2 卡组，跑完的任务把卡组还给后面的任务
        assert groups == [[0, 1], [2, 3]]
        assert unsched == []
        assert single.empty()
        assert [op["op_name"] for op in _queue_items(dist)] == ["D"]

    @staticmethod
    def test_mixed_keeps_singles_out_of_groups(bvo):
        ops = [
            _op("A", op_num=1),
            _op("D", dist={"world_size": 2}, op_num=2),
        ]
        single, dist, groups, _unsched = bvo.split_tasks_for_devices(
            ops, [0, 1, 2, 3]
        )
        assert sorted(op["op_name"] for op in _queue_items(single)) == ["A"]
        assert [op["op_name"] for op in _queue_items(dist)] == ["D"]
        # 单卡 worker 只用卡组之外的卡：2 卡组占掉 [0,1]，[2,3] 留给单卡 worker；
        # 卡组按容量建两副，跑完的任务把卡组还回队列复用；单卡任务不进分桶队列
        assert groups == [[0, 1], [2, 3]]
        assert single.empty()

    @staticmethod
    def test_insufficient_cards_marksunschedulable(bvo):
        ops = [
            _op("A", op_num=1),
            _op("D", dist={"world_size": 4}, op_num=2),
        ]
        single, dist, groups, unsched = bvo.split_tasks_for_devices(ops, [0, 1])
        # 最大任务 4 卡 > 最长连续段 2 卡：卡组构造失败，配不出分桶队列
        assert groups == []
        assert dist is None
        assert [op["op_name"] for op in unsched] == ["D"]
        assert [op["op_name"] for op in _queue_items(single)] == ["A"]

    @staticmethod
    def test_large_task_missing_cards_does_not_block_small_ones(bvo):
        """8 卡任务放不下时，2 卡任务仍要能跑。"""
        ops = [
            _op("D2", dist={"world_size": 2}, op_num=1),
            _op("D8", dist={"world_size": 8}, op_num=2),
        ]
        _single, dist, groups, unsched = bvo.split_tasks_for_devices(
            ops, [0, 1, 2, 3]
        )
        # 8 卡任务超过最长连续段（4），判不可调度；2 卡任务照常排队，
        # 不能被装不下的大任务连累成「一个卡组都建不出来」。
        assert groups == [[0, 1], [2, 3]]
        assert [op["op_name"] for op in _queue_items(dist)] == ["D2"]
        assert [op["op_name"] for op in unsched] == ["D8"]


    @staticmethod
    def test_broken_dist_json_never_enters_queues(bvo):
        """损坏或非法 world_size 的任务不进任何队列，单独报错。"""
        ops = [
            _op("BAD", dist={"world_size": 0, "error": "size bad"}, op_num=1),
            _op("NEG", dist={"world_size": -2}, op_num=2),
            _op("D2", dist={"world_size": 2}, op_num=3),
        ]
        _single, dist, groups, unsched = bvo.split_tasks_for_devices(
            ops, [0, 1, 2, 3]
        )
        assert [op["op_name"] for op in _queue_items(dist)] == ["D2"]
        # 损坏的任务归到 unschedulable 里，由 _run_all 按原因单独记录（record_dist_error）
        assert sorted(op["op_name"] for op in unsched) == ["BAD", "NEG"]
        assert groups == [[0, 1], [2, 3]]


class TestLeftoverDevices:
    @staticmethod
    def test_returns_cards_outside_groups(bvo):
        assert bvo.leftover_devices([[0, 1]], [0, 1, 2, 3]) == [2, 3]

    @staticmethod
    def test_no_groups_means_all_devices(bvo):
        assert bvo.leftover_devices([], [0, 1]) == [0, 1]


class TestRecordUnschedulable:
    @staticmethod
    def test_writes_fail_row(bvo, tmp_path):
        csv_path = str(tmp_path / "result.csv")
        results = []
        ops = [
            _op("D", dist={"world_size": 4}, op_num=1),
            _op("E", dist={"world_size": 8}, op_num=2),
        ]
        bvo.record_unschedulable(ops, results, csv_path, [0, 1])

        assert len(results) == 2
        assert all(r["verify_status"] == "FAIL" for r in results)
        assert all("4" in r["verify_error_summary"] or "8" in r["verify_error_summary"]
                   for r in results)
        assert os.path.isfile(csv_path)
        with open(csv_path, encoding="utf-8") as handle:
            assert "分布式任务" in handle.read()


def _drive_run_all(bvo, monkeypatch, tmp_path, ops, devices):
    """跑真实的调度循环，只把 test_operator 换成记录卡数的假实现。"""
    recorded = []
    lock = threading.Lock()

    def _fake(op, device, args):
        with lock:
            recorded.append((op, list(device) if isinstance(device, (list, tuple)) else [device]))
        result = bvo.build_result(op, "-")
        result["verify_status"] = "PASS"
        return result

    monkeypatch.setattr(bvo, "test_operator", _fake)
    csv_path = str(tmp_path / "result.csv")
    results, _elapsed = bvo.run_all(ops, devices, _Args(), csv_path)
    return recorded, results


class _Args:
    """批跑参数占位：假 test_operator 不看任何字段。"""

    scripts_dir = ""


class TestSchedulingLoop:
    @staticmethod
    def test_more_tasks_than_groups_all_run(bvo, monkeypatch, tmp_path):
        """意见 A：4 卡、3 个 world_size=2 任务，全部要跑到（卡组复用）。"""
        ops = [_op(f"D{index}", dist={"world_size": 2}, op_num=index) for index in range(3)]
        recorded, results = _drive_run_all(
            bvo, monkeypatch, tmp_path, ops, [0, 1, 2, 3]
        )

        assert sorted(op["op_name"] for op, _ in recorded) == ["D0", "D1", "D2"]
        assert all(len(devices) >= 2 for _, devices in recorded)
        assert all(result["verify_status"] == "PASS" for result in results)

    @staticmethod
    def test_mixed_sizes_never_taken_by_small_group(bvo, monkeypatch, tmp_path):
        """意见 B：6 卡，world_size 2 与 4 混排，4 卡任务不许落到小卡组。"""
        ops = [
            _op("S2", dist={"world_size": 2}, op_num=1),
            _op("S4", dist={"world_size": 4}, op_num=2),
        ]
        recorded, results = _drive_run_all(
            bvo, monkeypatch, tmp_path, ops, [0, 1, 2, 3, 4, 5]
        )

        assert sorted(op["op_name"] for op, _ in recorded) == ["S2", "S4"]
        for op, devices in recorded:
            assert len(devices) >= op["dist"]["world_size"]
        assert all(result["verify_status"] == "PASS" for result in results)

    @staticmethod
    def test_broken_dist_json_is_recorded_as_fail(bvo, tmp_path):
        """损坏的 _dist.json 必须记 FAIL 并写清原因，不能被静默跳过。"""
        ops = [
            _op("BAD", dist={"world_size": 0, "error": "world_size 非正整数"},
                op_num=1),
            _op("OK", dist={"world_size": 0, "error": ""}, op_num=2),
        ]
        results = []
        csv_path = str(tmp_path / "result.csv")
        bvo.record_dist_error(ops, results, csv_path)

        assert len(results) == 2
        assert all(row["verify_status"] == "FAIL" for row in results)
        assert all("_dist.json 不可用" in row["verify_error_summary"]
                   for row in results)
        assert os.path.isfile(csv_path)


class TestCardGroupLayout:
    """卡组切分：按任务桶分布切，不许退化成一副大组、不许切怪尺寸。"""

    @staticmethod
    def test_mixed_buckets_cover_every_runnable_task(bvo):
        """8 卡混 {2,4,8}：切出的卡组必须让每个桶都跑得起来（不会有桶永远没组）。"""
        groups = bvo.crate_card_groups([0, 1, 2, 3, 4, 5, 6, 7], {2, 4, 8})
        sizes = [len(group) for group in groups]
        # 8 卡放不下 8+4+2=14，不可能同时覆盖三个桶；契约是「每个桶至少能被某一副
        # 卡组容纳」——这里给出 8 卡组，2/4 卡任务由它复用兜底，都能执行。
        assert 8 in sizes
        assert sum(sizes) <= 8

    @staticmethod
    def test_single_bucket_fills_by_that_size(bvo):
        """只有 2 卡桶时，8 张卡应切出 4 副 2 卡组。"""
        groups = bvo.crate_card_groups([0, 1, 2, 3, 4, 5, 6, 7], {2})
        assert [len(group) for group in groups] == [2, 2, 2, 2]

    @staticmethod
    def test_segments_are_not_split_into_odd_sizes(bvo):
        """分段设备 [0,1,2,4,5,6] 只跑 2 卡任务：不得切出尺寸 3 的怪组。"""
        groups = bvo.crate_card_groups([0, 1, 2, 4, 5, 6], {2})
        assert [len(group) for group in groups] == [2, 2]
        assert groups == [[0, 1], [4, 5]]

    @staticmethod
    def test_groups_never_overlap(bvo):
        """同一张卡不能同时出现在两副卡组里。"""
        groups = bvo.crate_card_groups([0, 1, 2, 3, 4, 5, 6, 7], {2, 4})
        used = [device for group in groups for device in group]
        assert len(used) == len(set(used))


class TestScenarioContracts:
    """验收场景 A-G：装得下的任务一个都不许被误判 unschedulable。"""

    @staticmethod
    def test_a_mixed_sizes_all_executed(bvo, monkeypatch, tmp_path):
        """场景 A：8 卡 {2,2,4,8}，四个任务全部执行且都 PASS。"""
        # 8 卡卡段放不下 8+4+2=14 张，所以不要求首轮全并行；
        # 契约是「装得下的任务排队等卡组，最终必须全部跑到」。
        ops = [
            _op("A2a", dist={"world_size": 2}, op_num=1),
            _op("A2b", dist={"world_size": 2}, op_num=2),
            _op("A4", dist={"world_size": 4}, op_num=3),
            _op("A8", dist={"world_size": 8}, op_num=4),
        ]
        recorded, results = _drive_run_all(
            bvo, monkeypatch, tmp_path, ops, [0, 1, 2, 3, 4, 5, 6, 7]
        )

        names = sorted(op["op_name"] for op, _ in recorded)
        assert names == ["A2a", "A2b", "A4", "A8"]
        for op, devices in recorded:
            assert len(devices) >= op["dist"]["world_size"]
        assert all(result["verify_status"] == "PASS" for result in results)
        # 一个任务都不许被判 unschedulable
        assert not [r for r in results if r["verify_status"] == "FAIL"]

    @staticmethod
    def test_b_four_two_card_groups_parallel(bvo, monkeypatch, tmp_path):
        """场景 B：8 卡 {2,2,2,2}，切出 4 副 2 卡组并行。"""
        ops = [_op("B%d" % index, dist={"world_size": 2}, op_num=index)
               for index in range(4)]
        groups = bvo.crate_card_groups([0, 1, 2, 3, 4, 5, 6, 7], {2})
        assert [len(group) for group in groups] == [2, 2, 2, 2]

        recorded, results = _drive_run_all(
            bvo, monkeypatch, tmp_path, ops, [0, 1, 2, 3, 4, 5, 6, 7]
        )
        assert sorted(op["op_name"] for op, _ in recorded) == \
            ["B0", "B1", "B2", "B3"]
        assert all(len(devices) >= 2 for _, devices in recorded)
        assert all(result["verify_status"] == "PASS" for result in results)

    @staticmethod
    def test_c_mixed_four_card_tasks_serialize_by_reuse(bvo, monkeypatch, tmp_path):
        """场景 C：8 卡 {2,2,4,4}，2 卡并行、两个 4 卡任务复用一副 4 卡组。"""
        # 8 卡放不下 4+4+2=10，所以两副 4 卡组与 2 卡覆盖互斥；
        # 两个 4 卡任务在复用语义下串行，是 8 卡容不下 4+4+2 的结果，不是缺陷。
        ops = [
            _op("C2a", dist={"world_size": 2}, op_num=1),
            _op("C2b", dist={"world_size": 2}, op_num=2),
            _op("C4a", dist={"world_size": 4}, op_num=3),
            _op("C4b", dist={"world_size": 4}, op_num=4),
        ]
        groups = bvo.crate_card_groups([0, 1, 2, 3, 4, 5, 6, 7], {2, 4})
        assert any(len(group) == 4 for group in groups)
        assert any(len(group) == 2 for group in groups)

        recorded, results = _drive_run_all(
            bvo, monkeypatch, tmp_path, ops, [0, 1, 2, 3, 4, 5, 6, 7]
        )
        assert sorted(op["op_name"] for op, _ in recorded) == \
            ["C2a", "C2b", "C4a", "C4b"]
        for op, devices in recorded:
            assert len(devices) >= op["dist"]["world_size"]
        assert all(result["verify_status"] == "PASS" for result in results)
        assert not [r for r in results if r["verify_status"] == "FAIL"]

    @staticmethod
    def test_d_two_eight_card_tasks_serialize(bvo, monkeypatch, tmp_path):
        """场景 D：8 卡 {8,8}，只有一副 8 卡组，两个任务必须串行。"""
        ops = [
            _op("D8a", dist={"world_size": 8}, op_num=1),
            _op("D8b", dist={"world_size": 8}, op_num=2),
        ]
        groups = bvo.crate_card_groups([0, 1, 2, 3, 4, 5, 6, 7], {8})
        assert [len(group) for group in groups] == [8]

        recorded, results = _drive_run_all(
            bvo, monkeypatch, tmp_path, ops, [0, 1, 2, 3, 4, 5, 6, 7]
        )
        assert sorted(op["op_name"] for op, _ in recorded) == ["D8a", "D8b"]
        # 两个任务都拿到整段 8 张卡，但它们是复用的同一副卡组，必然串行
        assert all(devices == [0, 1, 2, 3, 4, 5, 6, 7] for _, devices in recorded)
        assert all(result["verify_status"] == "PASS" for result in results)

    @staticmethod
    def test_e_four_card_task_gets_four_card_group(bvo, monkeypatch, tmp_path):
        """场景 E：6 卡 {2,4}，4 卡进 4 卡组，2 卡任务不被挤掉。"""
        ops = [
            _op("E2", dist={"world_size": 2}, op_num=1),
            _op("E4", dist={"world_size": 4}, op_num=2),
        ]
        groups = bvo.crate_card_groups([0, 1, 2, 3, 4, 5], {2, 4})
        assert any(len(group) == 4 for group in groups)
        assert any(len(group) == 2 for group in groups)

        recorded, results = _drive_run_all(
            bvo, monkeypatch, tmp_path, ops, [0, 1, 2, 3, 4, 5]
        )
        assert sorted(op["op_name"] for op, _ in recorded) == ["E2", "E4"]
        for op, devices in recorded:
            assert len(devices) >= op["dist"]["world_size"]
        assert all(result["verify_status"] == "PASS" for result in results)

    @staticmethod
    def test_f_segmented_devices_two_groups(bvo, monkeypatch, tmp_path):
        """场景 F：分段设备 [0,1,2,4,5,6] 跑 {2,2}，要两副 2 卡组。"""
        ops = [
            _op("F2a", dist={"world_size": 2}, op_num=1),
            _op("F2b", dist={"world_size": 2}, op_num=2),
        ]
        groups = bvo.crate_card_groups([0, 1, 2, 4, 5, 6], {2})
        assert [len(group) for group in groups] == [2, 2]
        assert groups == [[0, 1], [4, 5]]

        recorded, results = _drive_run_all(
            bvo, monkeypatch, tmp_path, ops, [0, 1, 2, 4, 5, 6]
        )
        assert sorted(op["op_name"] for op, _ in recorded) == ["F2a", "F2b"]
        assert all(len(devices) >= 2 for _, devices in recorded)
        assert all(result["verify_status"] == "PASS" for result in results)

    @staticmethod
    def test_g_too_wide_task_fails_but_small_ones_run(bvo, monkeypatch, tmp_path):
        """场景 G：7 卡 {2,2,4,8}，8 卡任务超长必须 FAIL，其余正常跑。"""
        # 对照组：装不下的必须判 unschedulable，装得下的不许被误判。
        ops = [
            _op("G2a", dist={"world_size": 2}, op_num=1),
            _op("G2b", dist={"world_size": 2}, op_num=2),
            _op("G4", dist={"world_size": 4}, op_num=3),
            _op("G8", dist={"world_size": 8}, op_num=4),
        ]
        recorded, results = _drive_run_all(
            bvo, monkeypatch, tmp_path, ops, [0, 1, 2, 3, 4, 5, 6]
        )

        executed = sorted(op["op_name"] for op, _ in recorded)
        assert executed == ["G2a", "G2b", "G4"]
        by_name = {result["op_name"]: result for result in results}
        assert by_name["G8"]["verify_status"] == "FAIL"
        assert "最长只有 7 张连续卡" in by_name["G8"]["verify_error_summary"]
        for name in ("G2a", "G2b", "G4"):
            assert by_name[name]["verify_status"] == "PASS"
