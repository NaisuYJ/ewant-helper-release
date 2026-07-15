from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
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


MEDIA_PATTERN = re.compile(
    r"(\.mp4|\.m3u8|\.mpd|/hls/|/dash/|playlist|manifest|stream|youtube\.com/embed|youtu\.be/)",
    re.IGNORECASE,
)
VIDEO_LINK_PATTERN = re.compile(r"- \[(?P<title>[^\]]+)\]\((?P<url>https://[^\)]+/mod/ewantvideo/view\.php\?id=\d+)\)")
SECTION_PATTERN = re.compile(r"^##\s+(?P<title>.+?)\s*$")


@dataclass(frozen=True)
class VideoPageSource:
    section: str
    title: str
    page_url: str
    final_url: str
    dom_candidates: list[dict[str, str]]
    network_candidates: list[str]
    html_candidates: list[str]
    youtube_ids: list[str]


def latest_course_map(config: dict) -> Path:
    output_root = ROOT / config.get("output_dir", "data/courses")
    course_name = config.get("course_name", "ewant-course")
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
        video_match = VIDEO_LINK_PATTERN.search(line)
        if not video_match:
            continue
        if week_keyword and week_keyword not in current_section:
            continue
        results.append((current_section, video_match.group("title"), video_match.group("url")))
    return dedupe_video_links(results)


def dedupe_video_links(items: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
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


def unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def extract_youtube_ids(values: list[str]) -> list[str]:
    ids: list[str] = []
    patterns = [
        re.compile(r"youtube\.com/embed/([A-Za-z0-9_-]{6,})"),
        re.compile(r"youtube\.com/watch\?v=([A-Za-z0-9_-]{6,})"),
        re.compile(r"youtu\.be/([A-Za-z0-9_-]{6,})"),
    ]
    for value in values:
        for pattern in patterns:
            match = pattern.search(value)
            if match:
                ids.append(match.group(1))
    return unique(ids)


def inspect_one_video(page, config: dict, section: str, title: str, url: str, wait_ms: int) -> VideoPageSource:
    network_hits: list[str] = []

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

    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    if "login" in page.url.lower():
        click_relogin_if_present(page, config)
        if "login" in page.url.lower():
            print("Login is required in the opened browser.")
            input("Complete login, then press Enter to continue...")
            save_session(page.context, config)
            page.goto(url, wait_until="domcontentloaded", timeout=60000)

    page.wait_for_timeout(wait_ms)

    dom_candidates = page.evaluate(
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
          return out;
        }
        """
    )
    html_candidates = unique(
        re.findall(
            r"https?://[^\"'<>\\\s]+(?:mp4|m3u8|mpd|playlist|manifest|stream|youtube\.com/embed|youtu\.be)[^\"'<>\\\s]*",
            page.content(),
            flags=re.IGNORECASE,
        )
    )
    all_values = [item["value"] for item in dom_candidates] + network_hits + html_candidates
    youtube_ids = extract_youtube_ids(all_values)

    page.remove_listener("request", record_request)
    page.remove_listener("response", record_response)

    return VideoPageSource(
        section=section,
        title=title,
        page_url=url,
        final_url=page.url,
        dom_candidates=dom_candidates,
        network_candidates=unique(network_hits),
        html_candidates=html_candidates,
        youtube_ids=youtube_ids,
    )


def write_outputs(output_dir: Path, course_map: Path, week_keyword: str | None, results: list[VideoPageSource]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    json_path = output_dir / "video_sources.json"
    md_path = output_dir / "video_sources.md"

    json_path.write_text(
        json.dumps([asdict(result) for result in results], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    blocks = [
        "# 影片來源整理",
        "",
        f"產生時間：{generated_at}",
        f"來源 course_map：{course_map}",
        f"週次篩選：{week_keyword or '全部'}",
        "",
    ]
    for index, result in enumerate(results, start=1):
        blocks.extend(
            [
                f"## {index}. {result.title}",
                "",
                f"- ewant 頁面：{result.page_url}",
                f"- 最終網址：{result.final_url}",
            ]
        )
        if result.youtube_ids:
            blocks.append(f"- YouTube ID：{', '.join(result.youtube_ids)}")
            for youtube_id in result.youtube_ids:
                blocks.append(f"- YouTube embed：https://www.youtube.com/embed/{youtube_id}")
                blocks.append(f"- YouTube watch：https://www.youtube.com/watch?v={youtube_id}")
        blocks.append("")
        blocks.append("### DOM 候選來源")
        blocks.append("")
        if result.dom_candidates:
            for item in result.dom_candidates:
                blocks.append(f"- [{item['type']}] {item['label']}: {item['value']}")
        else:
            blocks.append("- 未找到")
        blocks.append("")
        blocks.append("### Network 候選來源")
        blocks.append("")
        if result.network_candidates:
            for url in result.network_candidates:
                blocks.append(f"- {url}")
        else:
            blocks.append("- 未找到")
        blocks.append("")
    md_path.write_text("\n".join(blocks), encoding="utf-8")
    print(f"Wrote: {md_path}")
    print(f"Wrote: {json_path}")


def inspect_week(course_map: Path, week_keyword: str | None, wait_ms: int) -> int:
    config = load_config()
    storage = session_path(config)
    if not storage.exists():
        print("No saved session found. Run run_weekly.py --weekly first.")
        return 1

    video_links = parse_course_map(course_map, week_keyword)
    if not video_links:
        print(f"No video links found in {course_map} for week filter: {week_keyword or '全部'}")
        return 1

    print(f"Found {len(video_links)} video links.")
    results: list[VideoPageSource] = []
    with sync_playwright() as playwright:
        browser, context = launch_context(playwright, config, use_session=True)
        page = context.new_page()
        for section, title, url in video_links:
            print(f"Inspecting: {section} / {title}")
            results.append(inspect_one_video(page, config, section, title, url, wait_ms))
            write_outputs(course_map.parent, course_map, week_keyword, results)
        save_session(context, config)
        browser.close()

    write_outputs(course_map.parent, course_map, week_keyword, results)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect all ewant video pages listed in course_map.md.")
    parser.add_argument("--course-map", type=Path, help="Path to course_map.md. Defaults to latest output.")
    parser.add_argument("--week-keyword", help="Only inspect sections containing this text, e.g. 第一週.")
    parser.add_argument("--wait-ms", type=int, default=2500, help="Milliseconds to wait after each video page loads.")
    args = parser.parse_args()

    config = load_config()
    try:
        course_map = args.course_map or latest_course_map(config)
    except FileNotFoundError as exc:
        print(str(exc))
        print("")
        print("Please generate course_map.md first:")
        print("  cd <your downloaded ewant-helper-release folder>")
        print("  .\\.venv\\Scripts\\python.exe run_weekly.py --weekly")
        print("")
        print("Then run this command again:")
        print("  .\\.venv\\Scripts\\python.exe inspect_week_videos.py --week-keyword \"第一週\" --wait-ms 1200")
        return 1
    return inspect_week(course_map, args.week_keyword, args.wait_ms)


if __name__ == "__main__":
    raise SystemExit(main())
