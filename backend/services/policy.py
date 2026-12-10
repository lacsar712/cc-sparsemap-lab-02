# -*- coding: utf-8 -*-
from __future__ import annotations

ALLOWED = {'volume_book': ['草稿', '已登记', '阻断'], 'extent_alloc': ['草稿', '已分配', '未对齐', '越界', '重叠', '阻断'], 'punch_hole': ['草稿', '已打洞', '未对齐', '越界', '阻断'], 'extent_journal': ['草稿', '已提交', '阻断'], 'scrub_scan': ['草稿', '待扫描', '校验通过', '校验不符', '阻断'], 'snap_pin': ['草稿', '已钉住', '阻断'], 'promote_sign': ['草稿', '待放行', '已升正', '阻断']}


def validate_status(table: str, status: str) -> None:
    allowed = ALLOWED.get(table)
    if allowed is None:
        return
    if status not in allowed:
        raise ValueError("状态不允许: " + status)


def transition_note(table: str, old: str, new: str) -> str:
    return table + " " + old + " -> " + new


def policy_bundle() -> dict:
    return {
        "product": "cc-sparsemap-lab",
        "title": "稀疏映射台",
        "chain": "卷册登记 → 区段分配 → 打洞回收 → 区段日志提交 → 校验扫描 → 快照钉 → 升正放行",
        "focus": "卷册、区段、打洞、日志、扫描、快照、升正",
        "tables": list(ALLOWED.keys()),
    }
