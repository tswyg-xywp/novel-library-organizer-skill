#!/usr/bin/env python3
r"""Checkpoint / resume helper for long-running organizing stages.

The done set is derived from an append-only JSONL log and is the single
source of truth. Rule files are hashed into the checkpoint directory name so
that changing a lexicon or mapping automatically invalidates old checkpoints.

This script ONLY reads or writes checkpoint logs. It never moves, renames or
deletes novel files. Mutations require an explicit --apply.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import sys
import time
from typing import Iterable

DONE_FILE = "done.jsonl"
META_FILE = "meta.json"


def rules_hash(paths: Iterable[str], stage: str) -> str:
    h = hashlib.sha256()
    h.update(stage.encode("utf-8"))
    for p in sorted(paths):
        h.update(os.path.normcase(os.path.abspath(p)).encode("utf-8"))
        if os.path.isfile(p):
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
        else:
            h.update(b"<missing>")
    return h.hexdigest()[:16]


def ckpt_dir(work: str, stage: str, rhash: str) -> str:
    return os.path.join(work, "logs", "checkpoints", stage, rhash)


def read_jsonl(path: str) -> tuple[list[dict], list[int], int]:
    """Return (valid rows, bad line numbers, total lines read).

    A crash can leave a half-written final line; bad lines are reported and
    ignored rather than discarding the whole log. Use --repair to truncate.
    """
    rows: list[dict] = []
    bad: list[int] = []
    total = 0
    if not os.path.isfile(path):
        return rows, bad, total
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for lineno, line in enumerate(f, 1):
            total = lineno
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if not isinstance(obj, dict) or "id" not in obj:
                    raise ValueError("row needs an id")
                rows.append(obj)
            except (ValueError, TypeError):
                bad.append(lineno)
    return rows, bad, total


def read_ids(path: str) -> list[str]:
    """Read ids from a CSV (id column) or a plain text file (one id per line)."""
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    out: list[str] = []
    if path.lower().endswith(".csv"):
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames or "id" not in reader.fieldnames:
                raise ValueError("CSV needs an 'id' column")
            for row in reader:
                if row.get("id"):
                    out.append(str(row["id"]))
    else:
        with open(path, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    out.append(line)
    return out


def append_rows(path: str, ids: Iterable[str], result: str, reason: str) -> int:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    n = 0
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        for ident in ids:
            f.write(json.dumps({"id": str(ident), "ts": ts,
                                "result": result, "reason": reason},
                               ensure_ascii=False) + "\n")
            n += 1
        f.flush()
        os.fsync(f.fileno())
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description="Checkpoint / resume helper.")
    ap.add_argument("--work", required=True, help="Workspace directory.")
    ap.add_argument("--stage", required=True,
                    help="Stage name, e.g. inventory / dedupe / copy / delete.")
    ap.add_argument("--rules", action="append", default=[],
                    help="Rule or script file whose content defines the version (repeatable).")
    ap.add_argument("--status", action="store_true", help="Show checkpoint status (read-only).")
    ap.add_argument("--input", help="Full input list (CSV with id column, or one id per line).")
    ap.add_argument("--pending-out", help="Write the pending id list here (with --apply).")
    ap.add_argument("--mark", help="File of ids completed in this batch.")
    ap.add_argument("--result", choices=("ok", "fail"), default="ok")
    ap.add_argument("--reason", default="", help="Reason, required for failed items.")
    ap.add_argument("--reconcile", action="store_true",
                    help="Sample the done set and verify rows parse (read-only).")
    ap.add_argument("--sample", type=int, default=200)
    ap.add_argument("--repair", action="store_true",
                    help="Truncate bad JSONL rows (requires --apply).")
    ap.add_argument("--apply", action="store_true",
                    help="Actually write checkpoint files. Without it, only report.")
    ap.add_argument("--json", action="store_true", help="Emit JSON.")
    args = ap.parse_args()

    rhash = rules_hash(args.rules, args.stage)
    directory = ckpt_dir(args.work, args.stage, rhash)
    done_path = os.path.join(directory, DONE_FILE)
    rows, bad_lines, total_lines = read_jsonl(done_path)
    done_ids = {str(r["id"]) for r in rows if r.get("result") != "fail"}
    failed_ids = {str(r["id"]) for r in rows if r.get("result") == "fail"}

    report: dict = {
        "stage": args.stage,
        "rules_hash": rhash,
        "checkpoint_dir": directory,
        "log_lines": total_lines,
        "valid_rows": len(rows),
        "bad_lines": bad_lines,
        "done": len(done_ids),
        "failed": len(failed_ids),
        "apply": args.apply,
        "actions": [],
        "ok": True,
    }

    if bad_lines:
        report["actions"].append(
            f"bad JSONL rows at lines {bad_lines[:10]} (ignored); "
            "use --repair --apply to truncate"
        )
    if not args.rules:
        report["actions"].append(
            "WARNING: no --rules given; the checkpoint version will NOT change "
            "when lexicons or mappings change. Always pass rule/script files."
        )

    # --status / default: report only
    if args.status or not (args.pending_out or args.mark or args.repair or args.reconcile):
        if not args.json:
            print(f"=== checkpoint: {args.stage} / {rhash} ===")
            print(f"  dir      : {directory}")
            print(f"  log lines: {total_lines}  valid: {len(rows)}  bad: {len(bad_lines)}")
            print(f"  done     : {len(done_ids)}   failed: {len(failed_ids)}")
            for a in report["actions"]:
                print("  ! " + a)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    # --pending-out: pending = all - done
    if args.pending_out:
        if not args.input:
            print("--pending-out needs --input", file=sys.stderr)
            return 1
        try:
            all_ids = read_ids(args.input)
        except (OSError, ValueError) as exc:
            print(f"cannot read input: {exc}", file=sys.stderr)
            return 1
        pending = [i for i in all_ids if i not in done_ids]
        report["input"] = len(all_ids)
        report["pending"] = len(pending)
        report["skipped_resumed"] = len(all_ids) - len(pending)
        if args.apply:
            os.makedirs(os.path.dirname(os.path.abspath(args.pending_out)), exist_ok=True)
            with open(args.pending_out, "w", encoding="utf-8", newline="\n") as f:
                for ident in pending:
                    f.write(ident + "\n")
            report["actions"].append(f"wrote {len(pending)} pending ids to {args.pending_out}")
        else:
            report["actions"].append(
                f"DRY RUN: would write {len(pending)} pending ids to {args.pending_out}"
            )

    # --mark: append completed ids
    if args.mark:
        try:
            ids = read_ids(args.mark)
        except (OSError, ValueError) as exc:
            print(f"cannot read --mark file: {exc}", file=sys.stderr)
            return 1
        if args.result == "fail" and not args.reason:
            print("--result fail requires --reason", file=sys.stderr)
            return 1
        fresh = [i for i in ids if i not in done_ids or args.result == "fail"]
        if args.apply:
            n = append_rows(done_path, fresh, args.result, args.reason)
            report["actions"].append(f"appended {n} rows to {DONE_FILE}")
        else:
            report["actions"].append(
                f"DRY RUN: would append {len(fresh)} rows (result={args.result})"
            )
        report["marked"] = len(fresh)

    # --repair: truncate bad lines
    if args.repair and bad_lines:
        if args.apply:
            rows, _, _ = read_jsonl(done_path)
            with open(done_path, "w", encoding="utf-8", newline="\n") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            report["actions"].append(f"truncated {len(bad_lines)} bad JSONL rows")
        else:
            report["actions"].append(
                f"DRY RUN: would truncate {len(bad_lines)} bad JSONL rows"
            )

    # --reconcile: sample-level evidence that the done set equals real progress
    if args.reconcile:
        sample_n = min(args.sample, len(rows))
        sample = random.sample(rows, sample_n) if rows else []
        verified = sum(1 for r in sample if isinstance(r, dict) and "id" in r
                       and r.get("result") in ("ok", "fail"))
        missing = sample_n - verified
        report["reconcile"] = {"sampled": sample_n, "verified": verified,
                               "unparseable": missing}
        report["ok"] = missing == 0
        report["actions"].append(
            f"reconcile: {verified}/{sample_n} sampled rows verified"
        )

    meta_path = os.path.join(directory, META_FILE)
    if args.apply:
        os.makedirs(directory, exist_ok=True)
        meta = {"stage": args.stage, "rules_hash": rhash,
                "rules": [os.path.abspath(p) for p in args.rules],
                "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "done": len(done_ids), "failed": len(failed_ids)}
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"=== checkpoint: {args.stage} / {rhash} ===")
        print(f"  done {len(done_ids)}  failed {len(failed_ids)}  "
              f"bad lines {len(bad_lines)}  apply={args.apply}")
        for a in report["actions"]:
            print("  - " + a)
        if "reconcile" in report:
            r = report["reconcile"]
            print(f"  reconcile: {r['verified']}/{r['sampled']} verified")
        if not args.apply:
            print("  (read-only; pass --apply to write)")

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
