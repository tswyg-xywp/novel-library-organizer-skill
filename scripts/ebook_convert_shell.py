# -*- coding: utf-8 -*-
r"""电子书转换外壳：成熟内核 + 自己的护栏（参数化，可复用于任意批次）。

内核：Calibre ebook-convert（epub/mobi/azw3/pdf 全覆盖）；官方便携版可用
      calibre-portable-installer.exe "<目标目录>" 无人值守解压，不装系统。
判定：只读 OPF 的 metadata 节点 + 路径关键词（不加载正文、不自己转换格式）
外壳：DRM 检测、无损断言、SHA256、checkpoint、失败分级、不删源

用法：
  python ebook_convert_shell.py --mode probe --inventory <inventory.csv> --report <csv> \
      --work <工作区> --calibre <ebook-convert.exe 路径>
  python ebook_convert_shell.py --mode convert --probe <probe.csv> \
      --out-dir <staging> --report <csv> --work <工作区> --apply --workers 4 --limit 200

依赖：pip install ebooklib；Calibre Portable 或系统 Calibre。缺内核时明确停机。
默认 dry-run，--apply 才写新 txt；绝不删源文件。
"""
import os, sys, csv, json, re, time, zipfile, hashlib, argparse, subprocess
import shutil, threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import Counter
from pathlib import Path

CALIBRE = None          # 由 --calibre 或自动探测填充
WORK = None             # 由 --work 填充
CK_BASE = None          # 由 main 计算

CANDIDATES = [
    'ebook-convert',
    r'C:\Program Files\Calibre2\ebook-convert.exe',
    r'C:\Program Files (x86)\Calibre2\ebook-convert.exe',
]


def detect_calibre(explicit=None):
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    from shutil import which
    for c in CANDIDATES:
        if os.path.isfile(c):
            return c
        w = which(c)
        if w:
            return w
    # 便携版：在工作区 tools/ 下找两层
    if WORK:
        base = os.path.join(WORK, 'tools')
        for dp, _, fs in os.walk(base):
            if 'ebook-convert.exe' in fs:
                return os.path.join(dp, 'ebook-convert.exe')
    return None

NOVEL_PATH = ('小说', '文学', '名著', '言情', '玄幻', '都市', '武侠', '仙侠', '科幻',
              '推理', '悬疑', '惊悚', '历史', '网文', '起点', '晋江', '传记', '故事',
              '经典书籍', '世界名著', '古典名著', '小说经典', '神秘惊悚', '科幻魔幻')
NONNOVEL_PATH = ('绘本', '图鉴', '儿童', '英语', '教材', '教辅', '词典', '字典', '杂志',
                 '菜谱', '摄影', '有声', '图片', '漫画', 'PPT', '课件', '录音', '生活类',
                 '译文纪实', '学习班', '工具书', '图册', '写真')
CHAP_RE = re.compile(r'^\s*(第[零〇一二三四五六七八九十百千万0-9]+[章节卷部篇回集]|Chapter\s+\d+|卷[零〇一二三四五六七八九十0-9]+)', re.I | re.M)
AD_LINE = re.compile(r'^(www\.|http|https|本书由|请收藏|最新网址|QQ群|微信公众号|电子书下载|更多好书|Calibre|calibre)', re.I)
DECOR = re.compile(r'^[=\-*~_—]{3,}\s*$')


def rules_hash(paths):
    h = hashlib.sha256()
    for p in sorted(paths or []):
        fp = Path(p)
        h.update(fp.name.encode('utf-8'))
        if fp.is_file():
            h.update(fp.read_bytes())
    h.update(str(CALIBRE).encode('utf-8'))
    return h.hexdigest()[:16]


def load_done(fp, only_ok=False, retry_match=None):
    """从 append-only JSONL 反算 done set（最后状态优先、容忍半行）。

    only_ok=True 时纯失败项不算完成；retry_match 可只重排某一类失败原因。
    """
    done = set()
    if not fp.is_file():
        return done
    last, ok_ids = {}, set()
    with open(fp, encoding='utf-8') as f:
        for line in f:
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except Exception:
                continue
            k = d.get('id')
            if not k:
                continue
            last[k] = d
            if d.get('result') == 'ok':
                ok_ids.add(k)
    for k, d in last.items():
        if only_ok and k not in ok_ids:
            if retry_match and retry_match not in str(d.get('reason', '')):
                done.add(k)
            continue
        done.add(k)
    return done


def has_drm(path):
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            return 'META-INF/encryption.xml' in names or 'META-INF/rights.xml' in names
    except Exception:
        return False


def decode_xml(raw):
    for enc in ('utf-8-sig', 'utf-8', 'gb18030', 'utf-16'):
        try:
            return raw.decode(enc)
        except UnicodeError:
            continue
    return raw.decode('utf-8', 'replace')


def meta_of(path):
    """只读 OPF 的 metadata 节点，不加载任何 XHTML 正文。

    EbookLib.read_epub 会解析整本书的全部文档项，上万本会慢到不可用；
    判定只需要 dc:title/creator/language/subject，读一个 OPF 即可。
    转换内核仍然是 Calibre，这里只是只读元数据探针，不是自写格式转换。
    """
    import xml.etree.ElementTree as ET
    from urllib.parse import unquote
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        opf = None
        if 'META-INF/container.xml' in names:
            try:
                root = ET.fromstring(decode_xml(z.read('META-INF/container.xml')))
                for el in root.iter():
                    if el.tag.split('}')[-1].lower() == 'rootfile' and el.get('full-path'):
                        opf = unquote(el.get('full-path'))
                        break
            except Exception:
                pass
        if not opf or opf not in names:
            cand = [n for n in names if n.lower().endswith('.opf')]
            opf = cand[0] if cand else None
        if not opf:
            return '', '', '', ''
        root = ET.fromstring(decode_xml(z.read(opf)))
        meta = {'title': '', 'creator': '', 'language': '', 'subject': ''}
        for el in root.iter():
            t = el.tag.split('}')[-1].lower()
            if t in meta and not meta[t] and (el.text or '').strip():
                meta[t] = (el.text or '').strip()[:160]
        return meta['title'], meta['creator'], meta['language'], meta['subject']


def is_novel(rel, title, subject):
    if any(k in rel for k in NONNOVEL_PATH):
        return False, 'path_nonnovel'
    if any(k in rel for k in NOVEL_PATH):
        return True, 'path_novel'
    if any(k in (title + subject) for k in NOVEL_PATH):
        return True, 'opf_novel'
    if re.search(r'(小说|文集|全集|选集|散文集)', title + subject):
        return True, 'opf_title'
    return False, 'undetermined'


def clean(text):
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    lines = [ln for ln in lines if not AD_LINE.match(ln) and not DECOR.match(ln)]
    return '\n'.join(lines) + '\n'


def lossless_ok(raw, body):
    # 必须全文比对：固定窗口（曾用 raw[:300000]）只覆盖前 30 万字符，
    # 3MiB 的网文约有 87% 在窗口外，后段丢章会静默通过。findall 全文成本可接受。
    ch_raw = len(CHAP_RE.findall(raw))
    ch_body = len(CHAP_RE.findall(body))
    if ch_body < ch_raw:
        return False, '章节数减少 %d→%d' % (ch_raw, ch_body)
    # 只比对「有效正文行」：清洗本来就会删掉首尾的广告/装饰行，
    # 拿原始末行去比会误杀正常书籍（实测 3 本里误杀 1 本）。
    def meaningful(lines):
        return [x for x in lines
                if x and not AD_LINE.match(x) and not DECOR.match(x)]
    rl = meaningful([x.strip() for x in raw.splitlines()])
    bl = meaningful([x.strip() for x in body.splitlines()])
    if rl and bl:
        # 全文查找而非固定窗口：末行可能超过 5000 字，窗口里找不到它的前 12 字。
        if rl[0][:12] not in body:
            return False, '首段缺失'
        if rl[-1][:12] not in body:
            return False, '尾段缺失'
    # 按「非空白有效字符」比较：折叠空行、strip 掉全角缩进不能算删正文。
    # 繁体排版书按总字符数比较会误报 12~20% 损失（实测 100 本误杀 15 本）。
    def eff(s):
        return len(re.sub(r'\s', '', s))
    raw_e, body_e = eff(raw), eff(body)
    dropped = [x.strip() for x in raw.splitlines()
               if x.strip() and (AD_LINE.match(x.strip()) or DECOR.match(x.strip()))]
    dropped_chars = sum(eff(x) for x in dropped)
    allowance = max(raw_e * 0.02, min(raw_e * 0.25, len(dropped) * 120 + 200))
    loss = raw_e - body_e
    if loss > allowance + dropped_chars:
        return False, '有效字数损失 %d > 额度 %d (%d→%d)' % (
            loss, int(allowance + dropped_chars), raw_e, body_e)
    if body.count('\ufffd') > raw.count('\ufffd'):
        return False, '引入替换符'
    if len(body) < 200:
        return False, '正文不足 200 字'
    return True, ''


def convert_one(row, out_dir, timeout, apply, rh, done_fp):
    src = row['src_path']
    key = '%s|%s|%s' % (src, row.get('size', ''), rh)
    r = dict(row)
    r.update({'decision': '', 'reason': '', 'chars': 0, 'chapters': 0,
              'sha256_source': '', 'sha256_txt': '', 'dst': '', 'elapsed': 0.0})
    t0 = time.time()
    # 每次用唯一临时名：safe-delete 钩子可能拦下 os.remove，
    # 复用同名 tmp 会让补跑在开头 os.remove 处直接失败。
    tmp = os.path.join(out_dir, '_tmp', '%s_%x_%d.txt' % (
        hashlib.sha1(src.encode('utf-8')).hexdigest()[:16],
        threading.get_ident(), time.time_ns() % 10 ** 9))
    try:
        if not CALIBRE or not os.path.isfile(CALIBRE):
            # 便携版 exe 并发时可能被瞬时锁定，属单本瞬时失败：重试 1 次。
            time.sleep(1.0)
            if not CALIBRE or not os.path.isfile(CALIBRE):
                raise RuntimeError('Calibre 内核瞬时不可读（重试 1 次仍失败）')
        if not apply:
            r['decision'] = 'dry_run_ok'
            return r
        os.makedirs(os.path.dirname(tmp), exist_ok=True)
        if os.path.exists(tmp):
            os.remove(tmp)
        cmd = [CALIBRE, src, tmp,
               '--txt-output-formatting=plain',
               '--txt-output-encoding=utf-8',
               '--max-line-length=0',
               '--newline=windows']
        cp = subprocess.run(cmd, capture_output=True, timeout=timeout)
        if cp.returncode != 0 or not os.path.isfile(tmp):
            err = (cp.stderr or cp.stdout).decode('utf-8', 'replace')[-300:]
            raise RuntimeError('ebook-convert 失败: %s' % err.replace('\n', ' '))
        raw = Path(tmp).read_text(encoding='utf-8', errors='replace')
        body = clean(raw)
        ok, why = lossless_ok(raw, body)
        if not ok:
            raise RuntimeError('无损断言失败: ' + why)
        sub = hashlib.sha1(src.encode('utf-8')).hexdigest()[:2]
        stem = re.sub(r'[\\/:*?"<>|]', '_', os.path.splitext(os.path.basename(src))[0])[:80]
        dst = os.path.join(out_dir, sub, stem + '.txt')
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        base, ext = os.path.splitext(dst)
        k = 2
        while os.path.exists(dst):
            dst = '%s__%d%s' % (base, k, ext)
            k += 1
        with open(dst, 'w', encoding='utf-8', newline='') as f:
            f.write(body)
        if Path(dst).read_text(encoding='utf-8') != body:
            raise RuntimeError('写出回读不一致')
        r.update({
            'decision': 'converted', 'chars': len(body),
            'chapters': len(CHAP_RE.findall(body)),
            'sha256_source': hashlib.sha256(open(src, 'rb').read()).hexdigest(),
            'sha256_txt': hashlib.sha256(body.encode('utf-8')).hexdigest(),
            'dst': dst,
        })
        done_fp.parent.mkdir(parents=True, exist_ok=True)
        with open(done_fp, 'a', encoding='utf-8') as f:
            f.write(json.dumps({'id': key, 'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
                                'result': 'ok'}, ensure_ascii=False) + '\n')
        try:
            os.remove(tmp)
        except OSError:
            pass
    except SystemExit:
        raise
    except Exception as exc:
        r['decision'] = 'fail'
        r['reason'] = '%s: %s' % (type(exc).__name__, str(exc)[:180])
        if apply:
            done_fp.parent.mkdir(parents=True, exist_ok=True)
            with open(done_fp, 'a', encoding='utf-8') as f:
                f.write(json.dumps({'id': key, 'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
                                    'result': 'fail', 'reason': r['reason']},
                                   ensure_ascii=False) + '\n')
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
    r['elapsed'] = round(time.time() - t0, 2)
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', choices=['probe', 'convert'], required=True)
    ap.add_argument('--inventory', default=None, help='probe 模式必传')
    ap.add_argument('--probe', default=None, help='probe 模式产出的 CSV，convert 时必传')
    ap.add_argument('--out-dir', default=None)
    ap.add_argument('--report', required=True)
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--workers', type=int, default=4)
    ap.add_argument('--timeout', type=int, default=90)
    ap.add_argument('--rules', action='append', default=[])
    ap.add_argument('--ext', default='.epub', help='处理的扩展名，逗号分隔')
    ap.add_argument('--calibre', default=None, help='ebook-convert 路径；不传则自动探测')
    ap.add_argument('--work', default=os.getcwd(), help='工作区（checkpoint/报告写这里）')
    ap.add_argument('--ck-key', default=None,
                    help='显式指定 checkpoint 键；脚本改版后继续旧断点时必传')
    ap.add_argument('--retry-failed', action='store_true',
                    help='checkpoint 中纯失败项重新排队（只把 ok 视为完成）')
    ap.add_argument('--retry-match', default=None,
                    help='配合 --retry-failed：只重排失败原因含此子串的条目')
    args = ap.parse_args()
    global CALIBRE, WORK, CK_BASE
    WORK = os.path.abspath(args.work)
    CK_BASE = os.path.join(WORK, 'logs', 'checkpoints', 'calibre_convert')
    CALIBRE = detect_calibre(args.calibre)
    if args.out_dir is None:
        args.out_dir = os.path.join(WORK, 'staging_epub')
    apply = args.apply and args.mode == 'convert'
    rh = rules_hash(args.rules + [__file__])
    ck = args.ck_key or rh          # 断点键与规则哈希解耦，便于脚本改版后续跑
    done_fp = Path(CK_BASE) / ck / 'done.jsonl'
    done = load_done(done_fp, only_ok=args.retry_failed,
                     retry_match=args.retry_match)

    if args.mode == 'probe':
        with open(args.inventory, encoding='utf-8-sig', newline='') as f:
            items = [r for r in csv.DictReader(f)
                     if r['ext'] in tuple(x.strip() for x in args.ext.split(','))]
        if args.limit:
            items = items[:args.limit]
        if args.inventory is None:
            print('probe 模式需要 --inventory')
            return 2
        print('PROBE', len(items), '本；内核 Calibre:', bool(CALIBRE) and os.path.isfile(CALIBRE))
        rows, tally, t0 = [], Counter(), time.time()
        for i, r0 in enumerate(items, 1):
            p = r0['src_path']
            r = {'src_path': p, 'rel': r0['rel'], 'size': r0['size'], 'ext': r0['ext'],
                 'title': '', 'author': '', 'lang': '', 'subject': '',
                 'is_novel': 0, 'signal': '', 'decision': '', 'reason': ''}
            try:
                if has_drm(p):
                    raise RuntimeError('检测到 DRM/加密标记，进人工桶')
                title, author, lang, subj = meta_of(p)
                r.update({'title': title, 'author': author, 'lang': lang, 'subject': subj})
                novel, sig = is_novel(r0['rel'], title, subj)
                r['is_novel'] = int(novel); r['signal'] = sig
                r['decision'] = 'novel_candidate' if novel else 'keep_source'
                if not novel:
                    r['reason'] = sig
            except Exception as exc:
                r['decision'] = 'quarantine'
                r['reason'] = '%s: %s' % (type(exc).__name__, str(exc)[:140])
            tally[r['decision']] += 1
            rows.append(r)
            if i % 500 == 0:
                print('  ', i, '/', len(items), dict(tally), round(time.time() - t0, 1), 's')
        with open(args.report, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader(); w.writerows(rows)
        print('=== PROBE ===', dict(tally), '用时', round(time.time() - t0, 1), 's')
        print('报告:', args.report, '（只读，未写出任何 txt，未改动源文件）')
        return 0

    # convert
    if not CALIBRE or not os.path.isfile(CALIBRE):
        print('系统性失败：找不到 Calibre ebook-convert；请用 --calibre 指定路径或安装便携版。停机。')
        return 2
    with open(args.probe, encoding='utf-8-sig', newline='') as f:
        cand = [r for r in csv.DictReader(f) if r['decision'] == 'novel_candidate']
    cand = [r for r in cand
            if '%s|%s|%s' % (r['src_path'], r['size'], ck) not in done]
    if args.limit:
        cand = cand[:args.limit]
    print('CONVERT 候选', len(cand), '已完成', len(done), '并发', args.workers,
          '超时', args.timeout, 's', '模式', 'APPLY' if apply else 'DRY-RUN')
    os.makedirs(args.out_dir, exist_ok=True)
    results, tally = [], Counter()
    try:
        with ThreadPoolExecutor(max_workers=args.workers) as ex:
            futs = {ex.submit(convert_one, r, args.out_dir, args.timeout, apply, ck, done_fp): r
                    for r in cand}
            for j, fu in enumerate(as_completed(futs), 1):
                r = fu.result()
                results.append(r); tally[r['decision']] += 1
                if j % 50 == 0:
                    print('  ', j, '/', len(cand), dict(tally))
    except SystemExit as exc:
        # 兜底：worker 抛 SystemExit 也不能吞掉已完成的计划项或跳过报告。
        print('警告：worker 触发 SystemExit(%s)，补齐剩余结果后照常落盘报告。' % exc,
              flush=True)
        got = {r['src_path'] for r in results}
        for fu, src in futs.items():
            if src['src_path'] in got:
                continue
            try:
                results.append(fu.result())
            except SystemExit:
                x = dict(src)
                x.update({'decision': 'fail',
                          'reason': 'SystemExit: 内核缺失（worker 停机保护）'})
                results.append(x)
            except Exception as e:
                x = dict(src)
                x.update({'decision': 'fail',
                          'reason': '%s: %s' % (type(e).__name__, str(e)[:180])})
                results.append(x)
        tally = Counter(r['decision'] for r in results)
    with open(args.report, 'w', encoding='utf-8-sig', newline='') as f:
        keys = ['src_path', 'rel', 'title', 'author', 'is_novel', 'signal', 'decision',
                'reason', 'chars', 'chapters', 'sha256_source', 'sha256_txt', 'dst', 'elapsed']
        w = csv.DictWriter(f, fieldnames=keys, extrasaction='ignore')
        w.writeheader(); w.writerows(results)
    print('=== 批末 ===', dict(tally), '报告:', args.report)
    for r in results:
        if r['decision'] == 'fail':
            print('  [✗]', os.path.basename(r['src_path'])[:55], r['reason'][:110])
    if not apply:
        print('DRY-RUN：未写出任何 txt、未写 checkpoint、未改动源 epub。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
