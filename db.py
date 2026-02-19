"""SQLite database for Google Photos Takeout index."""

import sqlite3
from typing import Optional


class Database:
    def __init__(self, db_path: str = "photos_cleanup.db"):
        self.db = sqlite3.connect(db_path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self._init_tables()

    def _init_tables(self):
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS photos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                photo_taken_ts INTEGER,
                creation_ts INTEGER,
                url TEXT,
                in_album INTEGER NOT NULL DEFAULT 0,
                in_immich INTEGER DEFAULT NULL,
                uploaded_to_immich INTEGER DEFAULT 0,
                deleted INTEGER DEFAULT 0,
                file_path TEXT,
                file_size INTEGER,
                UNIQUE(title, photo_taken_ts)
            );

            CREATE TABLE IF NOT EXISTS albums (
                folder_name TEXT PRIMARY KEY,
                title TEXT
            );

            CREATE TABLE IF NOT EXISTS album_photos (
                album_folder TEXT NOT NULL,
                photo_id INTEGER NOT NULL,
                PRIMARY KEY (album_folder, photo_id),
                FOREIGN KEY (photo_id) REFERENCES photos(id)
            );

            CREATE TABLE IF NOT EXISTS state (
                key TEXT PRIMARY KEY,
                value TEXT
            );


            CREATE INDEX IF NOT EXISTS idx_photos_title ON photos(title);
            CREATE INDEX IF NOT EXISTS idx_photos_in_album ON photos(in_album);
            CREATE INDEX IF NOT EXISTS idx_photos_in_immich ON photos(in_immich);
            CREATE INDEX IF NOT EXISTS idx_photos_deleted ON photos(deleted);
            CREATE INDEX IF NOT EXISTS idx_album_photos_photo ON album_photos(photo_id);
        """)
        self.db.commit()
        # Migrate: add delete_skipped columns if not present
        cols = {row[1] for row in self.db.execute("PRAGMA table_info(photos)")}
        if "delete_skipped" not in cols:
            self.db.execute("ALTER TABLE photos ADD COLUMN delete_skipped INTEGER DEFAULT 0")
        if "why_delete_skipped" not in cols:
            self.db.execute("ALTER TABLE photos ADD COLUMN why_delete_skipped TEXT DEFAULT NULL")
        self.db.commit()

    def commit(self):
        self.db.commit()

    def close(self):
        self.db.close()

    # -- State management --

    def get_state(self, key: str) -> Optional[str]:
        row = self.db.execute(
            "SELECT value FROM state WHERE key = ?", (key,)
        ).fetchone()
        return row[0] if row else None

    def set_state(self, key: str, value: str):
        self.db.execute(
            "INSERT OR REPLACE INTO state (key, value) VALUES (?, ?)",
            (key, value),
        )
        self.db.commit()

    # -- Photo upsert --

    def upsert_photo(self, title: str, photo_taken_ts: Optional[int],
                     creation_ts: Optional[int], url: Optional[str],
                     file_path: Optional[str], file_size: Optional[int],
                     is_year_folder: bool) -> int:
        """Insert or update a photo. Returns the photo id.

        For dedup: if (title, photo_taken_ts) already exists, prefer URL
        from year folders (canonical library URL for deletion).
        """
        existing = self.db.execute(
            "SELECT id, url FROM photos WHERE title = ? AND photo_taken_ts = ?",
            (title, photo_taken_ts),
        ).fetchone()

        if existing:
            photo_id = existing[0]
            # Prefer URL from year folders
            if is_year_folder and url:
                self.db.execute(
                    "UPDATE photos SET url = ? WHERE id = ?",
                    (url, photo_id),
                )
            # Update file_path/file_size if we have them and existing doesn't
            if file_path:
                self.db.execute(
                    "UPDATE photos SET file_path = COALESCE(file_path, ?), "
                    "file_size = COALESCE(file_size, ?) WHERE id = ?",
                    (file_path, file_size, photo_id),
                )
            return photo_id

        cursor = self.db.execute(
            """INSERT INTO photos (title, photo_taken_ts, creation_ts, url,
                                   file_path, file_size)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (title, photo_taken_ts, creation_ts, url, file_path, file_size),
        )
        return cursor.lastrowid

    # -- Album operations --

    def upsert_album(self, folder_name: str, title: str):
        self.db.execute(
            "INSERT OR REPLACE INTO albums (folder_name, title) VALUES (?, ?)",
            (folder_name, title),
        )

    def add_album_photo(self, album_folder: str, photo_id: int):
        self.db.execute(
            "INSERT OR IGNORE INTO album_photos (album_folder, photo_id) VALUES (?, ?)",
            (album_folder, photo_id),
        )

    def mark_album_photos(self):
        """Set in_album=1 for all photos that appear in any album."""
        self.db.execute("""
            UPDATE photos SET in_album = 1
            WHERE id IN (SELECT DISTINCT photo_id FROM album_photos)
        """)
        self.db.commit()

    # -- Immich verification --

    def get_unverified_candidates(self, cutoff_ts: int, limit: int = 100):
        """Get deletion candidates not yet checked against Immich."""
        return self.db.execute(
            """SELECT id, title, photo_taken_ts
               FROM photos
               WHERE in_album = 0
                 AND in_immich IS NULL
                 AND deleted = 0
                 AND photo_taken_ts >= ?
               LIMIT ?""",
            (cutoff_ts, limit),
        ).fetchall()

    def reset_in_immich(self):
        """Reset all in_immich flags to NULL so verify starts fresh."""
        self.db.execute("UPDATE photos SET in_immich = NULL")
        self.db.commit()

    def mark_in_immich(self, photo_id: int, found: bool):
        self.db.execute(
            "UPDATE photos SET in_immich = ? WHERE id = ?",
            (1 if found else 0, photo_id),
        )

    # -- Upload --

    def get_upload_candidates(self, cutoff_ts: int, limit: int = 100):
        """Get photos not in Immich that need uploading."""
        return self.db.execute(
            """SELECT id, title, file_path, photo_taken_ts
               FROM photos
               WHERE in_album = 0
                 AND in_immich = 0
                 AND uploaded_to_immich = 0
                 AND deleted = 0
                 AND file_path IS NOT NULL
                 AND photo_taken_ts >= ?
               LIMIT ?""",
            (cutoff_ts, limit),
        ).fetchall()

    def mark_uploaded(self, photo_id: int):
        self.db.execute(
            "UPDATE photos SET uploaded_to_immich = 1, in_immich = 1 WHERE id = ?",
            (photo_id,),
        )

    # -- Deletion --

    def get_ready_to_delete(self, cutoff_ts: int, limit: int = 100, offset: int = 0):
        """Get photos ready for deletion."""
        return self.db.execute(
            """SELECT id, url, title, photo_taken_ts
               FROM photos
               WHERE in_album = 0
                 AND in_immich = 1
                 AND deleted = 0
                 AND delete_skipped = 0
                 AND url IS NOT NULL
                 AND photo_taken_ts >= ?
               LIMIT ? OFFSET ?""",
            (cutoff_ts, limit, offset),
        ).fetchall()

    def mark_skip(self, photo_id: int, reason: str):
        """Mark a photo as skipped with a reason (will not be retried for deletion)."""
        self.db.execute(
            "UPDATE photos SET delete_skipped = 1, why_delete_skipped = ? WHERE id = ?",
            (reason, photo_id),
        )

    def mark_in_album(self, photo_id: int):
        """Mark a photo as in_album=1 (browser confirmed, DB was wrong)."""
        self.db.execute(
            "UPDATE photos SET in_album = 1 WHERE id = ?",
            (photo_id,),
        )

    def mark_deleted(self, photo_id: int):
        self.db.execute(
            "UPDATE photos SET deleted = 1 WHERE id = ?",
            (photo_id,),
        )

    # -- Status queries --

    def total_photos(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM photos").fetchone()[0]

    def total_size(self) -> int:
        return self.db.execute(
            "SELECT COALESCE(SUM(file_size), 0) FROM photos"
        ).fetchone()[0]

    def status_summary(self, cutoff_ts: int) -> dict:
        """Return comprehensive status data for the status command."""
        q = self.db.execute

        total = q("SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos").fetchone()
        missing_file = q("SELECT COUNT(*) FROM photos WHERE file_path IS NULL").fetchone()[0]
        in_album = q("SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE in_album=1").fetchone()
        not_in_album = q("SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE in_album=0").fetchone()

        before_cutoff = q(
            "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE photo_taken_ts < ?",
            (cutoff_ts,)
        ).fetchone()
        after_cutoff = q(
            "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE photo_taken_ts >= ?",
            (cutoff_ts,)
        ).fetchone()

        # Deletable candidates: not in album, after cutoff
        candidates = q(
            "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE in_album=0 AND photo_taken_ts >= ?",
            (cutoff_ts,)
        ).fetchone()
        verified = q(
            "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE in_album=0 AND in_immich=1 AND deleted=0 AND delete_skipped=0 AND photo_taken_ts >= ?",
            (cutoff_ts,)
        ).fetchone()
        skipped_rows = q(
            """SELECT why_delete_skipped, COUNT(*), COALESCE(SUM(file_size),0)
               FROM photos WHERE delete_skipped=1 AND photo_taken_ts >= ?
               GROUP BY why_delete_skipped""",
            (cutoff_ts,)
        ).fetchall()
        not_in_immich = q(
            "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE in_album=0 AND in_immich=0 AND deleted=0 AND photo_taken_ts >= ?",
            (cutoff_ts,)
        ).fetchone()
        unchecked = q(
            "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE in_album=0 AND in_immich IS NULL AND deleted=0 AND photo_taken_ts >= ?",
            (cutoff_ts,)
        ).fetchone()
        already_deleted = q(
            "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE in_album=0 AND deleted=1 AND photo_taken_ts >= ?",
            (cutoff_ts,)
        ).fetchone()

        # Before cutoff breakdowns
        before_in_album = q(
            "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE in_album=1 AND photo_taken_ts < ?",
            (cutoff_ts,)
        ).fetchone()
        before_not_album = q(
            "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE in_album=0 AND photo_taken_ts < ?",
            (cutoff_ts,)
        ).fetchone()

        # After cutoff breakdowns
        after_in_album = q(
            "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE in_album=1 AND photo_taken_ts >= ?",
            (cutoff_ts,)
        ).fetchone()
        after_not_album = q(
            "SELECT COUNT(*), COALESCE(SUM(file_size),0) FROM photos WHERE in_album=0 AND photo_taken_ts >= ?",
            (cutoff_ts,)
        ).fetchone()

        return {
            "total": total,
            "missing_file": missing_file,
            "skipped_rows": skipped_rows,
            "in_album": in_album,
            "not_in_album": not_in_album,
            "before_cutoff": before_cutoff,
            "after_cutoff": after_cutoff,
            "candidates": candidates,
            "verified": verified,
            "not_in_immich": not_in_immich,
            "unchecked": unchecked,
            "already_deleted": already_deleted,
            "before_in_album": before_in_album,
            "before_not_album": before_not_album,
            "after_in_album": after_in_album,
            "after_not_album": after_not_album,
        }

    def year_breakdown(self) -> list:
        """Return per-year stats."""
        return self.db.execute("""
            SELECT
                CAST(strftime('%Y', photo_taken_ts, 'unixepoch') AS INTEGER) as year,
                COUNT(*) as count,
                COALESCE(SUM(file_size), 0) as size,
                SUM(CASE WHEN in_album = 1 THEN 1 ELSE 0 END) as in_album_count,
                SUM(CASE WHEN in_album = 0 AND deleted = 0 THEN 1 ELSE 0 END) as deletable
            FROM photos
            WHERE photo_taken_ts IS NOT NULL
            GROUP BY year
            ORDER BY year
        """).fetchall()

    def top_albums(self, limit: int = 20) -> list:
        """Return top albums by total file size."""
        return self.db.execute("""
            SELECT a.title, COUNT(ap.photo_id) as count,
                   COALESCE(SUM(p.file_size), 0) as size
            FROM albums a
            JOIN album_photos ap ON ap.album_folder = a.folder_name
            JOIN photos p ON p.id = ap.photo_id
            GROUP BY a.folder_name
            ORDER BY size DESC
            LIMIT ?
        """, (limit,)).fetchall()
