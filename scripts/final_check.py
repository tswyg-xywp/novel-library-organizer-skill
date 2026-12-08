# -*- coding: utf-8 -*-
"""删除完成后的最终校验（只读）：
1) E 盘 30006 本仍在、DB dst_path 零缺失
2) F 盘保留文件数/大小符合预期（应≈9695 / 6.11 GiB）
3) 可删清单里的 F 源已全部消失
4) 抽样复核 E 副本 SHA256 与 DB 一致
"""

# --- --help 守卫（这些脚本没有 argparse，直接运行就会开工） ---
import sys as _sys
if "-h" in _sys.argv or "--help" in _sys.argv:
    print(__doc__ or "改脚本顶部常量后直接运行，不接受命令行参数")
    raise SystemExit(0)
import os, csv, sqlite3, hashlib, random
from collections import Counter

DB = r'E:\_小说整理工作区\state.sqlite'
BASE = r'E:\wyg小说库\版权著作&小说'
CSV = r'E:\_小说整理工作区\00_manifest\deletable_verified.csv'
ROOTS = [r'F:\小说-百度-路方-MD', r'F:\wyg-md-out']

con = sqlite3.connect(DB); cur = con.cursor()

# 1) E 盘与 DB
cur.execute('SELECT id,dst_path,sha256 FROM files WHERE kept=1 AND is_novel=1')
erows = cur.fetchall()
miss = [d for _, d, _ in erows if not os.path.isfile(d)]
def cnt_files(p):
    n = 0
    for dp, _, fs in os.walk(p):
        n += len([x for x in fs if x.lower().endswith('.md')])
    return n
print('E 盘 .md 总数:', cnt_files(BASE), ' DB kept&novel:', len(erows), ' dst_path缺失:', len(miss))
for d in miss[:5]: print('   ⚠', d)

# 2) F 盘保留
print('\nF 盘保留情况:')
tot_n = tot_s = 0
for root in ROOTS:
    n = 0; s = 0; ext = Counter()
    for dp, _, fs in os.walk(root):
        for f in fs:
            try:
                p = os.path.join(dp, f); sz = os.path.getsize(p)
                n += 1; s += sz; ext[os.path.splitext(f)[1].lower()] += 1
            except OSError: pass
    tot_n += n; tot_s += s
    print(f'  {root}: {n} 个 / {s/1024**3:.2f} GiB  扩展名={dict(ext.most_common(6))}')
print(f'  合计: {tot_n} 个 / {tot_s/1024**3:.2f} GiB')

# 3) 可删清单里的 F 源是否都消失
items = list(csv.DictReader(open(CSV, encoding='utf-8-sig', newline='')))
still = [x['src_path'] for x in items if os.path.isfile(x['src_path'])]
print(f'\n可删清单 {len(items)} 条，F 源仍存在: {len(still)}')
for p in still[:10]: print('   ⚠', p)

# 4) 抽样 SHA256（100 本）
random.seed(42)
sample = random.sample(erows, min(100, len(erows)))
bad = []
for rid, d, sha in sample:
    if not os.path.isfile(d): bad.append((rid, '缺失')); continue
    h = hashlib.sha256()
    with open(d, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    if sha and h.hexdigest() != sha: bad.append((rid, 'hash不符'))
print(f'E 副本抽样 SHA256: {len(sample)} 本, 异常 {len(bad)}')
for b in bad[:10]: print('   ⚠', b)

# 5) 最终结构
print('\nE 盘顶层结构:')
for top in sorted(os.listdir(BASE)):
    p = os.path.join(BASE, top)
    if os.path.isdir(p):
        print(f'  {top}: {cnt_files(p)}')
print('\n未分类剩余:', cnt_files(os.path.join(BASE, '06_网络文学', '未分类')))
con.close()
