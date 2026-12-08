# -*- coding: utf-8 -*-
"""章节碎片拼合还原（默认 dry-run）：把被下载器切碎的书拼回一本。

识别特征
--------
一本书散在几十个同级目录里、每个目录几个到几十个 md、单文件几 KB。
实测 46 个目录 / 902 个文件拼回 18 本。

排序键是唯一的成败点
--------------------
**绝对不能用文件名排序。** 章号只在同一卷内有效，跨卷会重复（每卷都从第一章开始）。
必须两级键：

    (卷序号, 卷内文件序号)

- 卷序号从父目录名解析（第3卷 / 卷三 / vol_03 / 纯数字目录名）
- 卷内序号从文件名解析，解析不出用自然序 + mtime 兜底
- ml.md（简介+目录）必须排在正文之前

曾经用纯文件名排序，把《封神天子》的「完结篇」排到了第十九章前面。
改成两级键后拼出 151.8 万字、22 卷连续。

有更全版就别拼
--------------
拼合是有损操作（顺序可能错、可能重复段）。库内已有版本字数 >= 拼合预估 × 1.01，
直接 SKIP，不浪费时间去拼一个更差的版本。

用法
----
  python merge_fragments.py --roots G:\\wyg小说库-2\\小说碎片 --library E:\\wyg小说库 ^
      --out-dir E:\\_小说整理工作区\\00_manifest
  python merge_fragments.py ... --apply        # 才真正写拼合后的 txt
"""
import argparse
import csv
import os
import re
import sys
from collections import defaultdict

TXT_EXT = {".txt", ".md", ".text"}
CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
NUM = re.compile(r"(\d{1,6})")
CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
            "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNIT = {"十": 10, "百": 100, "千": 1000, "万": 10000}
VOL_HINT = re.compile(r"(?:第\s*([0-9零〇一二两三四五六七八九十百千万]{1,8})\s*[卷部册集篇]"
                      r"|(?:vol|volume|part|book)[\s._-]*(\d{1,3}))", re.I)
INTRO = re.compile(r"^(ml|mulu|目录|简介|内容简介|序|前言|封面|index)$", re.I)


def cn2int(s):
    if not s:
        return 0
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch in CN_DIGIT:
            cur = CN_DIGIT[ch]
        elif ch in CN_UNIT:
            u = CN_UNIT[ch]
            if u == 10000:
                total = (total + cur) * u
                cur = 0
            else:
                total += (cur or 1) * u
                cur = 0
        else:
            return 0
    return total + cur


def natural_key(s):
    """自然序：0003 与 3 等价，'第10章' 排在 '第9章' 之后。"""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def vol_of(dirname):
    """从目录名解析卷号；解析不出返回 None（调用方按自然序兜底）。"""
    m = VOL_HINT.search(dirname)
    if m:
        v = cn2int(m.group(1) or m.group(2))
        if v:
            return v
    if dirname.strip().isdigit():
        return int(dirname.strip())
    return None


def build_order(book, items):
    """两级排序键：卷号来自父目录名，卷内序号来自文件名。

    返回 (ordered, vol_map, ok, dirs_seen)。ok=False 表示多个卷目录中有卷号解析不出来，
    此时顺序不可信，调用方必须降级为人工复核而不是直接拼。
    """
    dirs_seen = sorted({i[0] for i in items})
    vol_map, v, ok = {}, 0, True
    for d in dirs_seen:
        base = os.path.basename(d)
        # 文件直接放在书名目录下（ml.md 常在这层）：属卷 0，不是"卷号解析失败"
        if base == book:
            vol_map[d] = 0
            continue
        vv = vol_of(base)
        if vv is None:
            if len(dirs_seen) > 1:
                ok = False
            vv = v
        vol_map[d] = vv
        v = max(v, vv)

    def key(it):
        dp, fn, p = it
        stem = os.path.splitext(fn)[0]
        intro = 0 if INTRO.match(stem) else 1     # 简介/目录排正文前
        m = NUM.search(fn)
        if m:
            idx = int(m.group(1))
        else:
            try:
                idx = os.path.getmtime(p)
            except OSError:
                idx = 0
        return (vol_map[dp], intro, idx, natural_key(fn))

    return sorted(items, key=key), vol_map, ok, dirs_seen


def read_text(path):
    with open(path, "rb", buffering=1 << 16) as f:
        data = f.read()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def main():
    ap = argparse.ArgumentParser(description="章节碎片拼合还原（默认 dry-run）")
    ap.add_argument("--roots", nargs="+", required=True, help="碎片根目录，一级子目录名视为书名")
    ap.add_argument("--library", default="", help="成品目录，用于判断是否已有更全版")
    ap.add_argument("--out-dir", default=".", help="清单输出目录")
    ap.add_argument("--min-files", type=int, default=2, help="少于这个文件数不成书，列 singleton")
    ap.add_argument("--preview", type=int, default=10, help="每组预览前 N 个文件，供人眼验排序")
    ap.add_argument("--apply", action="store_true", help="真正写拼合后的 txt（不删源碎片）")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)

    # ---- 分组：roots 下第一级目录名 = 书名 ----
    groups = defaultdict(list)      # book -> [(dirpath, filename, path)]
    for root in args.roots:
        for entry in sorted(os.listdir(root)):
            sub = os.path.join(root, entry)
            if not os.path.isdir(sub):
                continue
            for dp, dirs, files in os.walk(sub):
                for fn in files:
                    if os.path.splitext(fn)[1].lower() in TXT_EXT:
                        groups[entry].append((dp, fn, os.path.join(dp, fn)))

    print(f"{len(groups)} 个候选书名 / "
          f"{sum(len(v) for v in groups.values())} 个碎片文件")

    # ---- 库内索引（宽松：归一化书名包含匹配） ----
    lib_best = {}
    if args.library and os.path.isdir(args.library):
        for dp, dirs, files in os.walk(args.library):
            dirs[:] = [d for d in dirs if d.lower() not in
                       ("$recycle.bin", "system volume information", "_quarantine")]
            for fn in files:
                if os.path.splitext(fn)[1].lower() not in TXT_EXT:
                    continue
                p = os.path.join(dp, fn)
                try:
                    size = os.path.getsize(p)
                except OSError:
                    continue
                stem = os.path.splitext(fn)[0]
                for key in {stem, re.split(r"[-—_]", stem)[0]}:
                    if key and (key not in lib_best or size > lib_best[key]):
                        lib_best[key] = size
        print(f"库内索引 {len(lib_best)} 个书名键")

    rows, order_rows = [], []
    for book, items in sorted(groups.items()):
        if len(items) < args.min_files:
            rows.append(dict(book=book, dirs=len({i[0] for i in items}), files=len(items),
                             est_cjk="", vol_ok="", lib_better="", mode="singleton",
                             note="文件数不足，无法成书"))
            continue

        # ---- 两级排序 ----
        ordered, vol_map, ok, dirs_seen = build_order(book, items)

        est = 0
        for _dp, _fn, p in ordered:
            try:
                est += len(CJK.findall(read_text(p)))
            except OSError:
                pass

        # ---- 库内是否已有更全版（1% 门槛） ----
        cand = [lib_best[k] for k in (book, re.split(r"[-—_]", book)[0]) if k in lib_best]
        lib_better = ""
        if cand:
            # 粗略换算：库内字节 vs 拼合汉字数（汉字约 3 字节）
            lib_better = "yes" if max(cand) > est * 3 * 1.01 else ""

        mode = "skip_lib_better" if lib_better else ("merge" if ok else "review_vol_order")
        rows.append(dict(book=book, dirs=len(dirs_seen), files=len(items), est_cjk=est,
                         vol_ok=int(ok), lib_better=lib_better, mode=mode,
                         note="" if ok else "多目录但卷号解析不全，顺序需人工确认"))

        for i, (dp, fn, p) in enumerate(ordered[:args.preview], 1):
            order_rows.append(dict(book=book, seq=i, vol=vol_map[dp],
                                   dir=os.path.basename(dp), file=fn))

    with open(os.path.join(args.out_dir, "frag_groups.csv"), "w",
              encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["book", "dirs", "files", "est_cjk",
                                          "vol_ok", "lib_better", "mode", "note"])
        w.writeheader()
        w.writerows(rows)
    with open(os.path.join(args.out_dir, "frag_order_preview.csv"), "w",
              encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["book", "seq", "vol", "dir", "file"])
        w.writeheader()
        w.writerows(order_rows)

    from collections import Counter
    cnt = Counter(r["mode"] for r in rows)
    print("\n组判定：")
    for k in ("merge", "review_vol_order", "skip_lib_better", "singleton"):
        if cnt.get(k):
            print(f"  {k:<20}{cnt[k]:>4}")

    print(f"\n清单已写 {args.out_dir}\\frag_groups.csv + frag_order_preview.csv")
    print("  ← 先看 frag_order_preview.csv 的排序对不对，再考虑 --apply")

    if not args.apply:
        return 0

    # ---- apply：只拼 merge 组 ----
    todo = [r for r in rows if r["mode"] == "merge"]
    if not todo:
        print("\n没有可拼合的组（全部 skip/review/singleton）")
        return 0
    out_dir = os.path.join(args.out_dir, "_merged")
    os.makedirs(out_dir, exist_ok=True)
    done = []
    for r in todo:
        book = r["book"]
        items = groups[book]
        ordered, vol_map, _ok, _dirs = build_order(book, items)

        parts, seen_tail = [], ""
        for dp, fn, p in ordered:
            try:
                t = read_text(p).strip()
            except OSError:
                continue
            if not t:
                continue
            # 相邻重复段：同一段被切分器重复写入时去掉后者
            if seen_tail and t[:200] and t[:200] == seen_tail:
                t = t[200:].lstrip()
            seen_tail = t[-200:]
            parts.append(t)
        body = "\n\n".join(parts)
        out = os.path.join(out_dir, f"{book}.txt")
        with open(out, "w", encoding="utf-8") as f:
            f.write(body + "\n")
        got = len(CJK.findall(body))
        loss = (r["est_cjk"] - got) / r["est_cjk"] if r["est_cjk"] else 0
        done.append(dict(book=book, out=out, est_cjk=r["est_cjk"], got_cjk=got,
                         loss_pct=f"{loss:.3%}", files=r["files"]))

    with open(os.path.join(args.out_dir, "frag_merged.csv"), "w",
              encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["book", "out", "est_cjk", "got_cjk", "loss_pct", "files"])
        w.writeheader()
        w.writerows(done)
    print(f"\n[apply] 拼合 {len(done)} 本 → {out_dir}")
    bad = [d for d in done if abs(float(d["loss_pct"].rstrip('%'))) > 0.5]
    if bad:
        print(f"  [需复核] {len(bad)} 本字数差 >0.5%：")
        for d in bad[:5]:
            print(f"    {d['book']}  {d['loss_pct']}")
    print("  源碎片未删除；入库与删除另行走门禁")
    return 0


if __name__ == "__main__":
    sys.exit(main())
