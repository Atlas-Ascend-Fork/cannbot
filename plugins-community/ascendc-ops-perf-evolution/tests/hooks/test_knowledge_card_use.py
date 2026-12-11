#!/usr/bin/env python3
# ----------------------------------------------------------------------------------------------------------
# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.
# ----------------------------------------------------------------------------------------------------------
"""knowledge-card-use.sh / knowledge_card_use.py 的 UT。

覆盖：
  * 功能：P/D/A/R、runbooks/performance、discovered、failure_patterns 四类卡片路径
    到稳定 ID 的映射；card_use 事件 schema、sha256、上下文环境变量与追加写；
  * 异常：坏 JSON、非 dict 载荷、缺路径、非卡片路径、未配置事件日志、日志不可写、
    卡片文件缺失；所有异常路径都必须 fail-open（exit 0，不阻塞进化 agent）；
  * 边界：空卡片文件、零填充 ID、大小写、重复读取、路径含空格、日志目录自动创建。

运行：python3 tests/hooks/test_knowledge_card_use.py
"""

import hashlib
import json
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "helpers"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hooks"))

import knowledge_card_use as kcu  # noqa: E402
from plugin_sandbox import PluginSandbox  # noqa: E402


HOOK = "knowledge-card-use.sh"


class CardKeyTest(unittest.TestCase):
    """card_key 是纯函数，先覆盖路径解析矩阵。"""

    def test_card_paths(self):
        cases = {
            "/knowledge/cards/p12_foo.md": "P12",
            "/knowledge/cards/d5_barbaz.md": "D5",
            "/knowledge/cards/a003_x.md": "A3",
            "/knowledge/cards/r2.md": "R2",
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(kcu.card_key(path), expected)

    def test_runbook_performance_path(self):
        self.assertEqual(
            kcu.card_key("/knowledge/runbooks/performance/p7_launch.md"), "P7"
        )

    def test_discovered_path(self):
        self.assertEqual(kcu.card_key("/knowledge/discovered/disc_x185.md"), "X185")

    def test_failure_pattern_path(self):
        self.assertEqual(
            kcu.card_key("/knowledge/failure_patterns/f7_precision.md"), "F7"
        )

    def test_zero_padding_in_paths(self):
        self.assertEqual(kcu.card_key("/knowledge/cards/p007_foo.md"), "P7")
        self.assertEqual(kcu.card_key("/knowledge/discovered/disc_x012.md"), "X12")
        self.assertEqual(kcu.card_key("/knowledge/failure_patterns/f009_foo.md"), "F9")

    def test_bare_ids_are_not_paths(self):
        # 该 hook 只处理 PostToolUse(Read) 的文件路径；裸 ID 由
        # knowledge_eval.card_key 负责，不应在这里被误记。
        self.assertIsNone(kcu.card_key("P007"))
        self.assertIsNone(kcu.card_key("X12"))

    def test_uppercase_extension_and_segment(self):
        self.assertEqual(kcu.card_key("/Cards/P3_Foo.MD"), "P3")

    def test_non_card_paths_return_none(self):
        for value in ("", "notes/readme.md", "/cards/p12_foo.txt"):
            with self.subTest(value=value):
                self.assertIsNone(kcu.card_key(value))

    def test_out_of_range_suffix_does_not_match(self):
        # 正则要求 .md 结尾；带其他后缀的路径不能被误记
        self.assertIsNone(kcu.card_key("/cards/p12_foo.md.bak"))


class KnowledgeCardUseHookTest(unittest.TestCase):
    @staticmethod
    def payload_for(path):
        return {"tool_input": {"file_path": str(path)}}

    def setUp(self):
        self.sandbox = PluginSandbox()
        self.addCleanup(self.sandbox.cleanup)
        self.log = self.sandbox.root / "events.jsonl"

    # -- helpers --
    def make_card(self, relative, content=b"card body"):
        path = self.sandbox.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def run_hook(self, payload, extra_env=None, raw=None):
        env = {"CANNBOT_KNOWLEDGE_EVENT_LOG": str(self.log)}
        if extra_env:
            env.update(extra_env)
        if raw is not None:
            return self.sandbox.run_hook_raw(HOOK, raw, extra_env=env)
        return self.sandbox.run_hook(HOOK, payload, extra_env=env)

    def read_events(self):
        self.assertTrue(self.log.is_file(), "event log was not created")
        events = []
        for line in self.log.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))
        return events

    # -- functional --
    def test_p_card_emits_complete_event(self):
        card = self.make_card("knowledge/cards/p12_decode.md", b"p12 content")
        proc = self.run_hook(self.payload_for(card))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        events = self.read_events()
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["event"], "card_use")
        self.assertEqual(event["schema_version"], "lingxi-knowledge-event.v1")
        self.assertEqual(event["strategy_id"], "P12")
        self.assertEqual(event["action"], "read")
        self.assertEqual(event["reason"], "hook:Read")
        self.assertEqual(event["tool"], "Read")
        self.assertEqual(event["card"], str(card))
        self.assertIsNone(event["query_id"])
        self.assertEqual(
            event["card_sha256"], hashlib.sha256(b"p12 content").hexdigest()
        )
        self.assertEqual(event["agent_role"], "hook")

    def test_all_card_families_emit_stable_ids(self):
        cases = {
            "knowledge/cards/d5_foo.md": "D5",
            "knowledge/cards/a3_foo.md": "A3",
            "knowledge/cards/r2_foo.md": "R2",
            "knowledge/runbooks/performance/p7_foo.md": "P7",
            "knowledge/discovered/disc_x185.md": "X185",
            "knowledge/failure_patterns/f7_foo.md": "F7",
        }
        for relative, _ in cases.items():
            with self.subTest(relative=relative):
                card = self.make_card(relative)
                proc = self.run_hook(self.payload_for(card))
                self.assertEqual(proc.returncode, 0, proc.stderr)
        events = self.read_events()
        strategy_ids = []
        for event in events:
            strategy_ids.append(event["strategy_id"])
        self.assertEqual(strategy_ids, list(cases.values()))

    def test_zero_padded_id_is_normalized(self):
        card = self.make_card("knowledge/cards/p007_foo.md")
        self.run_hook(self.payload_for(card))
        self.assertEqual(self.read_events()[0]["strategy_id"], "P7")

    def test_uppercase_path_is_matched(self):
        card = self.make_card("knowledge/Cards/P3_Foo.MD")
        self.run_hook(self.payload_for(card))
        self.assertEqual(self.read_events()[0]["strategy_id"], "P3")

    def test_path_key_fallback(self):
        card = self.make_card("knowledge/cards/p4_foo.md")
        proc = self.run_hook({"tool_input": {"path": str(card)}})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read_events()[0]["strategy_id"], "P4")

    def test_environment_context_is_copied(self):
        card = self.make_card("knowledge/cards/p5_foo.md")
        self.run_hook(
            self.payload_for(card),
            extra_env={
                "CANNBOT_SESSION_ID": "sess-1",
                "CANNBOT_EVO_ROUND": "3",
                "CANNBOT_EVO_VARIANT": "parallel_2",
                "CANNBOT_AGENT_ROLE": "lingxi-evo",
            },
        )
        event = self.read_events()[0]
        self.assertEqual(event["session_id"], "sess-1")
        self.assertEqual(event["round"], "3")
        self.assertEqual(event["variant"], "parallel_2")
        self.assertEqual(event["agent_role"], "lingxi-evo")

    def test_empty_agent_role_falls_back_to_hook(self):
        card = self.make_card("knowledge/cards/p6_foo.md")
        self.run_hook(self.payload_for(card), extra_env={"CANNBOT_AGENT_ROLE": ""})
        self.assertEqual(self.read_events()[0]["agent_role"], "hook")

    def test_duplicate_reads_append_two_events(self):
        card = self.make_card("knowledge/cards/p8_foo.md")
        self.run_hook(self.payload_for(card))
        self.run_hook(self.payload_for(card))
        self.assertEqual(len(self.read_events()), 2)

    def test_existing_log_lines_are_preserved(self):
        self.log.write_text('{"keep": true}\n', encoding="utf-8")
        card = self.make_card("knowledge/cards/p9_foo.md")
        self.run_hook(self.payload_for(card))
        lines = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0]), {"keep": True})

    def test_log_parent_directory_is_created(self):
        self.log = self.sandbox.root / "deep" / "nested" / "events.jsonl"
        card = self.make_card("knowledge/cards/p10_foo.md")
        proc = self.run_hook(self.payload_for(card))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.read_events()), 1)

    # -- exception / fail-open --
    def test_malformed_json_exits_zero_without_log(self):
        proc = self.run_hook(None, raw="{not-json")
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_json_array_payload_exits_zero(self):
        proc = self.run_hook(None, raw="[]")
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_empty_stdin_exits_zero(self):
        proc = self.run_hook(None, raw="")
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_missing_tool_input_exits_zero(self):
        proc = self.run_hook({})
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_missing_file_path_exits_zero(self):
        proc = self.run_hook({"tool_input": {}})
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_non_string_file_path_exits_zero(self):
        proc = self.run_hook({"tool_input": {"file_path": 42}})
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_non_card_path_is_ignored(self):
        note = self.sandbox.root / "notes" / "readme.md"
        note.parent.mkdir(parents=True)
        note.write_text("not a card", encoding="utf-8")
        proc = self.run_hook(self.payload_for(note))
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_no_event_log_configured_has_no_side_effect(self):
        card = self.make_card("knowledge/cards/p11_foo.md")
        proc = self.run_hook(
            self.payload_for(card),
            extra_env={"CANNBOT_KNOWLEDGE_EVENT_LOG": ""},
        )
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(self.log.exists())

    def test_unwritable_log_path_is_fail_open(self):
        self.log.mkdir()
        card = self.make_card("knowledge/cards/p12_foo.md")
        proc = self.run_hook(self.payload_for(card))
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_missing_card_file_still_records_event(self):
        missing = self.sandbox.root / "knowledge" / "cards" / "p13_ghost.md"
        proc = self.run_hook(self.payload_for(missing))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        event = self.read_events()[0]
        self.assertEqual(event["strategy_id"], "P13")
        self.assertIsNone(event["card_sha256"])

    # -- boundary --
    def test_empty_card_file_uses_empty_sha256(self):
        card = self.make_card("knowledge/cards/p14_empty.md", b"")
        self.run_hook(self.payload_for(card))
        self.assertEqual(
            self.read_events()[0]["card_sha256"],
            hashlib.sha256(b"").hexdigest(),
        )

    def test_directory_with_spaces_in_path(self):
        card = self.make_card("my knowledge/cards/p15_foo.md")
        proc = self.run_hook(self.payload_for(card))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.read_events()[0]["strategy_id"], "P15")

    def test_no_md_suffix_is_not_a_card(self):
        path = self.sandbox.root / "knowledge" / "cards" / "p16_foo"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
        self.run_hook(self.payload_for(path))
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
