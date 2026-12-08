# -*- coding: utf-8 -*-
"""重建 manifest_final.csv：用 E:\\wyg小说库 中实际文件的 SHA256 反查 state.sqlite，
将每条 kept 记录的 dst_path 校正为 E 盘真实路径（同时完成一次完整性校验）。
不影响 E 盘任何文件，纯读取 + 写清单。"""

# --- --help 守卫（这些脚本没有 argparse，直接运行就会开工） ---
import sys as _sys
if "-h" in _sys.argv or "--help" in _sys.argv:
    print(__doc__ or "改脚本顶部常量后直接运行，不接受命令行参数")
    raise SystemExit(0)
import csv
import hashlib
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import organize_lite as o

DB = o.DB
MANIFEST = o.MANIFEST
LIB = o.LIBRARY


def sha256_file(p: Path):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    cache = MANIFEST / "_hash_cache.csv"
    # 1) 扫描 E 盘实际文件 -> sha256 -> 实际路径（同一 sha 取一个即可，内容相同）
    by_hash = {}
    if cache.exists() and cache.stat().st_size > 0:
        print("载入哈希缓存...", flush=True)
        with open(cache, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                by_hash.setdefault(r["sha256"], r["path"])
        print("缓存条数", len(by_hash), flush=True)
    else:
        print("扫描 E 盘成品文件...", flush=True)
        files = list(LIB.rglob("*.md"))
        print("E 盘文件数", len(files), flush=True)
        for i, p in enumerate(files):
            h = sha256_file(p)
            if h not in by_hash:
                by_hash[h] = str(p)
            if (i + 1) % 5000 == 0:
                print("  hashed", i + 1, flush=True)
        with open(cache, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f); w.writerow(["sha256", "path"])
            for h, p in by_hash.items():
                w.writerow([h, p])
        print("缓存已写", len(by_hash), flush=True)

    # 2) 从 DB 读取 kept 记录的元数据，按 sha256 关联实际路径
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute(
        "SELECT src_path,dst_path,title,author,category,secondary_genres,size,sha256,"
        "word_count,chapter_count,quality,dialogue_ratio,finished,suspected_public,"
        "group_id,source_collection,source_path,source_name,reason "
        "FROM files WHERE kept=1 AND is_novel=1 AND dst_path IS NOT NULL AND dst_path<>''"
    )]
    print("DB kept 记录", len(rows), flush=True)

    final = []
    nohash = 0
    for r in rows:
        actual = by_hash.get(r["sha256"])
        if actual is None:
            nohash += 1
            actual = r["dst_path"]
        final.append(dict(
            src_path=r["src_path"], dst_path=actual, status="relocated" if actual != r["dst_path"] else "ok",
            title=r["title"], author=r["author"], category=r["category"],
            secondary_genres=r["secondary_genres"], size=r["size"], sha256=r["sha256"],
            word_count=r["word_count"], chapter_count=r["chapter_count"],
            quality=r["quality"], dialogue_ratio=r["dialogue_ratio"], finished=r["finished"],
            suspected_public=r["suspected_public"], group_id=r["group_id"],
            source_collection=r["source_collection"], source_path=r["source_path"],
            source_name=r["source_name"], reason=r["reason"],
        ))
    print(f"nohash(no E match)={nohash}", flush=True)

    fields = ["src_path", "dst_path", "status", "title", "author", "category",
              "secondary_genres", "size", "sha256", "word_count", "chapter_count",
              "quality", "dialogue_ratio", "finished", "suspected_public", "group_id",
              "source_collection", "source_path", "source_name", "reason"]
    out = MANIFEST / "manifest_final.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(final)
    print("已写出 manifest_final.csv 行数", len(final), flush=True)
    con.close()


if __name__ == "__main__":
    main()
