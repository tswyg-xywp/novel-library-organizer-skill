# -*- coding: utf-8 -*-
"""库内归位：按新题材把 E:\\wyg小说库 中已落盘的文件从旧目录移动到新目录（同卷，安全）。
旧位置来自 manifest_final.csv（上次 apply 实测写入），新位置来自 state.sqlite.files.dst_path。
"""

# --- --help 守卫（这些脚本没有 argparse，直接运行就会开工） ---
import sys as _sys
if "-h" in _sys.argv or "--help" in _sys.argv:
    print(__doc__ or "改脚本顶部常量后直接运行，不接受命令行参数")
    raise SystemExit(0)
import csv
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import organize_lite as o

DB = o.DB
MANIFEST = o.MANIFEST


def main():
    # 1) 旧位置：manifest_final.csv 以 src_path 为键
    old = {}
    with open(MANIFEST / "manifest_final.csv", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            old[r["src_path"]] = r["dst_path"]
    print("manifest 旧记录", len(old), flush=True)

    # 2) 新位置：state.sqlite.files.dst_path（已按新题材刷新）
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    new = {}
    for r in con.execute(
        "SELECT src_path, dst_path, category, title, author FROM files "
        "WHERE kept=1 AND is_novel=1 AND dst_path IS NOT NULL AND dst_path<>''"
    ):
        new[r["src_path"]] = dict(
            dst=r["dst_path"], cat=r["category"], title=r["title"], author=r["author"]
        )
    print("DB 新记录", len(new), flush=True)

    moved = skipped = missing = same = conflicts = 0
    updated = []  # 用于回写 manifest
    conflict_rows = []

    # 先把 manifest 行转成可按 src_path 检索的列表
    with open(MANIFEST / "manifest_final.csv", encoding="utf-8-sig") as f:
        mrows = list(csv.DictReader(f))
    fields = list(mrows[0].keys()) if mrows else []

    for m in mrows:
        src = m["src_path"]
        old_dst = m["dst_path"]
        nv = new.get(src)
        if not nv:
            skipped += 1
            updated.append(m)
            continue
        new_dst = nv["dst"]
        if old_dst == new_dst:
            same += 1
            updated.append(m)
            continue
        op, nd = Path(old_dst), Path(new_dst)
        if not op.exists():
            missing += 1
            # 可能已经在 new 位置（重复执行防护）
            if nd.exists():
                same += 1
                m["dst_path"] = new_dst
            else:
                conflict_rows.append(dict(src=src, old=old_dst, new=new_dst, note="old missing & new absent"))
            updated.append(m)
            continue
        if nd.exists():
            # 同名碎片：在目标名上追加唯一后缀，避免覆盖、也不留旧目录
            cand = nd
            i = 2
            while cand.exists():
                cand = nd.parent / f"{nd.stem}__{i}{nd.suffix}"
                i += 1
            try:
                nd.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(op), str(cand))
                moved += 1
                m["dst_path"] = str(cand)
            except Exception as ex:
                conflicts += 1
                conflict_rows.append(dict(src=src, old=old_dst, new=new_dst, note=f"ERR {type(ex).__name__}: {ex}"))
                updated.append(m)
            continue
        try:
            nd.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(op), str(nd))
            moved += 1
            m["dst_path"] = new_dst
        except Exception as ex:
            conflicts += 1
            conflict_rows.append(dict(src=src, old=old_dst, new=new_dst, note=f"ERR {type(ex).__name__}: {ex}"))
            updated.append(m)

    # 3) 回写 manifest（dst_path 更新为新位置）
    with open(MANIFEST / "manifest_final.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(updated)

    # 4) 清理空目录（仅版权著作&小说 下）
    base = o.LIBRARY / o.COPY_PARTITION
    emptied = 0
    if base.exists():
        for d in sorted(base.rglob("*"), reverse=True):
            if d.is_dir():
                try:
                    if not any(d.iterdir()):
                        d.rmdir()
                        emptied += 1
                except Exception:
                    pass

    print(f"moved={moved} same={same} missing={missing} conflict={conflicts} skipped={skipped} emptied_dirs={emptied}", flush=True)
    if conflict_rows:
        with open(MANIFEST / "relocate_conflicts.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=["src", "old", "new", "note"])
            w.writeheader()
            w.writerows(conflict_rows[:500])
        print("冲突已写入 relocate_conflicts.csv 行数", len(conflict_rows), flush=True)
    con.close()


if __name__ == "__main__":
    main()
