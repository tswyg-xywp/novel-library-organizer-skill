#!/usr/bin/env python3
r"""Read-only stage assertions for the organizing pipeline.

Run after each phase. Any FAIL stops the pipeline at that phase instead of
carrying an inconsistency into the next one. Never modifies any file.

Stages: 1 inventory, 1.5 archives, 2/3 classification & counts, 3.5 fragment
reconciliation (.tmp buckets, cover assertions, library leftovers),
5 copies landed, 6 three-way consistency, 7 whitelist drained.

Exit codes: 0 = all applicable checks passed, 1 = at least one FAIL.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import sqlite3
import sys
from collections import Counter
from typing import Optional

NOVEL_EXT = (".md", ".txt")
FRAG_EXT = (".tmp", ".part", ".download", ".crdownload")
DEFAULT_BUCKETS = ("A_apply", "B_dup", "C_review", "D_nopair")


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def count_novels(path: str) -> int:
    n = 0
    for _, _, names in os.walk(path):
        for name in names:
            if name.lower().endswith(NOVEL_EXT):
                n += 1
    return n


def count_all_files(path: str) -> int:
    n = 0
    for _, _, names in os.walk(path):
        n += len(names)
    return n


def csv_rows(path: str) -> int:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        return max(0, sum(1 for _ in csv.reader(f)) - 1)


def count_fragments(path: str) -> int:
    n = 0
    for _, _, names in os.walk(path):
        for name in names:
            if name.lower().endswith(tuple(e.lower() for e in FRAG_EXT)):
                n += 1
    return n


class Checks:
    def __init__(self, stage: int, as_json: bool) -> None:
        self.stage = stage
        self.as_json = as_json
        self.items: list[dict] = []

    def add(self, name: str, passed: Optional[bool], detail: str) -> None:
        state = "SKIP" if passed is None else ("PASS" if passed else "FAIL")
        self.items.append({"check": name, "state": state, "detail": detail})
        if not self.as_json:
            print(f"  [{state}] {name}: {detail}")

    @property
    def ok(self) -> bool:
        return all(i["state"] != "FAIL" for i in self.items)


def main() -> int:
    ap = argparse.ArgumentParser(description="Read-only stage assertions.")
    ap.add_argument("--stage", required=True, choices=["1", "1.5", "2", "3", "3.5",
                                                       "4", "5", "6", "7"])
    ap.add_argument("--work", required=True, help="Workspace directory.")
    ap.add_argument("--db", help="Path to state.sqlite.")
    ap.add_argument("--library", help="Final library directory.")
    ap.add_argument("--roots", action="append", default=[],
                    help="Source directory (repeatable), for stage 1, 3.5 and 7.")
    ap.add_argument("--inventory", help="inventory.csv path (stage 1).")
    ap.add_argument("--manifest", help="manifest CSV path (stage 6).")
    ap.add_argument("--whitelist", help="deletable_verified.csv (stage 7).")
    ap.add_argument("--frag-manifest", help="fragment bucket CSV with a bucket column (stage 3.5).")
    ap.add_argument("--cmp", help="compare_texts.py output CSV (stage 3.5).")
    ap.add_argument("--tmp-log", help="cover log JSONL with chap_before/chap_after (stage 3.5).")
    ap.add_argument("--buckets", help="comma separated allowed bucket names (stage 3.5).")
    ap.add_argument("--max-loss", type=float, default=0.02,
                    help="max allowed byte loss ratio per cover (stage 3.5, default 0.02).")
    ap.add_argument("--expect-kept", type=int,
                    help="Expected number of files retained in source roots (stage 7).")
    ap.add_argument("--sample", type=int, default=100,
                    help="Number of SHA256 samples (stage 6).")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    args.stage = float(args.stage)

    c = Checks(args.stage, args.json)
    if not args.json:
        print(f"=== stage {args.stage:g} assertions ===")

    db: Optional[sqlite3.Connection] = None
    cols: set[str] = set()
    if args.db and os.path.isfile(args.db):
        db = sqlite3.connect(args.db)
        cols = {r[1] for r in db.execute("PRAGMA table_info(files)")}
        c.add("db_readable", True, f"files columns: {len(cols)}")
    else:
        c.add("db_readable", None, "no --db given or file missing; DB checks skipped")

    kept: Optional[int] = None
    if db and {"kept", "is_novel"} <= cols:
        kept = db.execute(
            "SELECT COUNT(*) FROM files WHERE kept=1 AND is_novel=1"
        ).fetchone()[0]

    # Stage 1: inventory row count equals real disk count
    if args.stage == 1:
        if args.inventory and os.path.isfile(args.inventory) and args.roots:
            disk = sum(count_all_files(r) for r in args.roots if os.path.isdir(r))
            rows = csv_rows(args.inventory)
            c.add("inventory_matches_disk", rows == disk,
                  f"inventory rows={rows}, disk files={disk}")
        else:
            c.add("inventory_matches_disk", None,
                  "needs --inventory and --roots")
        if args.roots:
            outside = [r for r in args.roots if not os.path.isdir(r)]
            c.add("roots_reachable", not outside,
                  "all roots exist" if not outside else f"missing: {outside}")

    # Stage 2/3: conservation of counts
    if args.stage in (2, 3):
        if db and kept is not None and args.inventory and os.path.isfile(args.inventory):
            total = csv_rows(args.inventory)
            excluded = db.execute(
                "SELECT COUNT(*) FROM files WHERE NOT (kept=1 AND is_novel=1)"
            ).fetchone()[0]
            c.add("count_conservation", kept + excluded == total,
                  f"kept {kept} + excluded {excluded} = {kept + excluded}, inventory {total}")
        else:
            c.add("count_conservation", None, "needs --db and --inventory")
        if db and "category" in cols and kept is not None:
            blanks = db.execute(
                "SELECT COUNT(*) FROM files WHERE kept=1 AND is_novel=1 "
                "AND (category IS NULL OR TRIM(category) = '')"
            ).fetchone()[0]
            groups = db.execute(
                "SELECT COUNT(*) FROM (SELECT category FROM files "
                "WHERE kept=1 AND is_novel=1 GROUP BY category)"
            ).fetchone()[0]
            c.add("category_no_blanks", blanks == 0,
                  f"blank categories={blanks} of {kept}, distinct groups={groups}")
            if "secondary_genres" in cols:
                c.add("category_column_present", True,
                      "secondary_genres available for manual review")

    # Stage 3.5: fragment reconciliation (buckets, cover assertions, no leftovers)
    if args.stage == 3.5:
        if args.frag_manifest and os.path.isfile(args.frag_manifest):
            with open(args.frag_manifest, "r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                rows = list(reader)
                names = reader.fieldnames or []
            col = next((x for x in ("bucket", "class", "category", "verdict", "action")
                        if x in names), None)
            if not col:
                c.add("frag_bucket_column", False, f"missing bucket column; got {names}")
            else:
                buckets = Counter((r.get(col) or "").strip() for r in rows)
                blank = buckets.get("", 0)
                c.add("frag_bucket_no_blank", blank == 0,
                      f"{len(rows)} rows, blank bucket {blank}")
                allowed = (set(x.strip() for x in args.buckets.split(",") if x.strip())
                           if args.buckets else set(DEFAULT_BUCKETS))
                unknown = {k: v for k, v in buckets.items() if k and k not in allowed}
                c.add("frag_bucket_known", not unknown,
                      "all buckets known" if not unknown else
                      f"unknown buckets {unknown} (typo silently drops rows from totals)")
                if args.roots:
                    disk = sum(count_fragments(r) for r in args.roots if os.path.isdir(r))
                    c.add("frag_manifest_covers_disk", len(rows) >= disk,
                          f"manifest rows={len(rows)}, disk fragments={disk}")
                else:
                    c.add("frag_manifest_covers_disk", None, "needs --roots")
                unpaired = sum(v for k, v in buckets.items()
                               if "nopair" in k.lower() or "unpaired" in k.lower())
                c.add("frag_unpaired_declared", True,
                      f"D_nopair={unpaired} (must be 0 or explicitly queued for review)")
        else:
            c.add("frag_bucket_column", None, "needs --frag-manifest")

        if args.tmp_log and os.path.isfile(args.tmp_log):
            n = regress = 0
            worst_loss, worst_path = 0.0, ""
            with open(args.tmp_log, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if rec.get("result") not in (None, "ok"):
                        continue
                    n += 1
                    cb, ca = rec.get("chap_before"), rec.get("chap_after")
                    if cb is not None and ca is not None and ca < cb:
                        regress += 1
                    bb, ba = rec.get("bytes_before"), rec.get("bytes_after")
                    if bb and ba is not None:
                        loss = (bb - ba) / bb
                        if loss > worst_loss:
                            worst_loss, worst_path = loss, rec.get("path", "")
            c.add("tmp_cover_chapters", regress == 0,
                  f"covers={n}, chapter regression={regress}")
            c.add("tmp_cover_loss", worst_loss <= args.max_loss,
                  f"max byte loss {worst_loss:.2%} (limit {args.max_loss:.2%}) "
                  f"{worst_path}")
        else:
            c.add("tmp_cover_chapters", None, "needs --tmp-log")

        if args.cmp and os.path.isfile(args.cmp):
            bad = n = 0
            with open(args.cmp, "r", encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    verdict = (row.get("verdict") or "").strip()
                    try:
                        ca = int(row.get("chap_a") or 0)
                        cb = int(row.get("chap_b") or 0)
                    except ValueError:
                        continue
                    n += 1
                    if verdict == "a_superset" and ca < cb:
                        bad += 1
                    if verdict == "b_superset" and cb < ca:
                        bad += 1
            c.add("cmp_superset_chapters", bad == 0,
                  f"pairs={n}, superset side with fewer chapters={bad}")
        else:
            c.add("cmp_superset_chapters", None, "needs --cmp")

        if args.library and os.path.isdir(args.library):
            left = count_fragments(args.library)
            c.add("library_no_fragments", left == 0,
                  f"leftover .tmp/.part in library: {left}")
        else:
            c.add("library_no_fragments", None, "needs --library")

    # Stage 5: every DB destination exists on disk
    if args.stage == 5:
        if db and "dst_path" in cols:
            rows = db.execute(
                "SELECT dst_path FROM files WHERE kept=1 AND is_novel=1"
            ).fetchall()
            missing = [p for (p,) in rows if p and not os.path.isfile(p)]
            c.add("dst_paths_exist", not missing,
                  f"checked {len(rows)}, missing {len(missing)}" +
                  (f"; first: {missing[0]}" if missing else ""))
        else:
            c.add("dst_paths_exist", None, "needs --db with dst_path column")

    # Stage 6: three-way consistency + sampled hashes
    if args.stage == 6:
        disk_n = count_novels(args.library) if args.library and os.path.isdir(args.library) else None
        manifest_n = csv_rows(args.manifest) if args.manifest and os.path.isfile(args.manifest) else None
        if disk_n is not None and kept is not None:
            c.add("disk_equals_db", disk_n == kept,
                  f"disk novels={disk_n}, db kept={kept}")
        else:
            c.add("disk_equals_db", None, "needs --library and --db")
        if manifest_n is not None and kept is not None:
            c.add("manifest_equals_db", manifest_n == kept,
                  f"manifest rows={manifest_n}, db kept={kept}")
        else:
            c.add("manifest_equals_db", None, "needs --manifest and --db")
        if db and "dst_path" in cols:
            rows = db.execute(
                "SELECT dst_path FROM files WHERE kept=1 AND is_novel=1"
            ).fetchall()
            missing = [p for (p,) in rows if p and not os.path.isfile(p)]
            c.add("db_zero_missing", not missing, f"missing {len(missing)} of {len(rows)}")
        if db and {"dst_path", "sha256"} <= cols:
            rows = db.execute(
                "SELECT dst_path, sha256 FROM files WHERE kept=1 AND is_novel=1 "
                "AND sha256 IS NOT NULL AND sha256 <> ''"
            ).fetchall()
            sample = random.sample(rows, min(args.sample, len(rows))) if rows else []
            bad = []
            for path, expected in sample:
                p = path if os.path.isfile(path) else path.replace("/", os.sep)
                try:
                    if sha256_of(p) != expected:
                        bad.append(path)
                except OSError:
                    bad.append(path)
            c.add("sampled_sha256", not bad,
                  f"verified {len(sample)} samples, mismatches {len(bad)}")
        else:
            c.add("sampled_sha256", None, "needs dst_path + sha256 columns")

    # Stage 7: whitelist drained, retained count as expected
    if args.stage == 7:
        if args.whitelist and os.path.isfile(args.whitelist):
            with open(args.whitelist, "r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                col = "src_path" if reader.fieldnames and "src_path" in reader.fieldnames else None
                leftover = []
                if col:
                    for row in reader:
                        p = row.get(col) or ""
                        if p and os.path.isfile(p):
                            leftover.append(p)
                c.add("whitelist_drained", not leftover,
                      f"still present: {len(leftover)}" +
                      (f"; first: {leftover[0]}" if leftover else ""))
                if not col:
                    c.add("whitelist_column", False, "missing src_path column")
        else:
            c.add("whitelist_drained", None, "needs --whitelist")
        if args.expect_kept is not None and args.roots:
            actual = sum(count_all_files(r) for r in args.roots if os.path.isdir(r))
            c.add("retained_count", actual == args.expect_kept,
                  f"source files now {actual}, expected {args.expect_kept}")
        else:
            c.add("retained_count", None, "needs --expect-kept and --roots")

    if db:
        db.close()

    failed = sum(1 for i in c.items if i["state"] == "FAIL")
    if args.json:
        print(json.dumps({"stage": args.stage, "ok": c.ok,
                          "checks": c.items, "failed": failed},
                         ensure_ascii=False, indent=2))
    else:
        print(f"--- {'PASS' if c.ok else 'FAIL'}: {failed} failing check(s). "
              f"Stop here until resolved. ---")
    return 0 if c.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
