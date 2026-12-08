#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只读判定 v2：G 盘残留的 13,175 本 epub 是小说还是非小说。

v1 的问题：
  1. 按「取 4 个文件」取样 —— 碎片化 epub（320 个 xhtml）只读到 850 字；
  2. 只用引号密度 —— 出版书大量引用他人观点，会把自助/社科误判成小说。
v2 改为：
  1. 按累计字符取样（头 / 中 / 尾三段各 2 万字），适配碎片化 epub；
  2. 汉字占比分母只算文字（汉字 + 字母 + 数字）；
  3. 特征换成「虚构叙事」与「论述」两组互斥信号的对比。

用法：
  python triage_epub_pub.py --limit 300
  python triage_epub_pub.py --apply [--workers 8]
"""
import argparse
import collections
import csv
import html
import json
import os
import random
import re
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, '00_manifest')
PROBE = os.path.join(OUT, 'calibre_probe_full.csv')
REPORT = os.path.join(OUT, 'triage_epub_pub.csv')
RULES = os.path.join(OUT, 'triage_epub_rules.json')
CK = os.path.join(HERE, 'logs', 'checkpoints', 'triage_epub')

SEG_CHARS = 20000            # 每个取样段目标字符数
SAMPLE_CHARS = 60000
MAX_SINGLE = 3 * 1024 * 1024

TAG_RE = re.compile(r'<[^>]+>')
SCRIPT_RE = re.compile(r'<(script|style)[^>]*>.*?</\1>', re.S | re.I)
ENT_RE = re.compile(r'&[a-zA-Z#0-9]{2,8};')
CJK_RE = re.compile(r'[\u4e00-\u9fff]')
LETTER_RE = re.compile(r'[A-Za-z]')
DIGIT_RE = re.compile(r'[0-9]')
DIA_RE = re.compile(r'[“"「『]([^”"」』\n]{1,300})[”"」』]')
CHAP_RE = re.compile(
    r'^\s*(?:第\s*[0-9一二三四五六七八九十百千零两]+\s*[章节回卷集部篇]'
    r'|Chapter\s+\d+)')

# ---- 虚构叙事信号（小说）----
ACT_RE = re.compile(
    r'他(?:走|站|坐|转|抬|低|握|推|拉|看|望|盯|笑|叹|皱眉|点头|摇头|伸|收|靠|躺|跪|冲|跟|朝|把手|将手)'
    r'|她(?:走|站|坐|转|抬|低|握|推|拉|看|望|盯|笑|叹|皱眉|点头|摇头|伸|收|靠|躺|跪|冲|跟|朝|把手|将手)'
    r'|说道|问道|答道|笑道|叫道|喊道|低声|沉声|轻声|冷冷地|淡淡道'
    r'|忽然|突然|顿时|猛地|缓缓|慢慢|默默|不禁|忍不[住注]|喃喃')
TIME_RE = re.compile(
    r'第二天|当晚|趁着?夜色|半个?小时后|数日后|过了一会儿|片刻后|不久后'
    r'|这时|此时|与此同时|第二天一早|傍晚|清晨')
SCENE_RE = re.compile(r'^\s*[“"]')      # 以对话开头的段落

# ---- 论述信号（非小说）----
ARGUE_RE = re.compile(
    r'因此|然而|但是|综上|总之|也就是说|换句话说|这意味着|由此可见'
    r'|首先|其次|再次|最后|一方面|另一方面|不仅如此|更重要的是'
    r'|研究表明|数据显示|事实证明|换言之|本质上|实际上|一般来说'
    r'|我们认为|笔者认为|本书认为|可以看到|需要注意的是')
ACAD_RE = re.compile(
    r'参考文献|参考书目|索\s*引|注\s*释|图表目录|页\s*码'
    r'|如\s*图\s*[0-9一二三四五六七八九十]|见\s*表\s*[0-9一二三四五六七八九十]'
    r'|第\s*[0-9一二三四五六七八九十]+\s*章\s*小\s*结'
    r'|版权|图书在版编目|ISBN|出版社|定价|印张|字数\s*[0-9]')
WE_RE = re.compile(r'我们|咱们')


def restore_name(info):
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode('cp437').decode('gb18030')
        except (UnicodeEncodeError, UnicodeDecodeError):
            try:
                name = name.encode('cp437').decode('utf-8')
            except (UnicodeEncodeError, UnicodeDecodeError):
                pass
    return name.replace('\\', '/')


def html_to_text(raw):
    s = SCRIPT_RE.sub(' ', raw)
    s = re.sub(r'<br\s*/?>', '\n', s, flags=re.I)
    s = re.sub(r'</(p|div|h[1-6]|li|tr|blockquote)>', '\n', s, flags=re.I)
    s = TAG_RE.sub('', s)
    s = html.unescape(s)
    s = ENT_RE.sub('', s)
    s = s.replace('\u3000', ' ').replace('\xa0', ' ')
    lines = []
    prev = None
    for ln in s.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        if len(ln) >= 3 and len(set(ln)) == 1:
            continue
        if ln == prev:          # 连续重复行（页眉/标题重复）
            continue
        lines.append(ln)
        prev = ln
    return '\n'.join(lines)


def spine_order(z, infos, by_name):
    """返回 (order, title)。"""
    opf = next((n for n, _ in infos if n.lower().endswith('.opf')), None)
    title = ''
    order = []
    if not opf:
        return order, title
    try:
        xml = z.read(by_name[opf]).decode('utf-8', 'replace')
    except Exception:
        return order, title
    m = re.search(r'<dc:title[^>]*>(.*?)</dc:title>', xml, re.S | re.I)
    if m:
        title = html.unescape(re.sub(r'<[^>]+>', '', m.group(1))).strip()
    man = {}
    for mm in re.finditer(r'<item\b[^>]*>', xml, re.I):
        tag = mm.group(0)
        i_id = re.search(r'\bid="([^"]+)"', tag)
        href = re.search(r'\bhref="([^"]+)"', tag)
        if i_id and href:
            man[i_id.group(1)] = html.unescape(href.group(1))
    base = opf.rsplit('/', 1)[0] if '/' in opf else ''
    for mm in re.finditer(r'<itemref\b[^>]*>', xml, re.I):
        idref = re.search(r'\bidref="([^"]+)"', mm.group(0))
        if not idref:
            continue
        h = man.get(idref.group(1), '')
        if not h:
            continue
        h = h.split('#')[0]
        full = (base + '/' + h) if base else h
        full = os.path.normpath(full).replace('\\', '/')
        if full in by_name:
            order.append(full)
        else:                      # URL 编码/大小写容错
            low = {k.lower(): k for k in by_name}
            k2 = low.get(full.lower())
            if k2:
                order.append(k2)
    return order, title


def sample_text(z, infos, by_name, order):
    """按累计字符取样：头段 / 中段 / 尾段。"""
    docs = [n for n in order
            if n.lower().endswith(('.html', '.xhtml', '.htm', '.xml'))]
    if not docs:
        docs = [n for n, i in infos
                if n.lower().endswith(('.html', '.xhtml', '.htm'))
                and i.file_size < MAX_SINGLE]
        docs.sort(key=lambda n: -by_name[n].file_size)

    def grab(seq):
        buf = []
        acc = 0
        for n in seq:
            if acc >= SEG_CHARS:
                break
            info = by_name.get(n)
            if info is None or info.file_size > MAX_SINGLE:
                continue
            try:
                raw = z.read(info).decode('utf-8', 'replace')
            except Exception:
                continue
            t = html_to_text(raw)
            if t:
                buf.append(t)
                acc += len(t)
        return '\n'.join(buf), acc

    parts = []
    head, a1 = grab(docs[:40])
    if head:
        parts.append(head)
    if len(docs) > 12:
        mid_start = len(docs) // 2
        mid, a2 = grab(docs[mid_start:mid_start + 40])
        if mid:
            parts.append(mid)
    tail, a3 = grab(list(reversed(docs[-40:])))
    if tail:
        parts.append(tail)
    return '\n'.join(parts)[:SAMPLE_CHARS]


def feat(text):
    if not text or len(text) < 200:
        return None
    n = len(text)
    cjk = len(CJK_RE.findall(text))
    letters = len(LETTER_RE.findall(text))
    digits = len(DIGIT_RE.findall(text))
    denom = cjk + letters + digits
    if denom <= 0:
        return None
    cjk_ratio = cjk / denom

    lines = [x.strip() for x in text.splitlines() if x.strip()]
    nl = len(lines)

    dia = DIA_RE.findall(text)
    dia_chars = sum(len(x) for x in dia)
    dialogue = dia_chars / n

    act = len(ACT_RE.findall(text)) * 10000 / n
    timew = len(TIME_RE.findall(text)) * 10000 / n
    argue = len(ARGUE_RE.findall(text)) * 10000 / n
    acad = len(ACAD_RE.findall(text)) * 10000 / n
    we = len(WE_RE.findall(text)) * 10000 / n
    chap = sum(1 for x in lines if CHAP_RE.match(x))
    scene = sum(1 for x in lines if SCENE_RE.match(x))
    para_avg = sum(len(x) for x in lines) / nl if nl else 0
    dia_lines = sum(1 for x in lines if DIA_RE.search(x))

    return dict(
        chars=n, cjk_ratio=round(cjk_ratio, 4),
        dialogue=round(dialogue, 4), dia_n=len(dia),
        dia_line_ratio=round(dia_lines / nl, 4) if nl else 0,
        act_per_10k=round(act, 2), time_per_10k=round(timew, 2),
        argue_per_10k=round(argue, 2), acad_per_10k=round(acad, 2),
        we_per_10k=round(we, 2), chap=chap, scene=scene,
        para_avg=round(para_avg, 1), num_ratio=round(digits / n, 4))


def classify(f):
    """双信号打分。返回 (verdict, reason, score)。

    score > 0 偏小说，< 0 偏非小说。绝对值 < 阈值 → review。
    """
    if f is None:
        return 'review', 'no_text', 0
    if f['cjk_ratio'] < 0.55:
        return 'review', 'cjk_low', 0
    if f['chars'] < 3000:
        return 'review', 'too_short', 0

    s = 0.0
    reasons = []

    # 对话：小说典型 >5%，论述书 <2%；但访谈/引用会拉高，故权重不高
    if f['dialogue'] >= 0.10:
        s += 2.0; reasons.append('dia_hi')
    elif f['dialogue'] >= 0.05:
        s += 1.2; reasons.append('dia_mid')
    elif f['dialogue'] < 0.015:
        s -= 1.5; reasons.append('dia_lo')

    # 动作描写：小说强信号
    if f['act_per_10k'] >= 25:
        s += 2.0; reasons.append('act_hi')
    elif f['act_per_10k'] >= 12:
        s += 1.0; reasons.append('act_mid')
    elif f['act_per_10k'] < 5:
        s -= 1.0; reasons.append('act_lo')

    # 论述连接词：非小说强信号
    if f['argue_per_10k'] >= 30:
        s -= 2.5; reasons.append('argue_hi')
    elif f['argue_per_10k'] >= 15:
        s -= 1.2; reasons.append('argue_mid')

    # 学术/版权标记
    if f['acad_per_10k'] >= 12:
        s -= 1.5; reasons.append('acad_hi')

    # 「我们」（论述体常用）
    if f['we_per_10k'] >= 25:
        s -= 1.0; reasons.append('we_hi')

    # 场景时间词
    if f['time_per_10k'] >= 8:
        s += 1.0; reasons.append('time_hi')

    # 以对话开头的段落占比
    if f['dia_line_ratio'] >= 0.25:
        s += 0.8; reasons.append('dialine_hi')

    if s >= 2.5:
        return 'novel', '+'.join(reasons), round(s, 2)
    if s <= -2.0:
        return 'nonfiction', '+'.join(reasons), round(s, 2)
    return 'review', '+'.join(reasons) or 'weak', round(s, 2)


def work(args):
    idx, row = args
    p = row['src_path']
    base = dict(idx=idx, src_path=p, size=row['size'], title=row['title'],
                author=row['author'])
    try:
        with zipfile.ZipFile(p) as z:
            infos = [(restore_name(i), i) for i in z.infolist()]
            by_name = {n: i for n, i in infos}
            order, t2 = spine_order(z, infos, by_name)
            text = sample_text(z, infos, by_name, order)
    except Exception as e:
        return dict(base, verdict='review', reason='read_error:%s' % str(e)[:50],
                    score=0, chars=0)
    f = feat(text)
    if f is None:
        return dict(base, verdict='review', reason='empty_text', score=0,
                    chars=len(text or ''))
    v, why, sc = classify(f)
    return dict(base, verdict=v, reason=why, score=sc,
                opf_title=t2, **f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--workers', type=int, default=8)
    ap.add_argument('--fresh', action='store_true')
    a = ap.parse_args()

    allrows = list(csv.DictReader(open(PROBE, encoding='utf-8-sig')))
    rows = [r for r in allrows if r['decision'] == 'keep_source']
    print('keep_source %d' % len(rows))

    cols = ['idx', 'src_path', 'size', 'title', 'opf_title', 'author',
            'verdict', 'reason', 'score', 'chars', 'cjk_ratio', 'dialogue',
            'dia_n', 'dia_line_ratio', 'act_per_10k', 'time_per_10k',
            'argue_per_10k', 'acad_per_10k', 'we_per_10k', 'chap', 'scene',
            'para_avg', 'num_ratio']

    pool = rows
    if a.limit:
        random.seed(11 if a.fresh else 7)
        pool = random.sample(rows, min(a.limit, len(rows)))

    # ---- 断点续跑：jsonl 逐条落盘，重启跳过已完成 ----
    done_set = set()
    if a.apply:
        os.makedirs(CK, exist_ok=True)
        jsonl = os.path.join(CK, 'done.jsonl')
        if os.path.isfile(jsonl):
            with open(jsonl, encoding='utf-8') as f:
                for ln in f:
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        d = json.loads(ln)
                        done_set.add(d['src_path'])
                    except Exception:
                        pass          # 半行 / 残行直接忽略
        pool = [r for r in pool if r['src_path'] not in done_set]
        print('断点已有 %d 条，本轮待判 %d 本' % (len(done_set), len(pool)))
    else:
        jsonl = None
        print('本轮待判 %d 本' % len(pool))

    t0 = time.time()
    out = []
    done = 0
    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(work, (i, r)): r for i, r in enumerate(pool)}
        for fu in as_completed(futs):
            rec = None
            try:
                rec = fu.result()
            except Exception as e:
                r = futs[fu]
                rec = dict(idx=-1, src_path=r['src_path'], size=r['size'],
                           title=r['title'], author=r['author'],
                           verdict='review', score=0, chars=0,
                           reason='worker_error:%s' % str(e)[:40])
            out.append(rec)
            if jsonl:
                with open(jsonl, 'a', encoding='utf-8') as jf:
                    jf.write(json.dumps(rec, ensure_ascii=False) + '\n')
            done += 1
            if done % 500 == 0:
                print('  %d/%d  %.0fs' % (done, len(pool), time.time() - t0),
                      flush=True)

    # 有 checkpoint 时以 jsonl 为准重建输出，避免重复
    if a.apply:
        out = []
        seen = set()
        with open(jsonl, encoding='utf-8') as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    d = json.loads(ln)
                except Exception:
                    continue
                key = d.get('src_path')
                if key in seen:
                    continue
                seen.add(key)
                out.append(d)

    dst = REPORT if a.apply else REPORT.replace('.csv', '_pilot.csv')
    with open(dst, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        for r in sorted(out, key=lambda x: x['idx']):
            w.writerow(r)

    c = collections.Counter(r['verdict'] for r in out)
    print('\n=== 判定分布 ===')
    for k, v in c.most_common():
        print('  %-12s %5d  (%.1f%%)' % (k, v, v * 100 / len(out)))
    print('\n=== reason 分布 ===')
    for k, v in collections.Counter(r['reason'] for r in out).most_common(14):
        print('  %-40s %5d' % (k, v))
    print('\n用时 %.1fs  输出 %s' % (time.time() - t0, dst))

    if a.apply:
        os.makedirs(os.path.dirname(RULES), exist_ok=True)
        with open(RULES, 'w', encoding='utf-8') as f:
            json.dump({'version': 'triage-v2-20261116', 'seg_chars': SEG_CHARS,
                       'sample_chars': SAMPLE_CHARS,
                       'novel_threshold': 2.5, 'nonfic_threshold': -2.0},
                      f, ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
