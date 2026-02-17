"""Parse Google Takeout archives to build photo index."""

import json
import logging
import os
import re
from pathlib import Path

from db import Database

log = logging.getLogger(__name__)

SKIP_FOLDERS = {"Trash", "Locked Folder", "Archive"}
YEAR_FOLDER_RE = re.compile(r"^Photos from (\d{4})$")


def classify_folder(folder_name: str) -> str:
    """Classify a Takeout folder as 'year', 'album', or 'skip'."""
    if folder_name in SKIP_FOLDERS:
        return "skip"
    if YEAR_FOLDER_RE.match(folder_name):
        return "year"
    return "album"


def find_media_file(folder: Path, title: str) -> Path | None:
    """Find the media file matching a sidecar's title in the same folder."""
    candidate = folder / title
    if candidate.exists():
        return candidate
    # Sometimes the extension case differs or file has been edited
    for f in folder.iterdir():
        if f.is_file() and not f.name.endswith(".json") and f.name == title:
            return f
    return None


def parse_sidecar(json_path: Path) -> dict | None:
    """Parse a Takeout sidecar JSON and extract photo metadata."""
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        log.warning(f"Failed to parse {json_path}: {e}")
        return None

    title = data.get("title")
    if not title:
        return None

    photo_taken_ts = None
    creation_ts = None
    url = None

    if "photoTakenTime" in data and "timestamp" in data["photoTakenTime"]:
        photo_taken_ts = int(data["photoTakenTime"]["timestamp"])
    if "creationTime" in data and "timestamp" in data["creationTime"]:
        creation_ts = int(data["creationTime"]["timestamp"])
    if "url" in data:
        url = data["url"]

    return {
        "title": title,
        "photo_taken_ts": photo_taken_ts,
        "creation_ts": creation_ts,
        "url": url,
    }


def scan_takeout(takeout_path: str, db: Database):
    """Scan a Takeout Google Photos directory and populate the database.

    Expected structure:
        <takeout_path>/
            Photos from 2018/
            Photos from 2019/
            ...
            Album Name/
            ...

    Each folder contains media files + sidecar .json files.
    """
    root = Path(takeout_path)
    if not root.is_dir():
        log.error(f"Not a directory: {takeout_path}")
        return

    folders = sorted([d for d in root.iterdir() if d.is_dir()])
    log.info(f"Found {len(folders)} folders in {takeout_path}")

    total_photos = 0
    total_sidecars = 0
    skipped_folders = 0
    album_folders = 0
    year_folders = 0

    # First pass: process all folders, inserting/updating photos
    for folder in folders:
        folder_name = folder.name
        folder_type = classify_folder(folder_name)

        if folder_type == "skip":
            log.info(f"  Skipping: {folder_name}")
            skipped_folders += 1
            continue

        is_year_folder = folder_type == "year"
        if is_year_folder:
            year_folders += 1
        else:
            album_folders += 1
            db.upsert_album(folder_name, folder_name)

        # Find all sidecar JSONs (everything .json except metadata.json)
        json_files = [
            f for f in folder.iterdir()
            if f.is_file() and f.suffix == ".json" and f.name != "metadata.json"
        ]

        for json_file in json_files:
            total_sidecars += 1
            parsed = parse_sidecar(json_file)
            if not parsed:
                continue

            # Find corresponding media file
            media_file = find_media_file(folder, parsed["title"])
            file_path = str(media_file) if media_file else None
            file_size = media_file.stat().st_size if media_file else None

            photo_id = db.upsert_photo(
                title=parsed["title"],
                photo_taken_ts=parsed["photo_taken_ts"],
                creation_ts=parsed["creation_ts"],
                url=parsed["url"],
                file_path=file_path,
                file_size=file_size,
                is_year_folder=is_year_folder,
            )

            if not is_year_folder:
                db.add_album_photo(folder_name, photo_id)

            total_photos += 1

        if total_photos % 1000 == 0 and total_photos > 0:
            db.commit()
            log.info(f"  ...{total_photos} sidecars processed")

    db.commit()

    # Mark album membership
    db.mark_album_photos()

    log.info(
        f"Scan complete: {total_sidecars} sidecars, {total_photos} processed, "
        f"{year_folders} year folders, {album_folders} album folders, "
        f"{skipped_folders} skipped"
    )
    log.info(f"Unique photos in DB: {db.total_photos()}")
