# -*- coding: utf-8 -*-
"""Framework-agnostic handlers."""
from __future__ import annotations

import json
import os
from importlib import import_module
from pathlib import Path

from auth import ensure_users, login, user_of
from db import ensure_db
from seed import seed_data
from services import API_MAP, FIRST_PAGE, GATE_MOD
from services.policy import policy_bundle
from session_util import COOKIE, current_user, require_login, require_write

FRONTEND = Path(os.environ.get("LAB_FRONTEND") or str(Path(__file__).resolve().parents[1] / "frontend"))


def boot() -> None:
    ensure_users()
    ensure_db()
    seed_data()


def json_bytes(data, status: int = 200):
    return status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8"


def html_bytes(name: str):
    path = FRONTEND / name
    if not path.is_file():
        return 404, b"not found", "text/plain"
    return 200, path.read_text(encoding="utf-8").encode("utf-8"), "text/html; charset=utf-8"


def static_bytes(rel: str):
    base = FRONTEND.resolve()
    fp = (FRONTEND / rel).resolve()
    if not str(fp).startswith(str(base)) or not fp.is_file():
        return 404, b"not found", "text/plain"
    ctype = "application/octet-stream"
    if fp.suffix == ".css":
        ctype = "text/css; charset=utf-8"
    elif fp.suffix == ".js":
        ctype = "application/javascript; charset=utf-8"
    return 200, fp.read_bytes(), ctype


def _denied(exc: PermissionError):
    code = 401 if "未登录" in str(exc) else 403
    return json_bytes({"error": str(exc)}, code) + (None, None, None)


def handle(method: str, path: str, body: dict | None, cookies: dict, headers: dict, path_params: dict | None = None):
    class R:
        pass

    req = R()
    req.cookies = cookies or {}
    req.headers = headers or {}
    req.json_body = body or {}
    req.query = {}
    if "?" in path:
        path, qs = path.split("?", 1)
        for part in qs.split("&"):
            if "=" in part:
                key, val = part.split("=", 1)
                req.query[key] = val

    def _user():
        return current_user(req)

    if method == "GET" and path == "/login":
        return html_bytes("login.html") + (None, None, None)
    if method == "GET" and path in ("/", ""):
        if not _user():
            return 302, b"", "text/plain", None, None, "/login"
        return html_bytes(FIRST_PAGE + ".html") + (None, None, None)
    if method == "GET" and path.endswith(".html"):
        if not _user():
            return 302, b"", "text/plain", None, None, "/login"
        return html_bytes(path.lstrip("/")) + (None, None, None)
    if method == "GET" and path.startswith("/static/"):
        return static_bytes(path[len("/static/"):]) + (None, None, None)

    if method == "POST" and path == "/api/login":
        token = login(str((body or {}).get("username") or ""), str((body or {}).get("password") or ""))
        if not token:
            return json_bytes({"error": "用户名或密码错误"}, 401) + (None, None, None)
        st, raw, ct = json_bytes({"ok": True, "user": user_of(token), "token": token})
        return st, raw, ct, (COOKIE, token), None, None
    if method == "POST" and path == "/api/logout":
        return json_bytes({"ok": True}) + (None, COOKIE, None)
    if method == "GET" and path == "/api/me":
        try:
            user = require_login(req)
        except PermissionError as exc:
            return _denied(exc)
        return json_bytes({"user": user}) + (None, None, None)
    if method == "GET" and path == "/api/policy":
        try:
            require_login(req)
        except PermissionError as exc:
            return _denied(exc)
        return json_bytes(policy_bundle()) + (None, None, None)

    gate = import_module("services." + GATE_MOD)
    if method == "GET" and path.startswith("/api/gate/snapshot"):
        try:
            require_login(req)
        except PermissionError as exc:
            return _denied(exc)
        from services.readout import story_lines
        data = gate.snapshot(req.query.get("ref") or "")
        data["story"] = story_lines(data)
        return json_bytes(data) + (None, None, None)
    if method == "GET" and path == "/api/gate/triage":
        try:
            require_login(req)
        except PermissionError as exc:
            return _denied(exc)
        return json_bytes(gate.triage()) + (None, None, None)
    if method == "GET" and path == "/api/gate/board":
        try:
            require_login(req)
        except PermissionError as exc:
            return _denied(exc)
        return json_bytes(gate.board()) + (None, None, None)
    if method == "POST" and path == "/api/gate/probe":
        try:
            require_login(req)
        except PermissionError as exc:
            return _denied(exc)
        payload = body or {}
        return json_bytes(gate.run_probe(str(payload.get("text") or ""), str(payload.get("hex") or ""))) + (None, None, None)

    if path.startswith("/api/map/") and method == "POST":
        try:
            require_login(req)
        except PermissionError as exc:
            return _denied(exc)
        from services import map_core
        payload = body or {}
        action = path.rsplit("/", 1)[-1]
        if action == "probe":
            res = map_core.probe_payload(str(payload.get("text") or ""), str(payload.get("hex") or ""))
        elif action == "volume":
            res = map_core.validate_volume(payload.get("sector") or 512, payload.get("capacity"))
        elif action == "validate":
            res = map_core.validate_lba_range(payload.get("start"), payload.get("length"), payload.get("capacity"))
        elif action == "punch":
            res = map_core.split_after_punch(
                payload.get("ext_start"),
                payload.get("ext_len"),
                payload.get("hole_start"),
                payload.get("hole_len"),
            )
        elif action == "scrub":
            res = map_core.scrub_extent(
                payload.get("start"),
                payload.get("length"),
                payload.get("expect") or None,
                capacity=payload.get("capacity"),
            )
        elif action == "apply":
            ops = payload.get("ops")
            if isinstance(ops, str):
                parsed = map_core.lines_to_ops(ops)
                res = parsed if not parsed.get("ok") else map_core.apply_ops(payload.get("capacity"), parsed.get("ops"))
            else:
                res = map_core.apply_ops(payload.get("capacity"), ops or [])
        elif action == "reconcile":
            from services.reconcile import reconcile_ops
            ops = payload.get("ops")
            if isinstance(ops, str):
                parsed = map_core.lines_to_ops(ops)
                if not parsed.get("ok"):
                    res = parsed
                else:
                    res = reconcile_ops(payload.get("capacity"), parsed.get("ops"))
            else:
                res = reconcile_ops(payload.get("capacity"), ops or [])
        else:
            return json_bytes({"error": "未知映射动作"}, 404) + (None, None, None)
        return json_bytes(res) + (None, None, None)

    for slug, modname in API_MAP.items():
        base = "/api/" + slug
        if path == base and method == "GET":
            try:
                require_login(req)
            except PermissionError as exc:
                return _denied(exc)
            svc = import_module("services." + modname)
            return json_bytes({"items": svc.list_items()}) + (None, None, None)
        if path == base + "/summary" and method == "GET":
            try:
                require_login(req)
            except PermissionError as exc:
                return _denied(exc)
            svc = import_module("services." + modname)
            return json_bytes(svc.summarize()) + (None, None, None)
        if path == base + "/bundle" and method == "GET":
            try:
                require_login(req)
            except PermissionError as exc:
                return _denied(exc)
            svc = import_module("services." + modname)
            return json_bytes({"lines": svc.check_bundle()}) + (None, None, None)
        if path == base + "/page" and method == "GET":
            try:
                require_login(req)
            except PermissionError as exc:
                return _denied(exc)
            svc = import_module("services." + modname)
            return json_bytes(svc.page_bundle()) + (None, None, None)
        if path == base and method == "POST":
            try:
                user = require_write(req)
            except PermissionError as exc:
                return _denied(exc)
            svc = import_module("services." + modname)
            try:
                item = svc.create_item(body or {}, user["username"])
            except ValueError as exc:
                return json_bytes({"error": str(exc)}, 400) + (None, None, None)
            return json_bytes({"item": item}) + (None, None, None)
        if path.startswith(base + "/") and path.endswith("/status") and method == "POST":
            try:
                user = require_write(req)
            except PermissionError as exc:
                return _denied(exc)
            parts = path.strip("/").split("/")
            try:
                item_id = int(parts[2])
            except (IndexError, ValueError):
                return json_bytes({"error": "bad id"}, 400) + (None, None, None)
            svc = import_module("services." + modname)
            try:
                item = svc.update_status(item_id, str((body or {}).get("status") or ""), user["username"])
            except ValueError as exc:
                return json_bytes({"error": str(exc)}, 400) + (None, None, None)
            return json_bytes({"item": item}) + (None, None, None)

    return 404, b"not found", "text/plain", None, None, None
