from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from markdownify import markdownify as md
from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright


ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
BUNDLED_PLAYWRIGHT_BROWSERS = ROOT / "ms-playwright"
if BUNDLED_PLAYWRIGHT_BROWSERS.exists():
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(BUNDLED_PLAYWRIGHT_BROWSERS))

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass

DEFAULT_LOGIN_CHECK_TEXT = [
    "嗨，",
    "logout",
    "log out",
    "my courses",
    "dashboard",
    "我的課程",
    "登出",
    "個人檔案",
    "儀表板",
]
DEFAULT_LOGIN_REQUIRED_TEXT = [
    "login",
    "log in",
    "sign in",
    "登入",
    "管理者專用",
]


GENERAL_EWANT_URL = "https://www.ewant.org/"
GENERAL_EWANT_LOGIN_URL = "https://www.ewant.org/login/index.php"


@dataclass(frozen=True)
class LinkItem:
    text: str
    href: str
    category: str


@dataclass(frozen=True)
class CourseItem:
    title: str
    href: str
    item_type: str


@dataclass(frozen=True)
class CourseSection:
    title: str
    videos: list[CourseItem]
    assignments: list[CourseItem]
    materials: list[CourseItem]
    others: list[CourseItem]


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"Missing config file: {CONFIG_PATH}")
    with CONFIG_PATH.open("r", encoding="utf-8") as file:
        return json.load(file)


def slugify(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[\\/:*?\"<>|]+", "-", value)
    value = re.sub(r"\s+", "-", value)
    value = re.sub(r"-{2,}", "-", value).strip("-")
    return value or "ewant-course"


def ensure_dirs(config: dict) -> tuple[Path, Path]:
    session_dir = ROOT / config.get("session_dir", "data/session")
    output_dir = ROOT / config.get("output_dir", "data/courses")
    session_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    return session_dir, output_dir


def session_path(config: dict) -> Path:
    session_dir, _ = ensure_dirs(config)
    return session_dir / config.get("session_file", "storage_state.json")


def launch_context(playwright, config: dict, use_session: bool):
    browser = playwright.chromium.launch(headless=bool(config.get("headless", False)))
    storage = session_path(config)
    context_kwargs = {"viewport": {"width": 1366, "height": 900}}
    if use_session and storage.exists():
        context_kwargs["storage_state"] = str(storage)
    context = browser.new_context(**context_kwargs)
    return browser, context


def goto_with_wait(page: Page, url: str) -> None:
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except PlaywrightTimeoutError:
        pass


def visible_text(page: Page) -> str:
    try:
        text = page.locator("body").inner_text(timeout=10000)
    except PlaywrightTimeoutError:
        text = ""
    return normalize_text(text)


def normalize_text(text: str) -> str:
    lines = [line.strip() for line in text.replace("\r", "\n").split("\n")]
    return "\n".join(line for line in lines if line)


def contains_any(text: str, keywords: Iterable[str]) -> bool:
    lowered = text.lower()
    return any(keyword.lower() in lowered for keyword in keywords)


def merged_keywords(config: dict, key: str, defaults: list[str]) -> list[str]:
    configured = [str(item).strip() for item in config.get(key, []) if str(item).strip()]
    return list(dict.fromkeys([*configured, *defaults]))


def is_logged_in(page: Page, config: dict) -> bool:
    if "login" in page.url.lower():
        return False
    text = visible_text(page)
    if has_ewant_greeting(text):
        return True
    login_markers = merged_keywords(config, "login_check_text", DEFAULT_LOGIN_CHECK_TEXT)
    required_markers = merged_keywords(config, "login_required_text", DEFAULT_LOGIN_REQUIRED_TEXT)
    if contains_any(text, login_markers):
        return True
    if contains_any(text, required_markers):
        return False
    return bool(session_path(config).exists())


def has_ewant_greeting(text: str) -> bool:
    return "嗨，" in text or "嗨," in text


def has_ewant_greeting(text: str) -> bool:
    return "嗨，" in text or "嗨," in text


def login_completed_without_saved_session(page: Page, config: dict) -> bool:
    if "login" in page.url.lower():
        return False
    text = visible_text(page)
    if has_ewant_greeting(text):
        return True
    login_markers = merged_keywords(config, "login_check_text", DEFAULT_LOGIN_CHECK_TEXT)
    required_markers = merged_keywords(config, "login_required_text", DEFAULT_LOGIN_REQUIRED_TEXT)
    if contains_any(text, login_markers):
        return True
    if contains_any(text, required_markers):
        return False
    return looks_like_course_page(page.url)


def wait_for_manual_login(page: Page, config: dict) -> bool:
    timeout_seconds = int(config.get("login_auto_detect_timeout_seconds", 600))
    poll_seconds = int(config.get("login_auto_detect_poll_seconds", 2))
    deadline = datetime.now().timestamp() + timeout_seconds
    print("Waiting for login to complete automatically...")
    print("After you finish logging in in the browser, this tool will continue by itself.")
    while datetime.now().timestamp() < deadline:
        try:
            page = current_active_page(page.context, page)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=1000)
            except PlaywrightTimeoutError:
                pass
            if login_completed_without_saved_session(page, config):
                print(f"Login detected at: {page.url}")
                return True
        except Exception as exc:
            print(f"Login detection retrying: {exc}")
        page.wait_for_timeout(max(1, poll_seconds) * 1000)
    return False


def save_session(context, config: dict) -> None:
    storage = session_path(config)
    context.storage_state(path=str(storage))


def configured_course_url(config: dict) -> str | None:
    course_url = str(config.get("course_url", "")).strip()
    if not course_url or course_url.startswith("PASTE_") or course_url.startswith("請"):
        return None
    parsed = urlparse(course_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return course_url


def looks_like_course_page(url: str) -> bool:
    lowered = url.lower()
    course_markers = [
        "/course/view.php",
        "/course/",
    ]
    return any(marker in lowered for marker in course_markers) and "login" not in lowered


def normalized_url_key(url: str) -> tuple[str, str, str, str]:
    parsed = urlparse(url)
    return (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), parsed.query)


def is_same_page_url(left: str, right: str) -> bool:
    return normalized_url_key(left) == normalized_url_key(right)


def ensure_configured_course_page(page: Page, course_url: str) -> None:
    if is_same_page_url(page.url, course_url):
        return
    print(f"Returning to configured course URL before capture: {course_url}")
    goto_with_wait(page, course_url)


def let_user_navigate_to_course(page: Page, course_url: str, reason: str) -> None:
    print(reason)
    print("Use the opened browser window to navigate to the exact course page you want to capture.")
    print(f"Target course URL from config.json: {course_url}")
    print("When the browser is showing the correct course page, return here and press Enter.")
    input("Press Enter to capture the current browser page...")
    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except PlaywrightTimeoutError:
        pass
    print(f"Capturing current browser URL: {page.url}")


def click_relogin_if_present(page: Page, config: dict) -> bool:
    image_alt_keywords = config.get("relogin_image_alt_keywords", [])
    for keyword in image_alt_keywords:
        escaped = keyword.replace('"', '\\"')
        candidates = [
            f"a:has(img[alt*=\"{escaped}\" i])",
            f"img[alt*=\"{escaped}\" i]",
        ]
        for selector in candidates:
            locator = page.locator(selector)
            try:
                if locator.count() > 0 and locator.first.is_visible(timeout=1000):
                    print(f"Clicking login image/control with alt containing: {keyword}")
                    locator.first.click(timeout=5000)
                    try:
                        page.wait_for_load_state("networkidle", timeout=15000)
                    except PlaywrightTimeoutError:
                        pass
                    print(f"Current URL after login image click: {page.url}")
                    return True
            except Exception:
                continue

    keywords = config.get("relogin_keywords", [])
    selectors = [
        "a",
        "button",
        "input[type='button']",
        "input[type='submit']",
    ]
    for keyword in keywords:
        for selector in selectors:
            locator = page.locator(selector).filter(has_text=keyword)
            try:
                if locator.count() > 0 and locator.first.is_visible(timeout=1000):
                    print(f"Clicking login control containing text: {keyword}")
                    locator.first.click(timeout=5000)
                    try:
                        page.wait_for_load_state("networkidle", timeout=15000)
                    except PlaywrightTimeoutError:
                        pass
                    print(f"Current URL after login click: {page.url}")
                    return True
            except Exception:
                continue

    for keyword in keywords:
        locator = page.locator(f"input[value*='{keyword}']")
        try:
            if locator.count() > 0 and locator.first.is_visible(timeout=1000):
                print(f"Clicking login input with value containing: {keyword}")
                locator.first.click(timeout=5000)
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except PlaywrightTimeoutError:
                    pass
                print(f"Current URL after login click: {page.url}")
                return True
        except Exception:
            continue
    return False


def is_cou_login_page(page: Page) -> bool:
    parsed = urlparse(page.url)
    host = parsed.netloc.lower()
    path = parsed.path.lower()
    return host.startswith("cou") and host.endswith(".ewant.org") and path.endswith("/login/index.php")


def route_to_general_ewant_login(page: Page) -> bool:
    if not is_cou_login_page(page):
        return False

    print("Course-site login page detected. Routing to the general eWant login page...")
    home_selectors = [
        "a[href='https://www.ewant.org/']:has(img[alt*='eWant login' i])",
        "a[href='https://www.ewant.org/']:has(img[alt*='ewant' i])",
        "a:has(img[alt*='eWant login' i])",
        "a:has(img[alt*='ewant' i])",
    ]
    for selector in home_selectors:
        locator = page.locator(selector)
        try:
            if locator.count() > 0 and locator.first.is_visible(timeout=1000):
                print(f"Clicking eWant login image: {selector}")
                locator.first.click(timeout=5000)
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except PlaywrightTimeoutError:
                    pass
                break
        except Exception:
            continue
    else:
        goto_with_wait(page, GENERAL_EWANT_URL)

    login_selectors = [
        "a[href='https://www.ewant.org/login/index.php']",
        "a[href*='/login/index.php']:has-text('登入')",
        "a:has-text('登入')",
        "a:has-text('Login')",
        "a:has-text('Log in')",
    ]
    for selector in login_selectors:
        locator = page.locator(selector)
        try:
            if locator.count() > 0 and locator.first.is_visible(timeout=2000):
                print(f"Clicking general eWant login link: {selector}")
                locator.first.click(timeout=5000)
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except PlaywrightTimeoutError:
                    pass
                print(f"Current URL after general eWant login routing: {page.url}")
                return True
        except Exception:
            continue

    goto_with_wait(page, GENERAL_EWANT_LOGIN_URL)
    print(f"Current URL after direct general eWant login navigation: {page.url}")
    return True


def click_target_course_if_present(page: Page, config: dict) -> bool:
    target_name = str(config.get("target_course_name", "")).strip()
    keyword_groups = []
    if target_name:
        keyword_groups.append([target_name])
    configured_keywords = [str(item).strip() for item in config.get("target_course_keywords", []) if str(item).strip()]
    if configured_keywords:
        keyword_groups.append(configured_keywords)

    for keywords in keyword_groups:
        link = find_course_link(page, keywords)
        if not link:
            continue
        print(f"Clicking target course link matched by: {', '.join(keywords)}")
        click_and_follow_possible_popup(page, link)
        print(f"Current URL after target course click: {page.url}")
        return True
    return False


def click_and_follow_possible_popup(page: Page, locator) -> None:
    popup = None
    try:
        with page.expect_popup(timeout=5000) as popup_info:
            locator.click(timeout=10000)
        popup = popup_info.value
    except PlaywrightTimeoutError:
        pass

    if popup is not None:
        try:
            popup.wait_for_load_state("networkidle", timeout=20000)
        except PlaywrightTimeoutError:
            pass
        page.context.pages[-1].bring_to_front()
        return

    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except PlaywrightTimeoutError:
        pass


def find_course_link(page: Page, keywords: list[str]):
    links = page.locator("a")
    try:
        count = links.count()
    except Exception:
        return None

    for index in range(count):
        link = links.nth(index)
        try:
            if not link.is_visible(timeout=500):
                continue
            text = normalize_text(link.inner_text(timeout=1000))
            href = link.get_attribute("href") or ""
        except Exception:
            continue
        haystack = f"{text} {href}"
        if all(keyword.lower() in haystack.lower() for keyword in keywords):
            return link
    return None


def enter_course_from_info_page(page: Page) -> Page:
    if "mnetcourseinfo.php" not in page.url.lower():
        return page

    selectors = [
        "#btn_intocourse",
        "input#btn_intocourse",
        "input[value='進入課程']",
        "input[value*='進入課程']",
        ".button-green",
    ]
    for selector in selectors:
        locator = page.locator(selector)
        try:
            if locator.count() == 0 or not locator.first.is_visible(timeout=1000):
                continue
            print(f"Clicking course info page enter button: {selector}")
            try:
                with page.expect_popup(timeout=5000) as popup_info:
                    locator.first.click(timeout=10000)
                new_page = popup_info.value
                try:
                    new_page.wait_for_load_state("networkidle", timeout=20000)
                except PlaywrightTimeoutError:
                    pass
                new_page.bring_to_front()
                print(f"Current URL after enter-course popup: {new_page.url}")
                return new_page
            except PlaywrightTimeoutError:
                locator.first.click(timeout=10000)
                try:
                    page.wait_for_load_state("networkidle", timeout=20000)
                except PlaywrightTimeoutError:
                    pass
                print(f"Current URL after enter-course click: {page.url}")
                return page
        except Exception:
            continue

    print("Course info page detected, but the enter-course button was not found automatically.")
    return page


def click_course_map_if_present(page: Page) -> bool:
    selectors = [
        "a:has-text('課程地圖')",
        "li:has-text('課程地圖') a",
        "div:has-text('課程地圖')",
        "text=課程地圖",
    ]
    for selector in selectors:
        locator = page.locator(selector)
        try:
            if locator.count() == 0 or not locator.first.is_visible(timeout=1000):
                continue
            print(f"Clicking course map menu item: {selector}")
            locator.first.click(timeout=10000)
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except PlaywrightTimeoutError:
                pass
            print(f"Current URL after course map click: {page.url}")
            return True
        except Exception:
            continue
    print("Course map menu item was not found automatically.")
    return False


def current_active_page(context, fallback: Page) -> Page:
    pages = context.pages
    if not pages:
        return fallback
    return pages[-1]


def manual_login(config: dict) -> None:
    with sync_playwright() as playwright:
        browser, context = launch_context(playwright, config, use_session=False)
        page = context.new_page()
        login_start_url = configured_course_url(config) or config["ewant_url"]
        goto_with_wait(page, login_start_url)
        route_to_general_ewant_login(page)
        print("A browser window is open. Please log in to ewant manually.")
        print("Complete CAPTCHA/MFA if needed. Do not close the browser.")
        print(f"Login started at: {login_start_url}")
        if not wait_for_manual_login(page, config):
            browser.close()
            raise TimeoutError(
                "Login was not detected before timeout. "
                "Run --login again and keep the browser open until login completes."
            )
        save_session(context, config)
        browser.close()
    print(f"Saved session to {session_path(config)}")


def extract_links(html: str, base_url: str, config: dict) -> list[LinkItem]:
    soup = BeautifulSoup(html, "html.parser")
    links: list[LinkItem] = []
    for tag in soup.find_all("a"):
        href = (tag.get("href") or "").strip()
        if not href or href.startswith(("javascript:", "#")):
            continue
        text = normalize_text(tag.get_text(" ", strip=True)) or href
        absolute = urljoin(base_url, href)
        joined = f"{text} {absolute}"
        category = categorize(joined, config)
        links.append(LinkItem(text=text, href=absolute, category=category))
    return dedupe_links(links)


def extract_course_sections(html: str, base_url: str) -> list[CourseSection]:
    soup = BeautifulSoup(html, "html.parser")
    section_titles = soup.select("h3.sectionname, h3[data-for='section_title'], .sectionname")
    sections: list[CourseSection] = []
    seen_section_titles: set[str] = set()

    for title_tag in section_titles:
        title = clean_course_text(title_tag.get_text(" ", strip=True))
        if not title or title in seen_section_titles:
            continue
        seen_section_titles.add(title)
        container = find_section_container(title_tag)
        links = container.find_all("a", href=True) if container else []
        items = [course_item_from_link(link, base_url) for link in links]
        items = [item for item in items if item is not None]
        if not items:
            continue
        sections.append(
            CourseSection(
                title=title,
                videos=[item for item in items if item.item_type == "video"],
                assignments=[item for item in items if item.item_type == "assignment"],
                materials=[item for item in items if item.item_type == "material"],
                others=[item for item in items if item.item_type == "other"],
            )
        )
    return sections


def find_section_container(title_tag):
    for parent in title_tag.parents:
        classes = parent.get("class") or []
        class_text = " ".join(classes).lower()
        if parent.name in {"li", "section"} and "section" in class_text:
            return parent
        if parent.get("data-for") == "section":
            return parent
        if parent.get("role") == "region" and "section" in class_text:
            return parent
    return title_tag.parent


def course_item_from_link(link, base_url: str) -> CourseItem | None:
    href = (link.get("href") or "").strip()
    if not href or href.startswith(("javascript:", "#")):
        return None
    absolute = urljoin(base_url, href)
    text = clean_course_text(link.get_text(" ", strip=True)) or absolute
    item_type = classify_course_item(absolute, text)
    if item_type == "ignore":
        return None
    return CourseItem(title=text, href=absolute, item_type=item_type)


def classify_course_item(href: str, text: str) -> str:
    haystack = f"{href} {text}".lower()
    if "/mod/ewantvideo/" in haystack or "影音教材" in text or "影片" in text:
        return "video"
    if "/mod/quiz/" in haystack or "/mod/assign/" in haystack or "測驗" in text or "作業" in text:
        return "assignment"
    if any(marker in haystack for marker in ["/mod/resource/", "/mod/folder/", "/mod/url/", ".pdf", ".ppt", ".doc"]):
        return "material"
    if "/mod/" in haystack:
        return "other"
    return "ignore"


def clean_course_text(text: str) -> str:
    text = normalize_text(text).replace("  ", " ")
    text = re.sub(r"\s*-\s*開合\s*$", "", text)
    text = re.sub(r"\s*(影音教材|測驗卷|作業|檔案|URL)\s*$", "", text)
    return re.sub(r"\s+", " ", text).strip()


def dedupe_links(links: list[LinkItem]) -> list[LinkItem]:
    seen: set[tuple[str, str]] = set()
    result: list[LinkItem] = []
    for link in links:
        key = (link.text, link.href)
        if key in seen:
            continue
        seen.add(key)
        result.append(link)
    return result


def categorize(text: str, config: dict) -> str:
    if contains_any(text, config.get("video_keywords", [])):
        return "video"
    if contains_any(text, config.get("assignment_keywords", [])):
        return "assignment"
    if contains_any(text, config.get("material_keywords", [])):
        return "material"
    if re.search(r"\.(pdf|pptx?|docx?|xlsx?|zip)(\?|$)", text, re.IGNORECASE):
        return "material"
    return "other"


def extract_keyword_lines(text: str, config: dict) -> dict[str, list[str]]:
    categories = {
        "video": config.get("video_keywords", []),
        "material": config.get("material_keywords", []),
        "assignment": config.get("assignment_keywords", []),
    }
    result: dict[str, list[str]] = {key: [] for key in categories}
    for line in text.splitlines():
        for category, keywords in categories.items():
            if contains_any(line, keywords):
                result[category].append(line)
    return {key: dedupe_strings(values) for key, values in result.items()}


def dedupe_strings(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        normalized = value.strip()
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return result


def infer_week_title(text: str) -> str:
    patterns = [
        r"(第\s*\d+\s*週[^\n]*)",
        r"(Week\s*\d+[^\n]*)",
        r"(\d{4}[-/]\d{1,2}[-/]\d{1,2}[^\n]*)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return f"week-{date.today().isoformat()}"


def markdown_link_list(links: list[LinkItem], category: str) -> str:
    selected = [link for link in links if link.category == category]
    if not selected:
        return "- 未從連結中辨識到相關項目\n"
    return "".join(f"- [{escape_md(link.text)}]({link.href})\n" for link in selected)


def course_item_list(items: list[CourseItem]) -> str:
    if not items:
        return "- 未辨識到相關項目\n"
    return "".join(f"- [{escape_md(item.title)}]({item.href})\n" for item in dedupe_course_items(items))


def dedupe_course_items(items: Iterable[CourseItem]) -> list[CourseItem]:
    seen: set[tuple[str, str, str]] = set()
    result: list[CourseItem] = []
    for item in items:
        key = (item.title, item.href, item.item_type)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def course_sections_markdown(sections: list[CourseSection]) -> str:
    if not sections:
        return "未從課程地圖辨識到週次或單元。請檢查 raw.html 或 page_text.txt。\n"

    blocks: list[str] = []
    for section in sections:
        blocks.append(f"## {escape_md(section.title)}\n")
        blocks.append("### 影片\n\n")
        blocks.append(course_item_list(section.videos))
        blocks.append("\n### 測驗與作業\n\n")
        blocks.append(course_item_list(section.assignments))
        if section.materials:
            blocks.append("\n### 教材\n\n")
            blocks.append(course_item_list(section.materials))
        if section.others:
            blocks.append("\n### 其他活動\n\n")
            blocks.append(course_item_list(section.others))
        blocks.append("\n")
    return "\n".join(blocks)


def assignments_by_section_markdown(sections: list[CourseSection]) -> str:
    if not sections:
        return "未從課程地圖辨識到測驗或作業。\n"
    blocks: list[str] = []
    for section in sections:
        if not section.assignments:
            continue
        blocks.append(f"## {escape_md(section.title)}\n\n")
        blocks.append(course_item_list(section.assignments))
        blocks.append("\n")
    return "\n".join(blocks) or "未從課程地圖辨識到測驗或作業。\n"


def videos_by_section_markdown(sections: list[CourseSection]) -> str:
    if not sections:
        return "未從課程地圖辨識到影片。\n"
    blocks: list[str] = []
    for section in sections:
        if not section.videos:
            continue
        blocks.append(f"## {escape_md(section.title)}\n\n")
        blocks.append(course_item_list(section.videos))
        blocks.append("\n")
    return "\n".join(blocks) or "未從課程地圖辨識到影片。\n"


def line_list(lines: list[str]) -> str:
    if not lines:
        return "- 未從頁面文字中辨識到相關段落\n"
    return "".join(f"- {escape_md(line)}\n" for line in lines)


def escape_md(text: str) -> str:
    return text.replace("\n", " ").strip()


def write_outputs(
    output_path: Path,
    config: dict,
    page_url: str,
    html: str,
    page_text: str,
    markdown_body: str,
    links: list[LinkItem],
    keyword_lines: dict[str, list[str]],
    course_sections: list[CourseSection],
) -> None:
    output_path.mkdir(parents=True, exist_ok=True)
    course_name = config.get("course_name", "ewant-course")
    week_title = infer_week_title(page_text)
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    (output_path / "raw.html").write_text(html, encoding="utf-8")
    (output_path / "page_text.txt").write_text(page_text, encoding="utf-8")
    (output_path / "page.md").write_text(markdown_body, encoding="utf-8")
    course_map = f"""# 課程地圖影片與作業整理

課程名稱：{course_name}
抓取時間：{generated_at}
來源網址：{page_url}

{course_sections_markdown(course_sections)}
"""

    materials = f"""# 講義與教材

課程名稱：{course_name}
抓取時間：{generated_at}
來源網址：{page_url}

## 教材連結

{markdown_link_list(links, "material")}
## 相關頁面文字

{line_list(keyword_lines.get("material", []))}
"""
    assignments = f"""# 作業與測驗

課程名稱：{course_name}
抓取時間：{generated_at}
來源網址：{page_url}

## 依課程地圖分組

{assignments_by_section_markdown(course_sections)}

## 作業或測驗連結

{markdown_link_list(links, "assignment")}
## 相關頁面文字

{line_list(keyword_lines.get("assignment", []))}
"""
    weekly_report = f"""# 本週 ewant 課程資料

課程名稱：{course_name}
週次或最新單元：{week_title}
抓取時間：{generated_at}
來源網址：{page_url}

## 影片清單

### 依課程地圖分組

{videos_by_section_markdown(course_sections)}

### 影片連結

{markdown_link_list(links, "video")}
### 影片相關頁面文字

{line_list(keyword_lines.get("video", []))}
## 講義與教材

### 教材連結

{markdown_link_list(links, "material")}
### 教材相關頁面文字

{line_list(keyword_lines.get("material", []))}
## 作業內容

### 依課程地圖分組

{assignments_by_section_markdown(course_sections)}

### 作業或測驗連結

{markdown_link_list(links, "assignment")}
### 作業相關頁面文字

{line_list(keyword_lines.get("assignment", []))}
## 其他連結

{markdown_link_list(links, "other")}
## 原始頁面文字

```text
{page_text[:12000]}
```
"""
    prompt = f"""請根據以下 ewant 課程資料協助我學習。

你的任務：
1. 整理本週課程摘要
2. 解釋重要觀念
3. 分析影片與講義重點
4. 分析作業題目在問什麼
5. 提供答題方向與大綱
6. 列出需要我自己補充的內容
7. 建立提交前檢查清單

限制：
- 不要替我直接提交作業
- 不要自動填寫測驗
- 不要假設我已經看完影片
- 如果資訊不足，請列出需要我補充的資料
- 如果作業需要個人經驗或觀點，請先問我問題

課程資料如下：

{weekly_report}
"""

    (output_path / "course_map.md").write_text(course_map, encoding="utf-8")
    (output_path / "materials.md").write_text(materials, encoding="utf-8")
    (output_path / "assignments.md").write_text(assignments, encoding="utf-8")
    (output_path / "weekly_report.md").write_text(weekly_report, encoding="utf-8")
    (output_path / "prompt_for_ai.md").write_text(prompt, encoding="utf-8")


def weekly_run(config: dict) -> Path:
    storage = session_path(config)
    if not storage.exists():
        raise RuntimeError("No saved session found. Run: python run_weekly.py --login")
    course_url = configured_course_url(config)
    if not course_url:
        raise RuntimeError("Please edit config.json and set course_url before running --weekly.")

    with sync_playwright() as playwright:
        browser, context = launch_context(playwright, config, use_session=True)
        page = context.new_page()
        print(f"Opening course URL: {course_url}")
        goto_with_wait(page, course_url)
        print(f"Current URL after navigation: {page.url}")
        if "login" in page.url.lower():
            route_to_general_ewant_login(page)
            click_relogin_if_present(page, config)

        if not is_logged_in(page, config):
            print("The saved session is not logged in for this course page.")
            print("Please log in manually in the opened browser window.")
            print("Complete CAPTCHA/MFA if needed. The tool will continue automatically after login is detected.")
            if not wait_for_manual_login(page, config):
                browser.close()
                raise TimeoutError(
                    "Login was not detected before timeout. "
                    "Run --login again and keep the browser open until login completes."
                )
            save_session(context, config)
            goto_with_wait(page, course_url)
            print(f"Current URL after re-login: {page.url}")
            if not is_logged_in(page, config):
                let_user_navigate_to_course(
                    page,
                    course_url,
                    "The page still does not look logged in after re-login.",
                )

        if "login" in page.url.lower():
            let_user_navigate_to_course(
                page,
                course_url,
                "ewant is still showing a login page.",
            )

        if not looks_like_course_page(page.url):
            if not click_target_course_if_present(page, config):
                let_user_navigate_to_course(
                    page,
                    course_url,
                    "The current page does not look like a course page, and the target course link was not found automatically.",
                )
            page = current_active_page(context, page)

        page = enter_course_from_info_page(page)
        ensure_configured_course_page(page, course_url)
        if not click_course_map_if_present(page):
            ensure_configured_course_page(page, course_url)
        elif not is_same_page_url(page.url, course_url) and "/course/view.php" not in page.url.lower():
            ensure_configured_course_page(page, course_url)

        html = page.content()
        page_url = page.url
        page_text = visible_text(page)
        markdown_body = md(html, heading_style="ATX")
        save_session(context, config)
        browser.close()

    _, output_root = ensure_dirs(config)
    course_slug = slugify(config.get("course_name", "ewant-course"))
    week_slug = f"week-{date.today().isoformat()}"
    output_path = output_root / course_slug / week_slug
    links = extract_links(html, page_url, config)
    course_sections = extract_course_sections(html, page_url)
    keyword_lines = extract_keyword_lines(page_text, config)
    write_outputs(output_path, config, page_url, html, page_text, markdown_body, links, keyword_lines, course_sections)
    return output_path


def print_next_steps(output_path: Path) -> None:
    print(f"Output written to: {output_path}")
    print(f"- {output_path / 'course_map.md'}")
    print(f"- {output_path / 'weekly_report.md'}")
    print(f"- {output_path / 'prompt_for_ai.md'}")
    print("Paste prompt_for_ai.md into AI for summary and assignment analysis.")


def main() -> int:
    parser = argparse.ArgumentParser(description="ewant weekly course helper")
    parser.add_argument("--login", action="store_true", help="Open ewant for manual login and save session")
    parser.add_argument("--weekly", action="store_true", help="Fetch configured course and write weekly reports")
    args = parser.parse_args()

    if not args.login and not args.weekly:
        parser.print_help()
        return 2

    config = load_config()
    ensure_dirs(config)

    try:
        if args.login:
            manual_login(config)
        if args.weekly:
            output_path = weekly_run(config)
            print_next_steps(output_path)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
