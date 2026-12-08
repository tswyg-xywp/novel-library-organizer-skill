#!/usr/bin/env python3
r"""Read-only prerequisite check for a new organizing batch.

Checks Python version, SQLite availability, optional PDF backends, path
reachability/writability and free disk space. Never touches novel files.
Exit codes: 0 = all good, 1 = blocking problem, 2 = warnings only.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sqlite3
import sys

MIN_PYTHON = (3, 9)
PDF_BACKENDS = ("fitz", "pypdf", "PyPDF2", "pdfplumber", "pdfminer")


def human(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.2f} {unit}"
        n /= 1024
    return f"{n:.2f} TiB"


def dir_size(path: str) -> tuple[int, int]:
    files = 0
    total = 0
    for dirpath, _, names in os.walk(path):
        for name in names:
            full = os.path.join(dirpath, name)
            try:
                total += os.path.getsize(full)
                files += 1
            except OSError:
                pass
    return files, total


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Read-only prerequisite check before starting a batch."
    )
    ap.add_argument("--roots", action="append", default=[],
                    help="Source directory (repeatable). Must already exist.")
    ap.add_argument("--library", help="Final library directory.")
    ap.add_argument("--work", help="Workspace directory for DB, manifests and logs.")
    ap.add_argument("--need-pdf", action="store_true",
                    help="Require at least one PDF text-extraction backend.")
    ap.add_argument("--estimate-size", action="store_true",
                    help="Walk source directories to estimate required free space.")
    ap.add_argument("--probe-write", action="store_true",
                    help="Create and remove a zero-byte probe file in --work.")
    ap.add_argument("--json", action="store_true", help="Emit a JSON report.")
    args = ap.parse_args()

    checks: list[dict] = []

    def add(name: str, ok: bool, detail: str, blocking: bool = True) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail,
                       "blocking": blocking, "level": "OK" if ok else
                       ("BLOCK" if blocking else "WARN")})

    py = sys.version_info
    add("python>=3.9", py >= MIN_PYTHON,
        f"Python {py.major}.{py.minor}.{py.micro} at {sys.executable}")

    try:
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE t (x INTEGER)")
        con.execute("INSERT INTO t VALUES (1)")
        con.commit()
        con.close()
        add("sqlite3", True, "in-memory DB create/insert/commit OK")
    except Exception as exc:  # pragma: no cover - environment dependent
        add("sqlite3", False, f"SQLite unusable: {exc}")

    found = [m for m in PDF_BACKENDS if importlib.util.find_spec(m)]
    pdf_ok = bool(found) or not args.need_pdf
    add("pdf_backend", pdf_ok,
        ("available: " + ", ".join(found)) if found else
        "none installed; install with: pip install pymupdf  (fallback: pip install pypdf)",
        blocking=args.need_pdf)

    for i, root in enumerate(args.roots, 1):
        exists = os.path.isdir(root)
        add(f"root_{i}", exists,
            f"{root} - {'reachable' if exists else 'MISSING or not a directory'}")

    for label, path in (("library", args.library), ("work", args.work)):
        if not path:
            continue
        parent = path if os.path.isdir(path) else os.path.dirname(os.path.abspath(path))
        parent_ok = os.path.isdir(parent)
        add(f"{label}_path", parent_ok,
            f"{path} - parent {'exists' if parent_ok else 'MISSING'}: {parent}")
        if parent_ok:
            writable = os.access(path if os.path.isdir(path) else parent, os.W_OK)
            add(f"{label}_writable", writable,
                f"{path} - {'writable' if writable else 'NOT writable'}")

    if args.probe_write and args.work and os.path.isdir(args.work):
        probe = os.path.join(args.work, ".write_probe.tmp")
        try:
            with open(probe, "wb"):
                pass
            os.remove(probe)
            add("work_probe", True, "zero-byte probe create/remove OK")
        except OSError as exc:
            add("work_probe", False, f"probe failed: {exc}")

    est = 0
    if args.estimate_size and args.roots:
        for root in args.roots:
            if os.path.isdir(root):
                n, s = dir_size(root)
                est += s
                add(f"size:{os.path.basename(root)}", True,
                    f"{n} files, {human(s)}", blocking=False)

    free_targets: list[tuple[str, str]] = []
    if args.library and os.path.isdir(os.path.dirname(os.path.abspath(args.library))):
        free_targets.append(("library", args.library))
    if args.work and os.path.isdir(os.path.dirname(os.path.abspath(args.work))):
        free_targets.append(("work", args.work))
    for label, path in free_targets:
        try:
            free = shutil.disk_usage(path).free
            enough = free >= est * 1.2 if est else free >= 1024 ** 3
            detail = f"{human(free)} free on {path}"
            if not enough:
                detail += f" - WARNING: need about {human(est * 1.2) if est else '1 GiB'}"
            add(f"free_space:{label}", enough, detail, blocking=False)
        except OSError as exc:
            add(f"free_space:{label}", False, f"disk_usage failed: {exc}")

    blocking_fail = [c for c in checks if not c["ok"] and c["blocking"]]
    warnings = [c for c in checks if not c["ok"] and not c["blocking"]]

    if args.json:
        print(json.dumps({
            "ok": not blocking_fail,
            "checks": checks,
            "blocking_failures": len(blocking_fail),
            "warnings": len(warnings),
            "estimated_source_bytes": est,
        }, ensure_ascii=False, indent=2))
    else:
        print("=== prerequisite check ===")
        for c in checks:
            print(f"  [{c['level']:5s}] {c['check']:24s} {c['detail']}")
        print(f"--- {len(checks)} checks, {len(blocking_fail)} blocking, "
              f"{len(warnings)} warnings ---")
        if est:
            print(f"estimated source size: {human(est)}")
        if blocking_fail:
            print("BLOCKED: fix the items above before starting the batch.")
        else:
            print("READY: proceed to read-only inventory (Phase 1).")

    return 1 if blocking_fail else (2 if warnings else 0)


if __name__ == "__main__":
    raise SystemExit(main())
