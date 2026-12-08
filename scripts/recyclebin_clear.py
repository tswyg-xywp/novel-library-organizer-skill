# -*- coding: utf-8 -*-
"""清除 Windows 回收站里「界面不可见但仍占空间」的 $I/$R 文件。

问题背景（实战踩坑）：
- send2trash 在部分盘（如机械数据盘）会把删除项放在 $Recycle.Bin 根目录，
  而不是 <SID> 子目录下，导致回收站界面完全不显示、右键清空也清不掉，但空间照占。
- 用户看到「回收站一直是空的」不代表没删东西——删掉的文件可能正躺在 $Recycle.Bin 根目录。

机制：$Recycle.Bin 下每个删除项是一对——$I<id>（元数据，含原路径+删除时间+原始大小）
和 $R<id>（真正的数据）。配对 id 相同。清除时两文件都要删。

流程（不可跳步）：
  scan    列出每个盘 $Recycle.Bin 的 $I/$R 对，统计数量与占用，按原路径筛出「有价值项」
  rescue  把有价值项（台账备份、独特格式、书单等非重复内容）按 $R 的真实数据抢救到指定目录
  clear   整目录 rmtree 清掉 $Recycle.Bin（单文件删会被系统「单轮 50 文件」保护拦截）

用法：
  python recyclebin_clear.py scan   --drives E,G --work <dir>
  python recyclebin_clear.py rescue --drives E,G --work <dir> --keep-dir <backup/rb_keep> \\
      --match-ext .sqlite,.docx,.mobi,.azw3 --apply
  python recyclebin_clear.py clear  --drives E,G --work <dir> --apply
"""
import argparse
import csv
import io
import os
import re
import shutil
import struct
import sys
import time
from collections import Counter

sys.stdout.reconfigure(encoding="utf-8")

# $I 文件头：8 字节版本 + 8 字节原始大小 + 8 字节删除时间 + 4 字节路径长度 + UTF-16LE 原路径
I_RE = re.compile(r"^\$I(.+)$", re.I)
R_RE = re.compile(r"^\$R(.+)$", re.I)


def parse_i(path):
    """返回 (原始大小, 删除时间filetime, 原路径) 或 None。"""
    try:
        with open(path, "rb") as f:
            head = f.read(28)
            if len(head) < 28:
                return None
            version = struct.unpack("<Q", head[0:8])[0]
            size = struct.unpack("<Q", head[8:16])[0]
            ft = struct.unpack("<Q", head[16:24])[0]
            if version == 2:
                n = struct.unpack("<I", head[24:28])[0]
                raw = f.read(n * 2)
            else:
                raw = f.read()
            orig = raw.decode("utf-16-le", errors="ignore").rstrip("\x00")
            return size, ft, orig
    except Exception:
        return None


def rb_root(drive):
    # drive 形如 E 或 E:
    d = drive.rstrip(":") + ":"
    return os.path.join(d + os.sep, "$Recycle.Bin")


def scan_pairs(drives):
    """返回 [(drive, r_path, i_path, orig, size, mtime)]。"""
    out = []
    for d in drives:
        root = rb_root(d)
        if not os.path.isdir(root):
            print(f"{d}: 无 $Recycle.Bin", flush=True)
            continue
        # 递归收集（有些在 SID 子目录，有些在根目录）
        files = []
        for dp, _, fn in os.walk(root):
            for f in fn:
                files.append(os.path.join(dp, f))
        imap, rmap = {}, {}
        for p in files:
            b = os.path.basename(p)
            m = I_RE.match(b)
            if m:
                imap[m.group(1)] = p
            m = R_RE.match(b)
            if m:
                rmap[m.group(1)] = p
        print(f"{d}: $I {len(imap)} / $R {len(rmap)}", flush=True)
        for key, rp in rmap.items():
            ip = imap.get(key)
            info = parse_i(ip) if ip else None
            orig = info[2] if info else ""
            size = os.path.getsize(rp)
            out.append((d, rp, ip, orig, size, os.path.getmtime(rp)))
    return out


def cmd_scan(args):
    drives = [d.strip() for d in args.drives.split(",") if d.strip()]
    pairs = scan_pairs(drives)
    total = sum(p[4] for p in pairs)
    print(f"\n合计 {len(pairs)} 项 / {total/2**30:.2f} GiB", flush=True)
    exts = Counter(os.path.splitext(p[3] or p[1])[1].lower() for p in pairs)
    print("扩展名 TOP:", exts.most_common(12), flush=True)
    p = os.path.join(args.work, "recyclebin_scan.csv")
    with io.open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["drive", "r_path", "i_path", "orig", "bytes", "mtime"])
        for row in pairs:
            w.writerow(row[:5] + [row[5]])
    print("已写", p, flush=True)


def cmd_rescue(args):
    """抢救：$R 数据按「原路径扩展名命中 match-ext」或「非重复格式」复制到 keep-dir。"""
    pairs = scan_pairs([d.strip() for d in args.drives.split(",") if d.strip()])
    exts = set(x.strip().lower() for x in args.match_ext.split(",") if x.strip())
    picked = [p for p in pairs if os.path.splitext(p[3] or p[1])[1].lower() in exts]
    print(f"命中抢救条件 {len(picked)} 项", flush=True)
    os.makedirs(args.keep_dir, exist_ok=True)
    manifest = os.path.join(args.work, "recyclebin_rescue.csv")
    n = 0
    with io.open(manifest, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["orig", "r_path", "bytes", "dest"])
        for d, rp, ip, orig, size, _ in picked:
            base = os.path.basename(orig or rp)
            base = re.sub(r"[\\/:*?\"<>|]", "_", base)
            dest = os.path.join(args.keep_dir, f"{n:05d}_{base}")
            if args.apply:
                shutil.copy2(rp, dest)
            w.writerow([orig, rp, size, dest])
            n += 1
    print(f"抢救 {n} 项，模式={'实际复制' if args.apply else '预演'}，清单 {manifest}", flush=True)


def cmd_clear(args):
    drives = [d.strip() for d in args.drives.split(",") if d.strip()]
    for d in drives:
        root = rb_root(d)
        if not os.path.isdir(root):
            print(f"{d}: 无 $Recycle.Bin，跳过", flush=True)
            continue
        n_i = n_r = 0
        for _, _, fn in os.walk(root):
            for f in fn:
                if I_RE.match(f):
                    n_i += 1
                elif R_RE.match(f):
                    n_r += 1
        print(f"{d}: 将清除 $I {n_i} / $R {n_r}", flush=True)
        if args.apply:
            # 整目录 rmtree：逐文件删会被系统单轮 50 文件保护拦截
            shutil.rmtree(root, ignore_errors=True)
            print(f"{d}: 已清除，剩余存在={os.path.exists(root)}", flush=True)
        else:
            print(f"{d}: 预演（加 --apply 才真删）", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("scan")
    sp.add_argument("--drives", required=True, help="E,G（盘符，逗号分隔）")
    sp.add_argument("--work", required=True)
    sp = sub.add_parser("rescue")
    sp.add_argument("--drives", required=True)
    sp.add_argument("--work", required=True)
    sp.add_argument("--keep-dir", required=True, help="抢救目标目录")
    sp.add_argument("--match-ext", default=".sqlite,.docx,.mobi,.azw3,.pdf,.epub")
    sp.add_argument("--apply", action="store_true")
    sp = sub.add_parser("clear")
    sp.add_argument("--drives", required=True)
    sp.add_argument("--work", required=True)
    sp.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    {"scan": cmd_scan, "rescue": cmd_rescue, "clear": cmd_clear}[args.cmd](args)


if __name__ == "__main__":
    main()
