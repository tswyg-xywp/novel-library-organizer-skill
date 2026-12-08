#!/usr/bin/env python3
"""
Score candidate files by CONTENT QUALITY after plain-text normalization,
then pick one keeper per work group.

Read-only by default: it only reads the candidate files and prints a summary.
With --apply it writes two CSV reports into the workspace. It NEVER moves,
renames, converts or deletes any novel file.

Input CSV needs: id, path (or src_path); optional: title, author, work_id,
source_priority, size. Extra columns are ignored.

Usage:
  python score_work.py --input candidates.csv --out quality.csv \
      --decisions work_decisions.csv --rules rules.txt [--apply] [--json]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import sys
import unicodedata
from collections import Counter

MAX_BYTES = 64 * 1024 * 1024
CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
CN_NUM = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
          "七": 7, "八": 8, "九": 9, "十": 10, "百": 100, "千": 1000,
          "万": 10000, "亿": 100000000}
CHAPTER_RE = re.compile(
    r"^[ \t　]*[【\[「]?[ \t]*第[ \t]*([零一二三四五六七八九十百千万亿\d]+)"
    r"[ \t]*[章节回卷集部篇].*$|^[ \t]*[Cc]hapter[ \t]+\d+.*$",
    re.M)
AD_RE = re.compile(
    r"本书来自|最新网址|收藏本站|无弹窗|全文阅读|手机阅读|请记住|首发|"
    r"https?://|www\.|本站|盗版|更多小说|Txt下载|txt下载|电子书下载", re.I)
ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
MOJIBAKE_RE = re.compile(r"[À-ÿ\u00a0-\u00bf]{2,}|âœ|æ—|ï»¿|锟斤拷|烫烫烫")
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
DECOR_RE = re.compile(r"^[ \t]*(?:[=\-*_~]{3,}|[·•]{3,})[ \t]*$")
MD_LINK_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def decode(raw: bytes) -> tuple[str, str]:
    """Return (text, encoding). Never raise on bad bytes; record the fallback."""
    for enc in ("utf-8", "utf-8-sig", "gb18030", "big5"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), "utf-8+replace"


def chinese_to_int(s: str) -> int:
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        v = CN_NUM.get(ch)
        if v is None:
            continue
        if v >= 10:
            cur = (cur or 1) * v
            total += cur
            cur = 0
        else:
            cur = v
    return total + cur


def chapter_stats(text: str) -> dict:
    nums: list[int] = []
    titles = 0
    for m in CHAPTER_RE.finditer(text):
        titles += 1
        g = m.group(1)
        if g:
            nums.append(chinese_to_int(g))
    missing = duplicated = descending = 0
    if len(nums) >= 2:
        span = max(nums) - min(nums) + 1
        present = set(nums)
        missing = max(0, span - len(present)) if span < 100000 else 0
        duplicated = len(nums) - len(present)
        descending = sum(1 for a, b in zip(nums, nums[1:]) if b < a)
    return {"titles": titles, "numbered": len(nums), "missing": missing,
            "duplicated": duplicated, "descending": descending,
            "max": max(nums) if nums else 0}


def ngram_repeat_ratio(text: str, n: int = 5, limit: int = 200000) -> float:
    s = text[:limit]
    if len(s) < n * 2:
        return 0.0
    grams = [s[i:i + n] for i in range(len(s) - n + 1)]
    c = Counter(grams)
    return sum(v - 1 for v in c.values() if v > 1) / max(len(grams), 1)


def evenly_spaced_cv(text: str, points: int) -> float:
    """Coefficient of variation of non-space chars across N equally spaced chunks."""
    if points < 2 or not text:
        return 0.0
    step = max(1, len(text) // points)
    counts = []
    for i in range(points):
        chunk = text[i * step:(i + 1) * step]
        counts.append(len(re.sub(r"\s", "", chunk)))
    mean = sum(counts) / len(counts)
    if mean < 1:
        return 1.0
    var = sum((c - mean) ** 2 for c in counts) / len(counts)
    return math.sqrt(var) / mean


def score_file(row: dict, sample_points: int) -> dict:
    path = row["path"]
    out = {"id": row.get("id", ""), "path": path, "title": row.get("title", ""),
           "work_id": row.get("work_id", ""), "author": row.get("author", "")}
    if not os.path.isfile(path):
        out.update({"score": 0.0, "decision": "missing", "penalties": "file not found"})
        return out
    size = os.path.getsize(path)
    out["size"] = size
    if size > MAX_BYTES:
        out.update({"score": 0.0, "decision": "too_large",
                    "penalties": f"size {size} exceeds {MAX_BYTES}"})
        return out
    with open(path, "rb") as f:
        raw = f.read()
    text, enc = decode(raw)
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    out["encoding"] = enc
    total = max(len(text), 1)
    lines = text.split("\n")

    cjk = len(CJK_RE.findall(text))
    repl = text.count("\ufffd")
    ctrl = len(CTRL_RE.findall(text))
    moji = len(MOJIBAKE_RE.findall(text))
    zero = len(ZERO_WIDTH_RE.findall(text))
    ad_lines = sum(1 for ln in lines if AD_RE.search(ln) and len(ln.strip()) < 80)
    decor_lines = sum(1 for ln in lines if DECOR_RE.match(ln))
    dup_lines = sum(1 for a, b in zip(lines, lines[1:]) if a.strip() and a == b)
    ch = chapter_stats(text)
    repeat = ngram_repeat_ratio(text)
    cv = evenly_spaced_cv(text, sample_points)

    body_lines = [ln for ln in lines
                  if not (AD_RE.search(ln) and len(ln.strip()) < 80)
                  and not DECOR_RE.match(ln)]
    effective = len(re.sub(r"\s", "", "\n".join(body_lines)))
    # Files normally end with a trailing newline, so body_lines[-1] is an EMPTY
    # string. Use the last non-empty line instead, otherwise every file loses
    # the tail_ok bonus and 0.15 coverage for no reason.
    nonempty = [ln for ln in body_lines if ln.strip()]
    head_ok = bool(nonempty)
    tail_ok = bool(nonempty) and \
        text.rstrip().endswith(("。", "！", "？", "」", "』", "”", "）", ".", "!", "?", "…"))

    cjk_ratio = cjk / total
    repl_ratio = repl / total
    ctrl_ratio = ctrl / total
    moji_ratio = moji / total
    zero_ratio = zero / total
    ad_ratio = ad_lines / max(len(lines), 1)
    dup_ratio = dup_lines / max(len(lines), 1)

    # --- coverage (35) ---
    # Missing chapters are scored as a FRACTION of the work, not a flat per-chapter
    # fee: losing 2 of 10 chapters is a 20% content loss and must clearly lose to a
    # complete copy, while a 200-chapter epic missing 2 chapters is a minor defect.
    cov = 1.0
    if ch["numbered"] >= 2:
        miss_frac = ch["missing"] / max(1, ch["numbered"] + ch["missing"])
        cov -= min(0.6, miss_frac * 1.5)
    elif ch["missing"]:
        cov -= min(0.5, ch["missing"] * 0.10)
    cov -= min(0.3, ch["duplicated"] * 0.05)
    cov -= min(0.4, ch["descending"] * 0.05)
    if not tail_ok:
        cov -= 0.15
    if ch["numbered"] == 0 and total > 20000:
        cov -= 0.20
    cov = clamp(cov)
    # --- encoding (25) ---
    enc_score = clamp(1 - 3 * repl_ratio * 100 - 2 * moji_ratio * 100
                      - 2 * ctrl_ratio * 100 - max(0.0, 0.35 - cjk_ratio) * 2)
    # --- cleanliness (20) ---
    # Chinese prose has a naturally high 5-gram repeat ratio (common idioms and
    # punctuation). Only penalise the part ABOVE a normal baseline, otherwise
    # every book scores 0 here and all real quality differences get compressed.
    clean = clamp(1 - 2 * ad_ratio - 1.5 * dup_ratio
                  - 0.8 * max(0.0, repeat - 0.45)
                  - 0.5 * zero_ratio * 100)
    # --- structural stability (10) ---
    stability = clamp(1 - cv)
    # --- layout (10) ---
    layout = 10 * clamp(0.45 + (0.3 if ch["titles"] else 0)
                        + (0.15 if head_ok else 0) + (0.10 if tail_ok else 0))
    score = 35 * cov + 25 * enc_score + 20 * clean + 10 * stability + layout
    if effective < 500:
        score *= 0.3
        out["short"] = True
    score = round(clamp(score / 100) * 100, 2)

    penalties = []
    if ch["missing"]:
        penalties.append(f"missing_chapters={ch['missing']}")
    if ch["duplicated"]:
        penalties.append(f"duplicate_chapters={ch['duplicated']}")
    if ch["descending"]:
        penalties.append(f"out_of_order={ch['descending']}")
    if not tail_ok:
        penalties.append("no_clean_ending")
    if repl:
        penalties.append(f"replacement_chars={repl}")
    if moji:
        penalties.append(f"mojibake={moji}")
    if ad_lines:
        penalties.append(f"ad_lines={ad_lines}")
    if dup_lines:
        penalties.append(f"consecutive_dup_lines={dup_lines}")
    if repeat > 0.55:
        penalties.append(f"repeated_5grams={repeat:.2f}")
    if cv > 0.8:
        penalties.append(f"sample_cv={cv:.2f}")
    if effective < 500:
        penalties.append(f"effective_chars={effective}")

    out.update({
        "score": score, "coverage": round(cov, 4), "effective_chars": effective,
        "total_chars": total, "cjk_ratio": round(cjk_ratio, 4),
        "replacement_ratio": round(repl_ratio, 6),
        "mojibake_ratio": round(moji_ratio, 6),
        "ctrl_ratio": round(ctrl_ratio, 6),
        "ad_line_ratio": round(ad_ratio, 4),
        "dup_line_ratio": round(dup_ratio, 4),
        "repeated_5gram_ratio": round(repeat, 4),
        "sample_cv": round(cv, 4),
        "chapter_titles": ch["titles"], "chapter_numbered": ch["numbered"],
        "chapter_missing": ch["missing"], "chapter_duplicated": ch["duplicated"],
        "chapter_out_of_order": ch["descending"],
        "head_ok": int(head_ok), "tail_ok": int(tail_ok),
        "s_coverage": round(35 * cov, 2), "s_encoding": round(25 * enc_score, 2),
        "s_clean": round(20 * clean, 2), "s_stability": round(10 * stability, 2),
        "s_layout": round(layout, 2),
        "penalties": "; ".join(penalties) or "none",
        "decision": "scored",
    })
    return out


def norm_work_id(row: dict) -> str:
    if (row.get("work_id") or "").strip():
        return row["work_id"].strip()
    title = unicodedata.normalize("NFKC", row.get("title") or "").lower()
    author = unicodedata.normalize("NFKC", row.get("author") or "").lower()
    title = re.sub(r"[（(\[【].*?[)）\]】]", "", title)
    title = re.sub(r"(精校|完整|完结|全集|合集|修订|典藏|版|卷\d+|第\d+部)\s*$", "", title)
    title = re.sub(r"[\s_\-·、,，。!！?？:：]", "", title)
    key = title + "|" + re.sub(r"\s", "", author)
    if not key.strip("|"):
        key = "row:" + str(row.get("id", ""))
    return "w_" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def decide(scored: list[dict], min_margin: float) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for s in scored:
        groups.setdefault(s["work_id"], []).append(s)
    decisions = []
    for wid, members in sorted(groups.items()):
        usable = [m for m in members if m["decision"] == "scored"]
        if not usable:
            for m in members:
                decisions.append({**m, "role": "review", "margin": "",
                                  "reason": "no usable candidate"})
            continue
        def sort_key(m):
            try:
                pr = int(float(m.get("source_priority", 0) or 0))
            except (TypeError, ValueError):
                pr = 0
            return (-m["score"], -m["coverage"], -m["effective_chars"],
                    -pr, m["path"].lower())
        ranked = sorted(usable, key=sort_key)
        top = ranked[0]
        margin = top["score"] - (ranked[1]["score"] if len(ranked) > 1 else 0.0)
        runner_cov = ranked[1]["coverage"] if len(ranked) > 1 else 0.0
        ok = (len(ranked) == 1) or (margin >= min_margin and top["coverage"] >= runner_cov)
        reason = ("single candidate" if len(ranked) == 1 else
                  f"margin={margin:.2f} vs {ranked[1]['score']:.2f}; "
                  f"coverage={top['coverage']:.3f} vs {runner_cov:.3f}; "
                  f"threshold={min_margin}")
        if not ok and "margin" in reason and margin < min_margin:
            reason += " -> REVIEW (not a clear win)"
        for m in members:
            role = "review" if not ok else ("keeper" if m is top else "loser")
            decisions.append({**m, "role": role, "margin": round(margin, 2),
                              "reason": reason if (m is top or role == "review") else
                              f"loser of {top['id']}"})
    return decisions


def read_rows(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for i, r in enumerate(rows, 1):
        p = (r.get("path") or r.get("src_path") or r.get("dst_path") or "").strip()
        if not p:
            log(f"  skip row {i}: no path column")
            continue
        r["path"] = p
        r.setdefault("id", str(i))
        out.append(r)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True, help="candidate CSV")
    ap.add_argument("--out", help="per-file quality detail CSV")
    ap.add_argument("--decisions", help="per-work keeper decision CSV")
    ap.add_argument("--rules", help="rules/lexicon file; hash is recorded in reports")
    ap.add_argument("--sample-points", type=int, default=10)
    ap.add_argument("--min-margin", type=float, default=8.0,
                    help="minimum score gap to auto-pick a keeper; below -> review")
    ap.add_argument("--apply", action="store_true", help="write CSV reports")
    ap.add_argument("--json", action="store_true", help="print JSON summary to stdout")
    args = ap.parse_args()

    if not os.path.isfile(args.input):
        log(f"input CSV not found: {args.input}")
        return 2
    rules_hash = ""
    if args.rules:
        if os.path.isfile(args.rules):
            rules_hash = hashlib.sha256(open(args.rules, "rb").read()).hexdigest()[:16]
        else:
            log(f"rules file not found: {args.rules}")
            return 2
    rows = read_rows(args.input)
    log(f"Scoring {len(rows)} candidates (read-only on novel files)...")
    scored = []
    for i, r in enumerate(rows, 1):
        s = score_file(r, args.sample_points)
        s["work_id"] = norm_work_id({**r, "work_id": s.get("work_id", "")})
        s["source_priority"] = r.get("source_priority", 0)
        s["rules_hash"] = rules_hash
        scored.append(s)
        if i % 200 == 0:
            log(f"  scored {i}/{len(rows)}")
    decisions = decide(scored, args.min_margin)
    keepers = sum(1 for d in decisions if d["role"] == "keeper")
    reviews = sum(1 for d in decisions if d["role"] == "review")
    groups = len({d["work_id"] for d in decisions})
    summary = {"input_rows": len(rows), "work_groups": groups,
               "keepers": keepers, "review_rows": reviews,
               "missing": sum(1 for s in scored if s["decision"] == "missing"),
               "too_large": sum(1 for s in scored if s["decision"] == "too_large"),
               "min_margin": args.min_margin, "rules_hash": rules_hash,
               "apply": args.apply,
               "writes_novel_files": False}

    if args.apply:
        for dest, data in ((args.out, scored), (args.decisions, decisions)):
            if not dest:
                continue
            parent = os.path.dirname(os.path.abspath(dest))
            os.makedirs(parent, exist_ok=True)
            keys = sorted({k for row in data for k in row.keys()})
            with open(dest, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
                w.writeheader()
                w.writerows(data)
            summary[os.path.basename(dest)] = dest
        log("Reports written. No novel file was modified/deleted.")
    else:
        log("DRY RUN: no file written. Add --apply to emit CSV reports.")
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        log(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
