# -*- coding: utf-8 -*-
from __future__ import annotations

import os

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import RedirectResponse

from http_core import boot, handle

PORT = int(os.environ.get("SPARSEMAP_PORT") or "15100")


def create_app() -> FastAPI:
    boot()
    app = FastAPI(title="稀疏映射台", docs_url=None, redoc_url=None, openapi_url=None)

    @app.api_route("/", methods=["GET", "POST"])
    @app.api_route("/{path:path}", methods=["GET", "POST"])
    async def all_routes(request: Request, path: str = ""):
        full = "/" + path
        if request.url.query:
            full += "?" + str(request.url.query)
        body = None
        if request.method == "POST":
            try:
                body = await request.json()
            except Exception:
                body = {}
        cookies = dict(request.cookies)
        headers = {k: v for k, v in request.headers.items()}
        st, raw, ct, set_c, del_c, redir = handle(request.method, full, body, cookies, headers)
        if redir:
            return RedirectResponse(redir, status_code=302)
        resp = Response(content=raw, status_code=st, media_type=ct)
        if set_c:
            resp.set_cookie(set_c[0], set_c[1], httponly=True, path="/", max_age=12 * 3600)
        if del_c:
            resp.delete_cookie(del_c, path="/")
        return resp

    return app


def main() -> None:
    uvicorn.run(create_app(), host="0.0.0.0", port=PORT, log_level="info")


if __name__ == "__main__":
    main()
