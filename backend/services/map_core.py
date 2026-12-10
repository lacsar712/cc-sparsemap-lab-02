# -*- coding: utf-8 -*-
"""卷册逻辑块地址、区段分配、打洞回收与校验和。"""
from __future__ import annotations

import struct
import zlib
from typing import Any

SECTOR_BYTES = 512
EXTENT_GRAIN = 8
PUNCH_GRAIN = 8
MAP_STAMP = b"SMAP"
MAP_VERSION = 1
HEADER_LEN = 20
RECORD_LEN = 13
SALT = b"sparsemap-lba-v1"
LIMIT_63 = 2**63 - 1


def _fail(reason: str, **kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"status": "失败", "ok": False, "reason": reason}
    out.update(kw)
    return out


def _ok(**kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"status": "成功", "ok": True, "reason": ""}
    out.update(kw)
    return out


def as_int(value: Any, name: str) -> tuple[int | None, str]:
    """把表单或库里的数收成整数扇区；空值、小数和布尔都明确失败。"""
    if value is None or (isinstance(value, str) and value.strip() == ""):
        return None, name + "不能为空"
    if isinstance(value, bool):
        return None, name + "不是整数"
    if isinstance(value, int):
        return value, ""
    if isinstance(value, float):
        if not value.is_integer():
            return None, name + "须为整数扇区"
        return int(value), ""
    text = str(value).strip()
    try:
        if "." in text:
            num = float(text)
            if not num.is_integer():
                return None, name + "须为整数扇区"
            return int(num), ""
        return int(text, 10), ""
    except (TypeError, ValueError):
        return None, name + "无法解析"


def aligned(n: int, grain: int) -> bool:
    if grain <= 0:
        return False
    return n % grain == 0


def bytes_of_sectors(sectors: int) -> int:
    return int(sectors) * SECTOR_BYTES


def lba_to_byte(lba: int) -> int:
    if lba < 0:
        raise ValueError("LBA不能为负")
    return int(lba) * SECTOR_BYTES


def describe_span(start: int, length: int) -> str:
    return (
        "LBA "
        + str(start)
        + " 起 "
        + str(length)
        + " 扇区，字节偏移 "
        + str(start * SECTOR_BYTES)
        + "，共 "
        + str(length * SECTOR_BYTES)
        + " 字节"
    )


def ranges_overlap(a0: int, a1: int, b0: int, b1: int) -> bool:
    """半开区间 [a0, a1) 与 [b0, b1) 是否相交。刚好相接不算重叠。"""
    return a0 < b1 and b0 < a1


def range_contains(outer0: int, outer1: int, inner0: int, inner1: int) -> bool:
    return outer0 <= inner0 and inner1 <= outer1


def validate_volume(sector: Any, capacity: Any) -> dict[str, Any]:
    """卷册登记：扇区 512，容量为正且按区段粒度对齐。"""
    sec, err_s = as_int(sector, "扇区字节")
    cap, err_c = as_int(capacity, "卷容量")
    if err_s or err_c or sec is None or cap is None:
        return _fail(err_s or err_c or "卷册无效")
    if sec != SECTOR_BYTES:
        return _fail("扇区字节只接受512")
    if cap <= 0:
        return _fail("卷容量须大于零")
    if cap > LIMIT_63:
        return _fail("卷容量溢出")
    if not aligned(cap, EXTENT_GRAIN):
        return _fail("卷容量未按8扇区对齐")
    return _ok(sector=sec, capacity=cap, nbytes=cap * sec, span_zh=describe_span(0, cap))


def validate_lba_range(
    start: Any,
    length: Any,
    capacity: Any,
    *,
    grain: int = EXTENT_GRAIN,
    require_align: bool = True,
) -> dict[str, Any]:
    """检查一段 LBA 是否落在卷内。默认要求起点和长度都按粒度对齐。"""
    s, e1 = as_int(start, "起始LBA")
    ln, e2 = as_int(length, "区段长度")
    cap, e3 = as_int(capacity, "卷容量")
    if e1 or e2 or e3 or s is None or ln is None or cap is None:
        return _fail(e1 or e2 or e3 or "区间无效")
    if grain <= 0:
        return _fail("粒度无效")
    if s < 0:
        return _fail("起始LBA为负")
    if ln <= 0:
        return _fail("区段长度须大于零")
    if cap <= 0:
        return _fail("卷容量须大于零")
    if s > LIMIT_63 - ln:
        return _fail("LBA区间溢出")
    end = s + ln
    if end > cap:
        return _fail("区段尾超出卷容量")
    if require_align and not aligned(s, grain):
        return _fail("起始LBA未按" + str(grain) + "扇区对齐")
    if require_align and not aligned(ln, grain):
        return _fail("区段长度未按" + str(grain) + "扇区对齐")
    return _ok(
        start=s,
        length=ln,
        end=end,
        capacity=cap,
        byte_off=s * SECTOR_BYTES,
        byte_len=ln * SECTOR_BYTES,
        span_zh=describe_span(s, ln),
    )


def validate_punch(hole_start: Any, hole_len: Any, ext_start: Any, ext_len: Any, *, grain: int = PUNCH_GRAIN) -> dict[str, Any]:
    """打洞必须对齐，并且整段包含在某一条区段里，不能只盖住边缘的一半。"""
    h, e1 = as_int(hole_start, "打洞起点")
    hl, e2 = as_int(hole_len, "打洞长度")
    es, e3 = as_int(ext_start, "区段起点")
    el, e4 = as_int(ext_len, "区段长度")
    if e1 or e2 or e3 or e4 or h is None or hl is None or es is None or el is None:
        return _fail(e1 or e2 or e3 or e4 or "打洞无效")
    if h < 0 or es < 0:
        return _fail("LBA不能为负")
    if hl <= 0 or el <= 0:
        return _fail("长度须大于零")
    if not aligned(h, grain) or not aligned(hl, grain):
        return _fail("打洞未按粒度对齐")
    if not aligned(es, EXTENT_GRAIN) or not aligned(el, EXTENT_GRAIN):
        return _fail("宿主区段未按粒度对齐")
    if h > LIMIT_63 - hl or es > LIMIT_63 - el:
        return _fail("打洞区间溢出")
    if not range_contains(es, es + el, h, h + hl):
        return _fail("打洞区间不在区段内")
    return _ok(start=h, length=hl, end=h + hl, ext_start=es, ext_end=es + el)


def split_after_punch(ext_start: Any, ext_len: Any, hole_start: Any, hole_len: Any) -> dict[str, Any]:
    """从一条区段上挖掉洞，左边和右边各自留下还占用的半开区间。"""
    checked = validate_punch(hole_start, hole_len, ext_start, ext_len)
    if not checked.get("ok"):
        return checked
    h = int(checked["start"])
    hl = int(checked["length"])
    es = int(checked["ext_start"])
    ext_end = int(checked["ext_end"])
    pieces: list[dict[str, int]] = []
    if h > es:
        pieces.append({"start": es, "length": h - es})
    right_start = h + hl
    if right_start < ext_end:
        pieces.append({"start": right_start, "length": ext_end - right_start})
    words = [describe_span(p["start"], p["length"]) for p in pieces] or ["整段区段已回收"]
    return _ok(pieces=pieces, reclaimed=hl, pieces_zh=words)


def merge_half_open(spans: list[dict]) -> list[dict]:
    """把相接或重叠的半开区间收成不重叠的占用段。"""
    norm: list[dict[str, int]] = []
    for sp in spans or []:
        s, e1 = as_int(sp.get("start"), "起始LBA")
        ln, e2 = as_int(sp.get("length"), "区段长度")
        if e1 or e2 or s is None or ln is None or s < 0 or ln <= 0:
            continue
        norm.append({"start": s, "length": ln})
    norm.sort(key=lambda item: (item["start"], item["length"]))
    out: list[dict[str, int]] = []
    for sp in norm:
        if not out:
            out.append(dict(sp))
            continue
        last = out[-1]
        last_end = last["start"] + last["length"]
        sp_end = sp["start"] + sp["length"]
        if sp["start"] <= last_end:
            last["length"] = max(last_end, sp_end) - last["start"]
        else:
            out.append(dict(sp))
    return out


def find_overlaps(extents: list[dict]) -> list[dict]:
    """只报告真正相交的区段对，终点相接的两段不算。"""
    norm = []
    for i, item in enumerate(extents or []):
        s, e1 = as_int(item.get("start"), "起始LBA")
        ln, e2 = as_int(item.get("length"), "区段长度")
        if e1 or e2 or s is None or ln is None or s < 0 or ln <= 0:
            continue
        norm.append({"start": s, "length": ln, "end": s + ln, "tag": str(item.get("tag") or i)})
    norm.sort(key=lambda item: (item["start"], item["end"]))
    hits = []
    for i, left in enumerate(norm):
        for right in norm[i + 1 :]:
            if right["start"] >= left["end"]:
                break
            if ranges_overlap(left["start"], left["end"], right["start"], right["end"]):
                hits.append(
                    {
                        "left": left["tag"],
                        "right": right["tag"],
                        "start": right["start"],
                        "end": min(left["end"], right["end"]),
                    }
                )
    return hits


def coverage(extents: list[dict], capacity: Any) -> dict[str, Any]:
    cap, err = as_int(capacity, "卷容量")
    if err or cap is None or cap <= 0:
        return _fail(err or "卷容量须大于零")
    merged = merge_half_open(extents)
    covered = 0
    for sp in merged:
        start = max(0, sp["start"])
        end = min(cap, sp["start"] + sp["length"])
        if end > start:
            covered += end - start
    free = max(0, cap - covered)
    return _ok(covered=covered, free=free, ratio=round(covered / cap, 6), fragments=len(merged), capacity=cap)


def fragmentation(extents: list[dict], capacity: Any) -> dict[str, Any]:
    cov = coverage(extents, capacity)
    if not cov.get("ok"):
        return cov
    frags = int(cov["fragments"])
    score = 0 if frags <= 1 else min(100, (frags - 1) * 12)
    note = "区段连续" if frags <= 1 else "区段之间有空洞"
    return _ok(score=score, fragments=frags, note=note, covered=cov["covered"], free=cov["free"])


def scrub_checksum(start: int, length: int, salt: bytes | None = None) -> str:
    """对区段跨度做确定性校验。过长的跨度按步长抽样，短跨度按粒度逐段走。"""
    try:
        s = int(start)
        ln = int(length)
    except (TypeError, ValueError):
        return "00000000"
    if s < 0 or ln <= 0:
        return "00000000"
    base = SALT if salt is None else salt
    crc = zlib.crc32(base) & 0xFFFFFFFF
    grain = PUNCH_GRAIN
    steps = ln // grain
    try:
        if steps > 4096:
            crc = zlib.crc32(struct.pack(">QQ", s, ln), crc) & 0xFFFFFFFF
            stride = max(1, steps // 256)
            off = 0
            guard = 0
            while off < ln and guard < 300:
                crc = zlib.crc32(struct.pack(">Q", s + off), crc) & 0xFFFFFFFF
                off += stride * grain
                guard += 1
            crc = zlib.crc32(struct.pack(">Q", s + ln - 1), crc) & 0xFFFFFFFF
        else:
            off = 0
            while off < ln:
                crc = zlib.crc32(struct.pack(">Q", s + off), crc) & 0xFFFFFFFF
                off += grain
            if ln % grain:
                crc = zlib.crc32(struct.pack(">Q", s + ln - 1), crc) & 0xFFFFFFFF
    except (struct.error, OverflowError):
        return "00000000"
    return f"{crc & 0xFFFFFFFF:08x}"


def scrub_extent(
    start: Any,
    length: Any,
    expect: Any = None,
    *,
    capacity: Any = None,
    require_align: bool = True,
    salt: bytes | None = None,
) -> dict[str, Any]:
    """先检查区间，再比较期望校验和。期望为空时只回算，不算失败。"""
    s, e1 = as_int(start, "起始LBA")
    ln, e2 = as_int(length, "区段长度")
    if e1 or e2 or s is None or ln is None:
        return _fail(e1 or e2 or "扫描区间无效")
    cap = capacity
    if cap is None or (isinstance(cap, str) and str(cap).strip() == ""):
        if s < 0 or ln <= 0 or s > LIMIT_63 - ln:
            return _fail("扫描区间无效")
        cap = s + ln
    checked = validate_lba_range(s, ln, cap, require_align=require_align)
    if not checked.get("ok"):
        return checked
    got = scrub_checksum(int(checked["start"]), int(checked["length"]), salt)
    exp_raw = "" if expect is None else str(expect).strip().lower()
    payload = {
        "got_crc": got,
        "expect_crc": exp_raw or got,
        "match": True,
        "start": checked["start"],
        "length": checked["length"],
        "span_zh": checked.get("span_zh") or "",
    }
    if exp_raw == "":
        return _ok(**payload)
    if exp_raw != got:
        return _fail("校验和不符", got_crc=got, expect_crc=exp_raw, match=False, start=checked["start"], length=checked["length"])
    return _ok(**payload)


def apply_ops(capacity: Any, ops: list[dict] | None) -> dict[str, Any]:
    """按顺序执行分配和打洞。任何一步失败都整笔返回失败，不带半成品区段。"""
    cap, err = as_int(capacity, "卷容量")
    if err or cap is None or cap <= 0:
        return _fail(err or "卷容量须大于零")
    if not aligned(cap, EXTENT_GRAIN):
        return _fail("卷容量未按8扇区对齐")
    if ops is None:
        return _fail("缺少操作")
    if len(ops) > 10000:
        return _fail("操作条数过多")
    live: list[dict[str, Any]] = []
    log: list[dict[str, Any]] = []
    for i, op in enumerate(ops):
        kind = str((op or {}).get("op") or "").lower()
        step = i + 1
        if kind == "alloc":
            res = validate_lba_range(op.get("start"), op.get("length"), cap)
            if not res.get("ok"):
                return _fail("第" + str(step) + "步分配失败:" + str(res.get("reason")))
            for item in live:
                if ranges_overlap(item["start"], item["start"] + item["length"], res["start"], res["end"]):
                    return _fail("第" + str(step) + "步与已有区段重叠")
            live.append({"start": res["start"], "length": res["length"], "tag": str(op.get("tag") or ("E" + str(step)))})
            log.append({"step": step, "op": "alloc", "start": res["start"], "length": res["length"]})
        elif kind == "punch":
            hs, e1 = as_int(op.get("start"), "打洞起点")
            hl, e2 = as_int(op.get("length"), "打洞长度")
            if e1 or e2 or hs is None or hl is None:
                return _fail("第" + str(step) + "步" + str(e1 or e2 or "打洞无效"))
            if hl <= 0:
                return _fail("第" + str(step) + "步打洞长度须大于零")
            if not aligned(hs, PUNCH_GRAIN) or not aligned(hl, PUNCH_GRAIN):
                return _fail("第" + str(step) + "步打洞未按粒度对齐")
            if hs > LIMIT_63 - hl:
                return _fail("第" + str(step) + "步打洞区间溢出")
            hit = None
            for idx, item in enumerate(live):
                if range_contains(item["start"], item["start"] + item["length"], hs, hs + hl):
                    hit = idx
                    break
            if hit is None:
                return _fail("第" + str(step) + "步打洞不在已分配区段内")
            host = live[hit]
            pieces = []
            if hs > host["start"]:
                pieces.append({"start": host["start"], "length": hs - host["start"], "tag": host["tag"]})
            right_start = hs + hl
            host_end = host["start"] + host["length"]
            if right_start < host_end:
                pieces.append({"start": right_start, "length": host_end - right_start, "tag": host["tag"]})
            live = live[:hit] + pieces + live[hit + 1 :]
            log.append({"step": step, "op": "punch", "start": hs, "length": hl})
        elif kind == "pin":
            n, e1 = as_int(op.get("start"), "钉住LBA")
            if e1 or n is None:
                return _fail("第" + str(step) + "步" + str(e1 or "钉住无效"))
            if n < 0:
                return _fail("第" + str(step) + "步钉住LBA为负")
            log.append({"step": step, "op": "pin", "start": n})
        else:
            return _fail("第" + str(step) + "步未知操作")
    live.sort(key=lambda item: (item["start"], item["length"]))
    covered = sum(int(item["length"]) for item in live)
    return _ok(extents=live, log=log, covered=covered, capacity=cap)


def pin_digest(extents: list[dict]) -> str:
    rows = []
    for item in extents or []:
        s, e1 = as_int(item.get("start"), "起始LBA")
        ln, e2 = as_int(item.get("length"), "区段长度")
        if e1 or e2 or s is None or ln is None:
            continue
        rows.append((s, ln))
    rows.sort()
    blob = "|".join(str(s) + ":" + str(ln) for s, ln in rows).encode("ascii")
    return f"{zlib.crc32(blob) & 0xFFFFFFFF:08x}"


def parse_journal_line(line: str) -> dict[str, Any]:
    text = (line or "").strip()
    if not text:
        return _fail("日志行为空")
    parts = text.replace(",", " ").split()
    op = parts[0].lower()
    if op not in ("alloc", "punch", "pin"):
        return _fail("日志操作无法识别")
    if op == "pin":
        if len(parts) < 2:
            return _fail("钉住行缺少LBA")
        n, err = as_int(parts[1], "钉住LBA")
        if err or n is None:
            return _fail(err or "钉住LBA不能为空")
        if n < 0:
            return _fail("钉住LBA为负")
        return _ok(op="pin", start=n, length=0)
    if len(parts) < 3:
        return _fail("日志行字段不足")
    s, e1 = as_int(parts[1], "起始LBA")
    ln, e2 = as_int(parts[2], "长度")
    if e1 or e2 or s is None or ln is None:
        return _fail(e1 or e2 or "日志数值无效")
    if s < 0:
        return _fail("起始LBA为负")
    if ln <= 0:
        return _fail("长度须大于零")
    grain = PUNCH_GRAIN if op == "punch" else EXTENT_GRAIN
    if not aligned(s, grain) or not aligned(ln, grain):
        word = "打洞未按粒度对齐" if op == "punch" else "区段未按粒度对齐"
        return _fail(word)
    return _ok(op=op, start=s, length=ln)


def lines_to_ops(text: str) -> dict[str, Any]:
    if text is None or not str(text).strip():
        return _fail("没有日志行")
    ops = []
    for i, raw in enumerate(str(text).splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parsed = parse_journal_line(line)
        if not parsed.get("ok"):
            return _fail("第" + str(i) + "行" + str(parsed.get("reason")))
        ops.append({"op": parsed["op"], "start": parsed["start"], "length": parsed["length"]})
    if not ops:
        return _fail("没有日志行")
    return _ok(ops=ops)


def parse_text_map(text: str) -> dict[str, Any]:
    """文本清单：VOL 卷号 容量，EXT 起点 长度，PUNCH 起点 长度。"""
    if text is None or not str(text).strip():
        return _fail("映射文本为空")
    vol = ""
    cap = None
    ops: list[dict[str, Any]] = []
    for raw in str(text).splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        kind = parts[0].upper()
        if kind == "VOL":
            if len(parts) < 3:
                return _fail("卷行字段不足")
            if cap is not None:
                return _fail("卷行重复")
            vol = parts[1]
            cap_i, err = as_int(parts[2], "卷容量")
            if err or cap_i is None:
                return _fail(err or "卷容量不能为空")
            cap = cap_i
        elif kind == "EXT":
            if len(parts) < 3:
                return _fail("区段行字段不足")
            ops.append({"op": "alloc", "start": parts[1], "length": parts[2], "tag": "T" + str(len(ops) + 1)})
        elif kind == "PUNCH":
            if len(parts) < 3:
                return _fail("打洞行字段不足")
            ops.append({"op": "punch", "start": parts[1], "length": parts[2]})
        else:
            return _fail("无法识别的行:" + kind)
    if cap is None:
        return _fail("缺少卷容量行")
    applied = apply_ops(cap, ops)
    if not applied.get("ok"):
        return applied
    return _ok(vol=vol, capacity=cap, extents=applied["extents"], ops=len(ops), covered=applied["covered"])


def pack_bin_map(capacity: Any, records: list[tuple[int, int, int]]) -> dict[str, Any]:
    """二进制清单：20 字节头加每条 13 字节的分配或打洞记录。"""
    cap, err = as_int(capacity, "卷容量")
    if err or cap is None:
        return _fail(err or "卷容量不能为空")
    if cap < 0 or cap > 0xFFFFFFFFFFFFFFFF:
        return _fail("卷容量超出映射头")
    if len(records) > 100000:
        return _fail("记录条数异常")
    try:
        chunks = [struct.pack(">4sHHQI", MAP_STAMP, MAP_VERSION, SECTOR_BYTES, cap, len(records))]
        for kind, start, length in records:
            k, e1 = as_int(kind, "记录类型")
            s, e2 = as_int(start, "起始LBA")
            ln, e3 = as_int(length, "区段长度")
            if e1 or e2 or e3 or k is None or s is None or ln is None:
                return _fail(e1 or e2 or e3 or "记录数值无效")
            if k not in (1, 2):
                return _fail("记录类型未知")
            if s < 0 or ln <= 0 or ln > 0xFFFFFFFF or s > 0xFFFFFFFFFFFFFFFF:
                return _fail("记录数值超出映射头")
            chunks.append(struct.pack(">BQI", k, s, ln))
    except struct.error:
        return _fail("映射打包失败")
    blob = b"".join(chunks)
    return _ok(hex=blob.hex(), nbytes=len(blob))


def parse_bin_map(data: bytes | None) -> dict[str, Any]:
    if data is None or not isinstance(data, (bytes, bytearray)) or len(data) == 0:
        return _fail("映射文件为空")
    if len(data) < HEADER_LEN:
        return _fail("映射头过短")
    if bytes(data[:4]) != MAP_STAMP:
        return _fail("映射戳不符")
    try:
        ver, sector, capacity, count = struct.unpack_from(">HHQI", data, 4)
    except struct.error:
        return _fail("映射头无法读取")
    if ver != MAP_VERSION:
        return _fail("映射版本不支持:" + str(ver))
    if sector != SECTOR_BYTES:
        return _fail("扇区字节不符:" + str(sector))
    if count < 0 or count > 100000:
        return _fail("记录条数异常")
    need = HEADER_LEN + count * RECORD_LEN
    if len(data) < need:
        return _fail("映射记录被截断")
    if len(data) > need:
        return _fail("映射尾部多余")
    ops = []
    off = HEADER_LEN
    for i in range(count):
        try:
            kind, start, length = struct.unpack_from(">BQI", data, off)
        except struct.error:
            return _fail("映射记录无法读取")
        off += RECORD_LEN
        if kind == 1:
            ops.append({"op": "alloc", "start": int(start), "length": int(length), "tag": "B" + str(i + 1)})
        elif kind == 2:
            ops.append({"op": "punch", "start": int(start), "length": int(length)})
        else:
            return _fail("记录类型未知:" + str(kind))
    applied = apply_ops(int(capacity), ops)
    if not applied.get("ok"):
        return applied
    return _ok(capacity=int(capacity), extents=applied["extents"], records=count, covered=applied["covered"])


def probe_payload(text: str = "", hex_blob: str = "") -> dict[str, Any]:
    hx = (hex_blob or "").strip()
    if hx:
        try:
            data = bytes.fromhex(hx.replace(" ", "").replace("\n", ""))
        except ValueError:
            return _fail("十六进制无法解析")
        return parse_bin_map(data)
    if (text or "").strip():
        return parse_text_map(text)
    return _fail("没有可解析的映射")


def promote_gate(flags: dict[str, Any] | None) -> dict[str, Any]:
    """六项都过才可以升正。缺任意一项都给出挡住原因。"""
    flags = flags or {}
    spec = [
        ("volume_ready", "卷册已登记", "卷册处于已登记", "卷册仍是草稿或阻断"),
        ("extents_clean", "区段可分配", "区段落在卷内且互不重叠", "区段越界、未对齐或互相重叠"),
        ("punches_aligned", "打洞可回收", "打洞按粒度落在区段内", "打洞未对齐或越出区段"),
        ("journal_committed", "日志已提交", "至少一条区段日志已提交", "还没有已提交的区段日志"),
        ("scrub_match", "扫描相符", "各区段校验和与期望一致", "扫描缺失或校验和不一致"),
        ("snap_pinned", "快照已钉", "该卷已有钉住的快照", "还没有钉住的快照"),
    ]
    checks = []
    for key, title, ok_detail, bad_detail in spec:
        ok = bool(flags.get(key))
        checks.append({"title": title, "ok": ok, "detail": ok_detail if ok else bad_detail})
    ready = all(item["ok"] for item in checks) and bool(flags.get("found", True))
    if flags.get("found") is False:
        ready = False
    return {"ready": ready, "checks": checks, "summary_zh": "可以升正" if ready else "升正被挡住"}


def _host_allocated(host: dict[str, Any]) -> bool:
    """宿主区段是否已划拨。旧调用方可能只传几何行（无 status 键），默认按已划拨处理。"""
    if "status" not in host or host.get("status") is None:
        return True
    return str(host.get("status") or "").strip() == "已分配"


def flags_from_rows(vol, extents, punches, journals, scrubs, snaps) -> dict[str, Any]:
    """用各页已经落库的行判断这一卷能不能升正。"""
    found = vol is not None
    cap = 0
    volume_ready = False
    if found:
        cap_i, err = as_int(vol.get("capacity_lba"), "卷容量")
        if not err and cap_i is not None and cap_i > 0:
            cap = cap_i
            if str(vol.get("status") or "") in {"已登记", "已升正"} and aligned(cap, EXTENT_GRAIN):
                volume_ready = True
    ext_bad: list[str] = []
    norm: list[dict[str, Any]] = []
    for item in extents or []:
        if cap <= 0:
            ext_bad.append("卷容量无效")
            continue
        res = validate_lba_range(item.get("start_lba"), item.get("length_sec"), cap)
        if res.get("ok"):
            norm.append({"start": res["start"], "length": res["length"], "tag": str(item.get("ext_code") or "")})
        else:
            ext_bad.append(str(res.get("reason")))
    overlaps = find_overlaps(norm)
    extents_clean = bool(norm) and not ext_bad and not overlaps
    ext_by = {str(item.get("ext_code") or ""): item for item in (extents or [])}
    punch_bad: list[str] = []
    for item in punches or []:
        host = ext_by.get(str(item.get("ext_code") or ""))
        if not host:
            punch_bad.append("打洞找不到区段")
            continue
        # 未划拨宿主上的打洞是影子打洞，账实不一致，不得计入可回收。
        if not _host_allocated(host):
            punch_bad.append("宿主区段 " + str(host.get("ext_code") or "") + " 未划拨，影子打洞不得晋升")
            continue
        res = validate_punch(item.get("hole_lba"), item.get("hole_len"), host.get("start_lba"), host.get("length_sec"))
        if not res.get("ok"):
            punch_bad.append(str(res.get("reason")))
    scrub_bad: list[str] = []
    if not scrubs:
        scrub_bad.append("没有扫描")
    else:
        for item in scrubs:
            host = ext_by.get(str(item.get("ext_code") or ""))
            if not host:
                scrub_bad.append("扫描缺区段")
                continue
            res = scrub_extent(
                host.get("start_lba"),
                host.get("length_sec"),
                item.get("expect_crc"),
                capacity=cap if cap > 0 else None,
            )
            if not res.get("match"):
                scrub_bad.append(str(res.get("reason") or "校验和不符"))
    return {
        "found": found,
        "volume_ready": bool(volume_ready and found),
        "extents_clean": extents_clean,
        "punches_aligned": not punch_bad,
        "journal_committed": any(str(item.get("status") or "") == "已提交" for item in (journals or [])),
        "scrub_match": not scrub_bad,
        "snap_pinned": any(str(item.get("status") or "") == "已钉住" for item in (snaps or [])),
        "extent_bad": ext_bad,
        "punch_bad": punch_bad,
        "scrub_bad": scrub_bad,
        "overlaps": overlaps,
        "capacity": cap,
    }
