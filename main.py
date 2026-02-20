#!/usr/bin/env python3
"""Google Photos Takeout Cleanup Tool.

Usage:
    python main.py scan <takeout_path>        # Parse sidecar JSONs, build index
    python main.py status                     # Rich summary dashboard
    python main.py verify                     # Check deletion candidates against Immich
    python main.py upload                     # Upload missing photos to Immich
    python main.py delete [--dry-run] [--limit N]  # Browser-based deletion
"""

import argparse
import asyncio
import logging
import sys

import yaml

from db import Database
from takeout import scan_takeout
from immich import ImmichClient
from deleter import run_deleter

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("main")

CUTOFF_TS = 1622505600  # June 1, 2021


def load_config(path: str = "config.yaml") -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def fmt_size(nbytes: int) -> str:
    """Format bytes as human-readable size."""
    if nbytes < 1024:
        return f"{nbytes} B"
    for unit in ("KB", "MB", "GB", "TB"):
        nbytes /= 1024
        if nbytes < 1024:
            return f"{nbytes:.1f} {unit}"
    return f"{nbytes:.1f} PB"


def fmt_count(n: int) -> str:
    return f"{n:,}"


def cmd_scan(args, config: dict, db: Database):
    log.info(f"Scanning Takeout archive: {args.takeout_path}")
    scan_takeout(args.takeout_path, db)
    print()
    cmd_status(args, config, db)


def cmd_status(args, config: dict, db: Database):
    cutoff = config.get("cutoff_ts", CUTOFF_TS)
    s = db.status_summary(cutoff)

    total_count, total_size = s["total"]
    album_count, album_size = s["in_album"]
    no_album_count, no_album_size = s["not_in_album"]
    before_count, before_size = s["before_cutoff"]
    after_count, after_size = s["after_cutoff"]
    cand_count, cand_size = s["candidates"]
    ver_count, ver_size = s["verified"]
    noim_count, noim_size = s["not_in_immich"]
    unch_count, unch_size = s["unchecked"]
    del_count, del_size = s["already_deleted"]
    before_alb_count, before_alb_size = s["before_in_album"]
    before_noalb_count, before_noalb_size = s["before_not_album"]
    after_alb_count, after_alb_size = s["after_in_album"]
    after_noalb_count, after_noalb_size = s["after_not_album"]

    missing_file = s["missing_file"]
    skipped_rows = s["skipped_rows"]

    print(f"\n=== Library Overview ===")
    print(f"Total unique photos: {fmt_count(total_count)}")
    print(f"Total size: {fmt_size(total_size)}")
    if missing_file:
        print(f"  *** {fmt_count(missing_file)} sidecar(s) with no matching file on disk (truncated Takeout filename?)")
    print()
    print(f"  In albums:     {fmt_count(album_count):>8}  ({fmt_size(album_size):>8})  — preserved")
    print(f"  Not in albums: {fmt_count(no_album_count):>8}  ({fmt_size(no_album_size):>8})  — deletion candidates")
    print()
    print(f"  Before Jun 2021 (free): {fmt_count(before_count):>8} ({fmt_size(before_size):>8}) — kept (free storage)")
    print(f"  After Jun 2021 (paid):  {fmt_count(after_count):>8} ({fmt_size(after_size):>8})")

    print(f"\n=== Deletable (not in album, after cutoff) ===")
    print(f"  Total candidates:    {fmt_count(cand_count):>8}  ({fmt_size(cand_size):>8})")
    print(f"  Verified in Immich:  {fmt_count(ver_count):>8}  ({fmt_size(ver_size):>8}) — ready to delete")
    print(f"  Not in Immich:       {fmt_count(noim_count):>8}  ({fmt_size(noim_size):>8}) — need upload first")
    print(f"  Unchecked:           {fmt_count(unch_count):>8}  ({fmt_size(unch_size):>8})")
    print(f"  Already deleted:     {fmt_count(del_count):>8}  ({fmt_size(del_size):>8})")
    if skipped_rows:
        print(f"  Skipped (browser):")
        reasons = {"free_storage": "free storage item", "in_album_browser": "in album (browser caught)"}
        for reason, count, size in skipped_rows:
            label = reasons.get(reason, reason)
            print(f"    {label:<30} {fmt_count(count):>6}  ({fmt_size(size):>8})")

    print(f"\n=== Before June 2021 (free storage, never deleted) ===")
    print(f"  Total:         {fmt_count(before_count):>8} photos   {fmt_size(before_size):>8}")
    print(f"  In albums:     {fmt_count(before_alb_count):>8} photos   {fmt_size(before_alb_size):>8}")
    print(f"  Not in albums: {fmt_count(before_noalb_count):>8} photos   {fmt_size(before_noalb_size):>8}")

    print(f"\n=== After June 2021 (paid storage) ===")
    print(f"  Total:         {fmt_count(after_count):>8} photos   {fmt_size(after_size):>8}")
    print(f"  In albums:     {fmt_count(after_alb_count):>8} photos   {fmt_size(after_alb_size):>8}  — preserved")
    print(f"  Not in albums: {fmt_count(after_noalb_count):>8} photos   {fmt_size(after_noalb_size):>8}  — deletion candidates")

    # Year breakdown
    years = db.year_breakdown()
    if years:
        print(f"\n=== Year-by-Year Breakdown ===")
        print(f"  {'Year':>6}   {'Photos':>8}    {'Size':>8}     {'In Album':>8}   {'Deletable':>10}")
        for year, count, size, in_alb, deletable in years:
            if year and year > 1970:
                cutoff_note = ""
                if year < 2021:
                    cutoff_note = " (free)"
                elif year == 2021:
                    cutoff_note = ""
                print(f"  {year:>6}   {fmt_count(count):>8}    {fmt_size(size):>8}     {fmt_count(in_alb):>8}   {fmt_count(deletable):>8}{cutoff_note}")

    # Top albums
    albums = db.top_albums(20)
    if albums:
        print(f"\n=== Albums (top 20 by size) ===")
        for title, count, size in albums:
            print(f"  {title:<30} {fmt_count(count):>6} photos   {fmt_size(size):>8}")

    print()


def cmd_verify(args, config: dict, db: Database):
    if args.reset:
        log.info("Resetting in_immich flags...")
        db.reset_in_immich()

    immich = ImmichClient(config["immich"], db)
    cutoff = config.get("cutoff_ts", CUTOFF_TS)
    tolerance = config.get("immich_verify", {}).get("timestamp_tolerance_seconds", 5)

    log.info("=== Verifying deletion candidates against Immich ===")
    immich.verify_all(cutoff_ts=cutoff, tolerance_seconds=tolerance)
    print()
    cmd_status(args, config, db)


def cmd_upload(args, config: dict, db: Database):
    immich = ImmichClient(config["immich"], db)
    cutoff = config.get("cutoff_ts", CUTOFF_TS)

    log.info("=== Uploading missing photos to Immich ===")
    immich.upload_missing(cutoff_ts=cutoff, limit=args.limit)
    print()
    cmd_status(args, config, db)


def cmd_delete(args, config: dict, db: Database):
    deletion_cfg = config.get("deletion", {})
    cutoff = config.get("cutoff_ts", CUTOFF_TS)

    dry_run = args.dry_run if hasattr(args, "dry_run") else deletion_cfg.get("dry_run", True)
    limit = args.limit if hasattr(args, "limit") else None
    photo_ids = args.ids if hasattr(args, "ids") else None

    log.info("=== Deleting photos ===")
    asyncio.run(
        run_deleter(
            db=db,
            cutoff_ts=cutoff,
            delay_per_photo=deletion_cfg.get("delay_per_photo", 4.0),
            chrome_port=deletion_cfg.get("chrome_remote_port", 9222),
            dry_run=dry_run,
            limit=limit,
            photo_ids=photo_ids,
        )
    )
    print()
    cmd_status(args, config, db)


def main():
    parser = argparse.ArgumentParser(description="Google Photos Takeout Cleanup Tool")
    parser.add_argument("--config", default="config.yaml", help="Path to config file")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # scan
    scan_parser = subparsers.add_parser("scan", help="Parse Takeout archive")
    scan_parser.add_argument("takeout_path", help="Path to Takeout Google Photos directory")

    # status
    subparsers.add_parser("status", help="Show status dashboard")

    # verify
    verify_parser = subparsers.add_parser("verify", help="Verify candidates against Immich")
    verify_parser.add_argument("--reset", action="store_true", default=False,
                               help="Reset all in_immich flags before verifying")

    # upload
    upload_parser = subparsers.add_parser("upload", help="Upload missing photos to Immich")
    upload_parser.add_argument("--limit", type=int, default=None,
                               help="Maximum number of photos to attempt")

    # delete
    delete_parser = subparsers.add_parser("delete", help="Delete photos via browser")
    delete_parser.add_argument("--dry-run", action="store_true", default=False,
                               help="Show what would be deleted without deleting")
    delete_parser.add_argument("--limit", type=int, default=None,
                               help="Maximum number of photos to delete")
    delete_parser.add_argument("--ids", type=int, nargs="+", default=None,
                               help="Specific photo IDs (DB primary keys) to process")

    args = parser.parse_args()
    config = load_config(args.config)
    db = Database()

    commands = {
        "scan": cmd_scan,
        "status": cmd_status,
        "verify": cmd_verify,
        "upload": cmd_upload,
        "delete": cmd_delete,
    }

    try:
        commands[args.command](args, config, db)
    finally:
        db.close()


if __name__ == "__main__":
    main()
