# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""Web 启动失败时的诊断响应。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from workflow_controller.api.core_api import BootError
from workflow_controller.core.orchestrator import InstanceAlreadyRunningError
from workflow_controller.hooks.server import HookServerStartupError
from workflow_controller.web.app import create_app

if TYPE_CHECKING:
    from pathlib import Path


def _serve_spa_from(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """让 SPA 指向一个只有 index.html 的伪构建目录。"""
    dist = tmp_path / "frontend-dist"
    dist.mkdir()
    (dist / "index.html").write_text("spa", encoding="utf-8")
    monkeypatch.setattr("workflow_controller.web.spa._frontend_dist", lambda: dist)


def test_boot_failure_serves_status_and_diagnostic_response(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """实例锁失败的第二实例保留诊断服务，并返回用户可读错误。"""
    _serve_spa_from(monkeypatch, tmp_path)

    async def fail_boot(*args: object, **kwargs: object) -> None:
        raise BootError("检测到 test-dir 下已有 controller 实例运行，拒绝启动") from (
            InstanceAlreadyRunningError()
        )

    monkeypatch.setattr("workflow_controller.api.core_api.boot", fail_boot)
    with TestClient(create_app()) as client:
        status = client.get("/api/v1/boot/status")
        session = client.get("/api/v1/sessions")

        assert status.status_code == 503
        assert status.json() == {
            "error": "该目录已有另一个 controller 实例运行",
            "detail": "检测到 test-dir 下已有 controller 实例运行，拒绝启动",
            "kind": "instance_already_running",
        }
        assert session.status_code == 503
        assert session.json()["error"] == "该目录已有另一个 controller 实例运行"
        assert client.get("/").status_code == 200


def test_empty_safe_boot_error_is_normalized(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """空消息的安全启动失败仍返回非空诊断文案。"""
    _serve_spa_from(monkeypatch, tmp_path)

    async def fail_boot(*args: object, **kwargs: object) -> None:
        raise BootError("") from HookServerStartupError()

    monkeypatch.setattr("workflow_controller.api.core_api.boot", fail_boot)
    with TestClient(create_app()) as client:
        response = client.get("/api/v1/boot/status")

    assert response.status_code == 503
    assert response.json()["error"] == "BootError"
    assert response.json()["kind"] == "boot_failed"


def test_post_start_boot_failure_exits_without_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    """启动后半程失败退出进程，避免已启动内核资源随诊断服务常驻。"""
    app = create_app()

    async def fail_boot(*args: object, **kwargs: object) -> None:
        raise RuntimeError("post-start failure")

    monkeypatch.setattr("workflow_controller.api.core_api.boot", fail_boot)
    with pytest.raises(RuntimeError, match="post-start failure"), TestClient(app):
        pass

    assert not hasattr(app.state, "boot_error")
