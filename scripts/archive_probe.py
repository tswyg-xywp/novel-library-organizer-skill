# -*- coding: utf-8 -*-
r"""
压缩包【只读】探查：读 central directory 列出条目，不解压、不执行、不改源盘。

产出（都写在工作区 --out-dir 下，绝不写源目录）：
  archive_probe.json    每包汇总统计与判定
  archive_entries.csv   逐条目清单（--full 时）
用法：
  python archive_probe.py --roots G:\下载批次 --out-dir E:\_work\00_manifest --full --sample 30
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

ARCHIVE_EXT = {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso",
               ".cab", ".arj", ".001", ".z01", ".part1", ".exe"}
VOL_RE = re.compile(r"(\.part\d+|\.z\d{2}|\.\d{3})$", re.I)
SKIP_DIRS = {"$RECYCLE.BIN", "System Volume Information",
             ".Spotlight-V100", ".fseventsd"}


def restore_name(info) -> tuple[str, str]:
    """ZIP 未设 UTF-8 flag 时 zipfile 用 cp437；中文按 gbk 还原。"""
    n = info.filename
    if info.flag_bits & 0x800:
        return n, "utf8"
    try:
        return n.encode("cp437").decode("gb18030"), "gb18030"
    except (UnicodeError, LookupError):
        try:
            return n.encode("cp437").decode("utf-8"), "utf8-fallback"
        except (UnicodeError, LookupError):
            return n, "cp437(raw)"


def find_archives(roots):
    out = []
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            print("警告：源目录不存在，跳过:", root)
            continue
        for dp, ds, fs in os.walk(root):
            ds[:] = [d for d in ds if d not in SKIP_DIRS]
            for name in fs:
                ext = os.path.splitext(name)[1].lower()
                if ext in ARCHIVE_EXT or VOL_RE.search(name):
                    p = os.path.join(dp, name)
                    try:
                        out.append((os.path.getsize(p), p, ext))
                    except OSError:
                        pass
    return sorted(out, reverse=True)


def probe_zip(path, size, sample_n, full):
    t0 = time.time()
    res = {"path": path, "size": size, "type": "zip", "ok": False}
    rows = []
    try:
        with zipfile.ZipFile(path, "r") as z:
            infos = z.infolist()
            res["entry_count"] = len(infos)
            res["zip64"] = any(i.file_size >= 2**32 or i.compress_size >= 2**32
                               for i in infos)
            raw_total = sum(i.file_size for i in infos)
            comp_total = sum(i.compress_size for i in infos)
            res["uncompressed_bytes"] = raw_total
            res["compressed_bytes"] = comp_total
            res["ratio"] = round(raw_total / comp_total, 3) if comp_total else None
            res["dir_entries"] = sum(1 for i in infos if i.is_dir())
            res["encrypted_entries"] = sum(1 for i in infos if i.flag_bits & 0x1)
            ext_c, ext_b = collections.Counter(), collections.Counter()
            enc_c, method_c = collections.Counter(), collections.Counter()
            biggest, sample = [], []
            for i in infos:
                if i.is_dir():
                    continue
                name, how = restore_name(i)
                enc_c[how] += 1
                method_c[i.compress_type] += 1
                e = os.path.splitext(name)[1].lower()
                ext_c[e] += 1
                ext_b[e] += i.file_size
                biggest.append((i.file_size, name))
                if len(sample) < sample_n:
                    sample.append({"name": name, "size": i.file_size,
                                   "csize": i.compress_size,
                                   "encrypted": bool(i.flag_bits & 0x1)})
                if full:
                    rows.append((path, name, i.file_size, i.compress_size,
                                 i.compress_type, bool(i.flag_bits & 0x1),
                                 how, i.CRC))
            res.update({
                "ext_count": ext_c.most_common(25),
                "ext_bytes_gib": [(e, round(b / 1024**3, 3))
                                  for e, b in ext_b.most_common(15)],
                "name_encoding": enc_c.most_common(),
                "compress_methods": method_c.most_common(),
                "top10_biggest": [{"gib": round(s / 1024**3, 4), "name": n}
                                  for s, n in sorted(biggest, reverse=True)[:10]],
                "sample": sample,
                "elapsed_sec": round(time.time() - t0, 1),
                "ok": True,
            })
    except Exception as exc:
        res["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
    return res, rows


def probe_rar_list(path, size):
    """只读列出 rar 内容；找不到 UnRAR 时明确报出，不静默跳过。"""
    res = {"path": path, "size": size, "type": "rar", "ok": False}
    exe = None
    for cand in (r"C:\Program Files\WinRAR\UnRAR.exe",
                 r"C:\Program Files (x86)\WinRAR\UnRAR.exe", "unrar"):
        if os.path.isfile(cand) or (cand == "unrar" and _which("unrar")):
            exe = cand
            break
    if not exe:
        res["error"] = "未找到 UnRAR.exe；请安装 WinRAR 或提供 --unrar 路径"
        return res, []
    try:
        cp = subprocess.run([exe, "lb", path], capture_output=True, timeout=300)
        names = cp.stdout.decode("gbk", "replace").splitlines()
        res["entry_count"] = len([n for n in names if n.strip()])
        res["sample"] = [{"name": n} for n in names[:15]]
        res["ok"] = True
    except Exception as exc:
        res["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
    return res, []


def _which(x):
    from shutil import which
    return which(x)


def main():
    ap = argparse.ArgumentParser(description="压缩包只读探查（不解压不执行）")
    ap.add_argument("--roots", action="append", required=True, help="源目录，可重复")
    ap.add_argument("--out-dir", required=True, help="报告输出目录（工作区内）")
    ap.add_argument("--full", action="store_true", help="输出逐条目 CSV")
    ap.add_argument("--sample", type=int, default=15, help="每包抽样条目数")
    ap.add_argument("--free-gib", type=float, default=None,
                    help="目标盘可用 GiB，用于判定是否必须流式抽取")
    args = ap.parse_args()

    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    archives = find_archives(args.roots)
    print("发现压缩包/疑似分卷:", len(archives))
    results, allrows = [], []
    for size, path, ext in archives:
        print("  探查 %7.3f GiB  %s" % (size / 1024**3, path))
        if ext == ".zip" or path.lower().endswith(".zip"):
            r, rows = probe_zip(path, size, args.sample, args.full)
        elif ext == ".rar":
            r, rows = probe_rar_list(path, size)
        else:
            r = {"path": path, "size": size, "type": ext, "ok": False,
                 "error": "非 zip/rar 后端未探查；自解压 exe 只按容器只读解析，绝不执行"}
            rows = []
        if args.free_gib is not None and r.get("uncompressed_bytes"):
            need = r["uncompressed_bytes"] / 1024**3
            r["must_stream"] = need > args.free_gib * 0.7
            r["free_gib_checked"] = args.free_gib
            r["verdict"] = ("解压后 %.1f GiB > 可用 %.1f GiB×0.7 → 必须流式抽取，禁止整包解压"
                            % (need, args.free_gib)) if r["must_stream"] else "空间可容纳，仍建议流式"
        results.append(r)
        allrows.extend(rows)
        if r.get("ok"):
            print("     entries=%s uncompressed=%.2f GiB ratio=%s encrypted=%s zip64=%s" % (
                r.get("entry_count"), r.get("uncompressed_bytes", 0) / 1024**3,
                r.get("ratio"), r.get("encrypted_entries"), r.get("zip64")))
        if r.get("error"):
            print("     ERROR:", r["error"])

    with open(out / "archive_probe.json", "w", encoding="utf-8") as f:
        json.dump({"generated": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "files": results}, f, ensure_ascii=False, indent=2)
    if allrows:
        with open(out / "archive_entries.csv", "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["archive", "entry", "size", "csize", "method",
                        "encrypted", "name_encoding", "crc"])
            w.writerows(allrows)
        print("写出 archive_entries.csv 行数:", len(allrows))
    total = sum(r.get("uncompressed_bytes", 0) for r in results)
    print("=== 汇总 ===")
    print("  包数:", len(results), " 条目总数:", sum(r.get("entry_count", 0) for r in results),
          " 解压后合计: %.2f GiB" % (total / 1024**3))
    print("  报告:", out / "archive_probe.json")
    print("本脚本只读，未解压、未执行、未改动任何源文件。")


if __name__ == "__main__":
    main()
