"""One-off: find Immich matches for the 90 unverified photos using perceptual hashing.

For each candidate:
  1. Search Immich for photos taken within ±1 day
  2. Download each candidate's thumbnail
  3. Compare perceptual hash against local file
  4. Report matches below hash distance threshold
"""

import io
import sqlite3
import sys
from datetime import datetime, timezone, timedelta

import imagehash
import requests
import yaml
from PIL import Image

HASH_THRESHOLD = 10   # max hamming distance to consider a match (0=identical, 64=max)
DATE_WINDOW = timedelta(days=1)
DB_PATH = "photos_cleanup.db"
CONFIG_PATH = "config.yaml"


def phash_file(path: str):
    try:
        return imagehash.phash(Image.open(path))
    except Exception as e:
        print(f"  [warn] could not hash {path}: {e}")
        return None


def phash_bytes(data: bytes):
    try:
        return imagehash.phash(Image.open(io.BytesIO(data)))
    except Exception as e:
        print(f"  [warn] could not hash thumbnail: {e}")
        return None


def main():
    cfg = yaml.safe_load(open(CONFIG_PATH))
    base_url = cfg["immich"]["url"].rstrip("/")
    session = requests.Session()
    session.headers.update({"x-api-key": cfg["immich"]["api_key"]})

    db = sqlite3.connect(DB_PATH)
    candidates = db.execute("""
        SELECT id, title, photo_taken_ts, file_path
        FROM photos
        WHERE in_album = 0 AND in_immich = 0 AND deleted = 0
          AND photo_taken_ts >= 1622505600
          AND file_path IS NOT NULL
    """).fetchall()

    print(f"Checking {len(candidates)} photos via perceptual hash...\n")

    matched = []
    no_file = 0
    no_candidates = 0
    checked = 0

    for photo_id, title, photo_taken_ts, file_path in candidates:
        local_hash = phash_file(file_path)
        if local_hash is None:
            no_file += 1
            continue

        dt = datetime.fromtimestamp(photo_taken_ts, tz=timezone.utc)
        after = (dt - DATE_WINDOW).isoformat()
        before = (dt + DATE_WINDOW).isoformat()

        resp = session.post(f"{base_url}/api/search/metadata",
                            json={"takenAfter": after, "takenBefore": before})
        if not resp.ok:
            print(f"  [warn] search failed for {title}: {resp.status_code}")
            continue

        items = resp.json().get("assets", {}).get("items", [])
        if not items:
            no_candidates += 1
            checked += 1
            continue

        best_dist = 999
        best_item = None
        for item in items:
            thumb_resp = session.get(
                f"{base_url}/api/assets/{item['id']}/thumbnail?size=preview"
            )
            if not thumb_resp.ok:
                continue
            immich_hash = phash_bytes(thumb_resp.content)
            if immich_hash is None:
                continue
            dist = local_hash - immich_hash
            if dist < best_dist:
                best_dist = dist
                best_item = item

        checked += 1
        if checked % 10 == 0:
            print(f"  ...{checked}/{len(candidates)} checked")

        if best_item and best_dist <= HASH_THRESHOLD:
            matched.append((photo_id, title, best_dist, best_item["id"],
                            best_item.get("originalFileName"), best_item.get("fileCreatedAt")))
            print(f"  MATCH  dist={best_dist:2d}  {title}  <=>  {best_item.get('originalFileName')}  ({best_item.get('fileCreatedAt', '')[:10]})")
        else:
            best_name = best_item.get("originalFileName") if best_item else "—"
            print(f"  no match  best_dist={best_dist:2d}  {title}  (closest: {best_name})")

    print(f"\n=== Results ===")
    print(f"Checked:          {checked}")
    print(f"Matched:          {len(matched)}")
    print(f"No Immich nearby: {no_candidates}")
    print(f"Unreadable files: {no_file}")

    if matched:
        print("\nMatched photos (update DB with: UPDATE photos SET in_immich=1 WHERE id IN (...)):")
        ids = [str(m[0]) for m in matched]
        print(f"  IDs: {', '.join(ids)}")

        update = input("\nMark these as in_immich=1 in the DB? [y/N] ").strip().lower()
        if update == "y":
            db.execute(
                f"UPDATE photos SET in_immich=1 WHERE id IN ({','.join(ids)})"
            )
            db.commit()
            print(f"Updated {len(ids)} photos.")

    db.close()


if __name__ == "__main__":
    main()
