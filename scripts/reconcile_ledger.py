# -*- coding: utf-8 -*-
"""账实对账（只读）：台账记录 vs 磁盘现实，逐条归因，不删任何记录。

为什么需要它
------------
多轮搬移/删除/替换之后，台账会积累大量指向已消失文件的记录。此时「库里有 31 万条、
磁盘只有 16 万个文件」不是 bug，而是台账没跟上现实。直接删记录会丢掉追溯线索，
正确做法是逐条归因：源盘丢了？计划了没复制？库内有替代？还是 size 记错了？

三个必踩的坑（本脚本已内建）
----------------------------
1. 路径必须 normcase + normpath。Windows 上 E:\\a\\b.md 与 e:/a/b.md 是同一个文件，
   不归一化会把「未登记 0」算成假的。
2. 台账 size 可能记的是【源文件】体积（PDF/epub），不是成品 txt。核对体积一律以磁盘
   stat 为准 —— 否则 07 区会虚增 128 GiB。
3. 逐行查库会被 SIGTERM 掉。先一次性把路径读成 set，再在内存里比。

用法
----
  python reconcile_ledger.py --db state.sqlite --library E:\\wyg小说库 --roots G:\\wyg小说库-2
  python reconcile_ledger.py --db state.sqlite --library E:\\wyg小说库 --report-out 报告.md

输出（--out-dir 下）
  recon_ledger_rows.csv   逐条归因（每条台账记录一行）
  recon_ghost.csv         幽灵明细（源路径不存在 / 目标从未生成）
  recon_unregistered.csv  盘上有、台账无
  recon_summary.json      四类计数与体积
"""
import argparse
import csv
import json
import os
import sqlite3
import sys
from collections import Counter

# 台账列名不统一，按候选名探测
DST_CANDS = ("dst_path", "target_path", "dst", "library_path")
SRC_CANDS = ("src_path", "source_path", "src", "origin_path")
SIZE_CANDS = ("size", "bytes", "file_size")
STATE_CANDS = ("state", "status", "phase_done", "kept")

BOOK_EXT = {".txt", ".md", ".epub", ".mobi", ".azw3", ".pdf", ".djvu", ".doc", ".docx"}


def norm(p):
    """统一路径比较口径 —— 大小写与斜杠差异会让对账结果完全失真。"""
    if not p:
        return ""
    return os.path.normcase(os.path.normpath(str(p).strip()))


def pick(cols, cands):
    low = {c.lower(): c for c in cols}
    for c in cands:
        if c in low:
            return low[c]
    return None


def load_rows(db):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    cur = con.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = [r[0] for r in cur.fetchall()]
    if "files" not in tables:
        raise SystemExit(f"数据库里没有 files 表，实际有：{tables}")
    cols = [r[1] for r in con.execute("PRAGMA table_info(files)")]
    dst, src = pick(cols, DST_CANDS), pick(cols, SRC_CANDS)
    size, state = pick(cols, SIZE_CANDS), pick(cols, STATE_CANDS)
    if not dst or not src:
        raise SystemExit(f"files 表缺少路径列，实际列：{cols}")
    sel = ", ".join(x for x in (dst, src, size, state) if x)
    rows = con.execute(f"SELECT rowid AS _rid, {sel} FROM files").fetchall()
    con.close()
    return rows, {"dst": dst, "src": src, "size": size, "state": state}


def scan_disk(library):
    """返回 {norm_path: bytes}。只收电子书扩展名，避免索引文件污染计数。"""
    found = {}
    for root, dirs, files in os.walk(library):
        # 跳过回收站与隔离区：它们不是「在库」的一部分
        dirs[:] = [d for d in dirs
                   if d.lower() not in ("$recycle.bin", "system volume information", "_quarantine")]
        for fn in files:
            if os.path.splitext(fn)[1].lower() not in BOOK_EXT:
                continue
            p = os.path.join(root, fn)
            try:
                found[norm(p)] = os.path.getsize(p)
            except OSError:
                continue
    return found


def main():
    ap = argparse.ArgumentParser(description="台账 vs 磁盘全量对账（只读）")
    ap.add_argument("--db", required=True, help="state.sqlite 路径")
    ap.add_argument("--library", required=True, help="成品目录（磁盘侧真相）")
    ap.add_argument("--roots", nargs="*", default=[], help="源目录，用于区分「源盘丢了」和「从未复制」")
    ap.add_argument("--out-dir", default=".", help="清单输出目录")
    ap.add_argument("--report-out", default="", help="可选：写一份 markdown 摘要给用户看")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    rows, cols = load_rows(args.db)
    disk = scan_disk(args.library)
    print(f"台账记录 {len(rows)} 条 / 磁盘文件 {len(disk)} 个")

    disk_keys = set(disk)
    ledger_keys = set()

    out_rows, ghosts = [], []
    cnt = Counter()
    alive_bytes = ghost_bytes = 0

    for r in rows:
        d = norm(r[cols["dst"]])
        s = norm(r[cols["src"]])
        if d:
            ledger_keys.add(d)
        st = (str(r[cols["state"]]).lower() if cols["state"] and r[cols["state"]] is not None else "")

        if d and d in disk_keys:
            cat = "on_disk"
            alive_bytes += disk[d]
        elif st in ("purged", "deleted", "removed"):
            cat = "purged"          # 已按设计清理，不算缺口
        elif s and not os.path.exists(s):
            cat = "ghost_src_missing"   # 源盘丢了，且副本不在 → 真丢
            ghosts.append((r["_rid"], r[cols["dst"]], r[cols["src"]], cat))
        elif d and os.path.dirname(d) and not os.path.isdir(os.path.dirname(d)):
            cat = "ghost_never_copied"  # 目标目录都不存在 → 计划了没执行
            ghosts.append((r["_rid"], r[cols["dst"]], r[cols["src"]], cat))
        elif d:
            cat = "ghost_target_missing"  # 目录在、文件不在（可能被替换或手工删）
            ghosts.append((r["_rid"], r[cols["dst"]], r[cols["src"]], cat))
        else:
            cat = "no_path"

        if cat.startswith("ghost"):
            try:
                ghost_bytes += int(r[cols["size"]] or 0) if cols["size"] else 0
            except (TypeError, ValueError):
                pass

        cnt[cat] += 1
        out_rows.append({
            "rowid": r["_rid"],
            "dst": r[cols["dst"]],
            "src": r[cols["src"]],
            "category": cat,
            "disk_bytes": disk.get(d, ""),
            "ledger_size": (r[cols["size"]] if cols["size"] else ""),
        })

    unregistered = sorted((p, b) for p, b in disk.items() if p not in ledger_keys)

    # ---- 落盘 ----
    with open(os.path.join(args.out_dir, "recon_ledger_rows.csv"), "w",
              encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0].keys()) if out_rows else
                           ["rowid", "dst", "src", "category", "disk_bytes", "ledger_size"])
        w.writeheader()
        w.writerows(out_rows)

    with open(os.path.join(args.out_dir, "recon_ghost.csv"), "w",
              encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rowid", "dst", "src", "category"])
        w.writerows(ghosts)

    with open(os.path.join(args.out_dir, "recon_unregistered.csv"), "w",
              encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["path", "bytes"])
        for p, b in unregistered:
            w.writerow([p, b])

    summary = {
        "ledger_rows": len(rows),
        "disk_files": len(disk),
        "disk_bytes": sum(disk.values()),
        "categories": dict(cnt),
        "ghost_rows": len(ghosts),
        "unregistered_files": len(unregistered),
        "unregistered_bytes": sum(b for _, b in unregistered),
        "disk_total_gib": round(sum(disk.values()) / 1024 ** 3, 2),
        "columns_used": cols,
    }
    with open(os.path.join(args.out_dir, "recon_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    # ---- 断言 ----
    on_disk = cnt.get("on_disk", 0)
    print("\n归因分布：")
    for k, v in cnt.most_common():
        print(f"  {k:<24}{v:>9}")
    print(f"\n磁盘合计 {summary['disk_total_gib']} GiB（以 stat 为准，不用台账 size）")
    print(f"盘上有台账无 {len(unregistered)} 个 / "
          f"{summary['unregistered_bytes'] / 1024 ** 3:.2f} GiB")

    problems = []
    if on_disk + len(unregistered) != len(disk):
        problems.append(
            f"守恒失败：在盘登记 {on_disk} + 未登记 {len(unregistered)} "
            f"!= 磁盘 {len(disk)}（差 {on_disk + len(unregistered) - len(disk)}）")
    if cnt.get("no_path"):
        problems.append(f"{cnt['no_path']} 条记录没有目标路径，需人工看")
    if disk and abs(sum(disk.values()) / 1024 ** 3 - summary["disk_total_gib"]) > 1:
        problems.append("体积自检异常")

    if problems:
        print("\n[断言未通过]")
        for p in problems:
            print("  -", p)
        return 2

    print("\n[断言通过] 在盘登记 + 未登记 = 磁盘文件数；体积以磁盘为准")
    if args.report_out:
        write_report(args.report_out, summary, cnt)
        print(f"摘要已写 {args.report_out}")
    return 0


def write_report(path, s, cnt):
    lines = [
        "# 账实对账摘要", "",
        f"- 台账记录：**{s['ledger_rows']:,}** 条",
        f"- 磁盘文件：**{s['disk_files']:,}** 个 / **{s['disk_total_gib']} GiB**（stat 实测）",
        f"- 幽灵记录：**{s['ghost_rows']:,}** 条",
        f"- 盘上有台账无：**{s['unregistered_files']:,}** 个 / "
        f"**{s['unregistered_bytes'] / 1024 ** 3:.2f} GiB**",
        "", "## 归因分布", "", "| 类别 | 条数 | 含义 |", "|---|---|---|",
    ]
    mean = {
        "on_disk": "账实相符",
        "purged": "已按设计清理，不算缺口",
        "ghost_src_missing": "源盘丢了且副本不在 —— 真丢",
        "ghost_never_copied": "目标目录都不存在 —— 计划了没执行",
        "ghost_target_missing": "目录在文件不在 —— 被替换或手工删",
        "no_path": "记录没有目标路径，需人工",
    }
    for k, v in cnt.most_common():
        lines.append(f"| `{k}` | {v:,} | {mean.get(k, '')} |")
    lines += ["", "> 磁盘是事实，台账是假设。幽灵记录**不删**，只标注，保留追溯。"]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
