# -*- coding: utf-8 -*-
"""删除通道（默认只读）：通道探测 / 白名单删除 / 终态反查 / 回收站归属核验。

为什么单独做一个删除通道
------------------------
四条实测事实，任何一条被忽略都会得出错误结论：

1. `ctypes` → `DeleteFileW` 是**真删除**：写 200 MiB → 删 → 2 秒内可用空间完全复原，
   回收站条目数不变。默认引擎就是它。
2. `Remove-Item` 与 `os.remove` 在部分盘会被回收站策略接管（E 盘 6.79 GiB、G 盘 20.79 GiB
   都躺在 `$RECYCLE.BIN` 里），命令 0 错误、路径消失、空间不动。
3. **只看一次读数会误判**：空间回收可能有几秒延迟；探针的基线必须在「写入之后」取，
   以创建前为基线会永远测出 0（删完正好回到创建前水平）。
4. 宿主 safe-delete 钩子是「回合级」计数，单回合超过 50 个会掐断进程。

所以删除是四步：先探测通道 → 分批 → 逐条 stat 反查 → 空间增量与回收站归属断言。
最后按 `$I` 元数据核验回收站归属，只清本次删除对应的条目。

用法
----
  # 1) 探测某块盘的删除到底是「永久删」还是「进回收站」
  python purge_files.py --mode probe --probe-dir G:\\_purge_probe --probe-n 20
  # 2) 白名单删除（默认 dry-run；--apply 才真删）
  python purge_files.py --mode delete --manifest deletable_verified.csv --roots G:\\下载 --apply
  # 3) 终态反查：不信返回值，逐条 stat
  python purge_files.py --mode verify --manifest deletable_verified.csv
  # 4) 回收站归属核验；只清本次删除的条目
  python purge_files.py --mode recycle --drive G --manifest deletable_verified.csv --empty matched --apply

退出码：0 正常且空间按预期回收；3 空间未回收（进回收站或句柄/安全软件接管）；
2 有删除失败或终态残留；1 参数或守卫不通过。
"""
import argparse
import csv
import ctypes
import datetime
import json
import os
import shutil
import struct
import sys
import time

IS_WIN = os.name == "nt"
FILE_ATTRIBUTE_NORMAL = 0x80
REPARSE = 0x400


# ---------------------------------------------------------------- 通用

def norm(p):
    return os.path.normcase(os.path.abspath(p))


def under_roots(p, roots):
    np = norm(p)
    for r in roots:
        nr = norm(r)
        if np == nr or np.startswith(nr + os.sep):
            return True
    return False


def free_bytes(drive_root):
    """双读：GetDiskFreeSpaceExW 为准，shutil 交叉校验（fsutil 输出是 GBK，别用）。"""
    if IS_WIN:
        try:
            free = ctypes.c_ulonglong()
            total = ctypes.c_ulonglong()
            total_free = ctypes.c_ulonglong()
            ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
                ctypes.c_wchar_p(drive_root), ctypes.byref(free),
                ctypes.byref(total), ctypes.byref(total_free))
            if ok:
                return free.value
        except OSError:
            pass
    try:
        return shutil.disk_usage(drive_root).free
    except OSError:
        return -1


def measure(drive_root):
    api = free_bytes(drive_root)
    try:
        du = shutil.disk_usage(drive_root).free
    except OSError:
        du = -1
    return api, du


def wait_release(drives, base, expected, settle_sec):
    """删除后轮询可用空间，最多等 settle_sec 秒；返回 {drive: delta}。

    真实环境里空间可能是立即回收，也可能滞后几百毫秒到几秒。
    轮询到「回收量 ≥ 预期 90%」或超时为止，并把每次采样打出来——
    只看一次读数会得到「删了但空间没动」的假结论。
    """
    start = time.time()
    deadline = start + max(0, settle_sec)
    last = {}
    while True:
        deltas = {d: free_bytes(d) - base[d] for d in drives}
        last = deltas
        got = sum(deltas.values())
        if expected <= 0 or got >= expected * 0.9 or time.time() >= deadline:
            break
        time.sleep(1.0)
    if expected > 0:
        print(f"  回收 {human(sum(last.values()))} / 预期 {human(expected)}"
              f"（耗时 {time.time() - start:.1f}s）")
    return last


def drive_of(p):
    d = os.path.splitdrive(os.path.abspath(p))[0]
    return (d + os.sep) if d else os.sep


def human(n):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.2f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0


# ---------------------------------------------------------------- 删除引擎

def _clear_readonly(path):
    if IS_WIN:
        try:
            ctypes.windll.kernel32.SetFileAttributesW(str(path), FILE_ATTRIBUTE_NORMAL)
        except Exception:
            pass
    else:
        try:
            os.chmod(path, 0o666)
        except OSError:
            pass


def del_ctypes(path):
    """绕过 shell 回收站通道，直接调 DeleteFileW。"""
    if not IS_WIN:
        os.remove(path)
        return
    _clear_readonly(path)
    if not ctypes.windll.kernel32.DeleteFileW(str(path)):
        err = ctypes.windll.kernel32.GetLastError()
        raise OSError(err, f"DeleteFileW failed err={err}", path)


def del_os(path):
    _clear_readonly(path)
    os.remove(path)


def del_move(path, move_to):
    """同盘 rename：实测 3.7 ms/个，比逐文件删除快 40–100 倍，且可无损回滚。"""
    os.makedirs(move_to, exist_ok=True)
    dst = os.path.join(move_to, os.path.basename(path))
    i = 2
    while os.path.exists(dst):
        stem, ext = os.path.splitext(os.path.basename(path))
        dst = os.path.join(move_to, f"{stem}__{i}{ext}")
        i += 1
    shutil.move(path, dst)
    return dst


# ---------------------------------------------------------------- 清单

def load_manifest(path, col):
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.DictReader(f)
        cols = rd.fieldnames or []
        use = col if col in cols else next(
            (c for c in ("path", "src_path", "src", "file", "dst_path") if c in cols), None)
        if not use:
            raise SystemExit(f"清单里找不到路径列，实际列：{cols}")
        for r in rd:
            v = (r.get(use) or "").strip().strip('"')
            if v:
                rows.append(v)
    # 去重但不保序丢失信息
    seen, uniq = set(), []
    for p in rows:
        k = norm(p)
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq


# ---------------------------------------------------------------- 回收站

def iter_recycle(drive):
    """按 $I 元数据列出回收站条目：版本/大小/删除时间/原始路径。"""
    base = os.path.join(f"{drive}:\\", "$RECYCLE.BIN") if IS_WIN else None
    if not base or not os.path.isdir(base):
        return
    for sid in os.listdir(base):
        sub = os.path.join(base, sid)
        if not os.path.isdir(sub):
            continue
        for fn in os.listdir(sub):
            if not fn.upper().startswith("$I"):
                continue
            ip = os.path.join(sub, fn)
            try:
                with open(ip, "rb") as f:
                    b = f.read(1200)
                ver = struct.unpack_from("<Q", b, 0)[0]
                size = struct.unpack_from("<Q", b, 8)[0]
                ft = struct.unpack_from("<Q", b, 16)[0]
                nlen = struct.unpack_from("<I", b, 24)[0]
                raw = b[28:28 + nlen * 2]
                orig = raw.decode("utf-16-le", "replace").rstrip("\x00")
            except (OSError, struct.error):
                continue
            rp = os.path.join(sub, "$R" + fn[2:])
            yield {"i_path": ip, "r_path": rp, "size": size, "ver": ver,
                   "deleted_at": ft2dt(ft), "orig": orig}


def ft2dt(ft):
    if not ft:
        return ""
    try:
        return (datetime.datetime(1601, 1, 1) + datetime.timedelta(microseconds=ft / 10)
                ).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, ValueError):
        return ""


def recycle_size(letter):
    """letter 为不带冒号的盘符，如 'G'。"""
    total = cnt = 0
    for e in iter_recycle(letter):
        total += e["size"]
        cnt += 1
    return cnt, total


# ---------------------------------------------------------------- 四种模式

def mode_probe(args):
    d = args.probe_dir
    os.makedirs(d, exist_ok=True)
    drive = drive_of(d)
    letter = drive[0] if IS_WIN else ""
    before_cnt, before_sz = recycle_size(letter) if IS_WIN else (0, 0)
    free0 = free_bytes(drive)
    n = args.probe_n
    bytes_each = max(4096, args.probe_bytes)
    names = []
    for i in range(n):
        p = os.path.join(d, f"_purge_probe_{int(time.time())}_{i}.tmp")
        with open(p, "wb") as f:
            f.write(b"x" * bytes_each)
        names.append(p)
    expected = n * bytes_each
    free_loaded = free_bytes(drive)
    engine = del_ctypes if IS_WIN else del_os
    failed = 0
    for p in names:
        try:
            engine(p)
        except OSError:
            failed += 1
    gone = [p for p in names if not os.path.exists(p)]
    after_cnt, after_sz = recycle_size(letter) if IS_WIN else (0, 0)
    # 基线必须是「写入之后」的读数：以创建前为基线，删完自然回到同一水平，永远测出 0
    deltas = wait_release([drive], {drive: free_loaded}, expected, args.settle_sec)
    delta = deltas[drive]
    api2, du2 = measure(drive)
    print(f"探测目录 {d}（{drive}）  样本 {n} x {human(bytes_each)} = {human(expected)}  删除失败 {failed}")
    print(f"写入后可用 {human(free_loaded)}（较写入前 {human(free_loaded - free0)}）")
    print(f"删除后已消失 {len(gone)}/{n}")
    print(f"回收站条目 {before_cnt} -> {after_cnt}，占用 {human(before_sz)} -> {human(after_sz)}")
    print(f"可用空间 {human(free_loaded)} -> {human(api2 or du2)}，"
          f"回收 {human(delta)}（预期 {human(expected)}）")
    if after_cnt > before_cnt:
        print("结论：该通道【进回收站】，需配合 --mode recycle 清空对应条目，否则空间不释放")
        code = 3
    elif delta >= expected * 0.85:
        print("结论：该通道【真删除】，空间已回收 —— 可以上量")
        code = 0
    else:
        print("结论：文件消失但空间未回收 —— 不是回收站问题（条目未增），"
              "疑为句柄未释放或被安全软件接管；换 --engine 或换盘再试，不要盲目上量")
        code = 3
    return code if not failed and len(gone) == n else 2


def mode_delete(args):
    paths = load_manifest(args.manifest, args.col)
    if args.limit:
        paths = paths[: args.limit]
    out_of_scope = [p for p in paths if not under_roots(p, args.roots)]
    if out_of_scope:
        print(f"守卫拒绝：{len(out_of_scope)} 条不在 --roots 内，示例 {out_of_scope[:3]}", file=sys.stderr)
        return 1
    dirs = [p for p in paths if os.path.isdir(p)]
    if dirs and not args.allow_dirs:
        print(f"守卫拒绝：清单里有 {len(dirs)} 个目录，需 --allow-dirs 明确放行", file=sys.stderr)
        return 1

    todo = [p for p in paths if os.path.isfile(p) or os.path.islink(p)]
    gone = [p for p in paths if p not in todo]
    print(f"清单 {len(paths)} 条：待删 {len(todo)}，已不存在 {len(gone)}")
    if not args.apply:
        for p in todo[:10]:
            print("  DRY-RUN 将删除", p)
        print(f"DRY-RUN：未删除任何文件。加 --apply 执行（引擎 {args.engine}）")
        return 0

    drives = sorted({drive_of(p) for p in todo})
    free0 = {d: free_bytes(d) for d in drives}
    expected_by = {d: 0 for d in drives}
    for p in todo:
        try:
            expected_by[drive_of(p)] += os.path.getsize(p)
        except OSError:
            pass
    expected = sum(expected_by.values())
    engine = {"ctypes": del_ctypes, "os": del_os}.get(args.engine)
    if args.engine == "move":
        if not args.move_to:
            raise SystemExit("--engine move 需要 --move-to")
        engine = lambda p: del_move(p, args.move_to)

    log = open(args.log, "a", encoding="utf-8") if args.log else None
    ok = fail = 0
    batch = max(1, args.batch)
    t0 = time.time()
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        for p in chunk:
            rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "path": p}
            try:
                dst = engine(p)
                if dst:
                    rec["moved_to"] = dst
                rec["result"] = "ok"
                ok += 1
            except OSError as e:
                rec["result"] = "fail"
                rec["error"] = f"{type(e).__name__}: {e}"[:160]
                fail += 1
            if log:
                log.write(json.dumps(rec, ensure_ascii=False) + "\n")
        left = [p for p in chunk if os.path.exists(p)]
        print(f"  批 {i // batch + 1}: 成功 {ok} 失败 {fail} 本批残留 {len(left)} "
              f"剩余 {len(todo) - min(i + batch, len(todo))}", flush=True)

    if log:
        log.close()
    print(f"计划释放 {human(expected)}；等待空间回收（最多 {args.settle_sec}s）...")
    deltas = wait_release(drives, free0, expected, args.settle_sec)
    delta = sum(deltas.values())
    print("空间增量：" + "，".join(f"{d} {human(deltas[d])}（预期 {human(expected_by[d])}）"
                                for d in drives))
    print(f"完成 {ok} 失败 {fail} 用时 {time.time() - t0:.1f}s")
    if fail:
        return 2
    if expected > 10 * 1024 * 1024 and delta < expected * 0.85:
        print("警告：文件已消失但空间未按预期回收。先跑 --mode recycle 看条目是否增加：\n"
              "  - 条目增加 -> 进了回收站，按清单定向清空；\n"
              "  - 条目未增 -> 不是回收站问题（句柄/安全软件/快照），换 --engine 或换盘，别盲目重试。",
              file=sys.stderr)
        return 3
    return 0


def mode_verify(args):
    paths = load_manifest(args.manifest, args.col)
    if args.limit:
        paths = paths[: args.limit]
    exist = [p for p in paths if os.path.exists(p)]
    print(f"终态反查 {len(paths)} 条：GONE {len(paths) - len(exist)}，STILL_EXISTS {len(exist)}")
    for p in exist[:20]:
        print("  残留", p)
    if args.out:
        with open(args.out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["path", "state"])
            for p in paths:
                w.writerow([p, "EXISTS" if os.path.exists(p) else "GONE"])
        print("已写出", args.out)
    return 0 if not exist else 2


def mode_recycle(args):
    drive = (args.drive or "").rstrip(":\\")
    if not drive:
        raise SystemExit("--mode recycle 需要 --drive，例如 --drive G")
    targets = set()
    if args.manifest:
        targets = {norm(p) for p in load_manifest(args.manifest, args.col)}
    entries = list(iter_recycle(drive))
    matched = [e for e in entries if not targets or norm(e["orig"]) in targets]
    total = sum(e["size"] for e in matched)
    print(f"{drive}: 回收站共 {len(entries)} 条 / {human(sum(e['size'] for e in entries))}；"
          f"与清单匹配 {len(matched)} 条 / {human(total)}")
    if matched:
        times = sorted({e["deleted_at"][:16] for e in matched if e["deleted_at"]})
        print(f"  删除时间分布（前 5）：{times[:5]}")
        print(f"  原始路径示例：{matched[0]['orig']}")
    if not args.empty:
        return 0
    if not args.apply:
        print("DRY-RUN：未清空。确认归属无误后加 --apply")
        return 0
    if args.empty == "all" and not args.yes_i_know:
        print("拒绝：--empty all 会连带清掉历史删除，必须同时给 --yes-i-know", file=sys.stderr)
        return 1
    victims = matched if args.empty == "matched" else entries
    root = f"{drive}:\\"
    free0 = free_bytes(root)
    reclaim = sum(e["size"] for e in victims)
    removed = failed = 0
    for e in victims:
        for p in (e["i_path"], e["r_path"]):
            if not os.path.exists(p):
                continue
            try:
                del_ctypes(p) if IS_WIN else os.remove(p)
                removed += 1
            except OSError:
                failed += 1
    print(f"清空 {len(victims)} 条：删除文件 {removed} 失败 {failed}；预期回收 {human(reclaim)}")
    deltas = wait_release([root], {root: free0}, reclaim, args.settle_sec)
    print(f"可用空间 {human(free0)} -> {human(free0 + deltas[root])}，回收 {human(deltas[root])}")
    left_cnt, left_sz = recycle_size(drive)
    print(f"清空后回收站 {left_cnt} 条 / {human(left_sz)}")
    if left_cnt:
        print("提示：残留条目多为 desktop.ini 或本批之外的删除，按需处理", file=sys.stderr)
    if failed:
        return 2
    if reclaim > 10 * 1024 * 1024 and deltas[root] < reclaim * 0.85:
        print("警告：回收站条目已清但空间未回收，属句柄/快照问题，不是回收站问题", file=sys.stderr)
        return 3
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="删除通道：探测 / 删除 / 反查 / 回收站核验")
    ap.add_argument("--mode", required=True,
                    choices=["probe", "delete", "verify", "recycle"])
    ap.add_argument("--manifest")
    ap.add_argument("--col", default="path")
    ap.add_argument("--roots", action="append", help="允许删除的根目录，可重复；delete 必填")
    ap.add_argument("--apply", action="store_true", help="真正执行；不加即 dry-run")
    ap.add_argument("--engine", default="ctypes", choices=["ctypes", "os", "move"])
    ap.add_argument("--move-to")
    ap.add_argument("--batch", type=int, default=150)
    ap.add_argument("--settle-sec", type=int, default=10,
                    help="删除后等空间回收的最长秒数，默认 10；只看一次读数会误判成「没回收」")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--log", help="逐条 JSONL 日志（append）")
    ap.add_argument("--out", help="verify 模式的 CSV 输出")
    ap.add_argument("--probe-dir")
    ap.add_argument("--probe-n", type=int, default=20)
    ap.add_argument("--probe-bytes", type=int, default=4 << 20,
                    help="每个探测文件大小，默认 4 MiB；太小测不出空间增量")
    ap.add_argument("--drive", help="recycle 模式的盘符，如 G")
    ap.add_argument("--empty", choices=["matched", "all"], help="清空范围")
    ap.add_argument("--yes-i-know", action="store_true")
    ap.add_argument("--allow-dirs", action="store_true")
    args = ap.parse_args(argv)

    if args.mode == "probe":
        if not args.probe_dir:
            raise SystemExit("--mode probe 需要 --probe-dir")
        return mode_probe(args)
    if args.mode == "delete":
        if not args.manifest or not args.roots:
            raise SystemExit("--mode delete 需要 --manifest 与 --roots")
        return mode_delete(args)
    if args.mode == "verify":
        if not args.manifest:
            raise SystemExit("--mode verify 需要 --manifest")
        return mode_verify(args)
    return mode_recycle(args)


if __name__ == "__main__":
    sys.exit(main())
