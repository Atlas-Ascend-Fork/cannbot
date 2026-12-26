# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software: you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""SPA 挂载的行为：静态资源缓存头、目录与越界路径的处理、API 路径与深层链接的回落。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from workflow_controller.web.spa import mount_spa

if TYPE_CHECKING:
    from pathlib import Path

INDEX_HTML = "<html>graph console</html>"
# dist 之外的文件，用来断言任何响应都没有把它的内容带出去
OUTSIDE = "settings.conf"
OUTSIDE_CONTENT = "api_key: do-not-leak"


@pytest.fixture
def spa_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> TestClient:
    """dist 内有 index.html 与一个资源文件、dist 外有一个敏感文件的应用。"""
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX_HTML, encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log('ok')", encoding="utf-8")
    (tmp_path / OUTSIDE).write_text(OUTSIDE_CONTENT, encoding="utf-8")
    monkeypatch.setattr("workflow_controller.web.spa._frontend_dist", lambda: dist)
    app = FastAPI()
    mount_spa(app)
    return TestClient(app)


def test_assets_are_long_cached(spa_client: TestClient) -> None:
    resp = spa_client.get("/assets/app.js")

    assert resp.status_code == 200
    assert resp.text == "console.log('ok')"
    assert resp.headers["cache-control"] == "public, max-age=604800"


def test_assets_reject_encoded_traversal_out_of_assets(spa_client: TestClient) -> None:
    """``%2f`` 解码成 ``/`` 后 ``..`` 才生效：资源路由不得借此读到 assets 之外的文件。"""
    resp = spa_client.get("/assets/..%2findex.html")

    assert resp.status_code == 404
    assert INDEX_HTML not in resp.text
    assert OUTSIDE_CONTENT not in resp.text


def test_assets_reject_directory(spa_client: TestClient) -> None:
    resp = spa_client.get("/assets/")

    assert resp.status_code == 404


def test_catchall_never_serves_files_outside_dist(spa_client: TestClient) -> None:
    resp = spa_client.get(f"/..%2f{OUTSIDE}")

    assert resp.status_code == 200
    assert resp.text == INDEX_HTML
    assert OUTSIDE_CONTENT not in resp.text


def test_catchall_keeps_unknown_api_paths_as_json_404(spa_client: TestClient) -> None:
    resp = spa_client.get("/api/nope")

    assert resp.status_code == 404
    assert resp.json() == {"error": "not found"}


def test_catchall_falls_back_to_index_for_deep_links(spa_client: TestClient) -> None:
    resp = spa_client.get("/runs/anything")

    assert resp.status_code == 200
    assert resp.text == INDEX_HTML
    assert resp.headers["cache-control"] == "no-cache"


def test_spa_routes_stay_out_of_openapi(spa_client: TestClient) -> None:
    resp = spa_client.get("/openapi.json")

    assert "/assets/{path}" not in resp.json()["paths"]
    assert "/{full_path:path}" not in resp.json()["paths"]


def test_spa_sees_decoded_traversal(
    monkeypatch: pytest.MonkeyPatch, spa_client: TestClient
) -> None:
    """守护上面的越界用例：测试客户端必须把 ``%2f`` 解码后原样交给应用。"""
    seen: list[str] = []
    app = spa_client.app

    @app.middleware("http")
    async def record_path(request: Request, call_next):  # type: ignore[no-untyped-def]
        seen.append(request.scope["path"])
        return await call_next(request)

    spa_client.get("/assets/..%2findex.html")

    assert seen == ["/assets/../index.html"]


def test_mount_spa_is_a_noop_without_frontend_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("workflow_controller.web.spa._frontend_dist", lambda: tmp_path / "absent")
    app = FastAPI()

    with caplog.at_level("WARNING", logger="workflow_controller.web.spa"):
        mount_spa(app)

    # 只剩 FastAPI 自带的文档路由，没有挂任何 SPA 路由
    assert [getattr(route, "path", None) for route in app.router.routes] == [
        getattr(route, "path", None) for route in FastAPI().router.routes
    ]
    assert TestClient(app).get("/").status_code == 404
    assert "Frontend build not found" in caplog.text
