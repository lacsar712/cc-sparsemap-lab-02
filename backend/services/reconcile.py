# -*- coding: utf-8 -*-
"""大批量映射对账：流式吃操作流，只保留合并后的占用段与计数。

值班红线：默认 5 万条操作的对账，tracemalloc 峰值不得超过
``MEM_RED_LINE_BYTES``（默认 32 MiB）。可由环境变量
``SPARSEMAP_RECONCILE_REDLINE`` 覆盖。整个过程不物化全量操作明细，
也不保留每步日志，占用段用 (start, length) 元组的有序表维护。
"""
from __future__ import annotations

import os
from typing import Any, Iterable

from services.map_core import (
    EXTENT_GRAIN,
    LIMIT_63,
    PUNCH_GRAIN,
    _fail,
    _ok,
    aligned,
    as_int,
    range_contains,
)

DEFAULT_MAX_OPS = 100_000
DEFAULT_MEM_RED_LINE_BYTES = 32 * 1024 * 1024
# 单卷对账上限：再大的卷也不允许把占用表撑爆内存。
MAX_CAPACITY = 2**56


def mem_red_line_bytes() -> int:
    raw = str(os.environ.get("SPARSEMAP_RECONCILE_REDLINE") or "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_MEM_RED_LINE_BYTES


def _merge_insert(used: list[tuple[int, int]], start: int, length: int) -> None:
    """把 [start, start+length) 并入有序占用表，相邻即合并，不保留碎片副本。"""
    end = start + length
    lo, hi = 0, len(used)
    while lo < hi:
        mid = (lo + hi) // 2
        if used[mid][0] < start:
            lo = mid + 1
        else:
            hi = mid
    idx = lo
    while idx > 0 and used[idx - 1][1] >= start:
        ps, pe = used.pop(idx - 1)
        idx -= 1
        start = min(start, ps)
        end = max(end, pe)
    while idx < len(used) and used[idx][0] <= end:
        _, pe = used.pop(idx)
        end = max(end, pe)
    used.insert(idx, (start, end))


def _subtract_hole(used: list[tuple[int, int]], hole_start: int, hole_len: int) -> bool:
    """只挖掉完整包住洞的占用段；跨段或落空的洞不动账，返回是否消费。

    used 内部统一存半开区间 (start, end)。
    """
    hole_end = hole_start + hole_len
    for idx, (start, end) in enumerate(used):
        if range_contains(start, end, hole_start, hole_end):
            pieces: list[tuple[int, int]] = []
            if hole_start > start:
                pieces.append((start, hole_start))
            if hole_end < end:
                pieces.append((hole_end, end))
            used[idx : idx + 1] = pieces
            return True
    return False


def reconcile_ops(capacity: Any, ops: Iterable[dict[str, Any]] | None) -> dict[str, Any]:
    """流式对账。ops 可以是生成器；函数内部绝不把它物化成列表。"""
    cap, err = as_int(capacity, "卷容量")
    if err or cap is None or cap <= 0:
        return _fail(err or "卷容量须大于零")
    if not aligned(cap, EXTENT_GRAIN):
        return _fail("卷容量未按8扇区对齐")
    if cap > MAX_CAPACITY:
        return _fail("卷容量超出对账上限")
    if ops is None:
        return _fail("缺少操作")

    used: list[tuple[int, int]] = []
    counts = {"alloc": 0, "punch": 0, "pin": 0, "skipped_punch": 0, "rejected": 0}
    skipped: list[dict[str, Any]] = []
    step = 0
    for raw in ops:
        step += 1
        if step > DEFAULT_MAX_OPS:
            return _fail("对账操作条数超过值班上限 " + str(DEFAULT_MAX_OPS))
        op = raw or {}
        kind = str(op.get("op") or "").lower()
        if kind == "alloc":
            s, e1 = as_int(op.get("start"), "起始LBA")
            ln, e2 = as_int(op.get("length"), "区段长度")
            if e1 or e2 or s is None or ln is None:
                counts["rejected"] += 1
                continue
            if s < 0 or ln <= 0 or not aligned(s, EXTENT_GRAIN) or not aligned(ln, EXTENT_GRAIN):
                counts["rejected"] += 1
                continue
            if s > LIMIT_63 - ln or s + ln > cap:
                counts["rejected"] += 1
                continue
            _merge_insert(used, s, ln)
            counts["alloc"] += 1
        elif kind == "punch":
            hs, e1 = as_int(op.get("start"), "打洞起点")
            hl, e2 = as_int(op.get("length"), "打洞长度")
            if e1 or e2 or hs is None or hl is None or hl <= 0:
                counts["rejected"] += 1
                continue
            if not aligned(hs, PUNCH_GRAIN) or not aligned(hl, PUNCH_GRAIN) or hs > LIMIT_63 - hl:
                counts["rejected"] += 1
                continue
            if _subtract_hole(used, hs, hl):
                counts["punch"] += 1
            else:
                counts["skipped_punch"] += 1
                if len(skipped) < 32:
                    skipped.append({"step": step, "start": hs, "length": hl, "reason": "打洞不在已分配区段内"})
        elif kind == "pin":
            n, e1 = as_int(op.get("start"), "钉住LBA")
            if e1 or n is None or n < 0:
                counts["rejected"] += 1
                continue
            counts["pin"] += 1
        else:
            counts["rejected"] += 1

    covered = sum(end - start for start, end in used)
    return _ok(
        steps=step,
        counts=counts,
        used=[{"start": s, "length": end - s} for s, end in used],
        fragment_count=len(used),
        covered=covered,
        free_sectors=max(0, cap - covered),
        skipped_holes=skipped,
        capacity=cap,
        mem_red_line_bytes=mem_red_line_bytes(),
    )
