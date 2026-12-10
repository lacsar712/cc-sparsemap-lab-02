# -*- coding: utf-8 -*-


def test_seed_tables_and_writes(tmp_path, monkeypatch):
    monkeypatch.setenv("SPARSEMAP_DATA", str(tmp_path))
    from db import connect
    from seed import seed_data
    from services.extents_svc import create_item as create_extent
    from services.promotes_svc import create_item as create_promote
    from services.punches_svc import create_item as create_punch
    from services.scrubs_svc import create_item as create_scrub
    from services.volumes_svc import check_bundle, create_item as create_volume

    seed_data()
    expect = {
        "volume_book": 5,
        "extent_alloc": 5,
        "punch_hole": 2,
        "extent_journal": 3,
        "scrub_scan": 3,
        "snap_pin": 2,
        "promote_sign": 2,
    }
    with connect() as conn:
        for table, floor in expect.items():
            got = conn.execute("SELECT COUNT(*) AS c FROM " + table).fetchone()["c"]
            assert got >= floor
    lines = check_bundle()
    assert len(lines) >= 30
    assert "卷册登记" in lines[0]

    promoted = create_promote(
        {"promo_code": "PRM-NEW", "snap_code": "SNP-A", "signer": "admin", "gate_note": "放行", "status": "已升正", "note": ""},
        "admin",
    )
    assert promoted["status"] == "已升正"
    try:
        create_promote(
            {"promo_code": "PRM-NO", "snap_code": "SNP-C", "signer": "admin", "gate_note": "不该过", "status": "已升正", "note": ""},
            "admin",
        )
        raise AssertionError("dirty snap should block promote")
    except ValueError as exc:
        assert "挡住" in str(exc)

    row = create_volume(
        {"vol_code": "VOL-Z", "label": "临时卷", "sector_bytes": 512, "capacity_lba": 4096, "status": "已登记", "note": "t"},
        "admin",
    )
    assert row["vol_code"] == "VOL-Z"
    try:
        create_volume(
            {"vol_code": "VOL-Y", "label": "坏容量", "sector_bytes": 512, "capacity_lba": 1004, "status": "已登记", "note": ""},
            "admin",
        )
        raise AssertionError("misaligned capacity should fail")
    except ValueError as exc:
        assert "对齐" in str(exc)

    try:
        create_extent(
            {"ext_code": "EXT-OVER", "vol_code": "VOL-A", "start_lba": 8, "length_sec": 16, "status": "已分配", "note": ""},
            "admin",
        )
        raise AssertionError("overlap should fail")
    except ValueError as exc:
        assert "重叠" in str(exc)

    fresh = create_extent(
        {"ext_code": "EXT-NEW", "vol_code": "VOL-A", "start_lba": 16384, "length_sec": 8, "status": "已分配", "note": ""},
        "admin",
    )
    assert fresh["ext_code"] == "EXT-NEW"
    try:
        create_punch(
            {"punch_code": "PUN-BAD", "ext_code": "EXT-A1", "hole_lba": 1004, "hole_len": 8, "status": "已打洞", "note": ""},
            "admin",
        )
        raise AssertionError("misaligned punch should fail")
    except ValueError as exc:
        assert "对齐" in str(exc)

    scrub = create_scrub(
        {"scrub_code": "SCR-NEW", "ext_code": "EXT-A1", "expect_crc": "deadbeef", "got_crc": "", "status": "待扫描", "note": ""},
        "admin",
    )
    assert scrub["status"] == "校验不符"
    assert scrub["got_crc"]
