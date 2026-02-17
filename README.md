# Photos Cleanup

Python rewrite of the Google Photos cleanup tools. Finds photos not in any album, optionally verifies they exist in Immich, then deletes them via browser automation.

## Setup

```bash
pip install -r requirements.txt
playwright install chromium
```

### Credentials

1. **Google OAuth**: Place `client_secret.json` in this directory (Desktop app type from Google Cloud Console, with Photos Library API enabled)
2. **Immich**: Edit `config.yaml` with your Immich URL and API key
3. **config.yaml**: Copy from the template and fill in values

### First-time auth

```bash
python orchestrator.py scan
```
This will open a browser for Google OAuth consent on first run.

## Usage

```bash
# Step 1: Scan Google Photos — find all albums, then find dangling photos
python orchestrator.py scan

# Step 2: Verify dangling photos exist in Immich
python orchestrator.py verify

# Step 3: Delete (start Chrome with remote debugging first!)
google-chrome --remote-debugging-port=9222
python orchestrator.py delete

# Or run everything:
python orchestrator.py full

# Check current state:
python orchestrator.py status
```

## Config

See `config.yaml` for all options:
- Date range filter
- Parallel deletion tabs (default 3)
- Dry run mode (default ON)
- Immich verification toggle
- Timestamp tolerance for matching

## Architecture

- **orchestrator.py** — Main entry point, runs phases in order
- **google_photos.py** — Google Photos API client (OAuth2, pagination)
- **immich_client.py** — Immich API client (search by filename/date)
- **deleter.py** — Playwright browser automation (multi-tab deletion)
- **cache.py** — SQLite cache for all state (resumable across runs)

## Notes

- Google Photos API doesn't support deletion, hence the browser automation
- All state is in `photos_cleanup.db` (SQLite) — safe to stop and resume
- Deletion defaults to dry_run=true — set to false in config when ready
- CSS selectors for album detection may need updating if Google changes their UI
