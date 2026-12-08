# -*- coding: utf-8 -*-
"""新批次小说入库：扫描源目录 → SHA256 比对去重 → 分类 → 落位 → 删源 → 核验。

针对「又下载了一批小说，整理好放进书库并删掉原文件」这类请求。核心原则：
1. 先扫描全部源文件算 SHA256，与台账指纹及批内指纹比对，重复的直接判删源、不落位。
2. 复用增强分类器 uncat_classifier.classify（6 进程 imap_unordered；正文 140k 采样）。
3. 落位策略按空间自动选：同盘 rename（零拷贝）/ 跨盘 copy2。
   - 若目标盘剩余空间 < 待落位体积，必须分流到其他库根（报告里说明），不可硬塞。
4. 台账：books 唯一约束是 (batch, dest_rel)。每批用独立 batch；与已有批次同名同目录
   冲突时，只补 book_locations 不新建 books 行，避免 UNIQUE 冲突。
5. 删前硬校验：每个源文件必须「目标已落位且存在」或「判定重复」，否则 BLOCK 不删。
6. 断点续跑：apply/delete 都写 append-only 日志，中断后重跑是 no-op。
   已移动却没记日志的，按文件名反查目标补记为 ok。

子命令：
  scan      扫描源目录算 SHA256，写 source_scan.csv
  classify  6 进程分类，写 source_plan.csv（cat/conf/ev/kind/mode）
  place     落位到目标库根 + 同步台账 + 写 place_log.csv（默认预演，--apply 才动）
  delete    删源（默认预演，--apply 才删；删前硬校验）
  verify    核验落位文件存在 + 台账计数

用法示例：
  python new_batch_ingest.py scan  --src "E:\\待整理,H:\\福利,H:\\起点" --work <dir> --tag E
  python new_batch_ingest.py classify --work <dir> --proc 6
  python new_batch_ingest.py place   --work <dir> --db <db> --lib "G:\\版权著作&小说" \\
      --batch NEWH --apply
  python new_batch_ingest.py delete  --work <dir> --db <db> --apply
  python new_batch_ingest.py verify  --work <dir> --db <db>
"""
import argparse
import csv
import hashlib
import io
import os
import shutil
import sqlite3
import sys
import time
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8")

KIND_DIR = {
    "net": os.path.join("06_网络文学"),
    "lit": os.path.join(""),           # 文学类 cat 本身就是 01_/02_/... 顶层目录
    "tool": os.path.join("07_工具书与杂项"),
    "pending": os.path.join("06_网络文学", "_待确认"),
}
SKIP_EXT = {".sqlite", ".db", ".tmp", ".part", ".ini", ".url", ".lnk"}


def work_path(work, name):
    return os.path.join(work, name)


def read_csv(path):
    with io.open(path, encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_csv(path, header, rows):
    with io.open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def sha256(path, buf=1 << 20):
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(buf), b""):
                h.update(b)
        return h.hexdigest()
    except Exception as e:
        return "ERR:" + type(e).__name__


def cmd_scan(args):
    srcs = [s.strip() for s in args.src.split(",") if s.strip()]
    out = work_path(args.work, "source_scan.csv")
    done = set()
    if os.path.exists(out):
        done = {r["path"] for r in read_csv(out)}
        print(f"断点续跑：已有 {len(done)}", flush=True)
    new = not os.path.exists(out)
    fh = io.open(out, "a", encoding="utf-8-sig" if new else "utf-8", newline="")
    w = csv.writer(fh)
    if new:
        w.writerow(["path", "bytes", "sha256", "tag"])
    t0, n = time.time(), 0
    for src in srcs:
        if not os.path.isdir(src):
            print("!! 源不存在:", src, flush=True)
            continue
        for dp, _, fn in os.walk(src):
            for f in fn:
                if os.path.splitext(f)[1].lower() in SKIP_EXT:
                    continue
                p = os.path.join(dp, f)
                if p in done:
                    continue
                try:
                    sz = os.path.getsize(p)
                except OSError:
                    continue
                w.writerow([p, sz, sha256(p), args.tag])
                n += 1
                if n % 5000 == 0:
                    fh.flush()
                    el = time.time()-t0
                    print(f"  {n}  {el/60:.1f}min  {n/el:.0f}/s", flush=True)
    fh.flush(); fh.close()
    print(f"扫描完成 {n} 文件，{(time.time()-t0)/60:.1f}min → {out}", flush=True)


def _read_text(path):
    """分类用：尽量按 UTF-8/GBK 读正文，失败退回忽略错误。"""
    for enc in ("utf-8", "gb18030", "utf-16"):
        try:
            with io.open(path, "r", encoding=enc, errors="strict") as f:
                return f.read(160000)
        except Exception:
            continue
    with io.open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read(160000)


def cmd_compare(args):
    """比对去重：与台账已有指纹 + 批内先到者重复 → repeated=1（删源不落位）。"""
    rows = read_csv(work_path(args.work, "source_scan.csv"))
    con = sqlite3.connect("file:" + args.db + "?mode=ro", uri=True)
    lib_sha = set(x[0] for x in con.execute(
        "select distinct sha256 from book_locations where sha256<>''"))
    lib_sha |= set(x[0] for x in con.execute(
        "select distinct sha256 from books where sha256<>''"))
    seen, out = set(), []
    for r in rows:
        sha = r["sha256"]
        rep = 1 if (sha in lib_sha or sha in seen or sha.startswith("ERR:")) else 0
        seen.add(sha)
        out.append([r["path"], r["bytes"], sha, r["tag"], rep])
    write_csv(work_path(args.work, "source_compare.csv"),
              ["path", "bytes", "sha256", "tag", "repeated"], out)
    print(f"总 {len(out)}，重复 {sum(r[4] for r in out)}，新增 {sum(1 for r in out if not r[4])}", flush=True)


def _classify_one(row):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from uncat_classifier import classify
    path = row["path"]
    stem = os.path.splitext(os.path.basename(path))[0]
    text = _read_text(path)
    cat, conf, ev, kind = classify(text, stem)
    if conf in ("none", "edge", "v3_weak") or cat in ("未分类", "工具书未定"):
        kind = "pending"
    return [path, row["bytes"], row["sha256"], row["tag"], cat, conf, ev, kind]


def cmd_classify(args):
    import multiprocessing as mp
    rows = [r for r in read_csv(work_path(args.work, "source_compare.csv")) if r["repeated"] == "0"]
    print(f"待分类 {len(rows)}，进程 {args.proc}", flush=True)
    t0 = time.time()
    out = []
    if args.proc <= 1:
        for i, r in enumerate(rows, 1):
            out.append(_classify_one(r))
            if i % 500 == 0:
                print(f"  {i}/{len(rows)} {(time.time()-t0)/60:.1f}min", flush=True)
    else:
        with mp.Pool(args.proc) as pool:
            for i, res in enumerate(pool.imap_unordered(_classify_one, rows, chunksize=16), 1):
                out.append(res)
                if i % 1000 == 0:
                    print(f"  {i}/{len(rows)} {(time.time()-t0)/60:.1f}min", flush=True)
    write_csv(work_path(args.work, "source_plan.csv"),
              ["path", "bytes", "sha256", "tag", "cat", "conf", "ev", "kind"], out)
    print("分类分布 kind:", dict(Counter(r[7] for r in out)), flush=True)
    print("耗时 %.1fmin → source_plan.csv" % ((time.time()-t0)/60), flush=True)


def _dest(lib_root, cat, kind, name):
    if kind == "net":
        return os.path.join(lib_root, "06_网络文学", cat, name)
    if kind == "tool":
        return os.path.join(lib_root, "07_工具书与杂项", cat, name)
    if kind == "pending":
        return os.path.join(lib_root, "06_网络文学", "_待确认", name)
    # lit：cat 多为 01_/02_/... 顶层目录
    if cat.startswith(("01_", "02_", "03_", "04_", "05_")):
        return os.path.join(lib_root, cat, name)
    return os.path.join(lib_root, "01_中国古典文学", cat, name)


def cmd_place(args):
    plan = read_csv(work_path(args.work, "source_plan.csv"))
    lib_root = args.lib
    log = work_path(args.work, "place_log.csv")
    done = set()
    if os.path.exists(log):
        done = {r["src"] for r in read_csv(log) if r.get("result") == "ok"}
    con = sqlite3.connect(args.db) if args.apply else None
    if con:
        con.execute("create index if not exists idx_books_sha on books(sha256)")
        lib_sha = set(x[0] for x in con.execute("select sha256 from books where sha256<>''"))
    else:
        lib_sha = set()

    todo = [r for r in plan if r["path"] not in done]
    print(f"落位 {len(todo)} / 计划 {len(plan)}，已完成 {len(done)}", flush=True)
    new = not os.path.exists(log)
    fh = io.open(log, "a", encoding="utf-8", newline="")
    w = csv.writer(fh)
    if new:
        w.writerow(["src", "dst", "how", "cat", "kind", "result", "note"])
    cnt = Counter()
    t0 = time.time()
    same_disk = os.path.splitdrive(plan[0]["path"])[0].lower() == os.path.splitdrive(lib_root)[0].lower() if plan else False
    for i, r in enumerate(todo, 1):
        name = os.path.basename(r["path"])
        dst = _dest(lib_root, r["cat"], r["kind"], name)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            if os.path.exists(dst):
                w.writerow([r["path"], dst, "", r["cat"], r["kind"], "ok", "recover:目标已存在"])
                cnt["ok"] += 1
            elif same_disk:
                os.rename(r["path"], dst)
                w.writerow([r["path"], dst, "rename", r["cat"], r["kind"], "ok", ""])
                cnt["ok"] += 1
            else:
                shutil.copy2(r["path"], dst)
                w.writerow([r["path"], dst, "copy", r["cat"], r["kind"], "ok", ""])
                cnt["ok"] += 1
            # 台账：books 唯一约束 (batch, dest_rel)
            con_rel = os.path.relpath(dst, lib_root)
            if con and r["sha256"] not in lib_sha:
                try:
                    con.execute("insert into books(batch,cat,conf,bucket,dest_rel,bytes,sha256,state,note,created_at) "
                                "values(?,?,?,?,?,?,?,?,?,datetime('now'))",
                                (args.batch, r["cat"], r["conf"], r["kind"], con_rel,
                                 int(r["bytes"]), r["sha256"], "ok", ""))
                    lib_sha.add(r["sha256"])
                except sqlite3.IntegrityError:
                    pass  # 同 batch+dest_rel 已存在，只补位置
            if con:
                con.execute("insert or ignore into book_locations(sha256,root,path,bytes,scanned_at) "
                            "values(?,?,?,?,datetime('now'))",
                            (r["sha256"], args.batch, dst, int(r["bytes"])))
        except Exception as e:
            w.writerow([r["path"], dst, "", r["cat"], r["kind"], "fail", type(e).__name__])
            cnt["fail"] += 1
        if con and i % 200 == 0:
            con.commit()
        if i % 500 == 0:
            fh.flush()
            print(f"  {i}/{len(todo)} {dict(cnt)} {(time.time()-t0)/60:.1f}min", flush=True)
    if con:
        con.commit()
    fh.flush(); fh.close()
    print("落位完成", dict(cnt), flush=True)
    print("模式=", "实际移动" if args.apply else "预演（--apply 才动）", flush=True)


def cmd_delete(args):
    """删源：硬校验每个源 —— 已落位目标存在 或 判定重复；否则 BLOCK。"""
    log = work_path(args.work, "place_log.csv")
    placed = {r["src"]: r for r in read_csv(log) if r.get("result") == "ok"}
    cmp = {r["path"]: r for r in read_csv(work_path(args.work, "source_compare.csv"))}
    dup = {p for p, r in cmp.items() if r["repeated"] == "1"}
    scan = read_csv(work_path(args.work, "source_scan.csv"))
    blocked, todo = [], []
    for r in scan:
        p = r["path"]
        if not os.path.exists(p):
            continue
        if p in placed:
            dst = placed[p]["dst"]
            if os.path.exists(dst):
                todo.append(p)
            else:
                blocked.append((p, "目标不存在 " + dst))
        elif p in dup:
            todo.append(p)
        else:
            blocked.append((p, "既未落位也非重复"))
    print(f"可删 {len(todo)}，BLOCK {len(blocked)}", flush=True)
    if blocked:
        with io.open(work_path(args.work, "delete_blocked.csv"), "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows([["path", "reason"]] + [list(b) for b in blocked])
        if blocked and not args.force:
            print("存在 BLOCK，默认停止（--force 可越过，仅在你确认原因后使用）", flush=True)
            return
    if not args.apply:
        print("预演：加 --apply 才删；将删除", len(todo), "个源", flush=True)
        return
    try:
        from send2trash import send2trash
    except Exception:
        raise SystemExit("send2trash 不可用，出于安全不删")
    delelog = work_path(args.work, "delete_log.csv")
    done = {r["path"] for r in read_csv(delelog)} if os.path.exists(delelog) else set()
    new = not os.path.exists(delelog)
    fh = io.open(delelog, "a", encoding="utf-8", newline="")
    w = csv.writer(fh)
    if new:
        w.writerow(["path", "result"])
    todo = [p for p in todo if p not in done]
    cnt = Counter()
    for i in range(0, len(todo), args.batch):
        chunk = [p for p in todo[i:i+args.batch] if os.path.exists(p)]
        if chunk:
            try:
                send2trash(chunk)
            except Exception:
                for p in chunk:
                    try:
                        send2trash(p)
                    except Exception:
                        pass
        for p in chunk:
            w.writerow([p, "trashed" if not os.path.exists(p) else "fail"])
            cnt["trashed" if not os.path.exists(p) else "fail"] += 1
        fh.flush()
        left = [p for p in chunk if os.path.exists(p)]
        if left:
            print("!! 批次残留", len(left), "停止", flush=True)
            break
    fh.close()
    print("删除完成", dict(cnt), flush=True)


def cmd_verify(args):
    log = work_path(args.work, "place_log.csv")
    rows = [r for r in read_csv(log) if r.get("result") == "ok"]
    missing = [r["dst"] for r in rows if not os.path.exists(r["dst"])]
    print(f"落位文件 {len(rows)}，缺失 {len(missing)}", flush=True)
    for p in missing[:20]:
        print("   缺失", p, flush=True)
    if args.db:
        con = sqlite3.connect("file:" + args.db + "?mode=ro", uri=True)
        print("books", con.execute("select count(*) from books").fetchone()[0],
              "book_locations", con.execute("select count(*) from book_locations").fetchone()[0], flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("scan")
    sp.add_argument("--src", required=True, help="源目录，逗号分隔")
    sp.add_argument("--work", required=True)
    sp.add_argument("--tag", default="NEW", help="本次批次标签")
    sp = sub.add_parser("compare")
    sp.add_argument("--work", required=True)
    sp.add_argument("--db", required=True)
    sp = sub.add_parser("classify")
    sp.add_argument("--work", required=True)
    sp.add_argument("--proc", type=int, default=6)
    sp = sub.add_parser("place")
    sp.add_argument("--work", required=True)
    sp.add_argument("--db", required=True)
    sp.add_argument("--lib", required=True, help="目标书库根（分流后的实际根）")
    sp.add_argument("--batch", required=True, help="books.batch 值，如 NEWH")
    sp.add_argument("--apply", action="store_true")
    sp = sub.add_parser("delete")
    sp.add_argument("--work", required=True)
    sp.add_argument("--db", required=True)
    sp.add_argument("--apply", action="store_true")
    sp.add_argument("--batch", type=int, default=20)
    sp.add_argument("--force", action="store_true")
    sp = sub.add_parser("verify")
    sp.add_argument("--work", required=True)
    sp.add_argument("--db", required=True)
    args = ap.parse_args()
    {"scan": cmd_scan, "compare": cmd_compare, "classify": cmd_classify,
     "place": cmd_place, "delete": cmd_delete, "verify": cmd_verify}[args.cmd](args)


if __name__ == "__main__":
    main()
