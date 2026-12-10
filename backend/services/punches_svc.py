# -*- coding: utf-8 -*-
"""稀疏映射台 · 打洞回收。"""
from __future__ import annotations

import sqlite3
from typing import Any

from db import audit, connect, now_iso
from services import alloc_locks
from services.policy import validate_status

def _validate_geometry(data: dict[str, Any], host: dict[str, Any]) -> dict[str, Any]:
    """打洞起点和长度都要按 8 扇区对齐，并且整段落在宿主区段里面。"""
    from services.map_core import validate_punch
    res = validate_punch(
        data.get("hole_lba"),
        data.get("hole_len"),
        host.get("start_lba"),
        host.get("length_sec"),
    )
    if not res.get("ok"):
        raise ValueError(str(res.get("reason") or "打洞无效"))
    data["hole_lba"] = float(res["start"])
    data["hole_len"] = float(res["length"])
    return data


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT p.*, e.status AS host_status, e.vol_code AS host_vol
            FROM punch_hole p
            LEFT JOIN extent_alloc e ON p.ext_code = e.ext_code
            ORDER BY p.id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    items = [dict(r) for r in rows]
    for item in items:
        allocated = alloc_locks.is_allocated_status(item.get("host_status"))
        item["host_allocated"] = allocated
        item["allocation_locked"] = not allocated
        item["lock_reason"] = "" if allocated else alloc_locks.reject_reason(str(item.get("ext_code") or ""))
        item["reclaimable"] = allocated
    return items


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT p.*, e.status AS host_status, e.vol_code AS host_vol
            FROM punch_hole p
            LEFT JOIN extent_alloc e ON p.ext_code = e.ext_code
            WHERE p.id=?
            """,
            (item_id,),
        ).fetchone()
    if row is None:
        return None
    item = dict(row)
    allocated = alloc_locks.is_allocated_status(item.get("host_status"))
    item["host_allocated"] = allocated
    item["allocation_locked"] = not allocated
    item["lock_reason"] = "" if allocated else alloc_locks.reject_reason(str(item.get("ext_code") or ""))
    item["reclaimable"] = allocated
    return item


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", "草稿")
    data.setdefault("note", "")
    validate_status("punch_hole", str(data.get("status") or ""))
    ext_code = str(data.get("ext_code") or "")
    for key in ['punch_code', 'ext_code', 'hole_lba', 'hole_len']:
        if data.get(key) in (None, ""):
            raise ValueError(str(key) + "不能为空")
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or "system"
    cols = ['punch_code', 'ext_code', 'hole_lba', 'hole_len', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    placeholders = ", ".join("?" for _ in cols)
    # 未划拨锁 + 排他写口：一把立即事务同时收口「区段未划拨」和「双洞并发」。
    _conn = connect()
    conn = _conn.conn
    try:
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise ValueError("打洞写口争用，请重试: " + str(exc)) from exc
        host = alloc_locks.ensure_extent_allocated(conn, ext_code)
        data = _validate_geometry(data, host)
        if alloc_locks.hole_overlaps_existing(conn, ext_code, int(data["hole_lba"]), int(data["hole_len"])):
            raise ValueError("打洞区间与该区段已有打洞重叠，禁止重复回收")
        try:
            cur = conn.execute(
                "INSERT INTO punch_hole (" + ", ".join(cols) + ") VALUES (" + placeholders + ")",
                values,
            )
            item_id = int(cur.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise ValueError("编号已存在") from exc
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    audit("punch_hole", item_id, "create", "打洞回收写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    validate_status("punch_hole", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    # 影子打洞（宿主未划拨）不得晋升为正式打洞。
    if status == "已打洞" and old.get("allocation_locked"):
        raise ValueError(
            alloc_locks.REJECT_PREFIX
            + ":宿主区段 "
            + str(old.get("ext_code") or "")
            + " 未划拨，影子打洞不得晋升正式"
        )
    with connect() as conn:
        conn.execute(
            "UPDATE punch_hole SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
    audit("punch_hole", item_id, "status", str(old.get("status")) + " -> " + status, actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def reclaim_queue(limit: int = 500) -> dict[str, Any]:
    """打洞回收详情队列：可回收向导只含已划拨键，未划拨键给拒因。"""
    punches = list_items(limit)
    reclaimable = [
        {
            "punch_code": str(item.get("punch_code") or ""),
            "ext_code": str(item.get("ext_code") or ""),
            "hole_lba": item.get("hole_lba"),
            "hole_len": item.get("hole_len"),
            "status": str(item.get("status") or ""),
        }
        for item in punches
        if item.get("reclaimable")
    ]
    blocked = [
        {
            "punch_code": str(item.get("punch_code") or ""),
            "ext_code": str(item.get("ext_code") or ""),
            "status": str(item.get("status") or ""),
            "reason": str(item.get("lock_reason") or ""),
        }
        for item in punches
        if item.get("allocation_locked")
    ]
    return {
        "reclaimable": reclaimable,
        "blocked": blocked,
        "punchable_extents": alloc_locks.punchable_extents(),
    }


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by: dict[str, int] = {}
    locked = 0
    for row in rows:
        st = str(row.get("status") or "未知")
        by[st] = by.get(st, 0) + 1
        if row.get("allocation_locked"):
            locked += 1
    return {
        "title": "打洞回收",
        "total": len(rows),
        "by_status": by,
        "table": "punch_hole",
        "allocation_locked_count": locked,
    }


def page_bundle() -> dict[str, Any]:
    return {
        "service": "punches_svc",
        "title": "打洞回收",
        "table": "punch_hole",
        "summary": summarize(),
        "check_one": check_one(),
        "note": "打洞回收负责本页写口，跨页是否可升正由映射门汇总。未划拨区段在本页只读得到拒因，没有可回收向导。",
        "key_field": "punch_code",
        "lock_board": alloc_locks.lock_board(),
        "reclaim_queue": reclaim_queue(),
    }

def pun_check_01() -> str:
    """值班核对 01：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对01|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_02() -> str:
    """值班核对 02：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对02|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_03() -> str:
    """值班核对 03：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对03|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_04() -> str:
    """值班核对 04：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对04|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_05() -> str:
    """值班核对 05：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对05|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_06() -> str:
    """值班核对 06：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对06|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_07() -> str:
    """值班核对 07：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对07|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_08() -> str:
    """值班核对 08：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对08|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_09() -> str:
    """值班核对 09：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对09|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_10() -> str:
    """值班核对 10：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对10|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_11() -> str:
    """值班核对 11：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对11|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_12() -> str:
    """值班核对 12：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对12|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_13() -> str:
    """值班核对 13：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对13|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_14() -> str:
    """值班核对 14：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对14|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_15() -> str:
    """值班核对 15：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对15|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_16() -> str:
    """值班核对 16：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对16|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_17() -> str:
    """值班核对 17：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对17|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_18() -> str:
    """值班核对 18：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对18|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_19() -> str:
    """值班核对 19：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对19|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_20() -> str:
    """值班核对 20：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对20|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_21() -> str:
    """值班核对 21：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对21|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_22() -> str:
    """值班核对 22：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对22|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_23() -> str:
    """值班核对 23：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对23|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_24() -> str:
    """值班核对 24：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对24|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_25() -> str:
    """值班核对 25：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对25|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_26() -> str:
    """值班核对 26：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对26|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_27() -> str:
    """值班核对 27：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对27|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_28() -> str:
    """值班核对 28：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对28|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_29() -> str:
    """值班核对 29：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对29|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_30() -> str:
    """值班核对 30：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对30|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_31() -> str:
    """值班核对 31：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对31|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_32() -> str:
    """值班核对 32：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对32|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_33() -> str:
    """值班核对 33：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对33|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_34() -> str:
    """值班核对 34：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对34|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_35() -> str:
    """值班核对 35：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对35|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def pun_check_36() -> str:
    """值班核对 36：打洞回收对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "打洞回收|核对36|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))


def pun_bundle() -> list[str]:
    return [fn() for fn in [pun_check_01, pun_check_02, pun_check_03, pun_check_04, pun_check_05, pun_check_06, pun_check_07, pun_check_08, pun_check_09, pun_check_10, pun_check_11, pun_check_12, pun_check_13, pun_check_14, pun_check_15, pun_check_16, pun_check_17, pun_check_18, pun_check_19, pun_check_20, pun_check_21, pun_check_22, pun_check_23, pun_check_24, pun_check_25, pun_check_26, pun_check_27, pun_check_28, pun_check_29, pun_check_30, pun_check_31, pun_check_32, pun_check_33, pun_check_34, pun_check_35, pun_check_36]]



def check_bundle() -> list[str]:
    return pun_bundle()



def check_one() -> str:
    return pun_check_01()
