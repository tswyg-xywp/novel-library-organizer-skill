# -*- coding: utf-8 -*-
"""同书/丢内容判定（只读）：行级多重集 + 汉字总数 + 章节数，不用抽样覆盖率。

为什么不用抽样
--------------
固定步长 n-gram 采样只要两边错开一行（多一个空行、少一条水印），网格就全部错位，
覆盖率读数会塌到 0.17–0.66 —— 同一对文件实测两边的汉字总数是 910,756 = 910,756，一字不差。
覆盖率低有两种解释（内容真不同 / 采样与结构错位），抽样法无法区分，所以不用它下结论。

用法
----
  python compare_texts.py --a old.md --b new.txt --show 5
  python compare_texts.py --pairs pairs.csv --out cmp.csv [--workers 4]
  python compare_texts.py --pairs pairs.csv --out cmp.csv --only-doubt

pairs.csv 需要两列路径，列名自动识别：a/b、path_a/path_b、src/dst。
输出 verdict：identical / a_superset / b_superset / near_dup / different / inconclusive
"""
import argparse
import csv
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

# 站点水印/推广行：成品侧已清洗，原文侧仍在，整行相等比对会 100% 误报缺失
WATERMARK = re.compile(
    r"~啃?书?[^~\n]{0,40}?网|www\.[^\s\u3000]+|https?://\S+|"
    r"[（(【\[]?\s*(?:最快更新|最新更新|更新最快|无弹窗|全文阅读|手机阅读|"
    r"请收藏|求收藏|章节错误|举报|笔趣阁|顶点小说)[^）)】\]\n]{0,15}[）)】\]]?")
DROP = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]")
CHAP = re.compile(r"第\s*[0-9零一二三四五六七八九十百千万两]{1,10}\s*[章节回卷部篇集]")
CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")

MIN_LINE = 8          # 短行不进多重集：标题、分隔、广告残片会污染交集
MIN_CJK = 300         # 少于这个汉字数无判别力，直接 inconclusive
SAME = 0.995          # 行级包含率「完全包含」阈值
NEAR = 0.85           # 近似重复阈值


def read_text(path, cap=None):
    with open(path, "rb") as f:
        data = f.read() if cap is None else f.read(cap)
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def strip_watermark(text):
    return "\n".join(WATERMARK.sub("", ln) for ln in text.splitlines())


def build_profile(text):
    clean = strip_watermark(text)
    lines = []
    for ln in clean.splitlines():
        n = DROP.sub("", ln)
        if len(n) >= MIN_LINE:
            lines.append(n)
    cjk = len(CJK.findall(clean))
    return {
        "cjk": cjk,
        "distinct": len(set(CJK.findall(clean))),
        "chapters": len(CHAP.findall(clean)),
        "lines": Counter(lines),
        "line_total": len(lines),
        "head": DROP.sub("", clean)[:60],
        "tail": DROP.sub("", clean)[-60:],
    }


def sample_missing(a_lines, b_lines, k=3):
    out = []
    for ln, cnt in a_lines.items():
        miss = cnt - b_lines.get(ln, 0)
        if miss > 0:
            out.append(f"{ln[:40]}x{miss}")
            if len(out) >= k:
                break
    return " | ".join(out)


def compare(path_a, path_b):
    try:
        pa = build_profile(read_text(path_a))
        pb = build_profile(read_text(path_b))
    except OSError as e:
        return {"path_a": path_a, "path_b": path_b, "verdict": "unreadable", "note": str(e)[:80]}

    ta, tb = sum(pa["lines"].values()), sum(pb["lines"].values())
    inter = sum((pa["lines"] & pb["lines"]).values())
    # 用「行数加权」而不是「键数」：重复行（水印残片、章节名）不该只算一次
    contain_ab = round(inter / ta, 5) if ta else 0.0
    contain_ba = round(inter / tb, 5) if tb else 0.0
    gap = abs(pa["cjk"] - pb["cjk"])
    base = max(pa["cjk"], pb["cjk"]) or 1
    gap_pct = round(gap / base * 100, 4)

    if min(pa["cjk"], pb["cjk"]) < MIN_CJK:
        verdict, note = "inconclusive", "短文本，汉字数不足"
    elif pa["cjk"] == pb["cjk"] and contain_ab >= SAME and contain_ba >= SAME:
        verdict, note = "identical", "汉字总数相等且行全部互含"
    elif pa["cjk"] > pb["cjk"] and contain_ba >= SAME:
        verdict, note = "a_superset", "B 的行全部出现在 A，A 更大"
    elif pb["cjk"] > pa["cjk"] and contain_ab >= SAME:
        verdict, note = "b_superset", "A 的行全部出现在 B，B 更大"
    elif max(contain_ab, contain_ba) >= NEAR:
        verdict, note = "near_dup", "高度重叠但不完全包含，需人工"
    else:
        verdict, note = "different", "行级重叠不足"

    if verdict in ("identical", "a_superset", "b_superset") and pa["chapters"] != pb["chapters"]:
        note += f"；章节数 {pa['chapters']} vs {pb['chapters']} 不一致，抽看章标题"

    head_hit = (pa["head"] and pa["head"] in (pb["head"] + pb["tail"])) or \
               (pb["head"] and pb["head"] in (pa["head"] + pa["tail"]))
    head_hit = 1 if head_hit else 0

    return {
        "path_a": path_a, "path_b": path_b,
        "cjk_a": pa["cjk"], "cjk_b": pb["cjk"], "cjk_gap_pct": gap_pct,
        "lines_a": ta, "lines_b": tb,
        "contain_ab": contain_ab, "contain_ba": contain_ba,
        "chap_a": pa["chapters"], "chap_b": pb["chapters"],
        "head_hit": int(head_hit), "verdict": verdict,
        "missing_in_b": sample_missing(pa["lines"], pb["lines"]),
        "missing_in_a": sample_missing(pb["lines"], pa["lines"]),
        "note": note,
    }


def read_pairs(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        cols = rd.fieldnames or []
        for cand in (("a", "b"), ("path_a", "path_b"), ("src", "dst"), ("old", "new")):
            if all(c in cols for c in cand):
                pairs = [(r[cand[0]], r[cand[1]]) for r in rd if r.get(cand[0]) and r.get(cand[1])]
                return pairs
    raise SystemExit(f"清单需要两列路径（a,b / path_a,path_b / src,dst），实际列：{cols}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="同书/丢内容判定（只读）")
    ap.add_argument("--a")
    ap.add_argument("--b")
    ap.add_argument("--pairs", help="CSV，含两列路径")
    ap.add_argument("--out", help="输出 CSV")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--show", type=int, default=0, help="单文件模式打印前 N 行缺失样本")
    ap.add_argument("--only-doubt", action="store_true", help="只输出非 identical 的结果")
    args = ap.parse_args(argv)

    if args.a and args.b:
        r = compare(args.a, args.b)
        for k, v in r.items():
            print(f"{k:14s} {v}")
        if args.show and r.get("missing_in_b"):
            print("\nB 里找不到的 A 行（前几条）：")
            for s in r["missing_in_b"].split(" | ")[: args.show]:
                print("  -", s)
        return 0 if r["verdict"] in ("identical", "a_superset", "b_superset") else 2

    if not args.pairs:
        ap.error("需要 --a/--b 或 --pairs")
    pairs = read_pairs(args.pairs)
    if args.limit:
        pairs = pairs[: args.limit]
    print(f"待比对 {len(pairs)} 对", flush=True)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        rows = list(ex.map(lambda p: compare(p[0], p[1]), pairs))

    dist = Counter(r["verdict"] for r in rows)
    print("判定分布：" + ", ".join(f"{k}={v}" for k, v in sorted(dist.items())))

    if args.out:
        out_rows = [r for r in rows if not (args.only_doubt and r["verdict"] == "identical")]
        cols = ["path_a", "path_b", "cjk_a", "cjk_b", "cjk_gap_pct", "lines_a", "lines_b",
                "contain_ab", "contain_ba", "chap_a", "chap_b", "head_hit", "verdict",
                "missing_in_b", "missing_in_a", "note"]
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(out_rows)
        print("已写出", args.out, f"({len(out_rows)} 行)")

    bad = dist.get("different", 0) + dist.get("inconclusive", 0) + dist.get("unreadable", 0)
    return 2 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
