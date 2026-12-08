# -*- coding: utf-8 -*-
"""
哈希缺失时的内容同源补证（通用版）。

场景：候选文件（epub/zip 类容器）与已产出成品（txt）之间的 SHA256 链条断了，
但需要证明「成品确实来自这份源文件」才能安全删除源。

三重证据：
  A. size：候选文件大小 == 记录值
  B. 成品：txt 存在且 SHA256 == 记录的 sha256_txt
  C. 同源：解包容器内文本，归一化后在成品中定位 3 段样本（20%/50%/80% 各 40 字）
          >=2 段命中判同源

用法：
  python evidence_same_source.py --map quarantine_map.csv
  python evidence_same_source.py --map m.csv --only-empty-src-hash --out result.json

CSV 需要列：idx, qpath（候选文件）, size, sha256_txt, txt_path，
          可选 sha256_source（有值则直接核哈希，跳过内容同源）
"""
import argparse
import csv
import hashlib
import html
import json
import os
import re
import sys
import zipfile

CHUNK = 1024 * 1024
DROP = re.compile(r'[^\u4e00-\u9fffA-Za-z0-9]')


def sha256_of(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def strip_html(s):
    s = re.sub(r'(?is)<(script|style)[^>]*>.*?</\1>', ' ', s)
    s = re.sub(r'(?is)<br\s*/?>', '\n', s)
    s = re.sub(r'(?is)</(p|div|h[1-6]|li|tr)>', '\n', s)
    s = re.sub(r'(?s)<[^>]+>', '', s)
    return html.unescape(s)


def container_text(path):
    """从 zip/epub 容器取全部文本段落。非 zip 直接按文本读。"""
    if not zipfile.is_zipfile(path):
        for enc in ('utf-8', 'gb18030', 'big5', 'utf-16'):
            try:
                return open(path, encoding=enc, errors='replace').read()
            except Exception:
                continue
        return ''
    parts = []
    with zipfile.ZipFile(path) as z:
        for n in z.namelist():
            if not n.lower().endswith(('.xhtml', '.html', '.htm', '.txt')):
                continue
            try:
                b = z.read(n)
            except Exception:
                continue
            for enc in ('utf-8', 'gb18030', 'big5', 'utf-16'):
                try:
                    parts.append(strip_html(b.decode(enc)))
                    break
                except Exception:
                    continue
    return '\n'.join(parts)


def norm(s):
    return DROP.sub('', s)


def samples(ns, width=40):
    L = len(ns)
    if L < width * 3:
        return [ns] if L else []
    return [ns[max(0, min(L - width, int(L * fr))):][:width] for fr in (0.2, 0.5, 0.8)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--map', required=True)
    ap.add_argument('--out', default=None)
    ap.add_argument('--only-empty-src-hash', action='store_true')
    ap.add_argument('--min-hits', type=int, default=2)
    args = ap.parse_args()

    rows = list(csv.DictReader(open(args.map, encoding='utf-8-sig')))
    if args.only_empty_src_hash:
        rows = [r for r in rows if not (r.get('sha256_source') or '').strip()]
    out_path = args.out or os.path.splitext(args.map)[0] + '_evidence.json'

    res = []
    ok = 0
    for i, r in enumerate(rows, 1):
        rec = {'idx': r.get('idx'), 'qpath': r.get('qpath'),
               'txt_path': r.get('txt_path')}
        q, t = r.get('qpath'), r.get('txt_path')

        if not os.path.isfile(q):
            rec['verdict'] = 'FAIL_q_missing'
            res.append(rec); continue
        if str(os.path.getsize(q)) != str(r.get('size', '')).strip():
            rec['verdict'] = 'FAIL_size'
            res.append(rec); continue

        if not os.path.isfile(t):
            rec['verdict'] = 'FAIL_txt_missing'
            res.append(rec); continue
        if sha256_of(t) != (r.get('sha256_txt') or '').strip():
            rec['verdict'] = 'FAIL_txt_hash'
            res.append(rec); continue

        hs = (r.get('sha256_source') or '').strip()
        if hs:
            rec['verdict'] = 'PASS_hash' if sha256_of(q) == hs else 'FAIL_src_hash'
            if rec['verdict'] == 'PASS_hash':
                ok += 1
            res.append(rec); continue

        try:
            et = norm(container_text(q))
            tt = norm(open(t, encoding='utf-8', errors='replace').read())
        except Exception as e:
            rec['verdict'] = 'FAIL_read'; rec['err'] = repr(e)
            res.append(rec); continue

        segs = samples(et)
        hits = sum(1 for s in segs if s and s in tt)
        rec.update({'src_norm': len(et), 'txt_norm': len(tt), 'segs': len(segs),
                    'hits': hits,
                    'ratio': round(len(tt) / len(et), 3) if et else 0})
        rec['verdict'] = 'PASS_content' if hits >= args.min_hits else 'FAIL_not_same_source'
        if rec['verdict'] == 'PASS_content':
            ok += 1
        res.append(rec)

        if i % 20 == 0:
            print('  %d/%d  PASS=%d' % (i, len(rows), ok), flush=True)

    json.dump(res, open(out_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    bad = [r for r in res if not str(r['verdict']).startswith('PASS')]
    print('\nPASS %d / %d -> %s' % (ok, len(rows), out_path))
    for b in bad[:20]:
        print('  ', b['idx'], b['verdict'], b.get('hits'), b.get('ratio'))
    return 0 if not bad else 5


if __name__ == '__main__':
    sys.exit(main())
