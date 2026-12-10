# -*- coding: utf-8 -*-
"""跨页读取卷册、区段、打洞、日志、扫描、快照，判断能否升正。"""
from __future__ import annotations

from importlib import import_module
from typing import Any

from services.map_core import flags_from_rows, pin_digest, probe_payload, promote_gate
from services.span_ledger import live_used

CHAIN = "卷册登记 → 区段分配 → 打洞回收 → 区段日志提交 → 校验扫描 → 快照钉 → 升正放行"
BAD_STATUS = {"未对齐", "越界", "重叠", "校验不符", "阻断", "失败"}


def _items(modname: str) -> list[dict[str, Any]]:
    svc = import_module("services." + modname)
    return svc.list_items(500)


def flags_for_volume(vol_code: str) -> dict[str, Any]:
    code = str(vol_code or "")
    vols = _items("volumes_svc")
    extents = [row for row in _items("extents_svc") if str(row.get("vol_code") or "") == code]
    codes = {str(row.get("ext_code") or "") for row in extents}
    punches = [row for row in _items("punches_svc") if str(row.get("ext_code") or "") in codes]
    journals = [row for row in _items("journals_svc") if str(row.get("vol_code") or "") == code]
    scrubs = [row for row in _items("scrubs_svc") if str(row.get("ext_code") or "") in codes]
    snaps = [row for row in _items("snaps_svc") if str(row.get("vol_code") or "") == code]
    vol = next((row for row in vols if str(row.get("vol_code") or "") == code), None)
    flags = flags_from_rows(vol, extents, punches, journals, scrubs, snaps)
    flags["vol_code"] = code
    flags["found"] = vol is not None
    return flags


def flags_for_snap(snap_code: str) -> dict[str, Any]:
    snaps = _items("snaps_svc")
    hit = next((row for row in snaps if str(row.get("snap_code") or "") == str(snap_code or "")), None)
    if not hit:
        empty = flags_from_rows(None, [], [], [], [], [])
        empty["found"] = False
        empty["snap_code"] = snap_code
        return empty
    flags = flags_for_volume(str(hit.get("vol_code") or ""))
    flags["snap_code"] = str(hit.get("snap_code") or "")
    return flags


def snapshot(ref: str = "") -> dict[str, Any]:
    vols = _items("volumes_svc")
    chosen = str(ref or "")
    if not chosen:
        if any(str(row.get("vol_code") or "") == "VOL-A" for row in vols):
            chosen = "VOL-A"
        elif vols:
            chosen = str(vols[0].get("vol_code") or "")
    extents = [row for row in _items("extents_svc") if str(row.get("vol_code") or "") == chosen]
    codes = {str(row.get("ext_code") or "") for row in extents}
    punches = [row for row in _items("punches_svc") if str(row.get("ext_code") or "") in codes]
    journals = [row for row in _items("journals_svc") if str(row.get("vol_code") or "") == chosen]
    scrubs = [row for row in _items("scrubs_svc") if str(row.get("ext_code") or "") in codes]
    snaps = [row for row in _items("snaps_svc") if str(row.get("vol_code") or "") == chosen]
    snap_codes = {str(row.get("snap_code") or "") for row in snaps}
    promotes = [row for row in _items("promotes_svc") if str(row.get("snap_code") or "") in snap_codes]
    vol = next((row for row in vols if str(row.get("vol_code") or "") == chosen), None)
    flags = flags_for_volume(chosen) if chosen else flags_from_rows(None, [], [], [], [], [])
    layout: dict[str, Any]
    if vol:
        layout = live_used(
            vol.get("capacity_lba"),
            [
                {
                    "start": row["start_lba"],
                    "length": row["length_sec"],
                    "tag": row["ext_code"],
                    "status": row.get("status"),
                }
                for row in extents
            ],
            [
                {
                    "start": row["hole_lba"],
                    "length": row["hole_len"],
                    "tag": row.get("ext_code"),
                }
                for row in punches
            ],
        )
    else:
        layout = {"ok": False, "reason": "没有卷册", "status": "失败"}
    digest = ""
    if extents:
        digest = pin_digest([{"start": row["start_lba"], "length": row["length_sec"]} for row in extents])
    return {
        "ref": chosen,
        "volume": vol,
        "extents": extents,
        "punches": punches,
        "journals": journals,
        "scrubs": scrubs,
        "snaps": snaps,
        "promotes": promotes,
        "layout": layout,
        "pin": digest,
        "readiness": promote_gate(flags),
        "lock_board": __lock_board_for(chosen),
        "flags": {
            "found": flags.get("found"),
            "volume_ready": flags.get("volume_ready"),
            "extents_clean": flags.get("extents_clean"),
            "punches_aligned": flags.get("punches_aligned"),
            "journal_committed": flags.get("journal_committed"),
            "scrub_match": flags.get("scrub_match"),
            "snap_pinned": flags.get("snap_pinned"),
        },
    }


def __lock_board_for(vol_code: str) -> dict[str, Any]:
    from services.alloc_locks import lock_board
    code = str(vol_code or "")
    board = lock_board()
    items = [item for item in board.get("items", []) if not code or item.get("vol_code") == code]
    locked = [item["ext_code"] for item in items if item.get("locked")]
    return {
        "allocated_status": board.get("allocated_status"),
        "total": len(items),
        "allocated_count": len(items) - len(locked),
        "locked_count": len(locked),
        "locked_codes": locked,
        "items": items,
    }


def triage() -> dict[str, Any]:
    items: list[dict[str, str]] = []
    pairs = [
        ("volumes_svc", "卷册登记", "vol_code"),
        ("extents_svc", "区段分配", "ext_code"),
        ("punches_svc", "打洞回收", "punch_code"),
        ("journals_svc", "区段日志提交", "jrn_code"),
        ("scrubs_svc", "校验扫描", "scrub_code"),
        ("snaps_svc", "快照钉", "snap_code"),
        ("promotes_svc", "升正放行", "promo_code"),
    ]
    for modname, title, key in pairs:
        for row in _items(modname):
            status = str(row.get("status") or "")
            ref = str(row.get(key) or "")
            if status in BAD_STATUS:
                items.append({"kind": "阻断", "ref": title + " " + ref, "text": status})
            elif status == "草稿":
                items.append({"kind": "待办", "ref": title + " " + ref, "text": "仍是草稿"})
            elif status == "待放行":
                items.append({"kind": "待办", "ref": title + " " + ref, "text": "等待升正"})
    return {"count": len(items), "items": items}


def board() -> dict[str, Any]:
    from services.rules import rules_bundle

    lights = []
    for modname in (
        "volumes_svc",
        "extents_svc",
        "punches_svc",
        "journals_svc",
        "scrubs_svc",
        "snaps_svc",
        "promotes_svc",
    ):
        svc = import_module("services." + modname)
        lights.append(svc.check_one())
    return {
        "title": "稀疏映射台",
        "chain": CHAIN,
        "triage": triage(),
        "rules": rules_bundle(),
        "lights": lights,
    }


def run_probe(text: str = "", hex_blob: str = "") -> dict[str, Any]:
    return probe_payload(text, hex_blob)
