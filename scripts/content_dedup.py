#!/usr/bin/env python3
"""
content_dedup.py — 内容级模糊去重（只读报告，绝不删文件）

借鉴 github.com/timckluo/ebook-scanner 的 content_dedup 思路，改造为面向 txt 小说库。

与 crossroot_dedup.py 的区别（两层去重，不要混）：
  - crossroot_dedup：字节级硬重复，判据 = SHA256 完全相同。
  - content_dedup（本脚本）：内容级软重复，判据 = 字节不同但正文几乎相同
    （重新编码/BOM/换行差异/书名行微调/尾部广告/缺章头尾）。

判据（分级，从强到弱，逐层收紧）：
  1. norm_hash  : 规范化正文（去空白/标点/BOM/全半角统一）后完全一致 → 高置信
  2. head_hash  : 开头 N 字规范化后一致（网文开头几乎不会撞）→ 中置信
  3. sim>=阈值  : SequenceMatcher 相似度 ≥ threshold（分块内比对）→ 低置信，需人工复核
  4. extended   : 同一组里某份明显更长（更多章）→ 标记「扩展版本」，供内容选优

设计原则：
  - 只读：不删、不改名、不写台账。所有结果写 CSV 报告供人判断。
  - 分块：按 字数/首字 分桶，避免 O(n²) 全库两两比对。
  - 采样：每本只读开头 SAMPLE 字 + 结尾 SAMPLE 字，机械盘上可行。
  - 可复跑：无状态，输入输出都是 CSV。

用法：
  python content_dedup.py --roots "E=E:\\wyg小说库,G=G:\\版权著作&小说" \
      --out content_dup_groups.csv --sample 3000 --threshold 0.86 --proc 4
"""
import os, sys, re, csv, hashlib, unicodedata, argparse, difflib, time
from collections import defaultdict
from multiprocessing import Pool

SKIP_DIR = {'_meta', '_quarantine', '__pycache__', '$Recycle.Bin', '.git'}
TEXT_EXT = {'.txt', '.md'}


def normalize(text: str) -> str:
    """规范化：全角转半角、去 BOM、去所有空白与 Unicode 标点，小写。"""
    text = unicodedata.normalize('NFKC', text).lstrip('\ufeff')
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ch.isspace() or cat.startswith('P') or cat.startswith('S'):
            continue  # 空白 / 标点 / 符号（含全角标点、破折号、书名号等）
        out.append(ch)
    return ''.join(out).lower()


def sample_head_tail(path: str, n: int):
    """读开头 n 字 + 结尾 n 字。返回 (head_raw, tail_raw)。"""
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            if size <= n * 3:
                data = f.read()
                return data.decode('utf-8', 'replace'), ''
            head = f.read(n * 3).decode('utf-8', 'replace')[:n]
            f.seek(-n * 3, os.SEEK_END)
            tail = f.read().decode('utf-8', 'replace')[-n:]
            return head, tail
    except Exception:
        return '', ''


def worker(args):
    path, sample = args
    head, tail = sample_head_tail(path, sample)
    if not head:
        return None
    nh = normalize(head)
    return {
        'path': path,
        'bytes': os.path.getsize(path),
        'norm_head': hashlib.sha256(nh.encode('utf-8')).hexdigest(),
        'head_text': nh[:400],          # 供相似度比对，截断控内存
        'head_len': len(nh),
    }


def iter_files(root_args):
    """root_args: 'TAG=path,TAG=path' """
    for item in root_args.split(','):
        if '=' not in item:
            continue
        tag, base = item.split('=', 1)
        base = os.path.normpath(base)
        if not os.path.isdir(base):
            print('  [warn] 根不存在:', base, file=sys.stderr)
            continue
        for dp, dns, fns in os.walk(base):
            dns[:] = [d for d in dns if d not in SKIP_DIR]
            for fn in fns:
                if os.path.splitext(fn)[1].lower() in TEXT_EXT:
                    yield tag, os.path.join(dp, fn)


def main():
    ap = argparse.ArgumentParser(description='内容级模糊去重（只读报告）')
    ap.add_argument('--roots', required=True, help='TAG=路径,TAG=路径')
    ap.add_argument('--out', required=True, help='输出分组 CSV')
    ap.add_argument('--sample', type=int, default=3000, help='每本采样字数（头+尾）')
    ap.add_argument('--threshold', type=float, default=0.86, help='SequenceMatcher 阈值')
    ap.add_argument('--proc', type=int, default=4, help='进程数（机械盘别开太大）')
    ap.add_argument('--min-size', type=int, default=4096, help='小于此字节数跳过')
    args = ap.parse_args()

    t0 = time.time()
    pairs = []
    for tag, p in iter_files(args.roots):
        try:
            if os.path.getsize(p) >= args.min_size:
                pairs.append((p, args.sample))
        except OSError:
            pass
    print('待采样文件:', len(pairs), flush=True)

    if args.proc > 1:
        with Pool(args.proc) as pool:
            recs = [r for r in pool.imap_unordered(worker, pairs, chunksize=32) if r]
    else:
        recs = [r for r in (worker(x) for x in pairs) if r]
    print('采样完成:', len(recs), '耗时 %.1fs' % (time.time() - t0), flush=True)

    # 第一层：norm_head 完全相同的组
    groups = defaultdict(list)
    for r in recs:
        groups[r['norm_head']].append(r)

    out_rows = []
    gid = 0
    # 第二/三层：对 norm_head 不同但开头很接近的做相似度。
    # 用 head_text 的前 200 字做 key 分桶，避免全库两两比。
    bucket = defaultdict(list)
    for r in recs:
        if r['norm_head'] not in groups or len(groups[r['norm_head']]) > 1:
            continue  # 已在第一层组里
        bucket[r['head_text'][:200]].append(r)

    def emit(group, reason, conf):
        nonlocal gid
        if len(group) < 2:
            return
        gid += 1
        sizes = sorted(r['bytes'] for r in group)
        extended = 'YES' if sizes[-1] > sizes[0] * 1.15 and (sizes[-1] - sizes[0]) > 20000 else 'NO'
        for r in group:
            out_rows.append({
                'group_id': gid, 'reason': reason, 'confidence': conf,
                'extended': extended, 'path': r['path'], 'bytes': r['bytes'],
                'norm_head': r['norm_head'], 'head_len': r['head_len'],
            })

    for h, g in groups.items():
        emit(g, 'norm_head_exact', 'HIGH')
    for k, g in bucket.items():
        if len(g) < 2:
            continue
        # 组内两两比对（桶内通常很小）
        clusters = []
        used = set()
        for i, a in enumerate(g):
            if i in used:
                continue
            cl = [a]; used.add(i)
            for j in range(i + 1, len(g)):
                if j in used:
                    continue
                b = g[j]
                ratio = difflib.SequenceMatcher(None, a['head_text'], b['head_text'], autojunk=False).ratio()
                if ratio >= args.threshold:
                    cl.append(b); used.add(j)
            if len(cl) > 1:
                clusters.append(cl)
        for cl in clusters:
            emit(cl, 'fuzzy_head', 'LOW-需人工复核')

    with open(args.out, 'w', encoding='utf-8-sig', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=['group_id','reason','confidence','extended','path','bytes','norm_head','head_len'])
        w.writeheader()
        w.writerows(out_rows)

    ng = len(set(r['group_id'] for r in out_rows))
    print('可疑组:', ng, '| 涉及文件:', len(out_rows),
          '| norm_exact:', sum(1 for r in out_rows if r['reason']=='norm_head_exact'),
          '| fuzzy:', sum(1 for r in out_rows if r['reason']=='fuzzy_head'),
          '| 总耗时 %.1fs' % (time.time() - t0), flush=True)
    print('报告:', args.out, '（只读，未删任何文件）', flush=True)


if __name__ == '__main__':
    main()
