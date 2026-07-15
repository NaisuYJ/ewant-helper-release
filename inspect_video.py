from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

from run_weekly import (
    CONFIG_PATH,
    ROOT,
    click_relogin_if_present,
    goto_with_wait,
    launch_context,
    load_config,
    save_session,
    session_path,
)


MEDIA_PATTERN = re.compile(
    r"(\.mp4|\.m3u8|\.mpd|/hls/|/dash/|playlist|manifest|stream|video)",
    re.IGNORECASE,
)


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


def unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def inspect_video_page(url: str) -> int:
    config = load_config()
    storage = session_path(config)
    if not storage.exists():
        print("No saved session found. Run run_weekly.py --weekly or --login first.")
        return 1

    network_hits: list[str] = []

    with sync_playwright() as playwright:
        browser, context = launch_context(playwright, config, use_session=True)
        page = context.new_page()

        def record_request(request):
            request_url = request.url
            if MEDIA_PATTERN.search(request_url):
                network_hits.append(request_url)

        def record_response(response):
            response_url = response.url
            content_type = response.headers.get("content-type", "")
            if MEDIA_PATTERN.search(response_url) or "video" in content_type or "mpegurl" in content_type:
                network_hits.append(response_url)

        page.on("request", record_request)
        page.on("response", record_response)

        print(f"Opening video page: {url}")
        goto_with_wait(page, url)
        print(f"Current URL after navigation: {page.url}")

        if "login" in page.url.lower():
            click_relogin_if_present(page, config)
            if "login" in page.url.lower():
                print("Please complete login in the opened browser, then return here.")
                input("Press Enter after login succeeds...")
                save_session(context, config)
                goto_with_wait(page, url)

        try:
            page.wait_for_timeout(5000)
        except PlaywrightTimeoutError:
            pass

        dom_sources = page.evaluate(
            """
            () => {
              const out = [];
              const push = (type, label, value) => {
                if (value) out.push({ type, label: label || '', value });
              };
              document.querySelectorAll('video').forEach((el) => {
                push('video', el.getAttribute('id') || el.className || '', el.currentSrc || el.src);
                el.querySelectorAll('source').forEach((source) => {
                  push('source', source.getAttribute('type') || '', source.src || source.getAttribute('src'));
                });
              });
              document.querySelectorAll('source').forEach((el) => {
                push('source', el.getAttribute('type') || '', el.src || el.getAttribute('src'));
              });
              document.querySelectorAll('iframe').forEach((el) => {
                push('iframe', el.getAttribute('title') || el.getAttribute('name') || '', el.src || el.getAttribute('src'));
              });
              document.querySelectorAll('embed').forEach((el) => {
                push('embed', el.getAttribute('type') || '', el.src || el.getAttribute('src'));
              });
              document.querySelectorAll('a[href]').forEach((el) => {
                const href = el.href || el.getAttribute('href');
                if (/ewantvideo|\\.mp4|\\.m3u8|\\.mpd|playlist|manifest|stream|video/i.test(href)) {
                  push('link', (el.innerText || '').trim(), href);
                }
              });
              return out;
            }
            """
        )

        html_matches = unique(
            re.findall(
                r"https?://[^\"'<>\\\s]+(?:mp4|m3u8|mpd|playlist|manifest|stream|video)[^\"'<>\\\s]*",
                page.content(),
                flags=re.IGNORECASE,
            )
        )

        browser.close()

    print("\nDOM media candidates:")
    if dom_sources:
        for item in dom_sources:
            print(f"- [{item['type']}] {item['label']}: {item['value']}")
    else:
        print("- None found")

    print("\nNetwork media candidates:")
    for hit in unique(network_hits):
        print(f"- {hit}")
    if not network_hits:
        print("- None found")

    print("\nHTML URL candidates:")
    for match in html_matches:
        print(f"- {match}")
    if not html_matches:
        print("- None found")

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect an ewant video page for media source candidates.")
    parser.add_argument("url", help="ewantvideo page URL")
    args = parser.parse_args()
    return inspect_video_page(args.url)


if __name__ == "__main__":
    raise SystemExit(main())
