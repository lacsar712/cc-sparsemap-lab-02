# -*- coding: utf-8 -*-
"""未划拨锁：区段只有处于「已分配」时，打洞回收与打洞日志才放行。

区段分配列表、打洞回收详情、区段日志提交进度卡片三面共用这一把锁，
保证同一个区段键的现行态在所有页面上只有一种读法：未划拨时两面都读不到
可洞键，收口（已分配）后两面才同时亮可推进灯。
"""
from __future__ import annotations

from typing import Any, Iterable

from services.map_core import EXTENT_GRAIN, PUNCH_GRAIN, aligned, as_int, range_contains

# 区段分配收口态：只有这一种状态代表区段已经真正划拨。
ALLOCATED_STATUS = "已分配"
# 打洞落库通道在未划拨时给出的统一拒因前缀。
REJECT_PREFIX = "区段未划拨，打洞落库通道拒收"


def is_allocated_status(status: Any) -> bool:
    """区段是否已经划拨收口。空值、草稿、未对齐、越界、重叠、阻断都不算。"""
    return str(status or "").strip() == ALLOCATED_STATUS


def _extent_rows(extents: Iterable[dict[str, Any]] | None):
    if extents is not None:
        return list(extents)
    from services.extents_svc import list_items

    return list_items(500)


def extent_lock_map(extents: Iterable[dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """以区段编号为键，给出每个区段的划拨锁状态。三面页都从这里取态。"""
    out: dict[str, dict[str, Any]] = {}
    for row in _extent_rows(extents):
        code = str(row.get("ext_code") or "")
        if not code:
            continue
        status = str(row.get("status") or "")
        allocated = is_allocated_status(status)
        out[code] = {
            "ext_code": code,
            "vol_code": str(row.get("vol_code") or ""),
            "status": status,
            "allocated": allocated,
            "locked": not allocated,
            "reason": "" if allocated else ("区段 " + code + " 处于「" + (status or "空") + "」，未划拨收口"),
        }
    return out


def lock_board(extents: Iterable[dict[str, Any]] | None = None) -> dict[str, Any]:
    """区段分配列表用的锁面板：逐条段态徽标 + 未划拨计数。"""
    locks = extent_lock_map(extents)
    items = sorted(locks.values(), key=lambda item: item["ext_code"])
    locked_codes = [item["ext_code"] for item in items if item["locked"]]
    return {
        "allocated_status": ALLOCATED_STATUS,
        "total": len(items),
        "allocated_count": len(items) - len(locked_codes),
        "locked_count": len(locked_codes),
        "locked_codes": locked_codes,
        "items": items,
    }


def punchable_extents(extents: Iterable[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """打洞回收向导只列已划拨区段；未划拨键根本读不到可洞键。"""
    rows = _extent_rows(extents)
    out: list[dict[str, Any]] = []
    for row in rows:
        if not is_allocated_status(row.get("status")):
            continue
        out.append(
            {
                "ext_code": str(row.get("ext_code") or ""),
                "vol_code": str(row.get("vol_code") or ""),
                "start_lba": row.get("start_lba"),
                "length_sec": row.get("length_sec"),
                "status": ALLOCATED_STATUS,
            }
        )
    out.sort(key=lambda item: item["ext_code"])
    return out


def ensure_extent_allocated(conn, ext_code: str) -> dict[str, Any]:
    """打洞写口的硬门：区段不存在或未划拨，整笔拒收，不落任何打洞行。"""
    row = conn.execute(
        "SELECT ext_code, vol_code, start_lba, length_sec, status FROM extent_alloc WHERE ext_code=?",
        (ext_code,),
    ).fetchone()
    if row is None:
        raise ValueError(REJECT_PREFIX + ":区段不存在 " + str(ext_code or ""))
    if not is_allocated_status(row["status"]):
        raise ValueError(REJECT_PREFIX + ":区段 " + ext_code + " 当前为「" + str(row["status"] or "空") + "」")
    return dict(row)


def reject_reason(ext_code: str, extents: Iterable[dict[str, Any]] | None = None) -> str:
    """读侧拒因：打洞详情对未划拨键显示未划拨拒因而不是可回收向导。"""
    if extents is None:
        from services.extents_svc import get_item_by_code

        row = get_item_by_code(str(ext_code or ""))
        if row is None:
            return REJECT_PREFIX + ":区段不存在 " + str(ext_code or "")
        if is_allocated_status(row.get("status")):
            return ""
        return REJECT_PREFIX + ":区段 " + str(ext_code or "") + " 当前为「" + str(row.get("status") or "空") + "」"
    info = extent_lock_map(extents).get(str(ext_code or ""))
    if info is None:
        return REJECT_PREFIX + ":区段不存在 " + str(ext_code or "")
    if info["locked"]:
        return REJECT_PREFIX + ":" + info["reason"]
    return ""


def hole_overlaps_existing(conn, ext_code: str, hole_start: int, hole_len: int) -> bool:
    """同一已划拨区段上，新洞与既有洞半开区间相交即视为重复回收。"""
    h0, h1 = int(hole_start), int(hole_start) + int(hole_len)
    rows = conn.execute(
        "SELECT hole_lba, hole_len FROM punch_hole WHERE ext_code=?",
        (ext_code,),
    ).fetchall()
    for row in rows:
        s, e1 = as_int(row["hole_lba"], "打洞起点")
        ln, e2 = as_int(row["hole_len"], "打洞长度")
        if e1 or e2 or s is None or ln is None:
            continue
        if s < h1 and h0 < s + ln:
            return True
    return False


def journal_host_state(vol_code: str, parsed: dict[str, Any], extents: Iterable[dict[str, Any]] | None = None) -> dict[str, Any]:
    """日志进度卡片对一条 punch 日志行的宿主判定。

    alloc / pin 不受未划拨锁约束；punch 必须能在该卷的已划拨区段里找到
    完整包住洞区间的宿主，否则卡片保持未亮并给出拒因。
    """
    kind = str((parsed or {}).get("op") or "").lower()
    if kind != "punch":
        return {"locked": False, "submittable": True, "reason": "", "host_ext": ""}
    code = str(vol_code or "")
    hs, e1 = as_int((parsed or {}).get("start"), "打洞起点")
    hl, e2 = as_int((parsed or {}).get("length"), "打洞长度")
    if e1 or e2 or hs is None or hl is None:
        return {"locked": True, "submittable": False, "reason": str(e1 or e2 or "打洞数值无效"), "host_ext": ""}
    if not aligned(hs, PUNCH_GRAIN) or not aligned(hl, PUNCH_GRAIN):
        return {"locked": True, "submittable": False, "reason": "打洞未按粒度对齐", "host_ext": ""}
    host: dict[str, Any] | None = None
    for row in _extent_rows(extents):
        if str(row.get("vol_code") or "") != code:
            continue
        es, e3 = as_int(row.get("start_lba"), "区段起点")
        el, e4 = as_int(row.get("length_sec"), "区段长度")
        if e3 or e4 or es is None or el is None:
            continue
        if not aligned(es, EXTENT_GRAIN) or not aligned(el, EXTENT_GRAIN):
            continue
        if range_contains(es, es + el, hs, hs + hl):
            host = row
            break
    if host is None:
        return {
            "locked": True,
            "submittable": False,
            "reason": REJECT_PREFIX + ":打洞区间没有落在该卷任何已划拨区段内",
            "host_ext": "",
        }
    host_code = str(host.get("ext_code") or "")
    if not is_allocated_status(host.get("status")):
        return {
            "locked": True,
            "submittable": False,
            "reason": REJECT_PREFIX + ":宿主区段 " + host_code + " 当前为「" + str(host.get("status") or "空") + "」",
            "host_ext": host_code,
        }
    return {"locked": False, "submittable": True, "reason": "", "host_ext": host_code}
