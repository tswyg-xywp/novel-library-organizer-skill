# -*- coding: utf-8 -*-
"""多根书库全量 SHA256 扫描 + 位置表登记（参数化，断点续跑）。

把一批分散在多块盘的书库根扫一遍，算 SHA256，写位置表 book_locations。
这是「账实对账 / 跨根去重 / 迁移前后核验」的共同底座——磁盘是事实，台账是假设。

设计要点（来自实战）：
- 机械盘单进程顺序读：并发只会加剧随机 IO，SHA256 单核远快于磁盘顺序读。
- 断点续跑：按 path 去重，重跑只补新增，绝不重复算。
- SKIP：回收站 / 系统卷 / _meta / .git / sqlite 本体，避免把台账文件当书。

用法：
  # 扫描多根并写 CSV + 并入台账（预演）
  python multi_root_scan.py --roots G=G:\\版权著作&小说,E=E:\\书库\\版权著作&小说 \
      --work <工作区> --db <library.sqlite> --out <roots_scan.csv> --report
  # 实际写库
  python multi_root_scan.py ... --apply
  # 只扫不入库
  python multi_root_scan.py --roots ... --out <roots_scan.csv>
"""
import argparse
import csv
import hashlib
import io
import os
import sqlite3
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")

DEFAULT_SKIP_DIRS = {"$RECYCLE.BIN", "$recycle.bin", "System Volume Information", "_meta", ".git"}
DEFAULT_SKIP_EXT = {".sqlite", ".sqlite-journal", ".db", ".tmp"}


def sha256(path, buf=1 << 20):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(buf), b""):
                h.update(b)
        return h.hexdigest()
    except Exception as e:
        return "ERR:" + type(e).__name__


def iter_files(root, tag, skip_dirs, skip_ext):
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in skip_dirs]
        for f in fn:
            if os.path.splitext(f)[1].lower() in skip_ext:
                continue
            yield (tag, os.path.join(dp, f))


def parse_roots(s):
    """G=path,E=path -> [(tag, path)]，路径里可能含 '=' 与 ':'，只按第一个 = 切。"""
    out = []
    for item in s.split(","):
        item = item.strip()
        if not item:
            continue
        tag, sep, path = item.partition("=")
        if not sep:
            raise SystemExit("--roots 格式应为 TAG=path,TAG=path，收到: " + item)
        out.append((tag.strip(), path.strip()))
    return out


def scan(args):
    roots = parse_roots(args.roots)
    skip_dirs = set(DEFAULT_SKIP_DIRS) | set(x.strip() for x in args.skip_dirs.split(",") if x.strip())
    skip_ext = set(DEFAULT_SKIP_EXT) | set(x.strip().lower() for x in args.skip_ext.split(",") if x.strip())

    done = set()
    if os.path.exists(args.out):
        with io.open(args.out, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                done.add(r["path"])
        print(f"断点续跑：已有 {len(done)} 条", flush=True)

    todo = []
    for tag, root in roots:
        if not os.path.isdir(root):
            print(f"!! 根不存在: {tag}={root}", flush=True)
            continue
        n0 = len(todo)
        for item in iter_files(root, tag, skip_dirs, skip_ext):
            if item[1] not in done:
                todo.append(item)
        print(f"{tag} 待扫 {len(todo)-n0}", flush=True)
    if not todo:
        print("无新增，结束")
        return

    new = not os.path.exists(args.out)
    fh = io.open(args.out, "a", encoding="utf-8-sig" if new else "utf-8", newline="")
    w = csv.writer(fh)
    if new:
        w.writerow(["root", "path", "bytes", "sha256"])
        fh.flush()

    t0 = time.time()
    for i, (tag, path) in enumerate(todo, 1):
        try:
            sz = os.path.getsize(path)
        except OSError:
            continue
        w.writerow([tag, path, sz, sha256(path)])
        if i % 5000 == 0:
            fh.flush()
            el = time.time() - t0
            print(f"  {i}/{len(todo)}  {el/60:.1f}min  {i/el:.0f}文件/s", flush=True)
    fh.flush()
    fh.close()
    print(f"扫描完成：{len(todo)} 文件，{(time.time()-t0)/60:.1f} 分钟", flush=True)


def ingest(args):
    con = sqlite3.connect(args.db)
    con.execute("""create table if not exists book_locations(
        sha256 text, root text, path text, bytes integer, scanned_at text,
        primary key(sha256, path))""")
    con.execute("create index if not exists idx_bl_sha on book_locations(sha256)")
    con.execute("create index if not exists idx_bl_path on book_locations(path)")

    rows = list(csv.DictReader(io.open(args.out, encoding="utf-8-sig")))
    print(f"扫描记录 {len(rows)}", flush=True)
    n_loc = n_bad = 0
    for r in rows:
        sha = r["sha256"]
        if not sha or sha.startswith("ERR:"):
            n_bad += 1
            continue
        if args.apply:
            con.execute("insert or ignore into book_locations(sha256,root,path,bytes,scanned_at) "
                        "values(?,?,?,?,datetime('now'))",
                        (sha, r["root"], r["path"], int(r["bytes"] or 0)))
        n_loc += 1
    if args.apply:
        con.commit()
    print(f"位置记录 {n_loc}，跳过异常 {n_bad}，模式={'写库' if args.apply else '预演'}", flush=True)
    print("位置表总数", con.execute("select count(*) from book_locations").fetchone()[0], flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--roots", required=True, help="TAG=path,TAG=path（路径含 & : 均可）")
    ap.add_argument("--work", default=".", help="工作区（仅作记录用）")
    ap.add_argument("--db", help="library.sqlite 路径；不传则只扫不入库")
    ap.add_argument("--out", required=True, help="扫描结果 CSV")
    ap.add_argument("--skip-dirs", default="", help="额外跳过的目录名，逗号分隔")
    ap.add_argument("--skip-ext", default="", help="额外跳过的扩展名，逗号分隔")
    ap.add_argument("--apply", action="store_true", help="实际写 book_locations；默认预演")
    ap.add_argument("--report", action="store_true", help="扫描后打印位置表统计（需 --db）")
    args = ap.parse_args()

    scan(args)
    if args.db:
        ingest(args)
        if args.report:
            con = sqlite3.connect("file:" + args.db + "?mode=ro", uri=True)
            print("\n=== 位置表按根 ===")
            for root, n, b in con.execute("select root,count(*),sum(bytes) from book_locations group by root order by count(*) desc"):
                print(f"  {root}: {n} / {(b or 0)/2**30:.2f} GiB")


if __name__ == "__main__":
    main()
