# -*- coding: utf-8 -*-
"""跨根去重：同一 SHA256 在多处出现时，每个指纹只留一份，其余删除。

这是「文件级硬重复」去重（字节完全相同），与作品级/内容级去重是两个不同层。
不要把它用在「同书不同版本」上——那属于 compare_texts.py / score_work.py 的范畴。

保护规则（可被用户指令覆盖）：
- 路径命中 --protect 子串（默认 `_待确认`）的文件一律保留，不进删除候选。
- 某指纹同时有「受保护副本」和「正式类目副本」时，两者都留，不降级、不减少受保护内容。

四段式，每段独立可跑、可复核：
  plan   从 book_locations 生成删除候选（选保留份：路径质量评分 + 根优先级）
  verify 删前硬校验：候选与保留份重算 SHA256，双方必须在盘且字节/指纹一致；BLOCK 不删
  delete 只删 verify=OK 的候选，批量入回收站 + 同步台账（删除后逐条复核）
  stats  出统计报告

用法：
  python crossroot_dedup.py plan   --db <db> --work <dir> [--protect _待确认] [--root-prio G=0,E=1,G2=2]
  python crossroot_dedup.py verify --db <db> --work <dir> [--limit N]
  python crossroot_dedup.py delete --db <db> --work <dir> [--apply] [--batch 50]
  python crossroot_dedup.py stats  --db <db> --work <dir>
"""
import argparse
import csv
import hashlib
import io
import os
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict

sys.stdout.reconfigure(encoding="utf-8")

LEAD_NUM = re.compile(r"^\s*\d+[\s\.\-_、]")
TAG = re.compile(r"[『』【】\[\]]")
SUFFIX_N = re.compile(r"__\d+(\.[^.]+)?$", re.I)


def paths(work):
    return {k: os.path.join(work, f"dedup_{k}.csv")
            for k in ("plan", "keep", "verify", "executed")}


def sha256(p, buf=1 << 20):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(buf), b""):
            h.update(b)
    return h.hexdigest()


def cmd_plan(args):
    con = sqlite3.connect("file:" + args.db + "?mode=ro", uri=True)
    rows = con.execute("select sha256,root,path,bytes from book_locations "
                       "where sha256 is not null and sha256<>''").fetchall()
    print("位置表指纹行", len(rows), flush=True)
    g = defaultdict(list)
    for sha, root, path, b in rows:
        g[sha].append((root, path, b or 0))
    multi = {k: v for k, v in g.items() if len(v) > 1}
    print("多处出现的指纹", len(multi), flush=True)

    prio = {}
    for item in args.root_prio.split(","):
        if "=" in item:
            k, _, v = item.partition("=")
            prio[k.strip()] = int(v)

    def score(root, path):
        name = os.path.basename(path)
        stem = os.path.splitext(name)[0]
        s = 0
        if LEAD_NUM.match(stem):
            s += 10
        if SUFFIX_N.search(name):
            s += 8
        if TAG.search(name):
            s += 5
        if re.search(r"[\-\(（]\s*$", stem):
            s += 3
        s += prio.get(root, 5)
        return (s, len(name), path)

    protects = [p.strip() for p in args.protect.split(",") if p.strip()]
    is_prot = lambda p: any(x in p for x in protects)

    plan, keep_rows = [], []
    skipped = 0
    for sha, v in multi.items():
        prot = [x for x in v if is_prot(x[1])]
        norm = [x for x in v if not is_prot(x[1])]
        keepers = list(prot)
        if norm:
            nk = sorted(norm, key=lambda x: score(x[0], x[1]))
            keepers.append(nk[0])
            for root, path, b in nk[1:]:
                plan.append([sha, root, path, b, nk[0][0], nk[0][1]])
        elif len(prot) > 1:
            skipped += len(prot) - 1
        for root, path, b in keepers:
            keep_rows.append([sha, root, path, b, len(v)])

    P = paths(args.work)
    with io.open(P["plan"], "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sha256", "root", "path", "bytes", "keep_root", "keep_path"])
        w.writerows(plan)
    with io.open(P["keep"], "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sha256", "root", "path", "bytes", "copies"])
        w.writerows(keep_rows)
    print("删除候选", len(plan), "保留记录", len(keep_rows), "受保护未删", skipped, flush=True)
    print("可释放 %.2f GiB" % (sum(r[3] for r in plan) / 2**30), flush=True)
    print("删除候选中含保护子串的:", sum(1 for r in plan if is_prot(r[2])), flush=True)
    print("已写", P["plan"], P["keep"], flush=True)


def cmd_verify(args):
    P = paths(args.work)
    rows = list(csv.DictReader(io.open(P["plan"], encoding="utf-8-sig")))
    if args.limit:
        rows = rows[:args.limit]
    print("候选", len(rows), flush=True)
    t0, res, cnt = time.time(), [], Counter()
    for i, r in enumerate(rows, 1):
        cp, kp = r["path"], r["keep_path"]
        rec_b = int(r["bytes"] or 0)
        st, note = "OK", ""
        if not os.path.exists(cp):
            st, note = "BLOCK", "候选不存在"
        elif not os.path.exists(kp):
            st, note = "BLOCK", "保留份不存在"
        elif os.path.getsize(cp) != rec_b:
            st, note = "BLOCK", "候选字节不符"
        elif os.path.getsize(kp) != os.path.getsize(cp):
            st, note = "BLOCK", "保留份字节不同"
        else:
            try:
                ch, kh = sha256(cp), sha256(kp)
                if ch != r["sha256"]:
                    st, note = "BLOCK", "候选指纹不符"
                elif kh != ch:
                    st, note = "BLOCK", "保留份指纹不同"
            except Exception as e:
                st, note = "BLOCK", "读取失败 " + type(e).__name__
        cnt[st] += 1
        res.append([r["sha256"], r["root"], cp, rec_b, kp, st, note])
        if i % 500 == 0:
            print("  %d/%d %s %.1fmin" % (i, len(rows), dict(cnt), (time.time()-t0)/60), flush=True)
    with io.open(P["verify"], "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sha256", "root", "path", "bytes", "keep_path", "status", "note"])
        w.writerows(res)
    print("校验完成", dict(cnt), "%.1f min" % ((time.time()-t0)/60), flush=True)
    print("已写", P["verify"], "—— 只有 status=OK 才允许 delete", flush=True)


def cmd_delete(args):
    # 删除通道：优先 send2trash（进回收站可回滚）；不可用时打印提示并要求 --allow-hard
    try:
        from send2trash import send2trash
        trash = send2trash
    except Exception:
        if not args.allow_hard:
            raise SystemExit("send2trash 不可用；确认要永久删除请加 --allow-hard")
        trash = None

    P = paths(args.work)
    rows = list(csv.DictReader(io.open(P["verify"], encoding="utf-8-sig")))
    ok = [r for r in rows if r["status"] == "OK"]
    print("校验 OK", len(ok), "BLOCK", len(rows)-len(ok), flush=True)

    con = sqlite3.connect(args.db)
    def norm(p):
        return os.path.normpath(p).replace("/", "\\").lower()
    # books.dest_rel 反查：删除后把这些记录标 purged
    bmap = defaultdict(list)
    for rid, rel in con.execute("select id,dest_rel from books where dest_rel is not null and dest_rel<>''"):
        bmap[norm(rel)].append(rid)

    def sync_ledger(path, keep_path):
        c = con.execute("delete from book_locations where lower(replace(path,'/',?))=?", ("\\", norm(path)))
        for rid in bmap.get(norm(path), []):
            con.execute("update books set state='purged', note=? where id=?",
                        ("dup:" + keep_path, rid))
        return c.rowcount

    done = set()
    if os.path.exists(P["executed"]):
        for r in csv.DictReader(io.open(P["executed"], encoding="utf-8-sig")):
            done.add(r["path"])
    # 中断恢复：源已不存在但没记日志的按已删补记
    recover = [r for r in ok if r["path"] not in done and not os.path.exists(r["path"])]
    for r in recover:
        sync_ledger(r["path"], r["keep_path"])
    if recover:
        con.commit()
    print("中断补记", len(recover), flush=True)

    todo = [r for r in ok if r["path"] not in done]
    new = not os.path.exists(P["executed"])
    fh = io.open(P["executed"], "a", encoding="utf-8", newline="")
    w = csv.writer(fh)
    if new:
        w.writerow(["path", "root", "bytes", "sha256", "keep_path", "result", "note"])
    cnt = Counter()
    t0 = time.time()
    for i in range(0, len(todo), args.batch):
        chunk = todo[i:i+args.batch]
        batch = [r for r in chunk if os.path.exists(r["path"])]
        for r in chunk:
            if not os.path.exists(r["path"]):
                w.writerow([r["path"], r["root"], r["bytes"], r["sha256"], r["keep_path"], "skip", "源不存在"])
                cnt["skip"] += 1
        if batch and args.apply:
            paths_b = [r["path"] for r in batch]
            if trash:
                try:
                    trash(paths_b)
                except Exception:
                    for r in batch:
                        try:
                            trash(r["path"])
                        except Exception as e2:
                            w.writerow([r["path"], r["root"], r["bytes"], r["sha256"],
                                        r["keep_path"], "fail", type(e2).__name__])
                            cnt["fail"] += 1
            else:
                for r in batch:
                    os.remove(r["path"])
            for r in batch:
                if not os.path.exists(r["path"]):
                    sync_ledger(r["path"], r["keep_path"])
                    w.writerow([r["path"], r["root"], r["bytes"], r["sha256"],
                                r["keep_path"], "deleted", ""])
                    cnt["deleted"] += 1
            con.commit()
        elif batch:
            for r in batch:
                w.writerow([r["path"], r["root"], r["bytes"], r["sha256"],
                            r["keep_path"], "would_delete", "预演"])
                cnt["would_delete"] += 1
        fh.flush()
        left = [r["path"] for r in batch if os.path.exists(r["path"])]
        if left:
            print("!! 批次残留 %d，停止（见前 10 条）" % len(left), flush=True)
            for p in left[:10]:
                print("   ", p)
            break
        if (i // args.batch) % 10 == 0:
            print("  %d/%d %s %.1fmin" % (i+len(chunk), len(todo), dict(cnt), (time.time()-t0)/60), flush=True)
    fh.close()
    print("结束", dict(cnt), flush=True)
    print("模式=", "实际删除" if args.apply else "预演（默认，加 --apply 才删）", flush=True)


def cmd_stats(args):
    P = paths(args.work)
    for k in ("plan", "verify", "executed"):
        p = P[k]
        if not os.path.exists(p):
            continue
        rows = list(csv.DictReader(io.open(p, encoding="utf-8-sig")))
        key = "status" if k == "verify" else ("result" if k == "executed" else None)
        print(k, len(rows), "行", (dict(Counter(r.get(key) for r in rows)) if key else ""), flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    def common(sp):
        sp.add_argument("--db", required=True)
        sp.add_argument("--work", required=True, help="工作区（放 dedup_*.csv）")
    sp = sub.add_parser("plan")
    common(sp)
    sp.add_argument("--protect", default="_待确认", help="受保护子串，逗号分隔；传空串则关闭保护")
    sp.add_argument("--root-prio", default="", help="根优先级 G=0,E=1,G2=2，越小越优先保留")
    sp = sub.add_parser("verify")
    common(sp)
    sp.add_argument("--limit", type=int, default=0)
    sp = sub.add_parser("delete")
    common(sp)
    sp.add_argument("--apply", action="store_true")
    sp.add_argument("--batch", type=int, default=50)
    sp.add_argument("--allow-hard", action="store_true", help="send2trash 不可用时允许永久删除")
    sp = sub.add_parser("stats")
    common(sp)
    args = ap.parse_args()
    {"plan": cmd_plan, "verify": cmd_verify, "delete": cmd_delete, "stats": cmd_stats}[args.cmd](args)


if __name__ == "__main__":
    main()
