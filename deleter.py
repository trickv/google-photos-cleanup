"""Playwright-based Google Photos deleter with multi-tab support."""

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

        # Open info panel
        await page.keyboard.press("i")
        await asyncio.sleep(2.0)

        # Check: free storage (pre-June 2021, doesn't count against quota)
        free_el = await page.query_selector(".poqnhe")
        if free_el and await free_el.is_visible():
            log.warning(f"Free storage item (doesn't count against quota): {url}")
            await page.keyboard.press("i")
            await asyncio.sleep(0.5)
            return "free_storage"

        # Check: in album
        album_el = await page.query_selector(".KlIBpb > ul.cdLvR")
        if album_el and await album_el.is_visible():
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
        log.info("DRY RUN — will open photos and check album status but not delete")
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(
            f"http://localhost:{chrome_port}"
        )
        log.info(f"Connected to Chrome on port {chrome_port}")

        context = browser.contexts[0]

        deleted = 0
        skipped = 0
        errors = 0

        processed = 0
        while True:
            if limit and processed >= limit:
                log.info(f"Reached limit of {limit}.")
                break

            batch_limit = min(parallel_tabs, (limit - processed) if limit else parallel_tabs)
            batch = db.get_ready_to_delete(cutoff_ts, limit=batch_limit, offset=processed if dry_run else 0)
            if not batch:
                log.info("No more photos to delete.")
                break

            tasks = []
            for photo_id, url, title, photo_taken_ts in batch:
                page = await context.new_page()
                tasks.append((photo_id, page, url, title))

            results = await asyncio.gather(
                *[
                    delete_one_photo(page, url, delay_per_photo, dry_run=dry_run)
                    for _, page, url, _ in tasks
                ]
            )

            for (photo_id, page, url, title), result in zip(tasks, results):
                if result == "deleted":
                    if not dry_run:
                        db.mark_deleted(photo_id)
                    deleted += 1
                    log.info(f"{'[DRY RUN] ' if dry_run else ''}Would delete: {title}" if dry_run else f"Deleted: {title}")
                elif result == "free_storage":
                    if not dry_run:
                        db.mark_skip(photo_id, "free_storage")
                    skipped += 1
                    log.info(f"{'[DRY RUN] ' if dry_run else ''}Free storage, skipped: {title}")
                elif result == "in_album":
                    if not dry_run:
                        db.mark_in_album(photo_id)
                        db.mark_skip(photo_id, "in_album_browser")
                    skipped += 1
                    log.info(f"{'[DRY RUN] ' if dry_run else ''}In album, skipped: {title}")
                elif result == "skipped":
                    skipped += 1
                elif result == "error":
                    errors += 1
                processed += 1

                await page.close()

            db.commit()

            if processed % 50 == 0 and processed > 0:
                log.info(
                    f"Progress: {deleted} deleted, {skipped} skipped, {errors} errors"
                )

        log.info(
            f"Done. {deleted} deleted, {skipped} skipped, {errors} errors."
        )
