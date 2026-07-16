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

from inspect_week_quizzes import parse_course_map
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


CLICK_LABELS = [
    "開始測驗",
    "再測驗一次",
    "繼續作答",
    "Attempt quiz now",
    "Re-attempt quiz",
    "Continue the last attempt",
]

QUESTION_MARKERS = [
    ".que",
    ".question",
    "[id^='question-']",
    "input[type='radio']",
    "input[type='checkbox']",
    "textarea[name*='answer']",
    ".answer",
]


@dataclass(frozen=True)
class QuizNavigationResult:
    section: str
    title: str
    quiz_url: str
    before_url: str
    after_url: str
    clicked_label: str | None
    clicked: bool
    suspected_question_page: bool
    before_title: str
    after_title: str
    after_text: str
    image_assets: list[dict]
    created_at: str


def latest_course_map(config: dict) -> Path:
    output_root = ROOT / config.get("output_dir", "data/courses")
    course_name = slugify(config.get("course_name", "ewant-course"))
    course_root = output_root / course_name
    maps = sorted(course_root.glob("week-*/course_map.md"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not maps:
        raise FileNotFoundError(f"No course_map.md found under {course_root}. Run run_weekly.py --weekly first.")
    return maps[0]


def page_title_and_text(html: str) -> tuple[str, str]:
    soup = BeautifulSoup(html, "html.parser")
    for unwanted in soup.select("script, style, nav, header, footer"):
        unwanted.decompose()
    title = ""
    for selector in ["h1", "h2", "title"]:
        tag = soup.select_one(selector)
        if tag:
            title = clean_text(tag.get_text(" ", strip=True))
            if title:
                break
    main = soup.select_one("main") or soup.select_one("#region-main") or soup.body or soup
    text = clean_text(main.get_text("\n", strip=True))
    return title, text


def clean_text(text: str) -> str:
    lines = [line.strip() for line in str(text).replace("\r", "\n").split("\n")]
    return "\n".join(line for line in lines if line)


def suspected_question_page(page) -> bool:
    if "attempt.php" in page.url.lower():
        return True
    for selector in QUESTION_MARKERS:
        try:
            if page.locator(selector).count() > 0:
                return True
        except Exception:
            continue
    return False


def absolute_url(page, value: str) -> str:
    if not value:
        return ""
    try:
        return page.evaluate("(value) => new URL(value, document.baseURI).href", value)
    except Exception:
        return value


def capture_question_images(page, asset_dir: Path) -> list[dict]:
    assets: list[dict] = []
    try:
        images = page.locator("main img, #region-main img, .que img, .question img")
        for index in range(images.count()):
            image = images.nth(index)
            try:
                src = image.get_attribute("src") or ""
                alt = image.get_attribute("alt") or ""
                title = image.get_attribute("title") or ""
                assets.append(
                    {
                        "kind": "inline_image",
                        "src": absolute_url(page, src),
                        "alt": clean_text(alt),
                        "title": clean_text(title),
                    }
                )
            except Exception:
                continue
    except Exception:
        pass

    try:
        question_blocks = page.locator(".que, .question, [id^='question-']")
        count = min(question_blocks.count(), 50)
        if count:
            asset_dir.mkdir(parents=True, exist_ok=True)
        for index in range(count):
            block = question_blocks.nth(index)
            try:
                filename = f"question_{index + 1:02d}.png"
                path = asset_dir / filename
                block.screenshot(path=str(path), timeout=10000)
                assets.append(
                    {
                        "kind": "question_screenshot",
                        "path": str(path),
                        "filename": filename,
                    }
                )
            except Exception:
                continue
    except Exception:
        pass

    return assets


def click_navigation_button(page) -> tuple[bool, str | None]:
    for label in CLICK_LABELS:
        locators = [
            page.get_by_role("button", name=re.compile(re.escape(label), re.IGNORECASE)),
            page.locator("button, input[type='submit'], input[type='button'], a.btn").filter(has_text=label),
            page.locator(f"input[value*='{label}']"),
        ]
        for locator in locators:
            try:
                if locator.count() == 0 or not locator.first.is_visible(timeout=800):
                    continue
                print(f"Clicking navigation button: {label}")
                locator.first.click(timeout=10000)
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except PlaywrightTimeoutError:
                    pass
                return True, label
            except Exception:
                continue
    return False, None


def inspect_one(
    page,
    config: dict,
    section: str,
    title: str,
    url: str,
    capture_questions: bool,
    asset_dir: Path,
) -> QuizNavigationResult:
    goto_with_wait(page, url)
    if "login" in page.url.lower():
        click_relogin_if_present(page, config)
        if "login" in page.url.lower():
            print("Login is required in the opened browser.")
            input("Complete login, then press Enter to continue...")
            save_session(page.context, config)
            goto_with_wait(page, url)

    before_url = page.url
    before_title, _before_text = page_title_and_text(page.content())
    clicked, label = click_navigation_button(page)
    after_url = page.url
    is_question_page = suspected_question_page(page)
    after_html = page.content()
    after_title, after_text = page_title_and_text(after_html)
    image_assets = capture_question_images(page, asset_dir) if is_question_page and capture_questions else []

    if is_question_page and not capture_questions:
        after_text = (
            "Suspected quiz question/attempt page detected. Full question text was not captured by this QA tool.\n"
            f"URL: {after_url}"
        )

    return QuizNavigationResult(
        section=section,
        title=title,
        quiz_url=url,
        before_url=before_url,
        after_url=after_url,
        clicked_label=label,
        clicked=clicked,
        suspected_question_page=is_question_page,
        before_title=before_title,
        after_title=after_title,
        after_text=after_text,
        image_assets=image_assets,
        created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )


def write_outputs(output_dir: Path, week_keyword: str | None, results: list[QuizNavigationResult]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "quiz_navigation_qa.json"
    md_path = output_dir / "quiz_navigation_qa.md"
    structured_root = output_dir / "quiz_navigation_qa" / slugify(week_keyword or "all")
    json_path.write_text(
        json.dumps([asdict(result) for result in results], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    lines = [
        "# 測驗導覽 QA 報告",
        "",
        f"週次篩選：{week_keyword or '全部'}",
        "",
    ]
    for index, result in enumerate(results, start=1):
        lines.extend(
            [
                f"## {index}. {result.title}",
                "",
                f"- 單元：{result.section}",
                f"- 測驗首頁：{result.quiz_url}",
                f"- 點擊前 URL：{result.before_url}",
                f"- 點擊後 URL：{result.after_url}",
                f"- 點擊按鈕：{result.clicked_label or '未點擊'}",
                f"- 是否疑似題目頁：{result.suspected_question_page}",
                f"- 點擊前標題：{result.before_title}",
                f"- 點擊後標題：{result.after_title}",
                "",
                "### 點擊後可見文字",
                "",
                "```text",
                result.after_text[:12000],
                "```",
                "",
            ]
        )
        if result.image_assets:
            lines.extend(["### 題目圖片與截圖", ""])
            for asset in result.image_assets:
                if asset.get("kind") == "question_screenshot":
                    lines.append(f"- 題目截圖：{asset.get('path', '')}")
                else:
                    detail = asset.get("alt") or asset.get("title") or asset.get("src") or "(未命名圖片)"
                    lines.append(f"- 圖片：{detail} / {asset.get('src', '')}")
            lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8")
    write_structured_outputs(structured_root, results)
    print(f"Wrote: {md_path}")
    print(f"Wrote: {json_path}")
    print(f"Wrote structured quiz navigation outputs under: {structured_root}")


def write_structured_outputs(root: Path, results: list[QuizNavigationResult]) -> None:
    if root.exists():
        for old_file in root.rglob("*"):
            if old_file.is_file():
                old_file.unlink()
    root.mkdir(parents=True, exist_ok=True)

    index_lines = [
        "# 測驗導覽 QA 分類索引",
        "",
        f"產生時間：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "",
    ]
    for index, result in enumerate(results, start=1):
        section_dir = root / slugify(result.section or "uncategorized")
        quiz_dir = section_dir / f"{index:02d}-{slugify(result.title)}"
        quiz_dir.mkdir(parents=True, exist_ok=True)
        (quiz_dir / "quiz_navigation_qa.json").write_text(
            json.dumps(asdict(result), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        write_single_markdown(quiz_dir / "quiz_navigation_qa.md", result)
        rel = quiz_dir.relative_to(root).as_posix()
        index_lines.append(f"- [{result.section} / {result.title}]({rel}/quiz_navigation_qa.md)")
    (root / "index.md").write_text("\n".join(index_lines), encoding="utf-8")


def write_single_markdown(path: Path, result: QuizNavigationResult) -> None:
    lines = [
        f"# {result.title}",
        "",
        f"- 單元：{result.section}",
        f"- 測驗首頁：{result.quiz_url}",
        f"- 點擊前 URL：{result.before_url}",
        f"- 點擊後 URL：{result.after_url}",
        f"- 點擊按鈕：{result.clicked_label or '未點擊'}",
        f"- 是否疑似題目頁：{result.suspected_question_page}",
        f"- 點擊前標題：{result.before_title}",
        f"- 點擊後標題：{result.after_title}",
        f"- 擷取時間：{result.created_at}",
        "",
        "## 點擊後可見文字",
        "",
        "```text",
        result.after_text[:12000],
        "```",
    ]
    if result.image_assets:
        lines.extend(["", "## 題目圖片與截圖", ""])
        for asset in result.image_assets:
            if asset.get("kind") == "question_screenshot":
                lines.append(f"- 題目截圖：{asset.get('path', '')}")
            else:
                detail = asset.get("alt") or asset.get("title") or asset.get("src") or "(未命名圖片)"
                lines.append(f"- 圖片：{detail} / {asset.get('src', '')}")
    path.write_text("\n".join(lines), encoding="utf-8")


def inspect_week(course_map: Path, week_keyword: str | None, capture_questions: bool) -> int:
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
    results: list[QuizNavigationResult] = []
    with sync_playwright() as playwright:
        browser, context = launch_context(playwright, config, use_session=True)
        page = context.new_page()
        asset_root = course_map.parent / "quiz_navigation_qa_assets" / slugify(week_keyword or "all")
        for index, (section, title, url) in enumerate(quizzes, start=1):
            print(f"QA navigating quiz: {section} / {title}")
            asset_dir = asset_root / slugify(section or "uncategorized") / f"{index:02d}-{slugify(title)}"
            results.append(inspect_one(page, config, section, title, url, capture_questions, asset_dir))
            write_outputs(course_map.parent, week_keyword, results)
        save_session(context, config)
        browser.close()

    write_outputs(course_map.parent, week_keyword, results)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Click quiz navigation buttons for QA and capture the landing page.")
    parser.add_argument("--course-map", type=Path, help="Path to course_map.md. Defaults to latest output.")
    parser.add_argument("--week-keyword", help="Only inspect sections containing this text, e.g. 第一週.")
    parser.add_argument(
        "--capture-question-pages",
        action="store_true",
        help="Capture full text even if the landing page looks like a quiz question page.",
    )
    args = parser.parse_args()

    config = load_config()
    try:
        course_map = args.course_map or latest_course_map(config)
    except FileNotFoundError as exc:
        print(str(exc))
        return 1
    return inspect_week(course_map, args.week_keyword, args.capture_question_pages)


if __name__ == "__main__":
    raise SystemExit(main())
