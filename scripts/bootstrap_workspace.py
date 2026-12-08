# -*- coding: utf-8 -*-
r"""
新批次初始化：创建工作区骨架与 SQLite 状态库，并做只读源目录体检。

只读保证：不写入、不修改、不删除任何源目录下的文件；只在 --work 指定位置建目录/数据库。

用法：
  python bootstrap_workspace.py --work E:\_小说整理工作区 ^
      --roots F:\批次A --roots G:\批次B --library E:\wyg小说库
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

COLUMNS = """
id INTEGER PRIMARY KEY,
src_path TEXT, root TEXT, rel_path TEXT, size INTEGER, mtime REAL, ext TEXT,
sha256 TEXT, head_hash TEXT, title TEXT, author TEXT,
source_name TEXT, source_path TEXT, source_collection TEXT,
format TEXT, word_count INTEGER, chapter_count INTEGER,
cjk_ratio REAL, garbled REAL, ad_density REAL, dialogue_ratio REAL, quality REAL,
finished INTEGER, lang TEXT, is_novel INTEGER, exclude_reason TEXT,
category TEXT, category_signal TEXT, secondary_genres TEXT, suspected_public INTEGER,
sig TEXT, group_id INTEGER, kept INTEGER, dst_path TEXT, reason TEXT,
phase_done INTEGER, updated_at TEXT,
work_id TEXT, has_text_layer INTEGER, extractable_chars INTEGER,
is_scanned INTEGER, replace_of INTEGER, retired_at TEXT
"""

INDEXES = [
    "CREATE INDEX IF NOT EXISTS ix_files_src ON files(src_path)",
    "CREATE INDEX IF NOT EXISTS ix_files_dst ON files(dst_path)",
    "CREATE INDEX IF NOT EXISTS ix_files_sha ON files(sha256)",
    "CREATE INDEX IF NOT EXISTS ix_files_kept ON files(kept, is_novel)",
    "CREATE INDEX IF NOT EXISTS ix_files_category ON files(category)",
    "CREATE INDEX IF NOT EXISTS ix_files_work ON files(work_id)",
    "CREATE INDEX IF NOT EXISTS ix_files_group ON files(group_id)",
]


def scan_source(root: Path, top: int = 12):
    """只读统计：文件数、总大小、扩展名分布。"""
    count = 0
    total = 0
    ext = Counter()
    ext_size = Counter()
    for dp, _, fs in os.walk(root):
        for name in fs:
            p = os.path.join(dp, name)
            try:
                s = os.path.getsize(p)
            except OSError:
                s = 0
            count += 1
            total += s
            e = (os.path.splitext(name)[1] or "(无扩展名)").lower()
            ext[e] += 1
            ext_size[e] += s
    return {
        "root": str(root),
        "exists": root.is_dir(),
        "files": count,
        "bytes": total,
        "gib": round(total / 1024 ** 3, 2),
        "top_ext": [
            {"ext": e, "count": c, "gib": round(ext_size[e] / 1024 ** 3, 2)}
            for e, c in ext.most_common(top)
        ],
    }


def main():
    ap = argparse.ArgumentParser(description="初始化小说整理工作区（只读源目录）")
    ap.add_argument("--work", required=True, help="工作区目录（新建骨架与 state.sqlite）")
    ap.add_argument("--roots", action="append", required=True, help="源目录，可重复指定")
    ap.add_argument("--library", required=True, help="成品库根目录")
    ap.add_argument("--db", default=None, help="数据库路径，默认 <work>/state.sqlite")
    args = ap.parse_args()

    work = Path(args.work)
    library = Path(args.library)
    db = Path(args.db) if args.db else work / "state.sqlite"

    for sub in ("00_manifest", "01_queue", "logs"):
        (work / sub).mkdir(parents=True, exist_ok=True)

    existed = db.exists()
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE IF NOT EXISTS files (%s)" % COLUMNS)
    for sql in INDEXES:
        con.execute(sql)
    con.commit()
    cols = [r[1] for r in con.execute("PRAGMA table_info(files)")]
    con.close()

    report = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "work": str(work),
        "library": str(library),
        "db": str(db),
        "db_existed": existed,
        "db_columns": cols,
        "sources": [scan_source(Path(r)) for r in args.roots],
    }
    out = work / "00_manifest" / "bootstrap_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    cfg = work / "workspace_config.json"
    cfg.write_text(json.dumps({
        "roots": [str(Path(r)) for r in args.roots],
        "library": str(library),
        "work": str(work),
        "db": str(db),
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print("工作区:", work)
    print("数据库:", db, "(已存在，未覆盖)" if existed else "(新建)")
    print("表 files 列数:", len(cols))
    for s in report["sources"]:
        print("源目录: %s  存在=%s  文件=%d  %.2f GiB" %
              (s["root"], s["exists"], s["files"], s["gib"]))
        for e in s["top_ext"][:8]:
            print("    %-14s %6d 个  %.2f GiB" % (e["ext"], e["count"], e["gib"]))
    print("只读报告:", out)
    print("配置:", cfg)
    print("提示: 其余脚本顶部路径常量需按 workspace_config.json 调整后再运行。")


if __name__ == "__main__":
    main()
