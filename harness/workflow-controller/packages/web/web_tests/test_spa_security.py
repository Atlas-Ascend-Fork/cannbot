# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""SPA 静态资源路径包含与 CORS 安全回归：URL 路径不得逃逸 dist 目录，控制台不开放跨源。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.cors import CORSMiddleware

from workflow_controller.web.app import create_app
from workflow_controller.web.spa import mount_spa

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _spa_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FastAPI:
    """构造 dist 构建产物与 dist 之外的敏感文件，挂载 SPA 后返回应用。"""
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>index</html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('ok')", encoding="utf-8")
    (dist / "robots.txt").write_text("user-agent: *", encoding="utf-8")
    (tmp_path / "settings.conf").write_text("SECRET_TOKEN", encoding="utf-8")
    monkeypatch.setattr("workflow_controller.web.spa._frontend_dist", lambda: dist)
    app = FastAPI()
    mount_spa(app)
    return app


def test_assets_serves_file_inside_dist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``/assets/`` 正常返回 dist 内的静态资源。"""
    resp = TestClient(_spa_app(monkeypatch, tmp_path)).get("/assets/app.js")
    assert resp.status_code == 200
    assert resp.text == "console.log('ok')"


def test_assets_blocks_encoded_traversal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """``/assets/`` 拒绝经 URL 编码的 ``..`` 逃逸到 dist 之外。"""
    resp = TestClient(_spa_app(monkeypatch, tmp_path)).get("/assets/%2e%2e/%2e%2e/settings.conf")
    assert resp.status_code == 404
    assert "SECRET_TOKEN" not in resp.text


def test_catchall_serves_file_inside_dist(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """catch-all 正常返回 dist 内的文件。"""
    resp = TestClient(_spa_app(monkeypatch, tmp_path)).get("/robots.txt")
    assert resp.status_code == 200
    assert resp.text == "user-agent: *"


def test_catchall_blocks_encoded_traversal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """catch-all 拒绝 ``..`` 逃逸：回落到 SPA index，绝不返回 dist 之外的文件内容。"""
    resp = TestClient(_spa_app(monkeypatch, tmp_path)).get("/%2e%2e/settings.conf")
    assert resp.status_code == 200
    assert "SECRET_TOKEN" not in resp.text


def test_console_app_does_not_echo_cors_allow_origin() -> None:
    """控制台与前端同源，不注册 CORS 中间件，跨源预检不返回 ``Access-Control-Allow-Origin``。"""
    app = create_app()
    assert not any(m.cls is CORSMiddleware for m in app.user_middleware)

    resp = TestClient(app).options(
        "/api/v1/boot/status",
        headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in {k.lower() for k in resp.headers}
