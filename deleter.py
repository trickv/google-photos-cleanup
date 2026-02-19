"""Playwright-based Google Photos deleter with multi-tab support."""

import asyncio
import logging
from typing import Optional

from playwright.async_api import async_playwright, Page

from db import Database

log = logging.getLogger(__name__)

CUTOFF_TS = 1622505600  # June 1, 2021


async def delete_one_photo(page: Page, url: str, delay: float = 4.0) -> str:
    """Navigate to a photo URL and delete it.
    Returns: 'deleted', 'in_album', 'skipped', or 'error'.
    """
    try:
        response = await page.goto(url, wait_until="networkidle", timeout=30000)
        if response and response.status != 200:
            log.warning(f"Got status {response.status} for {url}")
            return "skipped"

        await asyncio.sleep(delay / 2)

        # Open info panel and check for album membership
        await page.keyboard.press("i")
        await asyncio.sleep(2.0)

        album_el = await page.query_selector(".KlIBpb > .wiOkb")
        if album_el:
            log.warning(f"In album per browser check (DB missed it), skipping: {url}")
            await page.keyboard.press("i")
            await asyncio.sleep(0.5)
            return "in_album"

        # Close info panel
        await page.keyboard.press("i")
        await asyncio.sleep(0.5)

        # Delete: press '#' then Enter
        await page.keyboard.press("#")
        await asyncio.sleep(0.5)
        await page.keyboard.press("Enter")
        await asyncio.sleep(delay / 2)

        return "deleted"

    except Exception as e:
        log.error(f"Error deleting {url}: {e}")
        return "error"


async def run_deleter(
    db: Database,
    cutoff_ts: int = CUTOFF_TS,
    parallel_tabs: int = 3,
    delay_per_photo: float = 4.0,
    chrome_port: int = 9222,
    dry_run: bool = True,
    limit: Optional[int] = None,
):
    """Connect to Chrome and delete photos using multiple tabs.
    Chrome must be running with --remote-debugging-port=<chrome_port>
    and signed into the target Google account.
    """
    if dry_run:
        log.info("DRY RUN mode — not actually deleting anything")
        photos = db.get_ready_to_delete(cutoff_ts, limit=limit or 999999)
        log.info(f"Would delete {len(photos)} photos")
        for pid, url, title, pts in photos[:10]:
            log.info(f"  Would delete: {title} ({url})")
        if len(photos) > 10:
            log.info(f"  ... and {len(photos) - 10} more")
        return

    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(
            f"http://localhost:{chrome_port}"
        )
        log.info(f"Connected to Chrome on port {chrome_port}")

        context = browser.contexts[0]

        deleted = 0
        skipped = 0
        errors = 0

        while True:
            if limit and deleted >= limit:
                log.info(f"Reached limit of {limit} deletions.")
                break

            batch_limit = min(parallel_tabs, (limit - deleted) if limit else parallel_tabs)
            batch = db.get_ready_to_delete(cutoff_ts, limit=batch_limit)
            if not batch:
                log.info("No more photos to delete.")
                break

            tasks = []
            for photo_id, url, title, photo_taken_ts in batch:
                page = await context.new_page()
                tasks.append((photo_id, page, url, title))

            results = await asyncio.gather(
                *[
                    delete_one_photo(page, url, delay_per_photo)
                    for _, page, url, _ in tasks
                ]
            )

            for (photo_id, page, url, title), result in zip(tasks, results):
                if result == "deleted":
                    db.mark_deleted(photo_id)
                    deleted += 1
                    log.info(f"Deleted: {title}")
                elif result == "in_album":
                    # Browser confirms album membership despite DB saying otherwise —
                    # mark it so we don't try again
                    db.mark_in_album(photo_id)
                    skipped += 1
                elif result == "skipped":
                    skipped += 1
                elif result == "error":
                    errors += 1

                await page.close()

            db.commit()

            if deleted % 50 == 0 and deleted > 0:
                log.info(
                    f"Progress: {deleted} deleted, {skipped} skipped, {errors} errors"
                )

        log.info(
            f"Done. {deleted} deleted, {skipped} skipped, {errors} errors."
        )
