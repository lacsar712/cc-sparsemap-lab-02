# -*- coding: utf-8 -*-
from __future__ import annotations

RULES = [{'slug': 'volumes', 'title': '卷册登记', 'status': '常驻', 'hint': '卷容量按扇区计，只接受 512 字节扇区。容量要是 8 扇区的整数倍，否则后面的区段无法对齐落盘。'}, {'slug': 'extents', 'title': '区段分配', 'status': '常驻', 'hint': '区段用半开区间记录，起点和长度都要按 8 扇区对齐，并且不能越过卷容量，也不能和同卷另一条区段相交。终点刚好相接是允许的。'}, {'slug': 'punches', 'title': '打洞回收', 'status': '常驻', 'hint': '打洞用来回收已经分配的中间一段。起点和长度同样按 8 扇区对齐，而且必须整段落在某一条区段内部。跨出区段或只对上一半粒度时不能回收。'}, {'slug': 'journals', 'title': '区段日志提交', 'status': '常驻', 'hint': '日志行写成 alloc、punch 或 pin，后面跟上 LBA。操作种类要和日志行一致，分配和打洞还要落在该卷容量里。提交之后升正才认这条日志。'}, {'slug': 'scrubs', 'title': '校验扫描', 'status': '常驻', 'hint': '扫描按区段跨度重算校验和。期望写成实测值就是通过，对不上就记成校验不符。未对齐的区段不能拿去升正。'}, {'slug': 'snaps', 'title': '快照钉', 'status': '常驻', 'hint': '快照把这一卷当前的区段条数和最低 LBA 钉住，并写下钉印。没有区段的卷不能钉。钉住只是冻结读数，不会自动放行。'}, {'slug': 'promotes', 'title': '升正放行', 'status': '常驻', 'hint': '升正要同时看到已登记的卷、干净的区段、对齐的打洞、已提交的日志、相符的扫描和已钉住的快照。少一项就停在待放行或阻断。'}]


def rules_bundle() -> dict:
    return {"count": len(RULES), "entries": list(RULES)}


def all_rule_entries() -> list[dict]:
    return list(RULES)
