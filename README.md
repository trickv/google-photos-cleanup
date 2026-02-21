# Photos Cleanup

Cleans up Google Photos storage by deleting non-album photos that are safely backed up in Immich. Uses Google Takeout archives as the data source (the Photos Library API was deprecated March 2025); uses Chrome DevTools to delete individual photos from Google.

This is a rewrite of the process I built years ago: https://github.com/trickv/google-photos-mass-delete-by-url

## Setup

```bash
uv sync
```

Edit `config.yaml` with your Immich URL and API key.

## Usage

```bash
# Step 1: Parse your Takeout archive — builds the photo index
uv run python main.py scan "/path/to/Takeout/Google Photos"

# Step 2: Check current state
uv run python main.py status

# Step 3: Verify deletion candidates exist in Immich
uv run python main.py verify

# Step 4: Upload any photos missing from Immich
uv run python main.py upload

# Step 5: Start Chrome with remote debugging, then delete
vnc/chrome
uv run python main.py delete --dry-run   # preview first
uv run python main.py delete             # actually delete
uv run python main.py delete --limit 100 # delete in batches
```

## Config

`config.yaml`:
- `immich.url` / `immich.api_key` — Immich instance
- `cutoff_ts` — Unix timestamp of June 1, 2021; photos before this were free storage and are never deleted
- `deletion.parallel_tabs` — browser tabs for parallel deletion (default 3)
- `deletion.dry_run` — set to `false` when ready to actually delete
- `deletion.chrome_remote_port` — Chrome remote debugging port (default 9222)

## Architecture

- **main.py** — CLI entry point (`scan`, `status`, `verify`, `upload`, `delete`)
- **takeout.py** — Parses Takeout sidecar JSONs, classifies folders, deduplicates photos
- **immich.py** — Immich API client (verify by filename+timestamp, upload)
- **deleter.py** — Playwright browser automation for deletion
- **db.py** — SQLite schema and queries

## Notes

- All state is in `photos_cleanup.db` — safe to stop and resume at any time
- Photos in albums are always preserved, regardless of Immich status
- Photos before June 1, 2021 (free storage era) are never deleted
- Deletion requires Chrome running with `--remote-debugging-port=9222` and signed into the Google account
