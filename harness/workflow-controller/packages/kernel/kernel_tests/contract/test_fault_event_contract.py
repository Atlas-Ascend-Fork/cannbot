# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY, OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""fault.* 告警事件约定 — 词表与 payload 字段和 manifest 清单互锁。"""

from __future__ import annotations

from workflow_controller.watchdog.core import FileStallRule, KeywordRule, SubagentTimeoutRule
from workflow_controller.watchdog.fault import fault_event_type
from workflow_controller.watchdog.state import Alert, Severity, make_alert_id

from .manifest import event_payload_fields, fault_event_types

_RULES = (SubagentTimeoutRule, FileStallRule, KeywordRule)


def test_fault_vocabulary_matches_manifest() -> None:
    """规则产生的事件类型集合必须与清单登记词表一致。"""
    assert {fault_event_type(r.rule) for r in _RULES} == set(fault_event_types())


def test_fault_payload_fields_match_manifest() -> None:
    """告警 payload 字段必须与清单登记一致。"""
    alert = Alert(
        alert_id=make_alert_id(),
        rule="subagent_timeout",
        severity=Severity.WARNING,
        session_id="s",
        message="m",
    )
    assert set(alert.to_dict()) == set(event_payload_fields("fault_alert"))
