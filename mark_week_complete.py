from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

from run_weekly import (
    ROOT,
    click_relogin_if_present,
    goto_with_wait,
    launch_context,
    load_config,
    save_session,
    session_path,
)


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


SECTION_PATTERN = re.compile(r"^##\s+(?P<title>.+?)\s*$")
ACTIVITY_LINK_PATTERN = re.compile(
    r"- \[(?P<title>[^\]]+)\]\((?P<url>https://[^\)]+/mod/[^/\)]+/view\.php\?id=(?P<cmid>\d+)[^\)]*)\)"
)


@dataclass(frozen=True)
class Activity:
    section: str
    title: str
    url: str
    cmid: str


def latest_course_map(config: dict) -> Path:
    output_root = ROOT / config.get("output_dir", "data/courses")
    course_name = config.get("course_name", "ewant-course")
    course_root = output_root / course_name
    maps = sorted(course_root.glob("week-*/course_map.md"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not maps:
        raise FileNotFoundError(f"No course_map.md found under {course_root}. Run run_weekly.py --weekly first.")
    return maps[0]


def parse_course_map(path: Path, week_keyword: str | None) -> list[Activity]:
    current_section = ""
    by_cmid: dict[str, Activity] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        section_match = SECTION_PATTERN.match(line)
        if section_match:
            current_section = section_match.group("title")
            continue
        if week_keyword and week_keyword not in current_section:
            continue
        activity_match = ACTIVITY_LINK_PATTERN.search(line)
        if not activity_match:
            continue
        cmid = activity_match.group("cmid")
        title = activity_match.group("title").strip()
        url = activity_match.group("url")
        existing = by_cmid.get(cmid)
        if existing is None or is_url_title(existing.title):
            by_cmid[cmid] = Activity(section=current_section, title=title, url=url, cmid=cmid)
    return list(by_cmid.values())


def is_url_title(title: str) -> bool:
    return title.startswith("http://") or title.startswith("https://")


def wait_quiet(page) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=5000)
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(400)


def ensure_logged_in(page, config: dict, url: str) -> None:
    goto_with_wait(page, url)
    if "login" not in page.url.lower():
        return
    click_relogin_if_present(page, config)
    if "login" not in page.url.lower():
        return
    print("Login is required in the opened browser.")
    input("Complete login, then press Enter to continue...")
    save_session(page.context, config)
    goto_with_wait(page, url)


def click_mark_done_button(page, selector: str, label: str) -> bool:
    locator = page.locator(selector)
    try:
        count = locator.count()
    except Exception:
        return False
    if count < 1:
        return False

    clicked = False
    for index in range(count):
        button = locator.nth(index)
        try:
            if not button.is_visible(timeout=1000):
                continue
            button.scroll_into_view_if_needed(timeout=3000)
            button.click(timeout=10000)
            wait_quiet(page)
            print(f"Marked complete: {label}")
            clicked = True
        except Exception as exc:
            print(f"Could not click completion button for {label}: {exc}")
    return clicked


def mark_from_course_page(page, activities: list[Activity]) -> int:
    changed = 0
    for activity in activities:
        selector = (
            "button[data-action='toggle-manual-completion']"
            f"[data-cmid='{activity.cmid}']"
            "[data-toggletype='manual:mark-done']"
        )
        if click_mark_done_button(page, selector, activity.title):
            changed += 1
    return changed


def mark_from_activity_pages(page, config: dict, activities: list[Activity]) -> int:
    changed = 0
    for activity in activities:
        print(f"Checking completion: {activity.section} / {activity.title}")
        ensure_logged_in(page, config, activity.url)
        selector = "button[data-action='toggle-manual-completion'][data-toggletype='manual:mark-done']"
        if click_mark_done_button(page, selector, activity.title):
            changed += 1
    return changed


def mark_week_complete(course_map: Path, week_keyword: str | None) -> int:
    config = load_config()
    storage = session_path(config)
    if not storage.exists():
        print("No saved session found. Run run_weekly.py --login first.")
        return 1

    activities = parse_course_map(course_map, week_keyword)
    if not activities:
        print(f"No activities found in {course_map} for week filter: {week_keyword or 'all'}")
        return 0

    course_url = str(config.get("course_url", "")).strip()
    if not course_url:
        print("course_url is not set in config.json.")
        return 1

    print(f"Found {len(activities)} activities for completion check.")
    with sync_playwright() as playwright:
        browser, context = launch_context(playwright, config, use_session=True)
        page = context.new_page()
        ensure_logged_in(page, config, course_url)

        changed = mark_from_course_page(page, activities)
        if changed:
            wait_quiet(page)

        changed += mark_from_activity_pages(page, config, activities)
        save_session(context, config)
        browser.close()

    print(f"Completion check finished. Newly marked activities: {changed}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Mark manual completion buttons for activities in one week.")
    parser.add_argument("--course-map", type=Path, help="Path to course_map.md. Defaults to latest output.")
    parser.add_argument("--week-keyword", help="Only mark sections containing this text, e.g. 第一週.")
    args = parser.parse_args()

    config = load_config()
    try:
        course_map = args.course_map or latest_course_map(config)
    except FileNotFoundError as exc:
        print(str(exc))
        return 1
    return mark_week_complete(course_map, args.week_keyword)


if __name__ == "__main__":
    raise SystemExit(main())
