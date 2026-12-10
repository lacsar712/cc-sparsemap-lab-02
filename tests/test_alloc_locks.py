# -*- coding: utf-8 -*-
"""未划拨锁：打洞写口、日志进度、并发排他、账实一致与内存红线。"""
import sqlite3
import threading

import pytest

from services import alloc_locks
from services.extents_svc import (
    create_item as create_extent,
    list_items as list_extents,
    update_status as update_extent_status,
)
from services.journals_svc import (
    create_item as create_journal,
    journal_progress,
    update_status as update_journal_status,
)
from services.map_core import flags_from_rows, scrub_checksum
from services.punches_svc import (
    create_item as create_punch,
    list_items as list_punches,
    page_bundle as punch_page,
    reclaim_queue,
    update_status as update_punch_status,
)
from services.span_ledger import live_used


def _make_volume(conn, code="VOL-T", cap=65536, status="已登记"):
    conn.execute(
        "INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,datetime('now'),datetime('now'))",
        (code, "测试卷", 512, cap, status, "", "test"),
    )


def _make_extent_raw(conn, code, vol="VOL-T", start=0, length=4096, status="草稿"):
    conn.execute(
        "INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at)"
        " VALUES (?,?,?,?,?,?,?,datetime('now'),datetime('now'))",
        (code, vol, start, length, status, "", "test"),
    )


def _punch_count(conn, ext_code=None):
    if ext_code:
        return conn.execute("SELECT COUNT(*) AS c FROM punch_hole WHERE ext_code=?", (ext_code,)).fetchone()["c"]
    return conn.execute("SELECT COUNT(*) AS c FROM punch_hole").fetchone()["c"]


@pytest.fixture()
def db_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SPARSEMAP_DATA", str(tmp_path))
    from db import connect, ensure_db
    ensure_db()
    with connect() as conn:
        _make_volume(conn)
        _make_volume(conn, "VOL-S", cap=1_048_576)
        _make_extent_raw(conn, "EXT-LOCK", status="草稿", start=0, length=4096)
        _make_extent_raw(conn, "EXT-OPEN", status="已分配", start=8192, length=4096)
    yield


# --- 失败测甲：打洞主行不得在 EXT-EMPTY 区段上立住 -----------------------------

def test_punch_write_fully_rejected_on_unallocated(db_env):
    from db import connect
    with connect() as conn:
        before = _punch_count(conn, "EXT-LOCK")
    assert before == 0
    with pytest.raises(ValueError) as exc:
        create_punch(
            {"punch_code": "PUN-LOCK", "ext_code": "EXT-LOCK", "hole_lba": 1024, "hole_len": 512,
             "status": "已打洞", "note": ""},
            "admin",
        )
    assert "未划拨" in str(exc.value)
    with connect() as conn:
        # 全盘拒收：主册打洞边没有任何新行
        assert _punch_count(conn, "EXT-LOCK") == 0
        assert _punch_count(conn) == 0
    # 同键在收口后立刻可写，锁是现行态而不是永久封死
    with connect() as conn:
        conn.execute("UPDATE extent_alloc SET status='已分配' WHERE ext_code='EXT-LOCK'")
    ok = create_punch(
        {"punch_code": "PUN-OK", "ext_code": "EXT-LOCK", "hole_lba": 1024, "hole_len": 512,
         "status": "已打洞", "note": ""},
        "admin",
    )
    assert ok["punch_code"] == "PUN-OK"
    with connect() as conn:
        assert _punch_count(conn, "EXT-LOCK") == 1


def test_punch_on_unknown_extent_rejected(db_env):
    with pytest.raises(ValueError) as exc:
        create_punch(
            {"punch_code": "PUN-X", "ext_code": "EXT-GHOST", "hole_lba": 8, "hole_len": 8,
             "status": "草稿", "note": ""},
            "admin",
        )
    assert "未划拨" in str(exc.value) and "不存在" in str(exc.value)


# --- 失败测乙：日志不得把空段打洞渲成可提交假绿 -------------------------------

def test_journal_punch_on_unallocated_rejected_and_card_not_green(db_env):
    with pytest.raises(ValueError) as exc:
        create_journal(
            {"jrn_code": "JRN-LOCK", "vol_code": "VOL-T", "op_kind": "punch",
             "payload_line": "punch 1024 512", "status": "已提交", "note": ""},
            "admin",
        )
    assert "未划拨" in str(exc.value)
    # 草稿态也一样拒收，写口没有旁路
    with pytest.raises(ValueError):
        create_journal(
            {"jrn_code": "JRN-LOCK2", "vol_code": "VOL-T", "op_kind": "punch",
             "payload_line": "punch 1024 512", "status": "草稿", "note": ""},
            "admin",
        )
    # 已分配宿主的 punch 日志正常落库且卡片亮可推进
    ok = create_journal(
        {"jrn_code": "JRN-OK", "vol_code": "VOL-T", "op_kind": "punch",
         "payload_line": "punch 9216 512", "status": "草稿", "note": ""},
        "admin",
    )
    assert ok["jrn_code"] == "JRN-OK"
    cards = {c["jrn_code"]: c for c in journal_progress()}
    assert cards["JRN-OK"]["submittable"] is True
    assert cards["JRN-OK"]["allocation_locked"] is False
    # alloc / pin 日志不受未划拨锁约束
    pin = create_journal(
        {"jrn_code": "JRN-PIN", "vol_code": "VOL-T", "op_kind": "pin",
         "payload_line": "pin 0", "status": "草稿", "note": ""},
        "admin",
    )
    assert pin["jrn_code"] == "JRN-PIN"


def test_journal_card_stays_locked_even_if_row_exists(db_env):
    """直接造一条挂靠未划拨区段的 punch 日志（绕过写口的历史脏行），进度卡仍须红。"""
    from db import connect
    with connect() as conn:
        conn.execute(
            "INSERT INTO extent_journal(jrn_code, vol_code, op_kind, payload_line, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,datetime('now'),datetime('now'))",
            ("JRN-DIRTY", "VOL-T", "punch", "punch 1024 512", "草稿", "脏行", "test"),
        )
    cards = {c["jrn_code"]: c for c in journal_progress()}
    card = cards["JRN-DIRTY"]
    assert card["allocation_locked"] is True
    assert card["submittable"] is False
    assert card["ready"] is False
    from services.journals_svc import list_items as list_journals
    dirty_id = next(r["id"] for r in list_journals() if r["jrn_code"] == "JRN-DIRTY")
    with pytest.raises(ValueError):
        update_journal_status(dirty_id, "已提交", "admin")


def test_committed_journal_on_unallocated_host_shows_no_false_green(db_env):
    """历史脏行即使状态已经是已提交，宿主未划拨时进度卡也不得亮绿。"""
    from db import connect
    with connect() as conn:
        conn.execute(
            "INSERT INTO extent_journal(jrn_code, vol_code, op_kind, payload_line, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,datetime('now'),datetime('now'))",
            ("JRN-FALSEGREEN", "VOL-T", "punch", "punch 1024 512", "已提交", "历史脏行", "test"),
        )
    cards = {c["jrn_code"]: c for c in journal_progress()}
    card = cards["JRN-FALSEGREEN"]
    assert card["status"] == "已提交"
    assert card["allocation_locked"] is True
    assert card["false_green"] is True
    assert card["ready"] is False


# --- 争用失败测：同空段（及同洞）两路并发抢打洞，只许一成 -----------------------

def test_concurrent_duplicate_punch_single_winner(db_env):
    from db import connect
    with connect() as conn:
        conn.execute("UPDATE extent_alloc SET status='已分配' WHERE ext_code='EXT-LOCK'")
    barrier = threading.Barrier(2)
    outcomes: list[bool] = []
    lock = threading.Lock()

    def worker(suffix):
        barrier.wait()
        try:
            create_punch(
                {"punch_code": "PUN-RACE-" + suffix, "ext_code": "EXT-LOCK",
                 "hole_lba": 2048, "hole_len": 256, "status": "已打洞", "note": ""},
                "admin",
            )
            with lock:
                outcomes.append(True)
        except ValueError:
            with lock:
                outcomes.append(False)

    t1 = threading.Thread(target=worker, args=("A",))
    t2 = threading.Thread(target=worker, args=("B",))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert sorted(outcomes) == [False, True]
    with connect() as conn:
        assert _punch_count(conn, "EXT-LOCK") == 1


def test_concurrent_punches_different_holes_both_succeed(db_env):
    from db import connect
    with connect() as conn:
        conn.execute("UPDATE extent_alloc SET status='已分配' WHERE ext_code='EXT-LOCK'")
    errors: list[Exception] = []

    def worker(suffix, start):
        try:
            create_punch(
                {"punch_code": "PUN-DIFF-" + suffix, "ext_code": "EXT-LOCK",
                 "hole_lba": start, "hole_len": 64, "status": "已打洞", "note": ""},
                "admin",
            )
        except ValueError as exc:
            errors.append(exc)

    t1 = threading.Thread(target=worker, args=("A", 256))
    t2 = threading.Thread(target=worker, args=("B", 512))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert errors == []
    with connect() as conn:
        assert _punch_count(conn, "EXT-LOCK") == 2


# --- 三面页同键现行态一致 -----------------------------------------------------

def test_lock_board_consistent_across_three_pages(db_env):
    board = alloc_locks.lock_board()
    by = {item["ext_code"]: item for item in board["items"]}
    assert by["EXT-LOCK"]["locked"] is True
    assert by["EXT-OPEN"]["locked"] is False
    # 区段分配列表的段态徽标
    ext_rows = {r["ext_code"]: r for r in list_extents()}
    assert ext_rows["EXT-LOCK"]["allocation_locked"] is True
    # 打洞详情：未划拨键读不到可洞键，只读到拒因
    queue = reclaim_queue()
    guide_codes = {e["ext_code"] for e in queue["punchable_extents"]}
    assert "EXT-OPEN" in guide_codes and "EXT-LOCK" not in guide_codes
    # 两面页 page_bundle 挂的是同一把锁
    pboard = punch_page()["lock_board"]
    assert {i["ext_code"]: i["locked"] for i in pboard["items"]} == {
        i["ext_code"]: i["locked"] for i in board["items"]
    }
    assert "EXT-LOCK" in pboard["locked_codes"]


def test_shadow_punch_listed_with_reject_reason_not_wizard(db_env):
    from db import connect
    # 绕过写口造一条影子打洞（模拟历史脏数据），详情队列必须给拒因
    with connect() as conn:
        conn.execute(
            "INSERT INTO punch_hole(punch_code, ext_code, hole_lba, hole_len, status, note, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,datetime('now'),datetime('now'))",
            ("PUN-SHADOW", "EXT-LOCK", 1024, 256, "已打洞", "影子", "test"),
        )
    rows = {r["punch_code"]: r for r in list_punches()}
    shadow = rows["PUN-SHADOW"]
    assert shadow["allocation_locked"] is True
    assert shadow["reclaimable"] is False
    assert "未划拨" in shadow["lock_reason"]
    blocked = {b["punch_code"]: b for b in reclaim_queue()["blocked"]}
    assert "PUN-SHADOW" in blocked
    # 影子打洞不得晋升（即使已经是已打洞，也不允许再走推进；这里验证其它状态推进被挡）
    with pytest.raises(ValueError):
        update_punch_status(
            next(r["id"] for r in list_punches() if r["punch_code"] == "PUN-SHADOW"),
            "已打洞", "admin",
        )


# --- 收口后空段意图禁止再点推进；同键现行态不得双边并存 -------------------------

def test_allocated_extent_cannot_downgrade_with_formal_punch(db_env):
    from db import connect
    with connect() as conn:
        conn.execute("UPDATE extent_alloc SET status='已分配' WHERE ext_code='EXT-LOCK'")
    create_punch(
        {"punch_code": "PUN-FORMAL", "ext_code": "EXT-LOCK", "hole_lba": 1024, "hole_len": 256,
         "status": "已打洞", "note": ""},
        "admin",
    )
    ext_id = next(r["id"] for r in list_extents() if r["ext_code"] == "EXT-LOCK")
    with pytest.raises(ValueError) as exc:
        update_extent_status(ext_id, "草稿", "admin")
    assert "正式打洞" in str(exc.value)


def test_flags_and_ledger_treat_shadow_punch_as_bad(db_env):
    vol = {"vol_code": "VOL-T", "status": "已登记", "capacity_lba": 65536}
    extents = [
        {"ext_code": "EXT-LOCK", "vol_code": "VOL-T", "start_lba": 0, "length_sec": 4096, "status": "草稿"},
        {"ext_code": "EXT-OPEN", "vol_code": "VOL-T", "start_lba": 8192, "length_sec": 4096, "status": "已分配"},
    ]
    punches = [
        {"ext_code": "EXT-LOCK", "hole_lba": 1024, "hole_len": 256, "status": "已打洞"},
        {"ext_code": "EXT-OPEN", "hole_lba": 9216, "hole_len": 256, "status": "已打洞"},
    ]
    flags = flags_from_rows(vol, extents, punches, [], [], [])
    assert flags["punches_aligned"] is False
    assert any("未划拨" in reason for reason in flags["punch_bad"])
    # 账实一致：影子打洞不挖占用，且被记为跳过
    layout = live_used(
        65536,
        [{"start": 0, "length": 4096, "tag": "EXT-LOCK", "status": "草稿"},
         {"start": 8192, "length": 4096, "tag": "EXT-OPEN", "status": "已分配"}],
        [{"start": 1024, "length": 256, "tag": "EXT-LOCK"},
         {"start": 9216, "length": 256, "tag": "EXT-OPEN"}],
    )
    assert layout["ok"] is True
    # 未划拨区段不计占用；已划拨区段被真洞挖掉 256
    assert layout["covered"] == 4096 - 256
    assert any("未划拨" in s.get("reason", "") for s in layout["skipped_holes"])


# --- 内存红线：大批量对账 -----------------------------------------------------

def test_bulk_reconcile_memory_redline():
    from services.reconcile import DEFAULT_MAX_OPS, mem_red_line_bytes, reconcile_ops
    import tracemalloc

    def stream(n):
        # 生成器：调用方不物化；每条 alloc 立刻被同区间 punch 全回收
        for i in range(n):
            base = i * 16
            yield {"op": "alloc", "start": base, "length": 8}
            yield {"op": "punch", "start": base, "length": 8}

    n_alloc = DEFAULT_MAX_OPS // 2
    tracemalloc.start()
    try:
        result = reconcile_ops(2 * n_alloc * 16, stream(n_alloc))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result["ok"] is True
    assert result["steps"] == 2 * n_alloc
    assert result["counts"]["alloc"] == n_alloc
    assert result["counts"]["punch"] == n_alloc
    # 每段打洞全回收，占用归并为空，账实一致
    assert result["covered"] == 0
    assert peak < mem_red_line_bytes()


def test_bulk_reconcile_worst_case_fragmentation_under_redline():
    """最坏内存形态：五万条互不相接的小占用段，占用表线性增长仍不得越红线。"""
    from services.reconcile import mem_red_line_bytes, reconcile_ops
    import tracemalloc

    n = 50_000

    def fragmented():
        for i in range(n):
            yield {"op": "alloc", "start": i * 1024, "length": 8}

    tracemalloc.start()
    try:
        result = reconcile_ops(n * 1024 + 8, fragmented())
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert result["ok"] is True
    assert result["fragment_count"] == n
    assert result["covered"] == n * 8
    # 红线 32MiB；实测最坏形态约 16MiB，留出近一倍裕量
    assert peak < mem_red_line_bytes()
    assert peak < 32 * 1024 * 1024


def test_bulk_reconcile_functional_equivalence_with_ledger(db_env):
    from services.reconcile import reconcile_ops
    cap = 65536
    ops = [
        {"op": "alloc", "start": 0, "length": 4096},
        {"op": "alloc", "start": 8192, "length": 2048},
        {"op": "punch", "start": 1024, "length": 512},
        {"op": "punch", "start": 300000, "length": 8},  # 落空，跳过
    ]
    result = reconcile_ops(cap, ops)
    assert result["ok"] is True
    assert result["counts"]["skipped_punch"] == 1
    ledger = live_used(
        cap,
        [{"start": 0, "length": 4096}, {"start": 8192, "length": 2048}],
        [{"start": 1024, "length": 512}],
    )
    got = sorted((s["start"], s["length"]) for s in result["used"])
    want = sorted((s["start"], s["length"]) for s in ledger["used"])
    assert got == want
    assert result["covered"] == ledger["covered"]


def test_reconcile_rejects_oversized_stream():
    from services.reconcile import DEFAULT_MAX_OPS, reconcile_ops
    def stream(n):
        for i in range(n):
            yield {"op": "pin", "start": i}
    res = reconcile_ops(65536, stream(DEFAULT_MAX_OPS + 10))
    assert res["ok"] is False and "上限" in res["reason"]
