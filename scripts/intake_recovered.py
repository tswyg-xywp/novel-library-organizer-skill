# -*- coding: utf-8 -*-
"""补录批次比对（默认 dry-run）：判断 recovered/补下载 目录里的书值不值得入库。

核心认知
--------
出现 `_recovered_日期`、`_补下载`、`_final` 这类目录时，默认假设是「内容库内大多已有」。
实测 320 本 recovered 里只有 23 本值得留（20 新书 + 3 更全），其余 297 本库内都有。
整批直接入库会凭空制造 297 组重复，往后每轮去重都要重新处理。

「更全」必须双条件
------------------
    更全 = 字数增幅 >= --min-gain (默认 1%)  且  末章号 > 库内末章号

只看章号会翻车：中文数字「第一百零八章」与「第108章」格式差异，曾算出「新版多 1908 章」。
只看字数会翻车：灌水版/广告版/合集版更长但更差。

判定
----
  new              库内无同名候选人 → 入库
  upgrade          双条件满足 → 入库覆盖，旧版进 _quarantine/retired/
  review           字数领先但末章号不更大（可能增补也可能删减）→ 人工
  skip_dup         字数差 < min-gain → 不动
  skip_inferior    库内更全 → 不动
  convert_then     格式不同无法直接比 → 先转 txt 再走本矩阵

用法
----
  python intake_recovered.py --src G:\\wyg小说库-2\\_recovered_20261118 ^
      --library E:\\wyg小说库 --out-dir E:\\_小说整理工作区\\00_manifest
  python intake_recovered.py ... --apply      # 才真正复制入库（仍然不删源）
"""
import argparse
import csv
import hashlib
import os
import re
import shutil
import sys
from collections import defaultdict

TXT_EXT = {".txt", ".md", ".text"}
BOOK_EXT = {".txt", ".md", ".epub", ".mobi", ".azw3", ".pdf", ".djvu"}
CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
# 章号：容忍「第 12 章」「第108回」「第一百零八节」「Chapter 12」
CHAP = re.compile(
    r"(?:第\s*([0-9零〇一二两三四五六七八九十百千万]{1,12})\s*[章节回话集部篇]"
    r"|Chapter\s*(\d{1,5}))", re.I)
CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
            "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNIT = {"十": 10, "百": 100, "千": 1000, "万": 10000}
# 书名归一化：只用来缩小比对范围，绝不用于判同一（见 text_integrity.md）
NOISE = re.compile(
    r"[（(【\[][^）)】\]]{0,30}(?:完结|全本|全集|番外|精校|无删减|校对|TXT|txt)[^）)】\]]{0,10}[）)】\]]|"
    r"\s*[-—_]\s*[^-—_]{1,20}$")   # 去掉「- 作者名」尾缀（作者另行处理更稳，这里只做宽松匹配）
BAD = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]")


def cn2int(s):
    """中文数字转整数；纯阿拉伯直接 int。『一百零八』→108。"""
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


def read_text(path):
    with open(path, "rb") as f:
        data = f.read()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def profile(path):
    """一次读盘同时得到：汉字数、章节数、末章号。"""
    try:
        t = read_text(path)
    except OSError as e:
        return None, {"error": str(e)}
    cjk = len(CJK.findall(t))
    nums = []
    for m in CHAP.finditer(t):
        v = cn2int(m.group(1) or m.group(2))
        if v:
            nums.append(v)
    return t, {
        "cjk": cjk,
        "chap_count": len(nums),
        "last_chap": max(nums) if nums else 0,
        "bytes": os.path.getsize(path),
    }


def norm_title(name):
    s = os.path.splitext(name)[0]
    s = NOISE.sub("", s)
    return BAD.sub("", s).lower()


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description="补录批次比对（默认 dry-run）")
    ap.add_argument("--src", required=True, help="补录目录，如 .../_recovered_20261118")
    ap.add_argument("--library", required=True, help="成品目录")
    ap.add_argument("--out-dir", default=".", help="清单输出目录")
    ap.add_argument("--min-gain", type=float, default=0.01,
                    help="字数领先阈值，默认 1%%；低于此值一律不动")
    ap.add_argument("--apply", action="store_true", help="真正复制 new/upgrade 入库（仍不删源）")
    ap.add_argument("--quarantine", default="", help="upgrade 时旧版移入的隔离目录")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)

    # ---- 建库内索引：归一化书名 → [路径] ----
    print("扫描成品库…")
    lib_index = defaultdict(list)
    for root, dirs, files in os.walk(args.library):
        dirs[:] = [d for d in dirs if d.lower() not in
                   ("$recycle.bin", "system volume information", "_quarantine")]
        for fn in files:
            if os.path.splitext(fn)[1].lower() in BOOK_EXT:
                lib_index[norm_title(fn)].append(os.path.join(root, fn))
    print(f"  库内索引 {len(lib_index)} 个书名键")

    srcs = []
    for root, _d, files in os.walk(args.src):
        for fn in files:
            if os.path.splitext(fn)[1].lower() in BOOK_EXT:
                srcs.append(os.path.join(root, fn))
    print(f"补录文件 {len(srcs)} 个")

    rows, need_convert = [], []
    for i, sp in enumerate(srcs, 1):
        fn = os.path.basename(sp)
        title = os.path.splitext(fn)[0]
        key = norm_title(fn)
        cands = lib_index.get(key, [])
        if i % 50 == 0 or i == len(srcs):
            print(f"  {i}/{len(srcs)}", end="\r")

        if not cands:
            rows.append(dict(book=title, src=sp, dst="", mode="new", gain="",
                             src_cjk="", lib_cjk="", src_last="", lib_last="", note="库内无同名候选"))
            continue

        # 同名候选可能有多个，取字数最大的那个当「库内版本」
        s_text, s_p = profile(sp)
        if s_p is None or "error" in s_p:
            rows.append(dict(book=title, src=sp, dst=cands[0], mode="review", gain="",
                             src_cjk="", lib_cjk="", src_last="", lib_last="",
                             note=f"读源失败：{s_p.get('error')}"))
            continue

        best = None
        for cp in cands:
            _t, c_p = profile(cp)
            if c_p is None or "error" in c_p:
                continue
            if best is None or c_p["cjk"] > best[1]["cjk"]:
                best = (cp, c_p)
        if best is None:
            rows.append(dict(book=title, src=sp, dst=cands[0], mode="review", gain="",
                             src_cjk=s_p["cjk"], lib_cjk="", src_last=s_p["last_chap"], lib_last="",
                             note="库内候选全不可读"))
            continue

        cp, c_p = best
        if os.path.splitext(sp)[1].lower() not in TXT_EXT:
            need_convert.append((sp, cp, s_p["cjk"], c_p["cjk"]))
            rows.append(dict(book=title, src=sp, dst=cp, mode="convert_then", gain="",
                             src_cjk=s_p["cjk"], lib_cjk=c_p["cjk"],
                             src_last=s_p["last_chap"], lib_last=c_p["last_chap"],
                             note="格式非纯文本，转 txt 后再判"))
            continue

        gain = (s_p["cjk"] - c_p["cjk"]) / c_p["cjk"] if c_p["cjk"] else 1.0
        if gain >= args.min_gain and s_p["last_chap"] > c_p["last_chap"]:
            mode, note = "upgrade", f"字数+{gain:.1%} 且末章 {c_p['last_chap']}→{s_p['last_chap']}"
        elif gain >= args.min_gain:
            mode, note = "review", f"字数+{gain:.1%} 但末章 {c_p['last_chap']}→{s_p['last_chap']} 不更大"
        elif gain <= -args.min_gain:
            mode, note = "skip_inferior", f"库内更全 {-gain:.1%}"
        else:
            mode, note = "skip_dup", "字数差在阈值内"

        rows.append(dict(book=title, src=sp, dst=cp, mode=mode, gain=f"{gain:.4f}",
                         src_cjk=s_p["cjk"], lib_cjk=c_p["cjk"],
                         src_last=s_p["last_chap"], lib_last=c_p["last_chap"], note=note))

    # ---- 落盘 ----
    for r in rows:
        if r["dst"]:
            r["dst"] = os.path.normpath(r["dst"])
    out_csv = os.path.join(args.out_dir, "intake_decision.csv")
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["book", "src", "dst", "mode", "gain",
                                          "src_cjk", "lib_cjk", "src_last", "lib_last", "note"])
        w.writeheader()
        w.writerows(rows)

    from collections import Counter
    cnt = Counter(r["mode"] for r in rows)
    print("\n判定分布：")
    for k in ("new", "upgrade", "review", "skip_dup", "skip_inferior", "convert_then"):
        if cnt.get(k):
            print(f"  {k:<16}{cnt[k]:>5}")

    # ---- 断言：守恒 ----
    if sum(cnt.values()) != len(srcs):
        print(f"\n[断言失败] 判定数 {sum(cnt.values())} != 源文件数 {len(srcs)}")
        return 2

    keep = [r for r in rows if r["mode"] in ("new", "upgrade")]
    print(f"\n值得入库：{len(keep)} 本；其余 {len(srcs) - len(keep)} 本库内已有 → 源目录可整体清理")

    if not args.apply:
        print(f"\n[dry-run] 判定表已写 {out_csv}")
        print("  加 --apply 才复制入库（仍然不删源；删除另行走门禁）")
        return 0

    # ---- apply 前的安全门 ----
    upgrades = [r for r in keep if r["mode"] == "upgrade"]
    if upgrades and not args.quarantine:
        # 没有隔离目录就等于直接覆盖旧版 = 唯一副本被抹掉，不允许
        print(f"\n[拒绝执行] 有 {len(upgrades)} 本 upgrade，但没给 --quarantine。")
        print("  upgrade 会把旧版覆盖掉，旧版必须先移入隔离目录。")
        print("  加 --quarantine <隔离目录> 再跑；或先只复制 new，upgrade 单独处理。")
        return 3

    # ---- apply：只复制 new/upgrade ----
    written = []
    for r in keep:
        if r["mode"] == "upgrade" and r["dst"]:
            dst = r["dst"]
        else:
            # new 不猜分类（自动分类实测上限 70%），统一进 _inbox 等归位
            dst = os.path.join(args.library, "_inbox", os.path.basename(r["src"]))
        dst = os.path.normpath(dst)
        if r["mode"] == "upgrade" and r["dst"]:
            q = os.path.join(args.quarantine, os.path.basename(r["dst"]))
            os.makedirs(os.path.dirname(q), exist_ok=True)
            if os.path.exists(r["dst"]) and not os.path.exists(q):
                shutil.move(r["dst"], q)
                print(f"  旧版进隔离：{q}")
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        base, ext = os.path.splitext(dst)
        n = 2
        while os.path.exists(dst) and r["mode"] == "new":
            dst = f"{base}__{n}{ext}"
            n += 1
        shutil.copy2(r["src"], dst)
        ok = sha256(r["src"]) == sha256(dst)
        written.append(dict(book=r["book"], src=r["src"], dst=dst, mode=r["mode"], sha_ok=int(ok)))
        if not ok:
            print(f"  [✗] SHA256 不符：{dst}")

    w_csv = os.path.join(args.out_dir, "intake_written.csv")
    with open(w_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["book", "src", "dst", "mode", "sha_ok"])
        w.writeheader()
        w.writerows(written)

    bad = [x for x in written if not x["sha_ok"]]
    print(f"\n[apply] 入库 {len(written)} 本，SHA256 失败 {len(bad)} 本")
    print(f"  清单 {w_csv}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
