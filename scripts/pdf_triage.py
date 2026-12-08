# -*- coding: utf-8 -*-
r"""
PDF 三分支只读判定：扫描版 / 高质量文字版 / 中间态。

只读保证：只读取 PDF 并输出 CSV 清单，绝不删除、转换、OCR 或改写任何文件。
判定依据是有无文本层与转出质量，不做 OCR。阈值需在真实样本上标定后再用于删除决策。

用法：
  python pdf_triage.py --roots G:\下载批次 --out E:\_小说整理工作区\00_manifest\pdf_triage.csv
"""
from __future__ import annotations

import argparse
import csv
import os
import random
import re
import sys
from collections import Counter
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

CJK_OR_ALNUM = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
BAD_CHARS = re.compile(r"[\ufffd\u25a1]|锟斤拷|烫烫烫")
BACKEND = None

try:
    import fitz  # PyMuPDF
    BACKEND = "fitz"
except ImportError:
    try:
        import pypdf
        BACKEND = "pypdf"
    except ImportError:
        try:
            import PyPDF2 as pypdf
            BACKEND = "pypdf2"
        except ImportError:
            BACKEND = None


def open_pdf(path):
    if BACKEND == "fitz":
        return fitz.open(path)
    return pypdf.PdfReader(path)


def page_text(doc, index):
    try:
        if BACKEND == "fitz":
            return doc[index].get_text() or ""
        return doc.pages[index].extract_text() or ""
    except Exception:
        return ""


def page_count(doc):
    if BACKEND == "fitz":
        return doc.page_count
    return len(doc.pages)


def quality_of(text):
    chars = len(CJK_OR_ALNUM.findall(text))
    bad = len(BAD_CHARS.findall(text))
    bad_ratio = bad / max(len(text), 1)
    lines = [ln.strip() for ln in text.splitlines() if len(ln.strip()) >= 6]
    dup = 0
    if lines:
        common = Counter(lines).most_common(1)[0][1]
        dup = common / len(lines) if len(lines) >= 10 else 0
    return chars, bad_ratio, dup


def triage(path, args):
    row = {
        "path": path, "size": os.path.getsize(path), "pages": 0,
        "sampled": 0, "avg_chars": 0.0, "bad_ratio": 0.0, "dup_ratio": 0.0,
        "decision": "", "reason": "",
    }
    try:
        doc = open_pdf(path)
        if getattr(doc, "is_encrypted", False):
            row["decision"] = "quarantine_review"
            row["reason"] = "加密 PDF，无法可靠提取"
            if BACKEND == "fitz":
                doc.close()
            return row
        n = page_count(doc)
        row["pages"] = n
        if n == 0:
            row["decision"] = "quarantine_review"
            row["reason"] = "无页面"
            return row
        idxs = sorted(set([0, n // 2, n - 1] +
                          [random.randrange(n) for _ in range(min(args.sample_pages, n))]))
        texts = [page_text(doc, i) for i in idxs]
        vals = [quality_of(t) for t in texts]
        row["sampled"] = len(idxs)
        row["avg_chars"] = round(sum(v[0] for v in vals) / len(vals), 1)
        row["bad_ratio"] = round(sum(v[1] for v in vals) / len(vals), 5)
        row["dup_ratio"] = round(sum(v[2] for v in vals) / len(vals), 3)
        pages_with_text = sum(1 for v in vals if v[0] >= args.scan_chars)
        ratio = pages_with_text / len(vals)

        if ratio < args.min_text_pages:
            row["decision"] = "scan_discard"
            row["reason"] = "无有效文本层，判定为扫描版（不做 OCR，列入待删清单）"
        elif (row["avg_chars"] >= args.min_chars and
              row["bad_ratio"] <= args.max_bad and
              row["dup_ratio"] <= args.max_dup):
            row["decision"] = "convert_txt"
            row["reason"] = "有文本层且抽取质量达标，可转换 txt"
        else:
            row["decision"] = "quarantine_review"
            row["reason"] = "有文本层但质量不达标（乱码/重复行/字数不足），隔离待人工"
        if BACKEND == "fitz":
            doc.close()
    except Exception as exc:
        row["decision"] = "quarantine_review"
        row["reason"] = "读取异常: %s: %s" % (type(exc).__name__, str(exc)[:120])
    return row


def main():
    ap = argparse.ArgumentParser(description="PDF 三分支只读判定（不删不改）")
    ap.add_argument("--roots", action="append", required=True, help="源目录，可重复指定")
    ap.add_argument("--out", required=True, help="输出 CSV 清单路径")
    ap.add_argument("--sample-pages", type=int, default=6, help="每本抽样页数，默认 6")
    ap.add_argument("--scan-chars", type=int, default=30, help="单页低于此有效字符数视为无文本层")
    ap.add_argument("--min-text-pages", type=float, default=0.6, help="有文本层页面占比下限")
    ap.add_argument("--min-chars", type=float, default=200.0, help="每页平均有效字符数下限")
    ap.add_argument("--max-bad", type=float, default=0.005, help="乱码比例上限")
    ap.add_argument("--max-dup", type=float, default=0.25, help="页眉页脚重复行比例上限")
    args = ap.parse_args()

    if BACKEND is None:
        print("缺少 PDF 解析库。请先安装其一：pip install pymupdf  或  pip install pypdf")
        print("未生成任何清单，也未改动任何文件。")
        sys.exit(2)

    random.seed(20261114)
    pdfs = []
    for r in args.roots:
        root = Path(r)
        if not root.is_dir():
            print("警告：源目录不存在，跳过:", root)
            continue
        for dp, _, fs in os.walk(root):
            for name in fs:
                if name.lower().endswith(".pdf"):
                    pdfs.append(os.path.join(dp, name))
    pdfs.sort()
    print("解析后端:", BACKEND, " 发现 PDF:", len(pdfs))

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tally = Counter()
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=[
            "path", "size", "pages", "sampled", "avg_chars",
            "bad_ratio", "dup_ratio", "decision", "reason"])
        w.writeheader()
        for i, p in enumerate(pdfs, 1):
            row = triage(p, args)
            w.writerow(row)
            tally[row["decision"]] += 1
            if i % 200 == 0:
                print("  已判定", i, "/", len(pdfs))
    print("=== 判定汇总 ===")
    for k, v in tally.most_common():
        print("  %-20s %d" % (k, v))
    print("清单:", out)
    print("本脚本未删除、未转换、未 OCR 任何文件。删除前须按原则出具清单并取得明确确认。")


if __name__ == "__main__":
    main()
