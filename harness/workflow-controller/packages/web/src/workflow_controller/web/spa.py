# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# This program is free software, you can redistribute it and/or modify it under the terms and conditions of
# CANN Open Software License Agreement Version 2.0 (the "License").
# Please refer to the License for details. You may not use this file except in compliance with the License.
# THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND, EITHER EXPRESS OR IMPLIED,
# INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT, MERCHANTABILITY OR FITNESS FOR A PARTICULAR PURPOSE.
# See LICENSE in the root of the software repository for the full text of the License.

"""SPA 静态资源与前端路由 fallback。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response

if TYPE_CHECKING:
    from fastapi import FastAPI

log = logging.getLogger(__name__)

# index.html 不让浏览器缓存：rebuild 后 chunk hash 变化，缓存的旧 index.html 会引用
# 已删除的 chunk → 白屏。no-cache 只要求每次向服务端重新取，本端点未实现条件请求，
# 不会返回 304。
_NO_CACHE = {"Cache-Control": "no-cache"}
# 带内容 hash 的静态资源可长缓存
_LONG_CACHE = {"Cache-Control": "public, max-age=604800"}


def frontend_dist_ready() -> bool:
    """前端是否已构建（dist/index.html 存在）。"""
    return (_frontend_dist() / "index.html").is_file()


def _frontend_dist() -> Path:
    """前端构建产物目录。"""
    return Path(__file__).parent / "frontend" / "dist"


def _file_under(base: Path, relative: str) -> Path | None:
    """把 URL 里的相对路径解析成 base 内的普通文件；越界或不是文件时返回 None。

    ``{path:path}`` 不过滤 ``..``，uvicorn 还会把 ``%2f`` 解码成 ``/``，所以必须先
    ``resolve()`` 再做包含校验，不能直接拼接后判断 ``exists()``。
    """
    try:
        root = base.resolve()
        fp = (root / relative).resolve()
        fp.relative_to(root)
    except (OSError, ValueError):
        return None
    return fp if fp.is_file() else None


def mount_spa(app: FastAPI) -> None:
    """挂载 SPA 静态资源与 catch-all 路由（构建产物缺失时跳过）。"""
    dist = _frontend_dist()
    if not frontend_dist_ready():
        log.warning(
            "Frontend build not found at %s: run `npm run build` in frontend/ to serve the web console",
            dist,
        )
        return

    @app.get("/assets/{path:path}", include_in_schema=False)
    async def _assets(path: str) -> Response:
        fp = _file_under(dist / "assets", path)
        if fp is not None:
            return FileResponse(fp, headers=_LONG_CACHE)
        # 缺失的 chunk 直接 404——绝不能回退 index.html（HTML 当 JS 加载 → SyntaxError 白屏）
        return PlainTextResponse("asset not found", status_code=404)

    @app.get("/{full_path:path}", include_in_schema=False)
    async def _spa(full_path: str) -> Response:
        if full_path.startswith("api/"):
            return JSONResponse({"error": "not found"}, status_code=404)
        fp = _file_under(dist, full_path)
        if fp is not None:
            return FileResponse(fp, headers=_NO_CACHE)
        return FileResponse(dist / "index.html", headers=_NO_CACHE)
