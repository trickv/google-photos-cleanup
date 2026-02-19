"""Immich API client — verify photos exist and upload missing ones."""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from db import Database

log = logging.getLogger(__name__)

CUTOFF_TS = 1622505600  # June 1, 2021


class ImmichClient:
    def __init__(self, config: dict, db: Database):
        self.base_url = config["url"].rstrip("/")
        self.api_key = config["api_key"]
        self.db = db
        self.session = requests.Session()
        self.session.headers.update({"x-api-key": self.api_key})

    def search_by_filename(self, filename: str) -> list:
        """Search Immich for assets matching a filename."""
        resp = self.session.post(
            f"{self.base_url}/api/search/metadata",
            json={"originalFileName": filename},
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("assets", {}).get("items", [])

    def verify_photo(self, filename: str, photo_taken_ts: int | None,
                     tolerance_seconds: int = 5) -> bool:
        """Check if a photo exists in Immich by filename + timestamp."""
        assets = self.search_by_filename(filename)
        if not assets:
            return False

        if not photo_taken_ts:
            return len(assets) > 0

        gp_time = datetime.fromtimestamp(photo_taken_ts, tz=timezone.utc)
        tolerance = timedelta(seconds=tolerance_seconds)

        for asset in assets:
            immich_time_str = asset.get("fileCreatedAt") or asset.get("localDateTime")
            if not immich_time_str:
                continue
            try:
                immich_time = datetime.fromisoformat(
                    immich_time_str.replace("Z", "+00:00")
                )
                diff_secs = abs((gp_time - immich_time).total_seconds())
                # Accept exact match within tolerance, or within tolerance of
                # any whole-hour offset (handles cameras with no timezone in EXIF)
                remainder = diff_secs % 3600
                if min(remainder, 3600 - remainder) <= tolerance_seconds:
                    return True
            except ValueError:
                continue

        return False

    def verify_all(self, cutoff_ts: int = CUTOFF_TS,
                   tolerance_seconds: int = 5, batch_size: int = 100):
        """Verify all unverified deletion candidates against Immich."""
        total_checked = 0
        total_found = 0

        while True:
            photos = self.db.get_unverified_candidates(cutoff_ts, limit=batch_size)
            if not photos:
                break

            for photo_id, title, photo_taken_ts in photos:
                found = self.verify_photo(title, photo_taken_ts, tolerance_seconds)
                self.db.mark_in_immich(photo_id, found)
                total_checked += 1
                if found:
                    total_found += 1

                if total_checked % 100 == 0:
                    log.info(
                        f"  Verified {total_checked}, "
                        f"{total_found} found in Immich"
                    )

            self.db.commit()

        log.info(
            f"Verification complete. {total_checked} checked, "
            f"{total_found} confirmed in Immich."
        )
        return total_checked, total_found

    def upload_photo(self, file_path: str, photo_taken_ts: int | None = None,
                     retries: int = 3) -> bool:
        """Upload a single photo to Immich."""
        path = Path(file_path)
        if not path.exists():
            log.warning(f"File not found: {file_path}")
            return False

        stat = path.stat()
        file_created_at = (
            datetime.fromtimestamp(photo_taken_ts, tz=timezone.utc).isoformat()
            if photo_taken_ts
            else datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
        )
        file_modified_at = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()

        for attempt in range(1, retries + 1):
            try:
                with open(path, "rb") as f:
                    resp = self.session.post(
                        f"{self.base_url}/api/assets",
                        files={"assetData": (path.name, f)},
                        data={"deviceAssetId": f"{path.name}-{stat.st_size}",
                              "deviceId": "photos-cleanup",
                              "fileCreatedAt": file_created_at,
                              "fileModifiedAt": file_modified_at},
                        timeout=120,
                    )
                if resp.status_code in (200, 201):
                    return True
                log.warning(f"Upload failed for {path.name}: {resp.status_code} {resp.text[:200]}")
                return False
            except Exception as e:
                log.warning(f"Upload attempt {attempt}/{retries} failed for {path.name}: {e}")
                if attempt == retries:
                    return False

        return False

    def upload_missing(self, cutoff_ts: int = CUTOFF_TS, batch_size: int = 100,
                       limit: int | None = None):
        """Upload photos not found in Immich."""
        total_uploaded = 0
        total_failed = 0

        while True:
            remaining = (limit - total_uploaded - total_failed) if limit else batch_size
            if remaining <= 0:
                break
            photos = self.db.get_upload_candidates(cutoff_ts, limit=min(batch_size, remaining))
            if not photos:
                break

            for photo_id, title, file_path, photo_taken_ts in photos:
                if not file_path:
                    log.warning(f"No file path for {title}, skipping")
                    continue

                if self.upload_photo(file_path, photo_taken_ts=photo_taken_ts):
                    self.db.mark_uploaded(photo_id)
                    total_uploaded += 1
                    log.info(f"  Uploaded: {title}")
                else:
                    total_failed += 1

                if total_uploaded % 50 == 0 and total_uploaded > 0:
                    log.info(f"  ...{total_uploaded} uploaded, {total_failed} failed")

                if limit and (total_uploaded + total_failed) >= limit:
                    break

            self.db.commit()

        log.info(
            f"Upload complete. {total_uploaded} uploaded, {total_failed} failed."
        )
        return total_uploaded, total_failed
