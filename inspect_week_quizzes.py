from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from bs4 import BeautifulSoup
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

from run_weekly import (
    ROOT,
    click_relogin_if_present,
    goto_with_wait,
    launch_context,
    load_config,
    save_session,
    session_path,
    slugify,
)


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


QUIZ_LINK_PATTERN = re.compile(r"- \[(?P<title>[^\]]+)\]\((?P<url>https://[^\)]+/mod/quiz/view\.php\?id=\d+)\)")
SECTION_PATTERN = re.compile(r"^##\s+(?P<title>.+?)\s*$")
BLOCKED_ATTEMPT_BUTTONS = [
    "開始測驗",
    "再測驗一次",
    "繼續作答",
    "Attempt quiz now",
    "Re-attempt quiz",
    "Continue the last attempt",
]


@dataclass(frozen=True)
class QuizInfo:
    section: str
    title: str
    url: str
    final_url: str
    visible_title: str
    buttons: list[str]
    blocked_attempt_buttons: list[str]
    overview_text: str
    tables: list[list[list[str]]]
    created_at: str


def latest_course_map(config: dict) -> Path:
    output_root = ROOT / config.get("output_dir", "data/courses")
    course_name = slugify(config.get("course_name", "ewant-course"))
    course_root = output_root / course_name
    maps = sorted(course_root.glob("week-*/course_map.md"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not maps:
        raise FileNotFoundError(f"No course_map.md found under {course_root}. Run run_weekly.py --weekly first.")
    return maps[0]


def parse_course_map(path: Path, week_keyword: str | None) -> list[tuple[str, str, str]]:
    current_section = ""
    results: list[tuple[str, str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        section_match = SECTION_PATTERN.match(line)
        if section_match:
            current_section = section_match.group("title")
            continue
        quiz_match = QUIZ_LINK_PATTERN.search(line)
        if not quiz_match:
            continue
        if week_keyword and week_keyword not in current_section:
            continue
        results.append((current_section, quiz_match.group("title"), quiz_match.group("url")))
    return dedupe_quiz_links(results)


def dedupe_quiz_links(items: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    by_url: dict[str, tuple[str, str, str]] = {}
    result: list[tuple[str, str, str]] = []
    for section, title, url in items:
        existing = by_url.get(url)
        if existing is None:
            by_url[url] = (section, title, url)
            result.append((section, title, url))
            continue
        if is_url_title(existing[1], url) and not is_url_title(title, url):
            replacement = (section, title, url)
            by_url[url] = replacement
            result = [replacement if saved[2] == url else saved for saved in result]
    return result


def is_url_title(title: str, url: str) -> bool:
    normalized = title.strip()
    return normalized == url or normalized.startswith("https://")


def inspect_one_quiz(page, config: dict, section: str, title: str, url: str) -> QuizInfo:
    goto_with_wait(page, url)
    if "login" in page.url.lower():
        click_relogin_if_present(page, config)
        if "login" in page.url.lower():
            print("Login is required in the opened browser.")
            input("Complete login, then press Enter to continue...")
            save_session(page.context, config)
            goto_with_wait(page, url)

    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except PlaywrightTimeoutError:
        pass

    html = page.content()
    soup = BeautifulSoup(html, "html.parser")
    visible_title = extract_title(soup) or title
    buttons = extract_buttons(soup)
    blocked = [button for button in buttons if any(marker in button for marker in BLOCKED_ATTEMPT_BUTTONS)]
    overview_text = extract_main_text(soup)
    tables = extract_tables(soup)

    return QuizInfo(
        section=section,
        title=title,
        url=url,
        final_url=page.url,
        visible_title=visible_title,
        buttons=buttons,
        blocked_attempt_buttons=blocked,
        overview_text=overview_text,
        tables=tables,
        created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )


def extract_title(soup: BeautifulSoup) -> str:
    for selector in ["h1", "h2", ".page-header-headings h1", ".activity-header h1"]:
        tag = soup.select_one(selector)
        if tag:
            text = clean_text(tag.get_text(" ", strip=True))
            if text:
                return text
    return ""


def extract_buttons(soup: BeautifulSoup) -> list[str]:
    labels: list[str] = []
    for tag in soup.select("button, input[type='submit'], input[type='button'], a.btn"):
        value = tag.get("value") or tag.get_text(" ", strip=True)
        text = clean_text(value)
        if text:
            labels.append(text)
    return dedupe(labels)


def extract_main_text(soup: BeautifulSoup) -> str:
    for unwanted in soup.select("script, style, nav, header, footer"):
        unwanted.decompose()
    main = soup.select_one("main") or soup.select_one("#region-main") or soup.body or soup
    return clean_text(main.get_text("\n", strip=True))


def extract_tables(soup: BeautifulSoup) -> list[list[list[str]]]:
    tables: list[list[list[str]]] = []
    for table in soup.select("table"):
        rows: list[list[str]] = []
        for row in table.select("tr"):
            cells = [clean_text(cell.get_text(" ", strip=True)) for cell in row.select("th, td")]
            cells = [cell for cell in cells if cell]
            if cells:
                rows.append(cells)
        if rows:
            tables.append(rows)
    return tables


def clean_text(text: str) -> str:
    lines = [line.strip() for line in str(text).replace("\r", "\n").split("\n")]
    return "\n".join(line for line in lines if line)


def dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def write_outputs(output_dir: Path, course_map: Path, week_keyword: str | None, results: list[QuizInfo]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "quiz_overviews.json"
    md_path = output_dir / "quiz_overviews.md"
    json_path.write_text(
        json.dumps([asdict(result) for result in results], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    blocks = [
        "# 測驗與作業首頁整理",
        "",
        f"來源 course_map：{course_map}",
        f"週次篩選：{week_keyword or '全部'}",
        "",
        "注意：本工具只擷取測驗首頁已可見內容，不會點擊「開始測驗」、「再測驗一次」或「繼續作答」。",
        "",
    ]
    for index, result in enumerate(results, start=1):
        blocks.extend(
            [
                f"## {index}. {result.title}",
                "",
                f"- 單元：{result.section}",
                f"- 測驗首頁：{result.url}",
                f"- 最終網址：{result.final_url}",
                f"- 頁面標題：{result.visible_title}",
                f"- 頁面按鈕：{', '.join(result.buttons) if result.buttons else '未辨識'}",
                f"- 不會自動點擊的作答按鈕：{', '.join(result.blocked_attempt_buttons) if result.blocked_attempt_buttons else '未偵測到'}",
                "",
                "### 可見頁面文字",
                "",
                "```text",
                result.overview_text[:12000],
                "```",
                "",
            ]
        )
    md_path.write_text("\n".join(blocks), encoding="utf-8")
    print(f"Wrote: {md_path}")
    print(f"Wrote: {json_path}")


def inspect_week(course_map: Path, week_keyword: str | None) -> int:
    config = load_config()
    storage = session_path(config)
    if not storage.exists():
        print("No saved session found. Run run_weekly.py --weekly first.")
        return 1

    quizzes = parse_course_map(course_map, week_keyword)
    if not quizzes:
        print(f"No quiz links found in {course_map} for week filter: {week_keyword or '全部'}")
        return 1

    print(f"Found {len(quizzes)} quiz links.")
    results: list[QuizInfo] = []
    with sync_playwright() as playwright:
        browser, context = launch_context(playwright, config, use_session=True)
        page = context.new_page()
        for section, title, url in quizzes:
            print(f"Inspecting quiz overview: {section} / {title}")
            results.append(inspect_one_quiz(page, config, section, title, url))
            write_outputs(course_map.parent, course_map, week_keyword, results)
        save_session(context, config)
        browser.close()

    write_outputs(course_map.parent, course_map, week_keyword, results)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect quiz overview pages listed in course_map.md without starting attempts.")
    parser.add_argument("--course-map", type=Path, help="Path to course_map.md. Defaults to latest output.")
    parser.add_argument("--week-keyword", help="Only inspect sections containing this text, e.g. 第一週.")
    args = parser.parse_args()

    config = load_config()
    try:
        course_map = args.course_map or latest_course_map(config)
    except FileNotFoundError as exc:
        print(str(exc))
        print("Run: .\\.venv\\Scripts\\python.exe run_weekly.py --weekly")
        return 1
    return inspect_week(course_map, args.week_keyword)


if __name__ == "__main__":
    raise SystemExit(main())
