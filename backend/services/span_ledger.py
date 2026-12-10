# -*- coding: utf-8 -*-
"""把已分配区段减去打洞，得到仍占用的 LBA 和空闲段。"""
from __future__ import annotations

from typing import Any

from services.map_core import (
    PUNCH_GRAIN,
    _fail,
    _ok,
    aligned,
    as_int,
    find_overlaps,
    merge_half_open,
    range_contains,
)


def subtract_contained(spans: list[dict], hole_start: int, hole_len: int) -> tuple[list[dict], bool]:
    """只挖掉完整包含洞的那一段。跨在两段上的洞不偷偷裁剪。"""
    hole_end = hole_start + hole_len
    out: list[dict] = []
    consumed = False
    for sp in spans:
        start = int(sp["start"])
        end = start + int(sp["length"])
        if (not consumed) and range_contains(start, end, hole_start, hole_end):
            consumed = True
            if hole_start > start:
                out.append({"start": start, "length": hole_start - start})
            if hole_end < end:
                out.append({"start": hole_end, "length": end - hole_end})
        else:
            out.append({"start": start, "length": int(sp["length"])})
    return out, consumed


def complement_spans(capacity: int, used: list[dict]) -> list[dict]:
    merged = merge_half_open(used)
    free: list[dict] = []
    cursor = 0
    for sp in merged:
        start = int(sp["start"])
        end = start + int(sp["length"])
        if start > cursor:
            free.append({"start": cursor, "length": start - cursor})
        if end > cursor:
            cursor = end
        if cursor >= capacity:
            break
    if cursor < capacity:
        free.append({"start": cursor, "length": capacity - cursor})
    clipped = []
    for sp in free:
        if sp["start"] >= capacity or sp["length"] <= 0:
            continue
        length = min(int(sp["length"]), capacity - int(sp["start"]))
        if length > 0:
            clipped.append({"start": int(sp["start"]), "length": length})
    return clipped


def live_used(capacity: Any, allocs: list[dict] | None, holes: list[dict] | None) -> dict[str, Any]:
    """分配减打洞之后的占用段。对不齐、不在区段内或宿主未划拨的洞记入跳过，不改占用。"""
    cap, err = as_int(capacity, "卷容量")
    if err or cap is None or cap <= 0:
        return _fail(err or "卷容量须大于零")
    norm: list[dict[str, Any]] = []
    for item in allocs or []:
        start, e1 = as_int(item.get("start"), "起始LBA")
        length, e2 = as_int(item.get("length"), "区段长度")
        if e1 or e2 or start is None or length is None or start < 0 or length <= 0:
            return _fail(e1 or e2 or "区段数值无效")
        norm.append({
            "start": start,
            "length": length,
            "tag": str(item.get("tag") or ""),
            "allocated": _alloc_state(item),
        })
    overlaps = find_overlaps(norm)
    # 占用只按已划拨区段计；未划拨区段不进主册占用账。
    used = [
        {"start": item["start"], "length": item["length"]}
        for item in norm
        if item["allocated"]
    ]
    allocated_tags = {item["tag"] for item in norm if item["allocated"]}
    skipped: list[dict[str, Any]] = []
    for hole in holes or []:
        hs, e1 = as_int(hole.get("start"), "打洞起点")
        hl, e2 = as_int(hole.get("length"), "打洞长度")
        if e1 or e2 or hs is None or hl is None:
            skipped.append({"reason": e1 or e2 or "打洞无效"})
            continue
        if hl <= 0 or not aligned(hs, PUNCH_GRAIN) or not aligned(hl, PUNCH_GRAIN):
            skipped.append({"start": hs, "length": hl, "reason": "打洞未按粒度对齐"})
            continue
        host_tag = str(hole.get("tag") or "")
        if host_tag and host_tag not in allocated_tags:
            skipped.append({"start": hs, "length": hl, "reason": "宿主区段未划拨，影子打洞跳过"})
            continue
        used, consumed = subtract_contained(used, hs, hl)
        if not consumed:
            skipped.append({"start": hs, "length": hl, "reason": "打洞不在区段内"})
    used = merge_half_open(used)
    free = complement_spans(cap, used)
    covered = sum(int(item["length"]) for item in used)
    return _ok(
        used=used,
        free=free,
        overlaps=overlaps,
        skipped_holes=skipped,
        covered=covered,
        free_sectors=max(0, cap - covered),
        capacity=cap,
    )


def _alloc_state(item: dict[str, Any]) -> bool:
    """调用方传入的区段是否已划拨。纯几何调用（无 status 键）默认按已划拨处理。"""
    if "status" not in item or item.get("status") is None:
        return True
    return str(item.get("status") or "").strip() == "已分配"
