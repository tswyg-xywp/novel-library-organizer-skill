#!/usr/bin/env python3
"""
Convert md / txt / html / epub / text-PDF to clean UTF-8 plain text.

Read-only by default (dry run): it reads sources and prints a summary but
writes nothing. With --apply it writes .txt files into --out-dir and a
per-file report CSV. It NEVER deletes, moves or overwrites a source file;
existing targets get a __2 suffix and are reported.

Lossless assertions (effective chars, chapter count, head/tail, replacement
chars) are checked per book. A failing book is marked [x] and NOT written.

Usage:
  python to_txt.py --input candidates.csv --out-dir <dir> \
      --report convert_report.csv [--rules rules.txt] [--apply] [--json]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata

MAX_BYTES = 64 * 1024 * 1024
SUPPORTED_PLAIN = {".md", ".markdown", ".txt", ".text", ""}
CHAPTER_RE = re.compile(
    r"^[ \t　]*[【\[「]?[ \t]*第[ \t]*[零一二三四五六七八九十百千万亿\d]+"
    r"[ \t]*[章节回卷集部篇].*$|^[ \t]*[Cc]hapter[ \t]+\d+.*$", re.M)
AD_RE = re.compile(
    r"本书来自|最新网址|收藏本站|无弹窗|全文阅读|手机阅读|请记住|首发|"
    r"https?://|www\.|更多小说|电子书下载|Txt下载", re.I)
DECOR_RE = re.compile(r"^[ \t]*(?:[=\-*_~]{3,}|[·•]{3,})[ \t]*$")
ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff]")
META_LINE_RE = re.compile(
    r"^[ \t]*(?:#\s*类别[:：]|source(?:_path|_name|_collection)?\s*[:：]|"
    r"title\s*[:：]|author\s*[:：]|date\s*[:：]|tags?\s*[:：]|categories?\s*[:：])",
    re.I)
MD_LINK_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)|\[([^\]]*)\]\([^)]*\)")
HTML_TAG_RE = re.compile(r"<[^>]+>")
CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def decode(raw: bytes) -> tuple[str, str]:
    for enc in ("utf-8", "utf-8-sig", "gb18030", "big5"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), "utf-8+replace"


def strip_front_matter(text: str) -> tuple[str, int]:
    lines = text.split("\n")
    removed = 0
    if lines and lines[0].strip() == "---":
        for i in range(1, min(len(lines), 80)):
            if lines[i].strip() == "---":
                removed = i + 1
                return "\n".join(lines[removed:]), removed
    # loose metadata block at the very top (no closing ---)
    j = 0
    while j < min(len(lines), 40) and (META_LINE_RE.match(lines[j]) or not lines[j].strip()):
        j += 1
    if j > 0:
        return "\n".join(lines[j:]), j
    return text, 0


def safe_fix_mojibake(text: str) -> tuple[str, int]:
    """Per-line repair: replace only when that whole line round-trips cleanly
    and decodes to noticeably more Chinese. Mixed CJK+mojibake books would
    fail a whole-file latin-1 encode, so a whole-string fix never fires."""
    bad = re.compile(r"[À-ÿ\u00a0-\u00bf]{2,}|âœ|æ—|锟斤拷")
    out: list[str] = []
    fixed = 0
    for ln in text.split("\n"):
        if not bad.search(ln):
            out.append(ln)
            continue
        try:
            candidate = ln.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            out.append(ln)
            continue
        before = len(CJK_RE.findall(ln)) / max(len(ln), 1)
        after = len(CJK_RE.findall(candidate)) / max(len(candidate), 1)
        if after > before + 0.15 and "\ufffd" not in candidate:
            out.append(candidate)
            fixed += 1
        else:
            out.append(ln)
    return "\n".join(out), fixed


def clean_text(text: str, ad_exempt: int = 50) -> tuple[str, dict]:
    stats = {"removed_meta_lines": 0, "removed_ad_lines": 0,
             "removed_decor_lines": 0, "removed_dup_lines": 0,
             "mojibake_fixed": 0, "html_unescaped": 0}
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text, n = strip_front_matter(text)
    stats["removed_meta_lines"] = n
    text, fixed = safe_fix_mojibake(text)
    stats["mojibake_fixed"] = fixed
    text = ZERO_WIDTH_RE.sub("", text)
    text = unicodedata.normalize("NFC", text)
    if "&" in text and re.search(r"&(?:[a-z]+|#\d+);", text, re.I):
        unescaped = html.unescape(text)
        stats["html_unescaped"] = len(text) - len(unescaped)
        text = unescaped
    text = HTML_TAG_RE.sub("", text)

    out_lines: list[str] = []
    for ln in text.split("\n"):
        if META_LINE_RE.match(ln):
            stats["removed_meta_lines"] += 1
            continue
        if AD_RE.search(ln) and len(ln.strip()) < ad_exempt:
            stats["removed_ad_lines"] += 1
            continue
        if DECOR_RE.match(ln):
            stats["removed_decor_lines"] += 1
            continue
        ln = MD_LINK_RE.sub(lambda m: m.group(1) or "", ln)
        ln = re.sub(r"^[ \t]*#{1,6}[ \t]+", "", ln)
        ln = ln.replace("**", "").replace("__", "").replace("`", "")
        ln = re.sub(r"[ \t]+$", "", ln)
        if out_lines and ln.strip() and ln == out_lines[-1]:
            stats["removed_dup_lines"] += 1
            continue
        out_lines.append(ln)
    cleaned = "\n".join(out_lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = cleaned.replace("。。。", "……").replace("...", "……")
    return cleaned.strip() + "\n", stats


def chapter_count(text: str) -> int:
    return len(CHAPTER_RE.findall(text))


def effective_chars(text: str) -> int:
    return len(re.sub(r"\s", "", text))


def extract_source(path: str, ext: str) -> tuple[str | None, str]:
    """Return (text, note). None text means unsupported/skipped."""
    if ext in SUPPORTED_PLAIN:
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None, "too_large"
        text, enc = decode(raw)
        return text, enc
    if ext in (".html", ".htm", ".xhtml"):
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
        text, enc = decode(raw)
        return text, enc + "+html"
    if ext == ".epub":
        pandoc = shutil.which("pandoc")
        if pandoc:
            with tempfile.TemporaryDirectory() as td:
                dst = os.path.join(td, "out.txt")
                r = subprocess.run(
                    [pandoc, path, "-t", "plain", "--wrap=none",
                     "--strip-comments", "-o", dst],
                    capture_output=True, text=True, timeout=120)
                if r.returncode == 0 and os.path.isfile(dst):
                    return open(dst, "r", encoding="utf-8", errors="replace").read(), "pandoc"
            return None, "pandoc_conversion_failed"
        if importlib.util.find_spec("ebooklib") and importlib.util.find_spec("bs4"):
            from ebooklib import epub, ITEM_DOCUMENT  # type: ignore
            from bs4 import BeautifulSoup  # type: ignore
            book = epub.read_epub(path)
            parts = []
            for item in book.get_items_of_type(ITEM_DOCUMENT):
                parts.append(BeautifulSoup(item.get_content(), "html.parser")
                             .get_text(separator="\n"))
            return "\n\n".join(parts), "ebooklib+bs4(spine)"
        return None, "needs pandoc OR ebooklib+beautifulsoup4"
    if ext == ".pdf":
        if importlib.util.find_spec("fitz"):
            import fitz  # type: ignore
            doc = fitz.open(path)
            return "\n".join(p.get_text() for p in doc), "pymupdf"
        if importlib.util.find_spec("pypdf"):
            from pypdf import PdfReader  # type: ignore
            return "\n".join((p.extract_text() or "") for p in PdfReader(path).pages), "pypdf"
        return None, "needs PyMuPDF or pypdf (and pdf_triage verdict first)"
    return None, f"unsupported extension {ext}"


def norm_key(s: str) -> str:
    return re.sub(r"[\s#*`>！。，、]", "", s)


def convert_one(row: dict, out_dir: str, max_ad_ratio: float,
                ad_exempt: int, apply: bool, reserved: set[str]) -> dict:
    src = row["path"]
    res = {"id": row.get("id", ""), "src": src, "dst": "", "encoding": "",
           "orig_chars": 0, "clean_chars": 0, "chapters_before": 0,
           "chapters_after": 0, "assertion": "SKIP", "reason": "",
           "removed_meta_lines": 0, "removed_ad_lines": 0,
           "removed_decor_lines": 0, "removed_dup_lines": 0,
           "mojibake_fixed": 0, "html_unescaped": 0}
    if not os.path.isfile(src):
        res["reason"] = "source missing"
        return res
    ext = os.path.splitext(src)[1].lower()
    try:
        text, note = extract_source(src, ext)
    except Exception as e:  # keep going; a single bad book must not kill the batch
        res["reason"] = f"extract error: {type(e).__name__}: {e}"
        return res
    if text is None:
        res["reason"] = note
        return res
    res["encoding"] = note
    stripped, _ = strip_front_matter(text)
    cleaned, st = clean_text(text, ad_exempt=ad_exempt)
    res.update({k: v for k, v in st.items() if k in res})
    a, b = effective_chars(stripped), effective_chars(cleaned)
    cb, ca = chapter_count(stripped), chapter_count(cleaned)
    res["orig_chars"], res["clean_chars"] = a, b
    res["chapters_before"], res["chapters_after"] = cb, ca
    head = next((ln.strip() for ln in stripped.split("\n") if ln.strip()), "")
    tail_lines = [ln.strip() for ln in stripped.split("\n") if ln.strip()]
    tail = tail_lines[-1] if tail_lines else ""
    cleaned_key = norm_key(cleaned)
    head_key, tail_key = norm_key(head)[:12], norm_key(tail)[-12:]

    problems = []
    # Every removed line is explicitly non-prose (front matter, watermark,
    # decoration, consecutive duplicate). A flat 2% ratio wrongly rejects SHORT
    # books, where one 28-char ad line is already >2% of the text. Budget the
    # allowance from the number of removed lines, capped at 25% of the book,
    # and keep the ratio as a floor for long books.
    removed_lines = (res["removed_ad_lines"] + res["removed_decor_lines"]
                     + res["removed_dup_lines"])
    line_budget = removed_lines * 120 + res["removed_meta_lines"] * 200
    allowance = max(a * max_ad_ratio, min(a * 0.25, line_budget))
    if a > 0 and (a - b) > allowance:
        problems.append(
            f"effective chars dropped {a}->{b} (allowance {allowance:.0f}, "
            f"removed_lines={removed_lines}, ratio>{max_ad_ratio:.0%})")
    if ca < cb:
        problems.append(f"chapters dropped {cb}->{ca}")
    if head_key and head_key not in cleaned_key:
        problems.append("opening paragraph missing")
    if tail_key and tail_key not in cleaned_key:
        problems.append("closing paragraph missing")
    if cleaned.count("\ufffd") > stripped.count("\ufffd"):
        problems.append("new replacement chars introduced")
    if problems:
        res["assertion"] = "FAIL"
        res["reason"] = "; ".join(problems)
        return res

    stem = os.path.splitext(os.path.basename(src))[0]
    dst = os.path.join(out_dir, stem + ".txt")
    suffix = 2
    while os.path.exists(dst) or dst in reserved:
        dst = os.path.join(out_dir, f"{stem}__{suffix}.txt")
        suffix += 1
    reserved.add(dst)
    res["dst"] = dst
    res["assertion"] = "OK"
    if apply:
        os.makedirs(out_dir, exist_ok=True)
        tmp = dst + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(cleaned)
        os.replace(tmp, dst)
    res["reason"] = "written" if apply else "dry-run only"
    return res


def read_rows(path: str) -> list[dict]:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    out = []
    for i, r in enumerate(rows, 1):
        p = (r.get("path") or r.get("src_path") or r.get("dst_path") or "").strip()
        if not p:
            continue
        r["path"] = p
        r.setdefault("id", str(i))
        out.append(r)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True, help="candidate CSV with a path column")
    ap.add_argument("--out-dir", required=True, help="destination dir for .txt files")
    ap.add_argument("--report", help="conversion report CSV")
    ap.add_argument("--rules", help="rules/lexicon file; hash recorded in report")
    ap.add_argument("--max-ad-ratio", type=float, default=0.02,
                    help="max allowed effective-char loss from cleaning (default 0.02)")
    ap.add_argument("--ad-exempt", type=int, default=50,
                    help="lines longer than this are never removed as ads")
    ap.add_argument("--apply", action="store_true", help="actually write .txt files")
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
    log(f"Converting {len(rows)} files (dry-run={not args.apply})...")
    results = []
    reserved: set[str] = set()
    for i, r in enumerate(rows, 1):
        one = convert_one(r, args.out_dir, args.max_ad_ratio, args.ad_exempt,
                          args.apply, reserved)
        one["rules_hash"] = rules_hash
        results.append(one)
        if i % 200 == 0:
            log(f"  processed {i}/{len(rows)}")
    ok = sum(1 for x in results if x["assertion"] == "OK")
    fail = sum(1 for x in results if x["assertion"] == "FAIL")
    skip = sum(1 for x in results if x["assertion"] == "SKIP")
    summary = {"input_rows": len(rows), "assert_ok": ok, "assert_fail": fail,
               "skipped": skip, "written": ok if args.apply else 0,
               "max_ad_ratio": args.max_ad_ratio, "rules_hash": rules_hash,
               "apply": args.apply, "source_files_deleted": 0,
               "source_files_modified": 0}
    if args.apply and args.report:
        parent = os.path.dirname(os.path.abspath(args.report))
        os.makedirs(parent, exist_ok=True)
        keys = sorted({k for row in results for k in row.keys()})
        with open(args.report, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
            w.writeheader()
            w.writerows(results)
        summary["report"] = args.report
        log(f"Report: {args.report}")
    if not args.apply:
        log("DRY RUN: nothing written. Add --apply to write .txt and the report.")
    else:
        log("Done. Sources were neither deleted nor modified.")
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        log(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
