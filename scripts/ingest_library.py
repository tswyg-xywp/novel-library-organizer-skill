# -*- coding: utf-8 -*-
"""入库：把 keeper 复制到成品库，逐本 SHA256 校验，写台账。

用法
----
    python ingest_library.py --plan 计划.csv --src "G://来源" --lib "G://成品库" \
        --log 台账.jsonl --db "G://成品库//_meta//library.sqlite" --batch G1
    ... --apply [--limit 500] [--workers 5]

计划 CSV 需含 keeper / src_rel / ext / bucket / dest_name / group / filename
（`g1_plan.py` 的产物即符合）。非 txt 的书会去 `--report` 指定的转换报告里取 `out`。
源文件只读不删；同名不同内容绝不覆盖（追加短后缀）。

安全纪律
  - 只复制，不移动、不删除源文件（源盘 G:\\小说合集1 保持原样，等最后单独确认后再清）
  - 每本：边读边算源 SHA256 -> 写目标 -> 回读目标重算 SHA256 -> 不一致就删目标并记失败
  - 断点续跑：append-only JSONL 反算 done set，重跑只补未完成的
  - 默认只演练，加 --apply 才真正复制

用法
    python g1_ingest.py                 # 演练：统计要复制多少、目标是否冲突
    python g1_ingest.py --apply         # 真正复制
    python g1_ingest.py --apply --limit 500   # 只跑前 500 本（试点）
"""
import csv
import hashlib
import io
import json
import os
import shutil
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor

PLAN = r"E:\_小说整理工作区\00_manifest\g1_plan.csv"
CONV = r"E:\_小说整理工作区\00_manifest\g1_convert_report.csv"
SRC = r"G:\小说合集1"
LIB = r"G:\版权著作&小说"
LOG = r"E:\_小说整理工作区\00_manifest\g1_ingest.jsonl"
DB = r"G:\版权著作&小说\_meta\library.sqlite"
BATCH = "G1"
WORKERS = 3
CHUNK = 1 << 20


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb", buffering=CHUNK) as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def copy_and_hash(src, dst):
    """边复制边算源哈希，返回 (sha256, bytes)。"""
    h = hashlib.sha256()
    n = 0
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".part"
    with open(src, "rb", buffering=CHUNK) as fi, open(tmp, "wb", buffering=CHUNK) as fo:
        while True:
            b = fi.read(CHUNK)
            if not b:
                break
            h.update(b)
            fo.write(b)
            n += len(b)
        fo.flush()
        os.fsync(fo.fileno())
    os.replace(tmp, dst)
    return h.hexdigest(), n


def init_db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    con = sqlite3.connect(DB)
    con.execute("""CREATE TABLE IF NOT EXISTS books(
        id INTEGER PRIMARY KEY,
        batch TEXT, work_key TEXT, title TEXT, cat TEXT, conf TEXT,
        bucket TEXT, src_path TEXT, src_ext TEXT, dest_rel TEXT,
        bytes INTEGER, sha256 TEXT, state TEXT, note TEXT,
        created_at TEXT)""")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_dest ON books(batch, dest_rel)")
    con.commit()
    return con


def load_plan():
    conv = {}
    if os.path.exists(CONV):
        for r in csv.DictReader(io.open(CONV, encoding="utf-8-sig")):
            if r.get("src_rel"):
                conv[r["src_rel"]] = r
    rows = []
    for r in csv.DictReader(io.open(PLAN, encoding="utf-8-sig")):
        if r["keeper"] != "1":
            continue
        if r["ext"] == ".txt":
            rows.append({"src": os.path.join(SRC, r["src_rel"]), "plan": r,
                         "conv": None, "ok": True, "why": ""})
            continue
        c = conv.get(r["src_rel"])
        if not c:
            rows.append({"src": None, "plan": r, "conv": None, "ok": False,
                         "why": "未转换"})
            continue
        if c["ok"] != "1":
            rows.append({"src": None, "plan": r, "conv": c, "ok": False,
                         "why": c["route"]})
            continue
        rows.append({"src": c["out"], "plan": r, "conv": c, "ok": True, "why": ""})
    return rows


def done_set():
    seen = {}
    if not os.path.exists(LOG):
        return seen
    with io.open(LOG, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except Exception:
                continue          # 半行（上次崩在写盘中）直接忽略
            if o.get("state") == "ok":
                seen[o["work_key"]] = o
    return seen


def do_one(item):
    r = item["plan"]
    dest_rel = os.path.join(r["bucket"].replace("/", os.sep), r["dest_name"])
    dst = os.path.join(LIB, dest_rel)
    src = item["src"]
    rec = {"work_key": r["group"] + "|" + r["dest_name"], "batch": BATCH,
           "title": r["dest_name"], "cat": r["cat"], "conf": r["conf"],
           "bucket": r["bucket"], "src_path": src or "",
           "src_ext": r["ext"], "dest_rel": dest_rel, "state": "failed",
           "bytes": 0, "sha256": "", "note": ""}
    try:
        if os.path.exists(dst):
            # 同名已存在：同内容算幂等成功，不同内容绝不覆盖
            if os.path.getsize(dst) == os.path.getsize(src) and \
                    sha256_of(dst) == sha256_of(src):
                rec.update(state="ok", bytes=os.path.getsize(dst),
                           sha256=sha256_of(dst), note="already_present")
                return rec
            stem, ext = os.path.splitext(dest_rel)
            dest_rel = f"{stem}__{r['group'][-6:]}{ext}"
            dst = os.path.join(LIB, dest_rel)
            rec["dest_rel"] = dest_rel
            rec["note"] = "renamed_on_collision"
        h, n = copy_and_hash(src, dst)
        h2 = sha256_of(dst)
        if h != h2:
            os.remove(dst)
            rec["note"] = "hash_mismatch"
            return rec
        rec.update(state="ok", bytes=n, sha256=h)
        return rec
    except Exception as e:
        rec["note"] = f"{type(e).__name__}:{e}"[:80]
        return rec


def main(argv):
    global PLAN, CONV, SRC, LIB, LOG, DB, BATCH, WORKERS
    import argparse
    ap = argparse.ArgumentParser(description="把 keeper 复制进成品库并逐本校验")
    ap.add_argument("--plan", required=True)
    ap.add_argument("--src", required=True, help="源根目录（只读）")
    ap.add_argument("--lib", required=True, help="成品库根目录")
    ap.add_argument("--conv", default="", help="转换报告 CSV（非 txt 书取 out 列）")
    ap.add_argument("--log", required=True, help="append-only JSONL 记录")
    ap.add_argument("--db", required=True, help="台账 sqlite")
    ap.add_argument("--batch", default="G1")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--apply", action="store_true", help="不开则只演练")
    a = ap.parse_args(argv)
    PLAN, SRC, LIB, LOG, DB = a.plan, a.src, a.lib, a.log, a.db
    CONV, BATCH, WORKERS = a.conv, a.batch, max(1, a.workers)
    limit, apply = a.limit, a.apply

    rows = load_plan()
    ok = [x for x in rows if x["ok"]]
    bad = [x for x in rows if not x["ok"]]
    total = sum(os.path.getsize(x["src"]) for x in ok if x["src"] and os.path.exists(x["src"]))
    print(f"计划 {len(rows)} 本：可入库 {len(ok)}，不可入库 {len(bad)}，"
          f"合计 {total / 2 ** 30:.2f} GiB")
    if bad:
        import collections
        print("  不可入库原因：", dict(collections.Counter(x["why"] for x in bad).most_common()))

    if not apply:
        print("\n（演练模式，加 --apply 才复制）示例：")
        for x in ok[:3]:
            print("  ", x["src"], "->", x["plan"]["bucket"], "/", x["plan"]["dest_name"])
        return 0

    done = done_set()
    todo = [x for x in ok if (x["plan"]["group"] + "|" + x["plan"]["dest_name"]) not in done]
    if limit:
        todo = todo[:limit]
    print(f"已完成 {len(done)}，本轮待做 {len(todo)}", flush=True)

    con = init_db()
    lf = io.open(LOG, "a", encoding="utf-8")
    t0 = time.time()
    n_ok = n_bad = 0
    moved = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for rec in ex.map(do_one, todo):
            lf.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if rec["state"] == "ok":
                n_ok += 1
                moved += rec["bytes"]
                con.execute(
                    "INSERT OR REPLACE INTO books(batch,work_key,title,cat,conf,bucket,"
                    "src_path,src_ext,dest_rel,bytes,sha256,state,note,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))",
                    (rec["batch"], rec["work_key"], rec["title"], rec["cat"], rec["conf"],
                     rec["bucket"], rec["src_path"], rec["src_ext"], rec["dest_rel"],
                     rec["bytes"], rec["sha256"], rec["state"], rec["note"]))
            else:
                n_bad += 1
            if (n_ok + n_bad) % 200 == 0:
                lf.flush()
                con.commit()
                el = time.time() - t0
                sp = moved / 2 ** 20 / max(el, 1)
                print(f"  {n_ok + n_bad}/{len(todo)}  成功 {n_ok} 失败 {n_bad}  "
                      f"{moved / 2 ** 30:.1f} GiB  {sp:.1f} MB/s", flush=True)
    lf.flush()
    lf.close()
    con.commit()
    con.close()
    print(f"\n本轮完成：成功 {n_ok}，失败 {n_bad}，写入 {moved / 2 ** 30:.2f} GiB，"
          f"耗时 {(time.time() - t0) / 60:.1f} 分钟")
    return 0


if __name__ == "__main__":
    if "-h" in sys.argv or "--help" in sys.argv:
        print(__doc__)
        raise SystemExit(0)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
