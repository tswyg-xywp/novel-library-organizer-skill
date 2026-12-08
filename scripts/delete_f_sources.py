# -*- coding: utf-8 -*-
"""删除 F 盘已入库源文件（用户明确确认：直接永久删除 + 清理空目录）。
安全约束：
 - 仅删 deletable_verified.csv 白名单中的确切路径
 - 路径必须位于两个指定源根目录下，且是普通文件
 - 每批 10 个；批前核验 E 盘副本存在且大小一致；批后复核 src 已消失、dst 仍在
 - 任何异常立即中止
 - MODE=precheck 只检查不删除
"""

# --- --help 守卫（这些脚本没有 argparse，直接运行就会开工） ---
import sys as _sys
if "-h" in _sys.argv or "--help" in _sys.argv:
    print(__doc__ or "改脚本顶部常量后直接运行，不接受命令行参数")
    raise SystemExit(0)
import os, csv, sys, hashlib, sqlite3, traceback

MODE = 'delete'            # 改为 'delete' 才真正删除
CSV = r'E:\_小说整理工作区\00_manifest\deletable_verified.csv'
HOLD = r'E:\_小说整理工作区\00_manifest\hold_problems.csv'
LOG = r'E:\_小说整理工作区\logs\delete_f_sources.log'
ROOTS = [r'F:\小说-百度-路方-MD', r'F:\wyg-md-out']
BATCH = 10

def norm(p): return os.path.normcase(os.path.normpath(p))
ROOT_N = [norm(r) for r in ROOTS]

def in_roots(p):
    n = norm(p)
    return any(n.startswith(r + os.sep) for r in ROOT_N)

def log(msg):
    print(msg, flush=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(msg + '\n')

# ---------- 读白名单 ----------
items = []
with open(CSV, 'r', encoding='utf-8-sig', newline='') as f:
    for row in csv.DictReader(f):
        items.append(row)
log(f'白名单条数: {len(items)}')

# 禁止删除集合：异常清单里的任何 src
blocked = set()
if os.path.isfile(HOLD):
    with open(HOLD, 'r', encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            if row.get('src_path'): blocked.add(norm(row['src_path']))
log(f'禁止删除数: {len(blocked)}')

# ---------- 预检 ----------
errors = []
valid = []
gone = []          # F 源已不在磁盘：仅当 E 副本 sha256 完好时才跳过
con = sqlite3.connect(r'E:\_小说整理工作区\state.sqlite')
shamap = {r[0]: r[1] for r in con.execute('SELECT id,sha256 FROM files WHERE kept=1 AND is_novel=1')}
con.close()

def e_ok(dst, rid, sz):
    if not os.path.isfile(dst): return False, 'E副本缺失'
    if sz is not None and os.path.getsize(dst) != sz: return False, 'E副本大小不符'
    h = hashlib.sha256()
    with open(dst, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    if shamap.get(rid) and h.hexdigest() != shamap[rid]: return False, 'E副本hash不符'
    return True, ''

for it in items:
    src = it['src_path']; dst = it['dst_path']; rid = int(it['id'])
    try: sz = int(it['size'])
    except: sz = None
    if not in_roots(src):
        errors.append(('越界路径', src)); continue
    if norm(src) in blocked:
        errors.append(('在禁止清单', src)); continue
    if os.path.isdir(src):
        errors.append(('是目录', src)); continue
    if not os.path.isfile(src):
        # 源已消失：必须完整核验 E 副本 hash 才允许跳过
        ok, why = e_ok(dst, rid, sz)
        if ok: gone.append(src)
        else: errors.append((f'源已不存在且{why}', src))
        continue
    # 源仍在：此前 verify_before_delete.py 已全量 SHA256 双向校验通过，
    # 此处只需快速复核 E 副本存在 + 大小一致（批前还会再查一次）
    if not os.path.isfile(dst):
        errors.append(('E副本缺失', src)); continue
    ssz = os.path.getsize(src); dsz = os.path.getsize(dst)
    if sz is not None and (ssz != sz or dsz != sz):
        errors.append((f'大小不符 src={ssz} dst={dsz} exp={sz}', src)); continue
    if ssz != dsz:
        errors.append(('F/E大小不一致', src)); continue
    valid.append((src, dst, ssz))
log(f'待删(源存在且副本完好): {len(valid)}  已无源(副本完好,跳过): {len(gone)}  异常: {len(errors)}')
for e in errors[:20]: log('  ⚠ ' + str(e))

if MODE != 'delete':
    total = sum(x[2] for x in valid)
    log(f'[PRECHECK] 未删除任何文件。预计可释放 {total/1024**3:.2f} GiB')
    sys.exit(0)
if errors:
    log('❌ 预检存在异常，中止删除。'); sys.exit(1)

# ---------- 分批删除 ----------
deleted = 0; freed = 0
for i in range(0, len(valid), BATCH):
    batch = valid[i:i+BATCH]
    # 批前再核验
    for src, dst, ssz in batch:
        if not os.path.isfile(dst):
            log(f'❌ 批前发现 E 副本缺失，中止: {dst}'); sys.exit(1)
        if not os.path.isfile(src) or os.path.getsize(src) != ssz:
            log(f'❌ 批前源文件变化，中止: {src}'); sys.exit(1)
    # 删除
    for src, dst, ssz in batch:
        try:
            os.remove(src)
        except Exception as e:
            log(f'❌ 删除失败，中止: {src} -> {e}'); sys.exit(1)
    # 批后复核
    for src, dst, ssz in batch:
        if os.path.exists(src):
            log(f'❌ 批后源仍存在，中止: {src}'); sys.exit(1)
        if not os.path.isfile(dst):
            log(f'❌ 批后 E 副本丢失，中止: {dst}'); sys.exit(1)
    deleted += len(batch); freed += sum(x[2] for x in batch)
    if (i // BATCH) % 200 == 0:
        log(f'  进度 {deleted}/{len(valid)}  已释放 {freed/1024**3:.2f} GiB')

log(f'✅ 删除完成: {deleted} 个文件, 释放 {freed/1024**3:.2f} GiB')

# ---------- 清理空目录（仅两个根内，自底向上，os.rmdir 只删空目录） ----------
removed_dirs = 0
for root in ROOTS:
    if not os.path.isdir(root): continue
    for dp, dns, fns in os.walk(root, topdown=False):
        if norm(dp) in ROOT_N:      # 保留两个根目录本身
            continue
        try:
            if not os.listdir(dp):
                os.rmdir(dp); removed_dirs += 1
        except OSError:
            pass                     # 非空或其他原因，跳过
log(f'已清理空目录: {removed_dirs}')

# ---------- 最终统计 ----------
for root in ROOTS:
    n = 0; tot = 0
    for dp,_,fs in os.walk(root):
        for f in fs:
            try: n += 1; tot += os.path.getsize(os.path.join(dp,f))
            except OSError: pass
    log(f'保留 {root}: {n} 个文件, {tot/1024**3:.2f} GiB')
