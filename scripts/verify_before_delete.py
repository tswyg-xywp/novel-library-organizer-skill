# -*- coding: utf-8 -*-
"""删除前只读核对：F 源文件与 E 副本逐条 SHA256 双向校验。
产出 deletable_verified.csv（确认可删）与 hold_problems.csv（异常，禁止删除）。
本脚本绝不删除、移动、修改任何文件。
"""

# --- --help 守卫（这些脚本没有 argparse，直接运行就会开工） ---
import sys as _sys
if "-h" in _sys.argv or "--help" in _sys.argv:
    print(__doc__ or "改脚本顶部常量后直接运行，不接受命令行参数")
    raise SystemExit(0)
import os, sqlite3, hashlib, csv
from concurrent.futures import ThreadPoolExecutor

DB = r'E:\_小说整理工作区\state.sqlite'
OUT = r'E:\_小说整理工作区\00_manifest'
con = sqlite3.connect(DB); cur = con.cursor()
cur.execute('SELECT id,src_path,dst_path,sha256,size,title FROM files WHERE kept=1 AND is_novel=1')
rows = cur.fetchall()
print('待校验:', len(rows), flush=True)

def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()

def one(r):
    rid, src, dst, dbsha, size, title = r
    s = src if os.path.isfile(src) else src.replace('/', '\\')
    d = dst if os.path.isfile(dst) else dst.replace('/', '\\')
    if not os.path.isfile(s): return (rid, src, dst, size, title, 'F源缺失')
    if not os.path.isfile(d): return (rid, src, dst, size, title, 'E副本缺失')
    try:
        hs, hd = sha(s), sha(d)
    except Exception as e:
        return (rid, src, dst, size, title, '读取失败:' + str(e)[:60])
    if dbsha and hs != dbsha:
        return (rid, src, dst, size, title, 'F源哈希≠DB')
    if dbsha and hd != dbsha:
        return (rid, src, dst, size, title, 'E副本哈希≠DB')
    if hs != hd:
        return (rid, src, dst, size, title, 'F≠E')
    return (rid, s, d, size, title, 'OK')

with ThreadPoolExecutor(max_workers=12) as ex:
    res = list(ex.map(one, rows))
ok = [x for x in res if x[5] == 'OK']
bad = [x for x in res if x[5] != 'OK']
print('校验通过(可删):', len(ok), ' 异常(禁止删):', len(bad), flush=True)
from collections import Counter
print('异常类型:', Counter(x[5] for x in bad).most_common(), flush=True)
sz = sum(x[3] or 0 for x in ok)
print('确认可释放: %.2f GiB' % (sz / 1024**3), flush=True)

os.makedirs(OUT, exist_ok=True)
shamap = {r[0]: r[3] for r in rows}
with open(os.path.join(OUT, 'deletable_verified.csv'), 'w', newline='', encoding='utf-8-sig') as f:
    w = csv.writer(f); w.writerow(['id', 'src_path', 'dst_path', 'size', 'title', 'sha256'])
    for rid, s, d, size, title, _ in ok:
        w.writerow([rid, s, d, size, title, shamap[rid]])
with open(os.path.join(OUT, 'hold_problems.csv'), 'w', newline='', encoding='utf-8-sig') as f:
    w = csv.writer(f); w.writerow(['id', 'src_path', 'dst_path', 'size', 'title', '问题'])
    for x in bad: w.writerow(x)
print('清单 ->', OUT, flush=True)
