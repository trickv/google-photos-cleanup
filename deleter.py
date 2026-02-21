"""Playwright-based Google Photos deleter."""

import asyncio
import logging
from typing import Optional

from playwright.async_api import async_playwright, Page

from db import Database

log = logging.getLogger(__name__)

CUTOFF_TS = 1622505600  # June 1, 2021


async def delete_one_photo(page: Page, url: str, delay: float = 4.0,
                           dry_run: bool = False) -> str:
    """Navigate to a photo URL, check album membership, and delete (unless dry_run).
    Returns: 'deleted', 'in_album', 'free_storage', 'skipped', or 'error'.
    """
    try:
        response = await page.goto(url, wait_until="load", timeout=30000)
        if response and response.status != 200:
            log.warning(f"Got status {response.status} for {url}")
            return "skipped"

        await asyncio.sleep(delay / 2)

        # Validate we're actually on a Google Photos photo page.
        # After a reboot or session expiry, the browser may redirect to a
        # login screen — blindly pressing keyboard shortcuts there would
        # do nothing while we falsely mark photos as deleted.
        current_url = page.url
        if "photos.google.com/photo/" not in current_url:
            log.critical(
                f"NOT on a photo page after navigation! Current URL: {current_url} "
                f"(expected photos.google.com/photo/). Aborting."
            )
            raise RuntimeError(
                f"Browser is not on a photo page (url: {current_url}). "
                "Possible login screen or redirect. Aborting to prevent false deletions."
            )

        # Open info panel — bring tab to front to ensure keyboard focus
        await page.bring_to_front()
        await asyncio.sleep(0.3)
        await page.keyboard.press("i")
        await asyncio.sleep(2.0)

        # Find the visible info panel to scope our checks
        # (SPA leaves stale hidden panels from previous navigations)
        visible_panel = None
        panels = await page.query_selector_all(".y1qTyb")
        for panel in panels:
            if await panel.is_visible():
                visible_panel = panel
                break

        # Check: free storage (pre-June 2021, doesn't count against quota)
        # Text-based check is more reliable than .poqnhe selector visibility
        if visible_panel:
            text = await visible_panel.text_content()
            if text and "doesn't take up space" in text.lower():
                log.warning(f"Free storage item (doesn't count against quota): {url}")
                await page.keyboard.press("i")
                await asyncio.sleep(0.5)
                return "free_storage"

        # Check: in album (page-level query — album list is outside .y1qTyb panel).
        # Playwright is_visible() fails on these elements (custom C-WIZ tags with
        # display:inline), so use bounding rect size to distinguish real vs stale.
        in_album = await page.evaluate("""() => {
            for (const el of document.querySelectorAll('ul.cdLvR')) {
                const r = el.getBoundingClientRect();
                if (r.width > 0 && r.height > 0) return true;
            }
            return false;
        }""")
        if in_album:
            log.warning(f"In album per browser check (DB missed it): {url}")
            await page.keyboard.press("i")
            await asyncio.sleep(0.5)
            return "in_album"

        # Close info panel
        await page.keyboard.press("i")
        await asyncio.sleep(0.5)

        if dry_run:
            return "deleted"

        # Delete: press '#' then Enter
        await page.keyboard.press("#")
        await asyncio.sleep(0.5)
        await page.keyboard.press("Enter")
        await asyncio.sleep(delay / 2)

        return "deleted"

    except RuntimeError:
        raise  # Fatal errors (e.g. not on photo page) must propagate
    except Exception as e:
        log.error(f"Error deleting {url}: {e}")
        return "error"


async def run_deleter(
    db: Database,
    cutoff_ts: int = CUTOFF_TS,
    delay_per_photo: float = 4.0,
    chrome_port: int = 9222,
    dry_run: bool = True,
    limit: Optional[int] = None,
    photo_ids: Optional[list[int]] = None,
):
    """Connect to Chrome and delete photos one at a time.
    Chrome must be running with --remote-debugging-port=<chrome_port>
    and signed into the target Google account.
    """
    if dry_run:
        log.info("DRY RUN — will open photos and check album status but not delete")
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(
            f"http://localhost:{chrome_port}"
        )
        log.info(f"Connected to Chrome on port {chrome_port}")

        context = browser.contexts[0]
        page = await context.new_page()

        deleted = 0
        skipped = 0
        errors = 0

        # If specific IDs provided, fetch them directly
        if photo_ids:
            placeholders = ",".join("?" * len(photo_ids))
            rows = db.db.execute(
                f"SELECT id, url, title, photo_taken_ts FROM photos WHERE id IN ({placeholders})",
                photo_ids,
            ).fetchall()
        else:
            rows = None

        processed = 0
        offset = 0
        while True:
            if limit and processed >= limit:
                log.info(f"Reached limit of {limit}.")
                break

            if photo_ids:
                if processed >= len(rows):
                    break
                photo_id, url, title, photo_taken_ts = rows[processed]
            else:
                batch = db.get_ready_to_delete(cutoff_ts, limit=1, offset=offset if dry_run else 0)
                if not batch:
                    log.info("No more photos to delete.")
                    break
                photo_id, url, title, photo_taken_ts = batch[0]

            result = await delete_one_photo(page, url, delay_per_photo, dry_run=dry_run)

            if result == "deleted":
                if not dry_run:
                    db.mark_deleted(photo_id)
                deleted += 1
                log.info(f"{'[DRY RUN] ' if dry_run else ''}Would delete: {title} (id={photo_id})" if dry_run else f"Deleted: {title} (id={photo_id})")
            elif result == "free_storage":
                if not dry_run:
                    db.mark_skip(photo_id, "free_storage")
                skipped += 1
                log.info(f"{'[DRY RUN] ' if dry_run else ''}Free storage, skipped: {title} (id={photo_id})")
            elif result == "in_album":
                if not dry_run:
                    db.mark_in_album(photo_id)
                    db.mark_skip(photo_id, "in_album_browser")
                skipped += 1
                log.info(f"{'[DRY RUN] ' if dry_run else ''}In album, skipped: {title} (id={photo_id})")
            elif result == "skipped":
                skipped += 1
            elif result == "error":
                errors += 1

            processed += 1
            offset += 1
            db.commit()

            if processed % 50 == 0:
                log.info(
                    f"Progress: {deleted} deleted, {skipped} skipped, {errors} errors"
                )

        await page.close()
        log.info(
            f"Done. {deleted} deleted, {skipped} skipped, {errors} errors."
        )
