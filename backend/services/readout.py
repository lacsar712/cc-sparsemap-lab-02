# -*- coding: utf-8 -*-
"""把跨页快照翻成值班员能直接读的中文。"""
from __future__ import annotations

from typing import Any

from services.map_core import describe_span


def _span_line(prefix: str, row: dict) -> str:
    start = int(row.get("start") or 0)
    length = int(row.get("length") or 0)
    return prefix + describe_span(start, length)


def format_used(layout: dict) -> list[str]:
    if not layout or not layout.get("ok"):
        return ["占用段还算不出来：" + str((layout or {}).get("reason") or "没有布局")]
    lines = []
    for row in (layout.get("used") or [])[:8]:
        lines.append(_span_line("占用 ", row))
    if not lines:
        lines.append("当前没有仍占用的扇区")
    return lines


def format_free(layout: dict) -> list[str]:
    if not layout or not layout.get("ok"):
        return []
    lines = ["空闲 " + str(layout.get("free_sectors")) + " 扇区"]
    for row in (layout.get("free") or [])[:6]:
        lines.append(_span_line("空闲段 ", row))
    return lines


def format_flags(flags: dict | None) -> list[str]:
    flags = flags or {}
    names = [
        ("volume_ready", "卷册"),
        ("extents_clean", "区段"),
        ("punches_aligned", "打洞"),
        ("journal_committed", "日志"),
        ("scrub_match", "扫描"),
        ("snap_pinned", "快照"),
    ]
    lines = []
    for key, title in names:
        lines.append(title + ("已齐" if flags.get(key) else "未齐"))
    return lines


def story_lines(snap: dict | None) -> list[str]:
    snap = snap or {}
    vol = snap.get("volume") or {}
    if not vol:
        return ["没有对上卷册，先在卷册登记里选一个编号"]
    lines = [
        "卷 " + str(vol.get("vol_code") or "") + " 容量 " + str(vol.get("capacity_lba") or "") + " 扇区，当前状态 " + str(vol.get("status") or ""),
        "区段 " + str(len(snap.get("extents") or [])) + " 条，打洞 " + str(len(snap.get("punches") or [])) + " 条，日志 " + str(len(snap.get("journals") or [])) + " 条",
        "升正判断：" + str((snap.get("readiness") or {}).get("summary_zh") or ""),
    ]
    if snap.get("pin"):
        lines.append("钉印 " + str(snap.get("pin")))
    lines.extend(format_used(snap.get("layout") or {}))
    lines.extend(format_free(snap.get("layout") or {}))
    lines.extend(format_flags(snap.get("flags") or {}))
    for item in (snap.get("readiness") or {}).get("checks") or []:
        lines.append(str(item.get("title") or "") + "：" + str(item.get("detail") or ""))
    return lines
