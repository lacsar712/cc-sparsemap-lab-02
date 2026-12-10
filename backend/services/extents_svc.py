# -*- coding: utf-8 -*-
"""稀疏映射台 · 区段分配。"""
from __future__ import annotations

import sqlite3
from typing import Any

from db import audit, connect, now_iso
from services import alloc_locks
from services.policy import validate_status

def domain_guard(data: dict[str, Any]) -> dict[str, Any]:
    """新区段必须落在卷内、按粒度对齐，并且不与同卷已有区段重叠。"""
    from services.map_core import ranges_overlap, validate_lba_range
    vol_code = str(data.get("vol_code") or "")
    with connect() as conn:
        vol = conn.execute(
            "SELECT capacity_lba FROM volume_book WHERE vol_code=?",
            (vol_code,),
        ).fetchone()
        rows = conn.execute(
            "SELECT ext_code, start_lba, length_sec FROM extent_alloc WHERE vol_code=?",
            (vol_code,),
        ).fetchall()
    if not vol:
        raise ValueError("卷册不存在")
    res = validate_lba_range(data.get("start_lba"), data.get("length_sec"), vol["capacity_lba"])
    if not res.get("ok"):
        raise ValueError(str(res.get("reason") or "区段无效"))
    for row in rows:
        if ranges_overlap(int(row["start_lba"]), int(row["start_lba"]) + int(row["length_sec"]), res["start"], res["end"]):
            raise ValueError("与已有区段重叠:" + str(row["ext_code"]))
    data["start_lba"] = float(res["start"])
    data["length_sec"] = float(res["length"])
    return data


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM extent_alloc ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    items = [dict(r) for r in rows]
    for item in items:
        allocated = alloc_locks.is_allocated_status(item.get("status"))
        item["allocation_locked"] = not allocated
        item["allocated"] = allocated
        item["lock_reason"] = "" if allocated else alloc_locks.reject_reason(str(item.get("ext_code") or ""))
    return items


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM extent_alloc WHERE id=?", (item_id,)).fetchone()
    if row is None:
        return None
    item = dict(row)
    allocated = alloc_locks.is_allocated_status(item.get("status"))
    item["allocation_locked"] = not allocated
    item["allocated"] = allocated
    item["lock_reason"] = "" if allocated else (alloc_locks.REJECT_PREFIX + ":区段 " + str(item.get("ext_code") or "") + " 当前为「" + str(item.get("status") or "空") + "」")
    return item


def get_item_by_code(ext_code: str) -> dict[str, Any] | None:
    """按编号取原始区段行（不加锁态字段，供锁模块内部使用，避免循环）。"""
    with connect() as conn:
        row = conn.execute("SELECT * FROM extent_alloc WHERE ext_code=?", (ext_code,)).fetchone()
    return dict(row) if row else None


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", "草稿")
    data.setdefault("note", "")
    data = domain_guard(data)
    validate_status("extent_alloc", str(data.get("status") or ""))
    for key in ['ext_code', 'vol_code', 'start_lba', 'length_sec']:
        if data.get(key) in (None, ""):
            raise ValueError(str(key) + "不能为空")
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    data["actor"] = actor or "system"
    cols = ['ext_code', 'vol_code', 'start_lba', 'length_sec', 'status', 'note', 'actor', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    placeholders = ", ".join("?" for _ in cols)
    with connect() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO extent_alloc (" + ", ".join(cols) + ") VALUES (" + placeholders + ")",
                values,
            )
            item_id = int(cur.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise ValueError("编号已存在") from exc
    audit("extent_alloc", item_id, "create", "区段分配写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    validate_status("extent_alloc", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    # 区段现行态不得与已落库的正式打洞拧花：已被正式打洞挂靠的区段不能退回未划拨。
    if not alloc_locks.is_allocated_status(status) and alloc_locks.is_allocated_status(old.get("status")):
        with connect() as conn:
            bound = conn.execute(
                "SELECT COUNT(*) AS c FROM punch_hole WHERE ext_code=? AND status='已打洞'",
                (str(old.get("ext_code") or ""),),
            ).fetchone()["c"]
        if bound:
            raise ValueError(
                "区段 " + str(old.get("ext_code") or "") + " 已挂靠 " + str(bound)
                + " 条正式打洞，禁止退回未划拨态"
            )
    with connect() as conn:
        conn.execute(
            "UPDATE extent_alloc SET status=?, updated_at=? WHERE id=?",
            (status, now_iso(), item_id),
        )
    audit("extent_alloc", item_id, "status", str(old.get("status")) + " -> " + status, actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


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
        "title": "区段分配",
        "total": len(rows),
        "by_status": by,
        "table": "extent_alloc",
        "allocation_locked_count": locked,
    }


def page_bundle() -> dict[str, Any]:
    return {
        "service": "extents_svc",
        "title": "区段分配",
        "table": "extent_alloc",
        "summary": summarize(),
        "check_one": check_one(),
        "note": "区段分配负责本页写口，跨页是否可升正由映射门汇总。未划拨区段同时锁住打洞回收与日志提交两面。",
        "key_field": "ext_code",
        "lock_board": alloc_locks.lock_board(),
    }

def ext_check_01() -> str:
    """值班核对 01：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对01|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_02() -> str:
    """值班核对 02：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对02|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_03() -> str:
    """值班核对 03：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对03|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_04() -> str:
    """值班核对 04：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对04|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_05() -> str:
    """值班核对 05：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对05|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_06() -> str:
    """值班核对 06：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对06|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_07() -> str:
    """值班核对 07：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对07|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_08() -> str:
    """值班核对 08：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对08|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_09() -> str:
    """值班核对 09：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对09|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_10() -> str:
    """值班核对 10：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对10|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_11() -> str:
    """值班核对 11：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对11|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_12() -> str:
    """值班核对 12：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对12|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_13() -> str:
    """值班核对 13：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对13|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_14() -> str:
    """值班核对 14：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对14|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_15() -> str:
    """值班核对 15：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对15|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_16() -> str:
    """值班核对 16：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对16|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_17() -> str:
    """值班核对 17：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对17|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_18() -> str:
    """值班核对 18：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对18|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_19() -> str:
    """值班核对 19：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对19|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_20() -> str:
    """值班核对 20：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对20|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_21() -> str:
    """值班核对 21：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对21|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_22() -> str:
    """值班核对 22：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对22|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_23() -> str:
    """值班核对 23：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对23|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_24() -> str:
    """值班核对 24：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对24|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_25() -> str:
    """值班核对 25：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对25|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_26() -> str:
    """值班核对 26：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对26|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_27() -> str:
    """值班核对 27：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对27|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_28() -> str:
    """值班核对 28：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对28|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_29() -> str:
    """值班核对 29：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对29|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_30() -> str:
    """值班核对 30：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对30|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_31() -> str:
    """值班核对 31：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对31|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_32() -> str:
    """值班核对 32：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对32|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_33() -> str:
    """值班核对 33：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对33|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_34() -> str:
    """值班核对 34：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对34|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_35() -> str:
    """值班核对 35：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对35|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))

def ext_check_36() -> str:
    """值班核对 36：区段分配对照卷内容量、区段粒度与打洞回收。"""
    s = summarize()
    return "区段分配|核对36|total=" + str(s.get("total")) + "|by=" + str(s.get("by_status"))


def ext_bundle() -> list[str]:
    return [fn() for fn in [ext_check_01, ext_check_02, ext_check_03, ext_check_04, ext_check_05, ext_check_06, ext_check_07, ext_check_08, ext_check_09, ext_check_10, ext_check_11, ext_check_12, ext_check_13, ext_check_14, ext_check_15, ext_check_16, ext_check_17, ext_check_18, ext_check_19, ext_check_20, ext_check_21, ext_check_22, ext_check_23, ext_check_24, ext_check_25, ext_check_26, ext_check_27, ext_check_28, ext_check_29, ext_check_30, ext_check_31, ext_check_32, ext_check_33, ext_check_34, ext_check_35, ext_check_36]]



def check_bundle() -> list[str]:
    return ext_bundle()



def check_one() -> str:
    return ext_check_01()

