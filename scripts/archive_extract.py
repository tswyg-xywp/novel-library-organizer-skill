# -*- coding: utf-8 -*-
r"""
压缩包【流式抽取】：逐条目读入内存 → 编码归一 → SHA256 → 只写 keeper。
默认 dry-run，零产出；--apply 才写新文件，绝不删源、绝不整包解压、绝不执行 exe。

前置：先跑 archive_probe.py --full 得到 archive_entries.csv 与 archive_probe.json。
用法：
  python archive_extract.py --probe <archive_probe.json> --entries <archive_entries.csv> \
      --out-dir <staging/成品目录> --work <工作区> --rules <规则文件> [--keeper keeper.csv] \
      [--limit 200] [--apply]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
import zipfile
from collections import Counter
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

BOOK_EXT = {".txt", ".md", ".epub", ".mobi", ".azw3", ".azw", ".pdf", ".html", ".htm"}
CHAP_RE = re.compile(r"^\s*(第[零〇一二三四五六七八九十百千万0-9]+[章节卷部篇回集]|Chapter\s+\d+)",
                     re.I | re.M)
ILLEGAL = re.compile(r'[<>:"|?*\x00-\x1f]')
RESERVED = {"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "LPT1", "LPT2"}


def rules_hash(paths):
    h = hashlib.sha256()
    for p in sorted(paths or []):
        fp = Path(p)
        h.update(fp.name.encode("utf-8"))
        if fp.is_file():
            h.update(fp.read_bytes())
    return h.hexdigest()[:16]


def restore_name(info):
    n = info.filename
    if info.flag_bits & 0x800:
        return n
    try:
        return n.encode("cp437").decode("gb18030")
    except (UnicodeError, LookupError):
        return n


def normalize_text(raw: bytes):
    """返回 (text, encoding)。先看 BOM → NUL 启发式判 UTF-16 → 候选解码打分。"""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", "replace"), "utf-8-sig"
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", "replace"), "utf-16-le-bom"
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", "replace"), "utf-16-be-bom"
    head = raw[:1024]
    has_nul = b"\x00" in head
    if has_nul:
        n_even, n_odd = len(head[0::2]), len(head[1::2])
        even = head[0::2].count(0) / max(1, n_even)
        odd = head[1::2].count(0) / max(1, n_odd)
        # 中文为主的 UTF-16 里 NUL 可能只占 1~5%，不能只靠整体 NUL 比例；
        # 只要某一奇偶位明显偏向 0，或整体 NUL 超过 15%，就走 UTF-16 快速路径。
        if max(even, odd) > 0.5 or head.count(0) / len(head) > 0.15:
            enc = "utf-16-be" if even > odd else "utf-16-le"
            return raw.decode(enc, "replace"), enc + "-nobom"

    def score(s):
        cjk = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff")
        ctrl = sum(1 for ch in s if ord(ch) < 32 and ch not in "\r\n\t")
        bad = s.count("\ufffd") * 4 + ctrl * 2
        return (cjk - bad) / max(1, len(s))

    # 只有确实含 NUL 才把 UTF-16 放进候选：任何偶数字节流都能被 UTF-16 解出，
    # 无条件加入会让纯 ASCII 的 XML/OPF 被误判成 UTF-16 乱码（EPUB 解析实测踩过）。
    # 有 NUL 时让「中文占比 − 控制字符/替换符」自然选出正确字节序。
    encs = ("utf-8", "gb18030", "big5")
    if has_nul:
        encs = encs + ("utf-16-le", "utf-16-be")
    best, best_enc, best_score = "", "replace", -1e9
    for enc in encs:
        try:
            s = raw.decode(enc)
        except UnicodeError:
            continue
        v = score(s)
        if v > best_score:
            best, best_enc, best_score = s, enc, v
    if not best:
        best = raw.decode("utf-8", "replace")
    return best, best_enc


def safe_target(out_dir: Path, entry: str, used: set) -> Path | None:
    """归一化并校验条目名不会越出目标目录。"""
    e = entry.replace("/", os.sep).replace("\\", os.sep)
    raw_parts = e.split(os.sep)
    # 出现 .. 或盘符/UNC 前缀一律拒绝，不做「清洗后照写」这种语义改变
    if ".." in raw_parts or (len(e) > 1 and e[1] == ":") or e.startswith("\\\\"):
        return None
    parts = []
    for part in raw_parts:
        if part in ("", "."):
            continue
        part = ILLEGAL.sub("_", part).rstrip(" .")
        if not part:
            continue
        if part.split(".")[0].upper() in RESERVED:
            part = "_" + part
        parts.append(part)
    if not parts:
        return None
    rel = os.sep.join(parts)
    dst = (out_dir / rel).resolve()
    try:
        dst.relative_to(out_dir.resolve())
    except ValueError:
        return None
    if len(str(dst)) > 250:
        stem = ILLEGAL.sub("_", parts[-1])[:80]
        dst = out_dir / ("_long_" + hashlib.sha1(entry.encode("utf-8", "replace")).hexdigest()[:12]
                         + "_" + stem)
    base, ext = os.path.splitext(str(dst))
    k, cand = 2, dst
    while str(cand) in used or cand.exists():
        cand = Path("%s__%d%s" % (base, k, ext))
        k += 1
    used.add(str(cand))
    return cand


def features(text):
    lines = text.splitlines()
    nonempty = [x.strip() for x in lines if x.strip()]
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return {
        "chars": len(text), "cjk": cjk,
        "cjk_ratio": round(cjk / max(1, len(text)), 4),
        "lines": len(lines), "nonempty": len(nonempty),
        "chapters": len(CHAP_RE.findall(text)),
        "replacement": text.count("\ufffd"),
        "head": " | ".join(nonempty[:2])[:120],
    }


def load_done(fp: Path):
    done = set()
    if not fp.is_file():
        return done
    with open(fp, encoding="utf-8") as f:
        for line in f:  # 半行单独解析，坏行跳过并重跑
            try:
                done.add(json.loads(line)["id"])
            except Exception:
                continue
    return done


def main():
    ap = argparse.ArgumentParser(description="压缩包流式抽取（默认 dry-run）")
    ap.add_argument("--probe", required=True, help="archive_probe.json")
    ap.add_argument("--entries", required=True, help="archive_entries.csv（--full 产出）")
    ap.add_argument("--out-dir", required=True, help="目标目录（staging 或成品库）")
    ap.add_argument("--work", required=True, help="工作区（checkpoint/报告写这里）")
    ap.add_argument("--rules", action="append", default=[], help="规则文件，参与 rules_hash")
    ap.add_argument("--keeper", default=None, help="可选：只处理这些条目，CSV 含 archive/entry 列")
    ap.add_argument("--limit", type=int, default=200, help="本批处理条数，默认 200")
    ap.add_argument("--max-entry-mib", type=int, default=512, help="单条目解压后上限 MiB")
    ap.add_argument("--apply", action="store_true", help="显式开启写动作")
    args = ap.parse_args()

    apply = args.apply
    out_dir = Path(args.out_dir)
    work = Path(args.work)
    rh = rules_hash(args.rules + [__file__])
    ck_dir = work / "logs" / "checkpoints" / "archive_extract" / rh
    done_fp = ck_dir / "done.jsonl"
    done = load_done(done_fp)

    with open(args.entries, encoding="utf-8-sig", newline="") as f:
        entries = list(csv.DictReader(f))
    keep = None
    if args.keeper and Path(args.keeper).is_file():
        with open(args.keeper, encoding="utf-8-sig", newline="") as f:
            keep = {(r["archive"], r["entry"]) for r in csv.DictReader(f)}

    pending = []
    for r in entries:
        key = "%s|%s|%s|%s" % (r["archive"], r["entry"], r.get("crc", ""), rh)
        if key in done:
            continue
        if r.get("encrypted", "").lower() in ("true", "1"):
            continue
        if os.path.splitext(r["entry"])[1].lower() not in BOOK_EXT:
            continue
        if keep is not None and (r["archive"], r["entry"]) not in keep:
            continue
        pending.append(r)
    pending = pending[:args.limit]
    print("规则哈希:", rh, " 已完成:", len(done), " 本批待办:", len(pending),
          " 模式:", "APPLY" if apply else "DRY-RUN")

    # 按包缓存 ZipFile 与「还原名 → ZipInfo」映射
    zcache, namemap = {}, {}
    for ar in sorted({r["archive"] for r in pending}):
        if not ar.lower().endswith(".zip"):
            continue
        try:
            z = zipfile.ZipFile(ar, "r")
            zcache[ar] = z
            namemap[ar] = {restore_name(i): i for i in z.infolist()}
        except Exception as exc:
            print("系统性失败：无法打开压缩包 %s (%s)。停机。" % (ar, exc))
            return 2

    used, report, tally = set(), [], Counter()
    for r in pending:
        ar, entry = r["archive"], r["entry"]
        key = "%s|%s|%s|%s" % (ar, entry, r.get("crc", ""), rh)
        row = {"archive": os.path.basename(ar), "entry": entry,
               "size": r.get("size"), "result": "", "reason": "", "encoding": "",
               "sha256": "", "dst": ""}
        try:
            if ar not in zcache:
                raise RuntimeError("非 zip 容器或打开失败")
            info = namemap[ar].get(entry)
            if info is None:
                raise RuntimeError("条目名无法在 central directory 中匹配")
            if info.file_size > args.max_entry_mib * 1024**2:
                raise RuntimeError("条目超过 %d MiB 上限，进人工桶" % args.max_entry_mib)
            dst = safe_target(out_dir, entry, used)
            if dst is None:
                raise RuntimeError("条目路径越界，拒绝写出")
            with zcache[ar].open(info, "r") as fh:
                raw = fh.read()
            text, enc = normalize_text(raw)
            row["encoding"] = enc
            row["sha256"] = hashlib.sha256(raw).hexdigest()
            ft = features(text)
            row.update({k: ft[k] for k in ("chars", "cjk_ratio", "lines", "chapters", "replacement", "head")})
            if ft["replacement"] > 0 or ft["cjk_ratio"] < 0.05:
                raise RuntimeError("解码质量不达标（替换符或中文占比），进人工桶")
            row["dst"] = str(dst)
            if apply:
                dst.parent.mkdir(parents=True, exist_ok=True)
                with open(dst, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
                # 回读断言：写出的内容与原文本一致
                if Path(dst).read_text(encoding="utf-8") != text:
                    raise RuntimeError("写出回读不一致")
                ck_dir.mkdir(parents=True, exist_ok=True)
                with open(done_fp, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"id": key, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                                        "result": "ok"}, ensure_ascii=False) + "\n")
            row["result"] = "ok"
            tally["ok"] += 1
        except Exception as exc:
            row["result"] = "fail"
            row["reason"] = "%s: %s" % (type(exc).__name__, str(exc)[:160])
            tally["fail"] += 1
            if apply:
                ck_dir.mkdir(parents=True, exist_ok=True)
                with open(done_fp, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"id": key, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                                        "result": "fail", "reason": row["reason"]},
                                       ensure_ascii=False) + "\n")
        report.append(row)

    for z in zcache.values():
        z.close()
    print("=== 批末 ===", "成功 %d / 失败 %d / 剩余 %d" % (
        tally["ok"], tally["fail"], max(0, len(entries) - len(done) - len(pending))))
    print("编码分布:", dict(Counter(r["encoding"] for r in report if r["encoding"])))
    for r in report:
        if r["result"] == "fail":
            print("  [✗]", r["entry"][:60], r["reason"])
    if apply:
        rp = work / "00_manifest" / "archive_extract_report.csv"
        rp.parent.mkdir(parents=True, exist_ok=True)
        keys = ["archive", "entry", "size", "result", "reason", "encoding", "sha256",
                "dst", "chars", "cjk_ratio", "lines", "chapters", "replacement", "head"]
        with open(rp, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
            w.writeheader(); w.writerows(report)
        print("报告:", rp)
    else:
        print("DRY-RUN：未写出任何文件、未写 checkpoint、未改动源压缩包。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
