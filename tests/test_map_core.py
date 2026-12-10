# -*- coding: utf-8 -*-
import struct
from pathlib import Path

from services.map_core import (
    apply_ops,
    lba_to_byte,
    parse_bin_map,
    parse_journal_line,
    parse_text_map,
    probe_payload,
    promote_gate,
    scrub_checksum,
    scrub_extent,
    split_after_punch,
    validate_lba_range,
    validate_volume,
    flags_from_rows,
)
from services.span_ledger import live_used

FIX = Path(__file__).resolve().parents[1] / "backend" / "fixtures"


def _norm(rows):
    return sorted((int(row["start"]), int(row["length"])) for row in rows)


def test_range_and_volume_rules():
    assert validate_volume(512, 65536)["ok"] is True
    assert validate_volume(4096, 65536)["ok"] is False
    assert validate_volume(512, 1004)["ok"] is False
    assert validate_lba_range(0, 4096, 65536)["ok"] is True
    assert "为负" in validate_lba_range(-8, 8, 65536)["reason"]
    assert "超出" in validate_lba_range(0, 8192, 4096)["reason"]
    assert "对齐" in validate_lba_range(1, 8, 65536)["reason"]
    assert "溢出" in validate_lba_range(2**62, 2**62, 2**63 - 1)["reason"]
    assert lba_to_byte(2) == 1024
    try:
        lba_to_byte(-1)
        raise AssertionError("negative lba")
    except ValueError:
        pass


def test_punch_split_and_apply():
    mid = split_after_punch(0, 4096, 2048, 512)
    assert mid["ok"] is True
    assert _norm(mid["pieces"]) == [(0, 2048), (2560, 1536)]
    whole = split_after_punch(0, 4096, 0, 4096)
    assert whole["ok"] is True and whole["pieces"] == []
    assert split_after_punch(0, 4096, 100, 8)["ok"] is False
    assert split_after_punch(0, 4096, 8192, 8)["ok"] is False
    touch = apply_ops(65536, [{"op": "alloc", "start": 0, "length": 4096}, {"op": "alloc", "start": 4096, "length": 8}])
    assert touch["ok"] is True and len(touch["extents"]) == 2
    clash = apply_ops(65536, [{"op": "alloc", "start": 0, "length": 4096}, {"op": "alloc", "start": 2048, "length": 2048}])
    assert clash["ok"] is False and "重叠" in clash["reason"]
    cleared = apply_ops(65536, [{"op": "alloc", "start": 0, "length": 4096}, {"op": "punch", "start": 0, "length": 4096}])
    assert cleared["ok"] is True and cleared["extents"] == []
    ops = apply_ops(65536, [{"op": "alloc", "start": 0, "length": 4096}, {"op": "punch", "start": 2048, "length": 512}])
    live = live_used(65536, [{"start": 0, "length": 4096}], [{"start": 2048, "length": 512}])
    assert _norm(ops["extents"]) == _norm(live["used"]) == [(0, 2048), (2560, 1536)]


def test_scrub_journal_and_gate():
    got = scrub_checksum(0, 4096)
    assert got == scrub_checksum(0, 4096)
    assert len(got) == 8
    assert scrub_checksum(0, 8) != scrub_checksum(8, 8)
    big = scrub_checksum(0, 8 * 5000)
    assert big == scrub_checksum(0, 8 * 5000) and len(big) == 8
    assert scrub_extent(0, 4096, got)["match"] is True
    bad = scrub_extent(0, 4096, "deadbeef")
    assert bad["ok"] is False and bad["got_crc"] == got
    assert parse_journal_line("punch 1024 512")["ok"] is True
    assert parse_journal_line("punch 100 8")["ok"] is False
    assert parse_journal_line("pin 0")["ok"] is True
    assert parse_journal_line("")["ok"] is False
    assert probe_payload("", "")["ok"] is False
    vol = {"vol_code": "VOL-A", "status": "已登记", "capacity_lba": 65536}
    extents = [
        {"ext_code": "EXT-A1", "start_lba": 0, "length_sec": 4096},
        {"ext_code": "EXT-A2", "start_lba": 8192, "length_sec": 2048},
    ]
    flags = flags_from_rows(
        vol,
        extents,
        [{"ext_code": "EXT-A1", "hole_lba": 1024, "hole_len": 512}],
        [{"status": "已提交"}],
        [
            {"ext_code": "EXT-A1", "expect_crc": scrub_checksum(0, 4096)},
            {"ext_code": "EXT-A2", "expect_crc": scrub_checksum(8192, 2048)},
        ],
        [{"status": "已钉住"}],
    )
    assert promote_gate(flags)["ready"] is True
    dirty = flags_from_rows(
        {"status": "已登记", "capacity_lba": 32768},
        [{"ext_code": "EXT-C1", "start_lba": 100, "length_sec": 16}],
        [],
        [],
        [],
        [],
    )
    assert promote_gate(dirty)["ready"] is False


def test_fixture_maps():
    ok = parse_text_map((FIX / "layout_ok.map").read_text(encoding="utf-8"))
    assert ok["ok"] is True and len(ok["extents"]) == 3
    assert parse_text_map((FIX / "punch_misalign.map").read_text(encoding="utf-8"))["ok"] is False
    assert parse_text_map((FIX / "overlap.map").read_text(encoding="utf-8"))["ok"] is False
    assert parse_text_map((FIX / "oversize.map").read_text(encoding="utf-8"))["ok"] is False
    assert parse_bin_map((FIX / "short_header.bin").read_bytes())["ok"] is False
    assert parse_bin_map((FIX / "bad_stamp.bin").read_bytes())["ok"] is False
    good = parse_bin_map((FIX / "good_smap.bin").read_bytes())
    assert good["ok"] is True and good["records"] == 3
    short = struct.pack(">4sHHQI", b"SMAP", 1, 512, 65536, 2) + struct.pack(">BQI", 1, 0, 4096)
    assert parse_bin_map(short)["ok"] is False
    odd = struct.pack(">4sHHQI", b"SMAP", 9, 512, 65536, 0)
    assert parse_bin_map(odd)["ok"] is False
