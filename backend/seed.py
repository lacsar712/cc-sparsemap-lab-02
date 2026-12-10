# -*- coding: utf-8 -*-
from __future__ import annotations

from pathlib import Path

from auth import ensure_users
from db import connect, ensure_db, now_iso

FIXTURES = Path(__file__).resolve().parent / "fixtures"
LAYOUT_OK = """# 稀疏区段清单
VOL VOL-FIX 65536
EXT 0 4096
EXT 8192 1024
PUNCH 2048 512
"""
PUNCH_BAD = """# 打洞起点没有落在 8 扇区粒度上
VOL VOL-FIX 65536
EXT 0 4096
PUNCH 100 8
"""
OVERLAP_MAP = """# 第二条区段压进了第一条
VOL VOL-FIX 65536
EXT 0 4096
EXT 2048 2048
"""
OVERSIZE_MAP = """# 区段尾超出卷容量
VOL VOL-FIX 4096
EXT 0 8192
"""


def ensure_fixtures() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    texts = {
        "layout_ok.map": LAYOUT_OK,
        "punch_misalign.map": PUNCH_BAD,
        "overlap.map": OVERLAP_MAP,
        "oversize.map": OVERSIZE_MAP,
    }
    for name, body in texts.items():
        path = FIXTURES / name
        if not path.is_file():
            path.write_text(body, encoding="utf-8")
    short = FIXTURES / "short_header.bin"
    if not short.is_file():
        short.write_bytes(b"SMAP\x00\x01")
    bad = FIXTURES / "bad_stamp.bin"
    if not bad.is_file():
        bad.write_bytes(b"XXXX" + b"\x00" * 24)
    good = FIXTURES / "good_smap.bin"
    if not good.is_file():
        from services.map_core import pack_bin_map
        packed = pack_bin_map(65536, [(1, 0, 4096), (1, 8192, 1024), (2, 2048, 512)])
        good.write_bytes(bytes.fromhex(packed["hex"]))


def seed_data() -> None:
    ensure_users()
    ensure_db()
    ensure_fixtures()
    from services.map_core import pin_digest, scrub_checksum

    with connect() as conn:
        n = conn.execute("SELECT COUNT(*) AS c FROM volume_book").fetchone()["c"]
        if n:
            return
        ts = now_iso()
        crc_a1 = scrub_checksum(0, 4096)
        crc_a2 = scrub_checksum(8192, 2048)
        crc_c = scrub_checksum(100, 16)
        digest = pin_digest([{"start": 0, "length": 4096}, {"start": 8192, "length": 2048}])
        rows = [
            ("INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("VOL-A", "主数据卷", 512, 65536, "已登记", "主链样例", "seeder", ts, ts)),
            ("INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("VOL-B", "草稿卷", 512, 8192, "草稿", "尚未登记", "seeder", ts, ts)),
            ("INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("VOL-C", "异常卷", 512, 32768, "已登记", "含未对齐区段", "seeder", ts, ts)),
            ("INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("VOL-D", "阻断卷", 512, 16384, "阻断", "停在登记", "seeder", ts, ts)),
            ("INSERT INTO volume_book(vol_code, label, sector_bytes, capacity_lba, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("VOL-E", "大容量卷", 512, 131072, "已登记", "只有一段分配", "seeder", ts, ts)),
            ("INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("EXT-A1", "VOL-A", 0, 4096, "已分配", "主卷前段", "seeder", ts, ts)),
            ("INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("EXT-A2", "VOL-A", 8192, 2048, "已分配", "主卷后段", "seeder", ts, ts)),
            ("INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("EXT-B1", "VOL-B", 0, 1024, "草稿", "草稿卷区段", "seeder", ts, ts)),
            ("INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("EXT-C1", "VOL-C", 100, 16, "未对齐", "起点未按 8 扇区对齐", "seeder", ts, ts)),
            ("INSERT INTO extent_alloc(ext_code, vol_code, start_lba, length_sec, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("EXT-E1", "VOL-E", 0, 8192, "已分配", "大卷单段", "seeder", ts, ts)),
            ("INSERT INTO punch_hole(punch_code, ext_code, hole_lba, hole_len, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("PUN-A1", "EXT-A1", 1024, 512, "已打洞", "主卷中间回收", "seeder", ts, ts)),
            ("INSERT INTO punch_hole(punch_code, ext_code, hole_lba, hole_len, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("PUN-C1", "EXT-C1", 1004, 8, "未对齐", "起点未对齐", "seeder", ts, ts)),
            ("INSERT INTO extent_journal(jrn_code, vol_code, op_kind, payload_line, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("JRN-A1", "VOL-A", "alloc", "alloc 0 4096", "已提交", "主卷分配", "seeder", ts, ts)),
            ("INSERT INTO extent_journal(jrn_code, vol_code, op_kind, payload_line, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("JRN-A2", "VOL-A", "punch", "punch 1024 512", "已提交", "主卷打洞", "seeder", ts, ts)),
            ("INSERT INTO extent_journal(jrn_code, vol_code, op_kind, payload_line, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("JRN-B1", "VOL-B", "alloc", "alloc 0 1024", "草稿", "草稿卷未提交", "seeder", ts, ts)),
            ("INSERT INTO scrub_scan(scrub_code, ext_code, expect_crc, got_crc, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("SCR-A1", "EXT-A1", crc_a1, crc_a1, "校验通过", "主卷前段相符", "seeder", ts, ts)),
            ("INSERT INTO scrub_scan(scrub_code, ext_code, expect_crc, got_crc, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("SCR-A2", "EXT-A2", crc_a2, crc_a2, "校验通过", "主卷后段相符", "seeder", ts, ts)),
            ("INSERT INTO scrub_scan(scrub_code, ext_code, expect_crc, got_crc, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("SCR-C1", "EXT-C1", "deadbeef", crc_c, "校验不符", "异常卷期望对不上", "seeder", ts, ts)),
            ("INSERT INTO snap_pin(snap_code, vol_code, pin_lba, extent_count, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("SNP-A", "VOL-A", 0, 2, "已钉住", "钉印" + digest, "seeder", ts, ts)),
            ("INSERT INTO snap_pin(snap_code, vol_code, pin_lba, extent_count, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("SNP-C", "VOL-C", 100, 1, "草稿", "异常卷未钉住", "seeder", ts, ts)),
            ("INSERT INTO promote_sign(promo_code, snap_code, signer, gate_note, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("PRM-A", "SNP-A", "值班员", "主卷待放行", "待放行", "六项齐后可升正", "seeder", ts, ts)),
            ("INSERT INTO promote_sign(promo_code, snap_code, signer, gate_note, status, note, actor, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
             ("PRM-C", "SNP-C", "值班员", "异常卷阻断", "阻断", "区段未对齐", "seeder", ts, ts)),
        ]
        for sql, row in rows:
            conn.execute(sql, row)
