# -*- coding: utf-8 -*-
r"""电子书转 txt：epub / azw3 / mobi / docx / pdf -> 纯文本，逐本过质量闸门。

用法
----
    python convert_ebooks.py --plan 计划.csv --src "G:/来源" --stage "G:/成品/_staging" --report 转换报告.csv
    python convert_ebooks.py ... --apply --workers 4

计划 CSV 需含 `src_rel`（相对 --src）与 `ext` 两列（`g1_plan.py` 的产物即符合）。
报告 CSV 是 append-only，重跑自动跳过已处理的 src_rel。
四条通道、三分支阈值与全部实测坑见 references/ebook_conversion.md

只写新文件，不动源文件。产物：
  G:\版权著作&小说\_staging\<name>.txt     转换结果（同盘后续 move 是 rename）
  00_manifest/g1_convert_report.csv       逐本结果与指标

四条通道
  epub / azw3 / mobi -> HTML -> 文本（azw3 走 mobi.extract 解出的 mobi8/*.epub）
  docx               -> word/document.xml 段落
  pdf                -> PyMuPDF 文本层；三分支：扫描版不转 / 高质量转 / 中间态隔离

PDF 三分支的判据（待真实样本校准）
  平均每页有效字符 < 30      -> scanned（扫描版，无文本层，不 OCR）
  30 <= 平均 < 150           -> middle（中间态，进隔离区等人工）
  >= 150 且 乱码率 < 2%      -> ok（转 txt）
乱码率 = 非常见字符（非 CJK 基本区、非 ASCII、非常见标点）占全部字符的比例。
"""
import csv
import html
import io
import os
import re
import shutil
import sys
import tempfile
import zipfile

INV = r"E:\_小说整理工作区\00_manifest\g1_inventory.csv"
PLAN = r"E:\_小说整理工作区\00_manifest\g1_plan.csv"
REPORT = r"E:\_小说整理工作区\00_manifest\g1_convert_report.csv"
STAGE = r"G:\版权著作&小说\_staging"
SRC = r"G:\小说合集1"

BLOCK = re.compile(r"</?(?:p|div|br|h[1-6]|li|tr|section|article|chapter|blockquote)[^>]*>",
                   re.I)
TAGS = re.compile(r"<[^>]{0,4000}>")   # docx 的 <w:document xmlns:...> 能长过 300 字符
SCRIPT = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.I | re.S)
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
OKCH = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3000-\u303f\uff00-\uffef"
                  r"a-zA-Z0-9\s.,;:!?'\"()\[\]{}\-—…·、，。；：！？“”‘’《》（）【】]")


def html_to_text(raw):
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    s = SCRIPT.sub(" ", raw)
    s = BLOCK.sub("\n", s)
    s = TAGS.sub("", s)
    s = html.unescape(s)
    s = s.replace("\u00a0", " ").replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for ln in s.split("\n"):
        ln = re.sub(r"[ \t\u3000]+", " ", ln).strip()
        if ln:
            lines.append(ln)
    out = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", out)


def from_epub(path):
    import ebooklib
    from ebooklib import epub
    book = epub.read_epub(path, options={"ignore_ncx": True})
    docs = [it for it in book.get_items() if it.get_type()
            == ebooklib.ITEM_DOCUMENT]
    docs.sort(key=lambda it: it.get_name())
    parts = []
    for it in docs:
        t = html_to_text(it.get_content())
        if t:
            parts.append(t)
    return "\n\n".join(parts)


def from_epub_loose(path):
    """兜底：不依赖 ebooklib 的结构约定，直接按 zip 里 html 文件顺序读。"""
    parts = []
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if n.lower().endswith((".xhtml", ".html", ".htm"))]
        names.sort()
        for n in names:
            t = html_to_text(z.read(n))
            if t:
                parts.append(t)
    return "\n\n".join(parts)


def from_mobi(path, ext=".mobi"):
    """mobi / azw3 -> 文本。

    azw3（KF8）在 mobi 包里会被解成 mobi8/<name>.epub，再当 epub 读；
    mobi7 的老书没有 mobi8，落回它的 html/txt。
    """
    import mobi
    td, main = mobi.extract(path)
    try:
        if isinstance(main, str) and main.lower().endswith(".epub") and os.path.exists(main):
            try:
                return from_epub(main), "azw3->epub"
            except Exception:
                return from_epub_loose(main), "azw3->epub_loose"
        cands = []
        for root, _d, files in os.walk(td):
            for f in files:
                if f.lower().endswith((".html", ".htm", ".xhtml", ".txt")):
                    cands.append(os.path.join(root, f))
        cands.sort(key=lambda p: (-os.path.getsize(p), p))
        parts = []
        for p in cands[:30]:
            with open(p, "rb") as fh:
                t = html_to_text(fh.read())
            if t:
                parts.append(t)
        return "\n\n".join(parts), ext + "->html"
    finally:
        shutil.rmtree(td, ignore_errors=True)


def fitz_text(path):
    """PyMuPDF 兜底：能直接读 mobi / epub / pdf 的排版文本。

    mobi.extract 对少数书会抛 EXTH/INDX 结构错误（《琅琊榜》《林语堂作品集》
    这类自制 mobi 常见），但它们本身是好好的书，换 MuPDF 解析通常能读出来。
    """
    import fitz
    d = fitz.open(path)
    try:
        parts = []
        for i in range(d.page_count):
            t = d[i].get_text("text")
            if t and t.strip():
                parts.append(t.strip())
        return reflow_cn("\n\n".join(parts))
    finally:
        d.close()


def from_docx(path):
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", errors="replace")
    xml = xml.replace("</w:p>", "\n")
    return html_to_text(xml), "docx->xml"


def pdf_stats(path):
    """返回 (pages, avg_valid_per_page, garble_ratio, chars)。"""
    import fitz
    doc = fitz.open(path)
    try:
        pages = max(doc.page_count, 1)
        total, good = 0, 0
        sample = min(pages, 12)
        step = max(pages // sample, 1)
        texts = []
        for i in range(0, pages, step):
            if len(texts) >= sample:
                break
            texts.append(doc[i].get_text("text"))
        if not texts:
            return pages, 0.0, 1.0, 0
        # 平均每页只按抽样页算，避免整本 500 页都抽
        for t in texts:
            for ch in t:
                if ch in "\n\r\t ":
                    continue
                total += 1
                if OKCH.match(ch):
                    good += 1
        avg = total / len(texts)
        garble = 1 - (good / total) if total else 1.0
        return pages, avg, garble, total
    finally:
        doc.close()


def pdf_to_text(path):
    """抽文本层，并剔除每页重复的页眉页脚。

    PDF 每页顶部常有「书名 / 作者」、底部有页码，直接抽出会插在正文中间
    把段落切碎。做法：统计出现在 >40% 页面上的短行（<=24 字），视为页眉页脚丢掉。
    """
    import fitz
    doc = fitz.open(path)
    try:
        pages = []
        for i in range(doc.page_count):
            t = doc[i].get_text("text")
            pages.append(t or "")
        cnt = {}
        for t in pages:
            for ln in set(x.strip() for x in t.split("\n")):
                if 0 < len(ln) <= 24:
                    cnt[ln] = cnt.get(ln, 0) + 1
        thresh = max(2, int(len(pages) * 0.4))
        junk = {k for k, v in cnt.items() if v >= thresh}
        parts = []
        for t in pages:
            keep = [x.strip() for x in t.split("\n")
                    if x.strip() and x.strip() not in junk]
            if keep:
                parts.append("\n".join(keep))
        return reflow_cn("\n\n".join(parts)), "pdf->text"
    finally:
        doc.close()


END_PUNCT = "。！？…」』”\"'）)》】"
CHAPTER = re.compile(r"^\s*(第[0-9一二三四五六七八九十百千零两]{1,8}[章节回卷篇部集]|"
                     r"序[章言]?|楔子|尾声|后记|前言|目录|Chapter\s+\d+|CHAPTER\s+\d+)")


def reflow_cn(text, ratio=0.85):
    """把 PDF 的「按版面硬换行」重排成自然段落。

    PDF 文本层每行只有 30 字上下，直接落盘会把一句话切成三四行，读起来像诗。
    规则：上一行没以句末标点结尾、且这行长度接近整行宽度，就并到上一行；
    以句末标点结尾、或以「第X章/序/楔子」开头的，视为新段落。
    """
    lines = [x.strip() for x in text.split("\n")]
    body = [len(x) for x in lines if len(x) > 12]
    if not body:
        return text
    body.sort()
    width = body[len(body) // 2]
    out = []
    for ln in lines:
        if not ln:
            out.append("")
            continue
        if not out or out[-1] == "":
            out.append(ln)
            continue
        prev = out[-1]
        if (len(prev) >= width * ratio
                and prev[-1] not in END_PUNCT
                and not CHAPTER.match(ln)
                and not ln.startswith(("　", "  "))):
            out[-1] = prev + ln
        else:
            out.append(ln)
    txt = "\n".join(out)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt


def cn(text):
    return len(CJK.findall(text))


def convert_one(rel, ext, dst_dir, src_root=None):
    # src_root 显式传入，避免多进程 spawn 时全局变量仍是硬编码的旧批次路径
    src = os.path.join(src_root or SRC, rel)
    stem = os.path.splitext(os.path.basename(rel))[0]
    stem = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", stem).strip(" .")[:90] or "未命名"
    out = os.path.join(dst_dir, stem + ".txt")
    if os.path.exists(out):
        # 同名的两本不同书不能互相覆盖：加源路径短哈希区分
        import zlib
        out = os.path.join(dst_dir, f"{stem}__{zlib.crc32(rel.encode('utf-8')) % 9999:04d}.txt")
    rec = {"src_rel": rel, "ext": ext, "out": out, "ok": 0, "chars": 0,
           "han": 0, "route": "", "note": ""}
    # 「书单目录」这类是清单不是书，转出来会变成几千行《书名》堆叠，进主库会污染检索
    if re.search(r"书单|目录清单|书单目录", stem):
        rec["route"] = "catalog_skip"
        return rec
    if ext == ".pdf":
        pages, avg, garble, tot = pdf_stats(src)
        rec["note"] = f"pages={pages} avg={avg:.0f} garble={garble * 100:.1f}%"
        if avg < 30:
            rec["route"] = "pdf_scanned"
            return rec
        if avg < 150 or garble > 0.02:
            rec["route"] = "pdf_middle"
            return rec
        try:
            text, route = pdf_to_text(src)
        except Exception as e:
            rec["route"] = "pdf_error"
            rec["note"] += f" {type(e).__name__}"
            return rec
    else:
        fn = {".epub": from_epub, ".mobi": from_mobi, ".azw3": from_mobi,
              ".docx": from_docx}.get(ext)
        if fn is None:
            rec["route"] = "unsupported"
            return rec
        try:
            text, route = fn(src) if ext != ".mobi" and ext != ".azw3" else from_mobi(src, ext)
        except Exception:
            if ext in (".mobi", ".azw3"):
                try:
                    text, route = fitz_text(src), ext + "->fitz"
                except Exception as e:
                    rec["route"] = "error"
                    rec["note"] = f"{type(e).__name__}:{e}"[:70]
                    return rec
            elif ext == ".epub":
                try:
                    text, route = from_epub_loose(src), "epub_loose"
                except Exception as e:
                    rec["route"] = "error"
                    rec["note"] = f"{type(e).__name__}:{e}"[:70]
                    return rec
            else:
                rec["route"] = "error"
                return rec
        rec["route"] = route

    # 电子书自带的排版残留：docx 的 TOC 域、对齐方式词、孤立的分页符
    text = re.sub(r"(?m)^(center|left|right|justify)$", "", text)
    text = re.sub(r"(?m)^TOC\s*\\h.*$", "", text)
    text = re.sub(r"(?m)^-{3,}$", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    rec["chars"] = len(text)
    rec["han"] = cn(text)
    # 闸门要认英文原版书：Dune / His Dark Materials / 冰与火之歌这类整本英文，
    # 汉字数必然是 0，但正文十万字符。只看汉字会把它们整批判成"太短"丢掉。
    letters = sum(1 for c in text if c.isascii() and c.isalpha())
    if len(text) < 800 or (rec["han"] < 300 and letters < 5000):
        rec["route"] += "|too_short"
        return rec
    with io.open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    rec["ok"] = 1
    return rec


def _work_pick(args):
    """子进程入口：参数用元组传，避免 pickle 复杂对象。"""
    rel, ext, dst, src_root = args
    try:
        return convert_one(rel, ext, dst, src_root)
    except Exception as e:
        return {"src_rel": rel, "ext": ext, "out": "", "ok": 0, "chars": 0, "han": 0,
                "route": "crash", "note": f"{type(e).__name__}:{e}"[:70]}


def main(argv):
    global PLAN, REPORT, STAGE, SRC
    import argparse
    ap = argparse.ArgumentParser(description="电子书批量转 txt（逐本质量闸门）")
    ap.add_argument("--plan", required=True, help="计划 CSV（含 src_rel / ext）")
    ap.add_argument("--src", required=True, help="源根目录")
    ap.add_argument("--stage", required=True, help="转换输出目录")
    ap.add_argument("--report", required=True, help="转换报告 CSV（可续跑）")
    ap.add_argument("--only", help="只处理某个扩展名，如 .pdf")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--apply", action="store_true", help="不开则只演练")
    a = ap.parse_args(argv)
    PLAN, SRC, STAGE, REPORT = a.plan, a.src, a.stage, a.report
    os.makedirs(STAGE, exist_ok=True)
    apply = a.apply
    only = a.only.lower() if a.only else None

    plan = [r for r in csv.DictReader(io.open(PLAN, encoding="utf-8-sig"))
            if r["ext"] != ".txt"]
    if only:
        plan = [r for r in plan if r["ext"] == only]
    print(f"待转换 {len(plan)} 本（apply={apply}）", flush=True)
    if not apply:
        for r in plan[:5]:
            print("  ", r["ext"], r["filename"][:40], "->", r["bucket"])
        print("（只读演练，加 --apply 才真正转换）")
        return 0

    os.makedirs(STAGE, exist_ok=True)
    done = {}
    if os.path.exists(REPORT):
        for r in csv.DictReader(io.open(REPORT, encoding="utf-8-sig")):
            if r.get("src_rel"):
                done[r["src_rel"]] = r
    cols = ["src_rel", "ext", "out", "ok", "chars", "han", "route", "note"]
    new = not os.path.exists(REPORT)
    fh = io.open(REPORT, "a", encoding="utf-8-sig" if new else "utf-8", newline="")
    w = csv.DictWriter(fh, fieldnames=cols)
    if new:
        w.writeheader()
    todo = [r for r in plan if r["src_rel"] not in done]
    workers = max(1, a.workers)
    print(f"本轮待转 {len(todo)} 本，{workers} 进程", flush=True)

    n = 0
    if workers > 1:
        import multiprocessing as mp
        args = [(r["src_rel"], r["ext"], STAGE, SRC) for r in todo]
        with mp.Pool(workers) as pool:
            for rec in pool.imap_unordered(_work_pick, args, chunksize=4):
                w.writerow({k: rec.get(k, "") for k in cols})
                n += 1
                if n % 50 == 0:
                    fh.flush()
                    print(f"  {n}/{len(todo)}  {rec['route']:<18}{rec['src_rel'][-42:]}", flush=True)
    else:
        for r in todo:
            rec = convert_one(r["src_rel"], r["ext"], STAGE, SRC)
            w.writerow({k: rec.get(k, "") for k in cols})
            n += 1
            if n % 20 == 0:
                fh.flush()
                print(f"  {n}/{len(todo)}  {rec['route']:<18}{rec['src_rel'][-42:]}", flush=True)
    fh.flush()
    fh.close()
    print(f"完成 {n} 本 -> {REPORT}")
    return 0


if __name__ == "__main__":
    if "-h" in sys.argv or "--help" in sys.argv:
        print(__doc__)
        raise SystemExit(0)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
