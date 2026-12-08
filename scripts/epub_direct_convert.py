#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""出版书 epub → txt 快速引擎（P8-fast）。

为什么不用 Calibre 跑全量：单本平均 41 秒（每次都要拉起整个运行时），
7,633 本需 14 小时；本引擎按 spine 顺序直读，单本 0.02–0.11 秒。

实测对比（同 3 本，Calibre vs 本引擎）：字数差 -0.0% / +0.5% / 0.0%，
前 3000 字相似度 1.00 / 0.97 / 1.00。

spine 解析沿用 triage 里已验证的实现（已解决 itemref/idref 与 cp437 文件名
两个历史坑），清洗与无损断言沿用 convert_pub 的规则，两者口径一致。

用法：
  python convert_pub_fast.py                     # dry-run
  python convert_pub_fast.py --apply             # 写 txt
  python convert_pub_fast.py --apply --workers 6
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

OUT = os.path.join(HERE, '00_manifest')
PROBE = os.path.join(OUT, 'pub_probe.csv')
STAGING = os.path.join(HERE, 'staging_pub_fast')
CK = os.path.join(HERE, 'logs', 'checkpoints', 'pub_fast')
REPORT = os.path.join(OUT, 'pub_fast_report.csv')

MAX_DOC = 8 * 1024 * 1024


def _import_libs():
    """子进程里导入，避免 Windows spawn 下重复初始化。"""
    import triage_epub_pub as T
    import convert_pub as C
    return T, C


def convert_one(args):
    idx, row = args
    T, C = _import_libs()
    src = row['src_path']
    rec = {'idx': idx, 'src_path': src, 'size': row.get('size', ''),
           'title': row.get('title', ''), 'author': row.get('author', ''),
           'triage': row.get('triage', ''), 'triage_score': row.get('triage_score', ''),
           'decision': '', 'reason': '', 'chars': 0, 'chapters': 0,
           'copy_block_lines': 0, 'n_docs': 0, 'sha256_source': '',
           'sha256_txt': '', 'dst': '', 'elapsed': 0.0}
    t0 = time.time()
    try:
        with zipfile.ZipFile(src) as z:
            infos = [(T.restore_name(i), i) for i in z.infolist()]
            by = {n: i for n, i in infos}
            order, _ = T.spine_order(z, infos, by)
            docs = [n for n in order
                    if n.lower().endswith(('.html', '.xhtml', '.htm', '.xml'))]
            if not docs:
                docs = [n for n, i in infos
                        if n.lower().endswith(('.html', '.xhtml', '.htm'))
                        and i.file_size < MAX_DOC]
                docs.sort(key=lambda n: -by[n].file_size)
            if not docs:
                raise RuntimeError('包内无 html 文档')
            parts = []
            for n in docs:
                info = by.get(n)
                if info is None or info.file_size > MAX_DOC:
                    continue
                try:
                    raw = z.read(info).decode('utf-8', 'replace')
                except Exception:
                    continue
                t = T.html_to_text(raw)
                if t:
                    parts.append(t)
            raw = '\n'.join(parts)
        if len(raw) < 500:
            raise RuntimeError('正文过短（%d 字）' % len(raw))

        raw2, cut = C.strip_copyright_head(raw)
        body = C.clean(raw2)
        ok, why = C.lossless_ok(raw2, body)
        if not ok:
            raise RuntimeError('无损断言失败: ' + why)

        sub = hashlib.sha1(src.encode('utf-8')).hexdigest()[:2]
        stem = re.sub(r'[\\/:*?"<>|]', '_', os.path.splitext(os.path.basename(src))[0])[:80]
        if not _APPLY:
            rec.update({'decision': 'dry_ok', 'chars': len(body),
                        'chapters': len(C.CHAP_RE.findall(body)),
                        'n_docs': len(docs)})
            rec['elapsed'] = round(time.time() - t0, 2)
            return rec

        d = os.path.join(STAGING, sub)
        os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, stem + '.txt')
        base, ext = os.path.splitext(dst)
        k = 2
        while os.path.exists(dst):
            dst = '%s__%d%s' % (base, k, ext)
            k += 1
        tmp = dst + '.tmp'
        with open(tmp, 'w', encoding='utf-8', newline='') as f:
            f.write(body)
        os.replace(tmp, dst)
        if open(dst, encoding='utf-8').read() != body:
            raise RuntimeError('写出回读不一致')

        h = hashlib.sha256()
        with open(src, 'rb') as f:
            while True:
                b = f.read(1024 * 1024)
                if not b:
                    break
                h.update(b)
        rec.update({'decision': 'converted', 'chars': len(body),
                    'chapters': len(C.CHAP_RE.findall(body)),
                    'copy_block_lines': cut, 'n_docs': len(docs),
                    'sha256_source': h.hexdigest(),
                    'sha256_txt': hashlib.sha256(body.encode('utf-8')).hexdigest(),
                    'dst': dst})
    except Exception as exc:
        rec['decision'] = 'fail'
        rec['reason'] = '%s: %s' % (type(exc).__name__, str(exc)[:170])
    rec['elapsed'] = round(time.time() - t0, 2)
    return rec


_APPLY = False


def _init(apply_flag):
    global _APPLY
    _APPLY = apply_flag


def main():
    global _APPLY
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--workers', type=int, default=6)
    ap.add_argument('--limit', type=int, default=0)
    a = ap.parse_args()
    _APPLY = a.apply

    rows = [r for r in csv.DictReader(open(PROBE, encoding='utf-8-sig'))
            if r['decision'] == 'novel_candidate']
    os.makedirs(CK, exist_ok=True)
    done = set()
    jf = os.path.join(CK, 'done.jsonl')
    if a.apply and os.path.isfile(jf):
        for ln in open(jf, encoding='utf-8'):
            ln = ln.strip()
            if not ln:
                continue
            try:
                done.add(json.loads(ln)['src_path'])
            except Exception:
                pass
        rows = [r for r in rows if r['src_path'] not in done]
    if a.limit:
        rows = rows[:a.limit]
    print('待转 %d 本（断点已完成 %d）并发 %d 模式 %s'
          % (len(rows), len(done), a.workers, 'APPLY' if a.apply else 'DRY-RUN'),
          flush=True)

    t0 = time.time()
    results = []
    ok = fail = 0
    with ProcessPoolExecutor(max_workers=a.workers, initializer=_init,
                             initargs=(a.apply,)) as ex:
        futs = {ex.submit(convert_one, (i, r)): r for i, r in enumerate(rows)}
        for j, fu in enumerate(as_completed(futs), 1):
            try:
                rec = fu.result()
            except Exception as e:
                r = futs[fu]
                rec = {'idx': -1, 'src_path': r['src_path'], 'title': r.get('title', ''),
                       'decision': 'fail', 'reason': 'worker:%s' % str(e)[:120],
                       'chars': 0, 'dst': '', 'size': r.get('size', '')}
            results.append(rec)
            if rec['decision'] == 'converted':
                ok += 1
            elif rec['decision'] == 'fail':
                fail += 1
            if a.apply:
                with open(jf, 'a', encoding='utf-8') as f:
                    f.write(json.dumps({'src_path': rec['src_path'],
                                        'result': rec['decision']}, ensure_ascii=False) + '\n')
            if j % 500 == 0:
                print('  %d/%d  成功 %d 失败 %d  %.0fs'
                      % (j, len(rows), ok, fail, time.time() - t0), flush=True)

    # 汇总（含历史断点）
    if a.apply:
        allrec = {}
        if os.path.isfile(REPORT):
            for r in csv.DictReader(open(REPORT, encoding='utf-8-sig')):
                allrec[r['src_path']] = r
        for r in results:
            allrec[r['src_path']] = r
        final = list(allrec.values())
    else:
        final = results

    cols = ['idx', 'src_path', 'size', 'title', 'author', 'triage', 'triage_score',
            'decision', 'reason', 'chars', 'chapters', 'copy_block_lines', 'n_docs',
            'sha256_source', 'sha256_txt', 'dst', 'elapsed']
    dst_rep = REPORT if a.apply else REPORT.replace('.csv', '_dry.csv')
    with open(dst_rep, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        for r in final:
            w.writerow(r)

    import collections
    c = collections.Counter(r.get('decision') for r in final)
    print('\n=== 结果 ===', dict(c), '用时 %.0fs' % (time.time() - t0))
    if a.apply:
        bad = [r for r in final if r.get('decision') == 'fail']
        print('失败 %d 本，前 6 条原因：' % len(bad))
        for r in bad[:6]:
            print('  [✗]', (r.get('title') or '')[:34], '|', (r.get('reason') or '')[:110])
    print('报告:', dst_rep)


if __name__ == '__main__':
    main()
