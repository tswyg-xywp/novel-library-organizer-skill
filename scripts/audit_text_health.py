# -*- coding: utf-8 -*-
"""文本健康度审计（只读）：判断「真乱码」还是「解码器坑了自己」。

为什么需要它
------------
实战中 2,134 对 .tmp/成品比对，首版审计报「1,341 本乱码」，实则没有一本真乱码：
脚本在 UTF-8 解码失败后回退 GBK，把正常 UTF-8 中文解成了 mojibake。
判定乱码的唯一合法顺序是「先穷举编码，再评健康度」，
绝不允许「解码失败 -> 换编码 -> 结果像乱码 -> 判乱码」。

用法
----
  python audit_text_health.py --roots <目录> [--roots <目录2>] [--ext .txt,.md] --out health.csv
  python audit_text_health.py --list files.csv [--col path] --out health.csv
  python audit_text_health.py --file a.txt --show 200
  python audit_text_health.py --roots X --out health.csv --min-common 0.30 --common-chars my.txt

退出码：0 = 无 garbled；2 = 存在 garbled；1 = 参数/环境错误。本脚本绝不改写任何文件。
"""
import argparse
import csv
import os
import sys
from concurrent.futures import ThreadPoolExecutor

# 高频汉字近似表（约 500 字，覆盖正文过半）。只作相对判据，不是词典查证；
# 阈值须在真实样本上标定，可用 --common-chars 换成自己的词表。
COMMON = (
    "的一是了我不人在他有这个上们来到时大地为子中你说生国年着就那和要她出也得里后自以会家可下而过天去能"
    "对小多然于心学么之都好看起发当没成只如事把还用第样道想作种开美总从无情己面最女但现前些所同日手又"
    "行意动方期它头经长儿回位分爱老因很给名法间斯知世什两次使身者被高已亲其进此话常与活正感见明问力理"
    "尔点文几定本公特做外孩相西果走将月十实向声车全信重三机工物气每并别真打太新比才便夫再书部水像眼等"
    "体却加电主界门利海受听表德少克代员许先口由死安写性马光白或住难望教命花结乐色更拉东神记处让母父应"
    "直字场平报友关放至张认接告入笑内英军候民岁往何度山觉路带万男边风解叫任金快原满飞语步客无同事已"
)
COMMON_SET = set(COMMON)

TEXT_EXT = {".txt", ".md", ".markdown", ".text", ".log"}


def count_cjk(t):
    """汉字数与不同汉字数（含扩展 A 区）。"""
    n = 0
    distinct = set()
    for ch in t:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
            n += 1
            if len(distinct) < 4096:
                distinct.add(ch)
    return n, len(distinct)


def non_text_ratio(t):
    """控制字符占比（保留 \\t \\r \\n），用于区分「文本」与「二进制」。"""
    if not t:
        return 0.0
    bad = sum(1 for ch in t if (ord(ch) < 32 and ch not in "\t\r\n") or ord(ch) == 0x7F)
    return bad / len(t)


def metrics(t):
    total = len(t) or 1
    cjk, distinct = count_cjk(t)
    common = sum(1 for ch in t if ch in COMMON_SET)
    fffd = t.count("\ufffd")
    return {
        "chars": len(t),
        "cjk_count": cjk,
        "distinct_cjk": distinct,
        "cjk_ratio": round(cjk / total, 4),
        "common_ratio": round(common / cjk, 4) if cjk else 0.0,
        "fffd_count": fffd,
        "fffd_ratio": round(fffd / total, 6),
    }


def detect_bom(data):
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if data.startswith(b"\xff\xfe\x00\x00"):
        return "utf-32-le"
    if data.startswith(b"\x00\x00\xfe\xff"):
        return "utf-32-be"
    if data.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if data.startswith(b"\xfe\xff"):
        return "utf-16-be"
    return None


def nul_ratio(data):
    if not data:
        return 0.0
    return data.count(b"\x00") / len(data)


def candidates(data, min_common):
    """按「先穷举编码」的顺序产出 (encoding, text, strict, metrics, why)。"""
    out = []
    bom = detect_bom(data)
    if bom:
        try:
            t = data.decode(bom, errors="strict")
            out.append((bom, t, True, "BOM"))
        except UnicodeDecodeError:
            pass

    # 1) 严格 UTF-8：成立即基本收工，多字节结构自带校验
    try:
        t = data.decode("utf-8", errors="strict")
        out.append(("utf-8", t, True, "strict-utf8"))
    except UnicodeDecodeError as e:
        utf8_err = f"utf8@{e.start}"
    else:
        utf8_err = ""

    has_strict_utf8 = any(c[0] == "utf-8" for c in out)

    # 2) 大量 NUL 且无 BOM -> 无 BOM 的 UTF-16，按 NUL 落在奇/偶位定字节序
    if not has_strict_utf8 and nul_ratio(data) > 0.20:
        for enc in ("utf-16-le", "utf-16-be"):
            try:
                out.append((enc, data.decode(enc, errors="strict"), True, "nul-pattern"))
            except UnicodeDecodeError:
                pass

    # 3) 东亚传统编码。gb18030 是 GBK 超集，容错更好
    if not has_strict_utf8:
        for enc in ("gb18030", "big5", "utf-8"):
            try:
                t = data.decode(enc, errors="strict")
                out.append((enc, t, True, "fallback"))
            except UnicodeDecodeError:
                continue
        if not out:
            # 4) 全部失败才用替换解码，并把替换率当损坏证据
            t = data.decode("utf-8", errors="replace")
            out.append(("utf-8-replace", t, False, utf8_err or "replace"))

    scored = []
    for enc, t, strict, why in out:
        m = metrics(t)
        # 打分：常用字率为主，汉字占比为辅；替换符重罚
        score = m["common_ratio"] * 1.0 + min(m["cjk_ratio"], 0.95) * 0.35
        score -= m["fffd_ratio"] * 20
        scored.append((score, enc, t, strict, why, m))
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored


def audit_one(path, head_bytes, min_common, min_cjk):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            data = f.read(head_bytes)
    except OSError as e:
        return {"path": path, "size_bytes": -1, "verdict": "unreadable",
                "encoding": "", "note": str(e)[:80]}

    if not data:
        return {"path": path, "size_bytes": size, "verdict": "empty", "encoding": "",
                "note": "0 字节"}

    scored = candidates(data, min_common)
    score, enc, text, strict, why, m = scored[0]
    text = text.lstrip("\ufeff")
    tried = ";".join(f"{c[1]}:{c[5]['common_ratio']:.2f}" for c in scored[:4])
    ntr = non_text_ratio(text)

    if m["cjk_count"] == 0:
        if ntr > 0.10:
            verdict, note = "binary", f"控制字符 {ntr:.1%}"
        elif m["fffd_ratio"] > 0.005:
            verdict, note = "garbled", "无汉字且大量替换符"
        else:
            verdict, note = "ok", "非中文/无汉字"
    elif m["fffd_ratio"] > 0.005:
        verdict, note = "garbled", f"替换符 {m['fffd_ratio']:.3%}，早于编码判定先拦下"
    elif m["fffd_ratio"] > 0.001:
        verdict, note = "suspect", f"替换符 {m['fffd_ratio']:.3%}"
    elif m["cjk_ratio"] < 0.05:
        verdict, note = "ok", "non_cjk 文本，交分类判定"
    elif ntr > 0.05:
        verdict, note = "suspect", f"混入控制字符 {ntr:.1%}，可能是半二进制文件"
    elif strict and m["common_ratio"] >= min_common and m["fffd_count"] == 0:
        verdict, note = "ok", why
    elif strict and m["common_ratio"] >= min_common:
        verdict, note = "ok", "源自带少量替换符 " + why
    elif m["common_ratio"] >= min_common * 0.75 and m["cjk_ratio"] >= min_cjk:
        verdict, note = "suspect", "常用字率偏低，抽看样本"
    else:
        verdict, note = "garbled", "所有候选编码健康度都低"

    if verdict in ("ok", "suspect") and m["distinct_cjk"] and m["cjk_count"] > 5000:
        if m["distinct_cjk"] < 120:
            verdict, note = "suspect", f"不同汉字仅 {m['distinct_cjk']} 个，疑重复损坏"

    sample = " ".join(text[:120].split())
    row = {
        "path": path, "size_bytes": size, "verdict": verdict, "encoding": enc,
        "cjk_count": m["cjk_count"], "distinct_cjk": m["distinct_cjk"],
        "cjk_ratio": m["cjk_ratio"], "common_ratio": m["common_ratio"],
        "fffd_count": m["fffd_count"], "fffd_ratio": m["fffd_ratio"],
        "sample": sample, "note": f"{note} | tried {tried}",
    }
    return row


def iter_inputs(args):
    if args.file:
        yield args.file
        return
    if args.list:
        with open(args.list, newline="", encoding="utf-8-sig") as f:
            rd = csv.DictReader(f)
            cols = rd.fieldnames or []
            col = args.col if args.col in cols else next(
                (c for c in ("path", "src_path", "src", "file", "dst_path") if c in cols), None)
            if not col:
                raise SystemExit(f"清单里找不到路径列，实际列：{cols}")
            for r in rd:
                v = (r.get(col) or "").strip()
                if v:
                    yield v
        return
    if not args.roots:
        raise SystemExit("需要 --roots / --list / --file 之一")
    exts = {e.strip().lower() for e in (args.ext or ",".join(TEXT_EXT)).split(",") if e.strip()}
    for root in args.roots:
        for dirpath, _dirnames, filenames in os.walk(root):
            for fn in filenames:
                if os.path.splitext(fn)[1].lower() in exts:
                    yield os.path.join(dirpath, fn)


def load_common(path):
    global COMMON_SET
    if not path:
        return
    with open(path, encoding="utf-8") as f:
        COMMON_SET = {ch for ch in f.read() if not ch.isspace()}
    if len(COMMON_SET) < 50:
        raise SystemExit("常用字表太小，至少 50 字")


def main(argv=None):
    ap = argparse.ArgumentParser(description="文本健康度审计（只读）")
    ap.add_argument("--roots", action="append", help="递归扫描目录，可重复")
    ap.add_argument("--list", help="CSV 清单，取其中的路径列")
    ap.add_argument("--col", default="path", help="清单里的路径列名")
    ap.add_argument("--file", help="只审一个文件（调试用）")
    ap.add_argument("--ext", default="", help="扩展名过滤，默认 .txt,.md,.markdown,.text,.log")
    ap.add_argument("--out", help="输出 CSV；不给则只打印摘要")
    ap.add_argument("--head-bytes", type=int, default=2 << 20, help="每本只读前 N 字节，默认 2 MiB")
    ap.add_argument("--min-common", type=float, default=0.35, help="常用字率下限，默认 0.35")
    ap.add_argument("--min-cjk", type=float, default=0.20, help="汉字占比下限，默认 0.20")
    ap.add_argument("--common-chars", help="自定义常用字表（纯文本，逐字有效）")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--show", type=int, default=0, help="同时打印前 N 字样本")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    load_common(args.common_chars)
    files = list(iter_inputs(args))
    if args.limit:
        files = files[: args.limit]
    if not files:
        print("没有匹配到文件", file=sys.stderr)
        return 0
    print(f"待审 {len(files)} 个文件，读取前 {args.head_bytes // 1024} KiB", flush=True)

    rows = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        for i, row in enumerate(ex.map(
                lambda p: audit_one(p, args.head_bytes, args.min_common, args.min_cjk), files), 1):
            rows.append(row)
            if args.show:
                print(f"[{i}] {row['verdict']:8s} {row.get('encoding',''):9s} "
                      f"{os.path.basename(row['path'])}")
                print(f"      {row.get('sample','')[: args.show]}")
            if i % 500 == 0:
                print(f"  ...{i}/{len(files)}", flush=True)

    dist = {}
    for r in rows:
        dist[r["verdict"]] = dist.get(r["verdict"], 0) + 1
    print("判定分布：" + ", ".join(f"{k}={v}" for k, v in sorted(dist.items())))

    if args.out:
        cols = ["path", "size_bytes", "verdict", "encoding", "cjk_count", "distinct_cjk",
                "cjk_ratio", "common_ratio", "fffd_count", "fffd_ratio", "sample", "note"]
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        print("已写出", args.out)

    if args.json:
        import json
        print(json.dumps({"total": len(rows), "dist": dist}, ensure_ascii=False))

    bad = dist.get("garbled", 0)
    if bad:
        print(f"注意：{bad} 个文件判为 garbled，先抽看 sample 列再决定处置", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
