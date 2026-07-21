from __future__ import annotations

import argparse
import base64
import csv
import json
import math
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from run_weekly import ROOT, configured_course_url, load_config, slugify


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


DEFAULT_QUIZ_AI_MODEL = "gpt-4.1-mini"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_AI_API_TYPE = "openai_responses"
SUPPORTED_AI_API_TYPES = {"openai_responses", "openai_chat", "gemini"}
TOKEN_RE = __import__("re").compile(r"[\w\u4e00-\u9fff]+", __import__("re").UNICODE)
SENTENCE_SPLIT_RE = __import__("re").compile(r"(?<=[。！？!?；;])\s*|\n+")
NEGATIVE_HINTS = ("不是", "錯誤", "不正確", "不屬於", "除外", "不包括", "incorrect", "not ")
STOPWORDS = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "of",
    "to",
    "in",
    "is",
    "are",
    "was",
    "were",
    "what",
    "which",
    "who",
    "when",
    "where",
    "why",
    "how",
    "請問",
    "下列",
    "何者",
    "哪一個",
    "關於",
    "正確",
    "錯誤",
    "不是",
}


@dataclass(frozen=True)
class Question:
    id: str
    text: str
    options: list[str] = field(default_factory=list)
    qtype: str = "auto"
    image_paths: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Evidence:
    text: str
    score: float
    index: int


@dataclass(frozen=True)
class Answer:
    question: Question
    answer: str
    confidence: float
    evidence: list[Evidence]
    rationale: str


@dataclass(frozen=True)
class AiSolverConfig:
    api_key: str
    model: str = DEFAULT_QUIZ_AI_MODEL
    base_url: str = DEFAULT_OPENAI_BASE_URL
    api_type: str = DEFAULT_AI_API_TYPE
    evidence_count: int = 5


def looks_like_local_path(value: str) -> bool:
    text = str(value or "").strip().strip('"').strip("'")
    if not text:
        return False
    if re.match(r"^[A-Za-z]:[\\/]", text):
        return True
    if text.startswith(("/", "\\")):
        return True
    return "\\" in text or ("/" in text and not text.startswith(("http://", "https://")))


def validate_api_key(value: str, provider: str = "AI") -> str:
    api_key = str(value or "").strip()
    if looks_like_local_path(api_key):
        raise ValueError(f"{provider} API key looks like a local file path. Please replace AI_API_KEY in .env with a real API key.")
    return api_key


def latest_week_dir(config: dict) -> Path:
    course = slugify(config.get("course_name", "ewant-course"))
    root = ROOT / config.get("output_dir", "data/courses") / course
    candidates = sorted(root.glob("week-*"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not candidates:
        raise FileNotFoundError("No week output folder found. Run run_weekly.py --weekly first.")
    return candidates[0]


def run_step(command: list[str]) -> None:
    print("")
    print("Running:")
    print(" ".join(command))
    started = time.perf_counter()
    try:
        subprocess.run(command, cwd=ROOT, check=True)
    except subprocess.CalledProcessError as exc:
        elapsed = time.perf_counter() - started
        print("")
        print(f"Step elapsed: {format_duration(elapsed)}")
        print(f"Step failed with exit code {exc.returncode}:")
        print(" ".join(command))
        raise SystemExit(exc.returncode) from exc
    elapsed = time.perf_counter() - started
    print(f"Step elapsed: {format_duration(elapsed)}")


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def script_command(script_name: str, *args: str) -> list[str]:
    if getattr(sys, "frozen", False):
        runner = ROOT / "ewant-helper-runner.exe"
        executable = runner if runner.exists() else Path(sys.executable)
        return [str(executable), "--tool", Path(script_name).stem, *args]
    return [sys.executable, script_name, *args]


def safe_slug(value: str) -> str:
    return slugify(value).strip("-") or "item"


PRESERVED_CONTENT_PATTERNS = (
    "quiz_answers.md",
    "quiz_answers.json",
    "quiz_answers_only_*.md",
    "quiz_answers_only_*.json",
    "quiz_answers_compare.md",
    "quiz_answers_compare.json",
    "quiz_answers_index.md",
    "quiz_answers_compare_index.md",
    "apply_quiz_answers_log.md",
    "apply_quiz_answers_log.json",
)


def collect_preserved_content_files(content_root: Path) -> dict[Path, str]:
    if not content_root.exists():
        return {}
    preserved: dict[Path, str] = {}
    for pattern in PRESERVED_CONTENT_PATTERNS:
        for path in content_root.rglob(pattern):
            if path.is_file():
                preserved[path.relative_to(content_root)] = path.read_text(encoding="utf-8")
    return preserved


def restore_preserved_content_files(content_root: Path, preserved: dict[Path, str]) -> None:
    for relative_path, text in preserved.items():
        target = content_root / relative_path
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def organize_outputs(week_dir: Path, transcripts_dir: Path, week_keyword: str) -> Path:
    video_sources_path = week_dir / "video_sources.json"
    if not video_sources_path.exists():
        raise FileNotFoundError(f"Missing video sources: {video_sources_path}")

    section_by_url = load_section_map(week_dir / "course_map.md", week_keyword)
    content_root = week_dir / "content" / safe_slug(week_keyword)
    preserved_files = collect_preserved_content_files(content_root)
    if content_root.exists():
        shutil.rmtree(content_root)
    content_root.mkdir(parents=True, exist_ok=True)

    video_sources = json.loads(video_sources_path.read_text(encoding="utf-8"))
    index_lines = [
        f"# {week_keyword} 課程內容索引",
        "",
        f"來源週次資料夾：{week_dir}",
        "",
    ]

    for idx, item in enumerate(video_sources, start=1):
        section = item.get("section") or section_by_url.get(item.get("page_url", "")) or "未分類單元"
        item["section"] = section
        title = item.get("title") or f"video-{idx:02d}"
        youtube_ids = item.get("youtube_ids") or []
        video_id = youtube_ids[0] if youtube_ids else f"no-youtube-{idx:02d}"

        section_dir = content_root / safe_slug(section)
        video_dir = section_dir / f"{idx:02d}-{safe_slug(title)}-{video_id}"
        video_dir.mkdir(parents=True, exist_ok=True)

        (video_dir / "video_source.json").write_text(
            json.dumps(item, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        write_video_source_md(video_dir / "video_source.md", item)

        transcript_source = transcripts_dir / f"{safe_slug(title)}-{video_id}"
        if transcript_source.exists():
            copy_if_exists(transcript_source / "transcript.md", video_dir / "transcript.md")
            copy_if_exists(transcript_source / "transcript.json", video_dir / "transcript.json")
            copy_if_exists(transcript_source / "audio.m4a", video_dir / "audio.m4a")
            chunks = transcript_source / "chunks"
            if chunks.exists():
                target_chunks = video_dir / "chunks"
                if target_chunks.exists():
                    shutil.rmtree(target_chunks)
                shutil.copytree(chunks, target_chunks)

        rel = video_dir.relative_to(week_dir).as_posix()
        index_lines.append(f"- [{section} / {title}]({rel}/transcript.md)")

    (content_root / "index.md").write_text("\n".join(index_lines), encoding="utf-8")
    organize_quiz_outputs(week_dir, content_root, week_keyword)
    restore_preserved_content_files(content_root, preserved_files)
    return content_root


def organize_quiz_outputs(week_dir: Path, content_root: Path, week_keyword: str) -> None:
    quiz_path = week_dir / "quiz_overviews.json"
    if not quiz_path.exists():
        return
    quiz_items = json.loads(quiz_path.read_text(encoding="utf-8"))
    quiz_index_lines = [
        f"# {week_keyword} 測驗與作業首頁索引",
        "",
        "注意：這裡只整理測驗首頁已可見內容，沒有開始或繼續作答。",
        "",
    ]
    for idx, item in enumerate(quiz_items, start=1):
        section = item.get("section") or "未分類單元"
        title = item.get("title") or f"quiz-{idx:02d}"
        section_dir = content_root / safe_slug(section)
        quiz_dir = section_dir / "quizzes" / f"{idx:02d}-{safe_slug(title)}"
        quiz_dir.mkdir(parents=True, exist_ok=True)
        (quiz_dir / "quiz_overview.json").write_text(
            json.dumps(item, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        write_quiz_overview_md(quiz_dir / "quiz_overview.md", item)
        rel = quiz_dir.relative_to(content_root).as_posix()
        quiz_index_lines.append(f"- [{section} / {title}]({rel}/quiz_overview.md)")
    (content_root / "quiz_index.md").write_text("\n".join(quiz_index_lines), encoding="utf-8")
    organize_quiz_navigation_outputs(week_dir, content_root, week_keyword)


def organize_quiz_navigation_outputs(week_dir: Path, content_root: Path, week_keyword: str) -> None:
    qa_path = week_dir / "quiz_navigation_qa.json"
    if not qa_path.exists():
        return
    qa_items = json.loads(qa_path.read_text(encoding="utf-8"))
    qa_index_lines = [
        f"# {week_keyword} 測驗導覽 QA 索引",
        "",
        "這裡整理點擊測驗導覽按鈕後的跳轉結果。",
        "",
    ]
    for idx, item in enumerate(qa_items, start=1):
        section = item.get("section") or "未分類單元"
        title = item.get("title") or f"quiz-navigation-{idx:02d}"
        section_dir = content_root / safe_slug(section)
        qa_dir = section_dir / "quiz_navigation_qa" / f"{idx:02d}-{safe_slug(title)}"
        qa_dir.mkdir(parents=True, exist_ok=True)
        item = dict(item)
        copy_quiz_image_assets(item, qa_dir)
        (qa_dir / "quiz_navigation_qa.json").write_text(
            json.dumps(item, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        write_quiz_navigation_md(qa_dir / "quiz_navigation_qa.md", item)
        rel = qa_dir.relative_to(content_root).as_posix()
        qa_index_lines.append(f"- [{section} / {title}]({rel}/quiz_navigation_qa.md)")
    (content_root / "quiz_navigation_qa_index.md").write_text("\n".join(qa_index_lines), encoding="utf-8")


def copy_quiz_image_assets(item: dict, qa_dir: Path) -> None:
    assets = item.get("image_assets") or []
    if not isinstance(assets, list):
        return
    images_dir = qa_dir / "images"
    copied_assets: list[dict] = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        copied = dict(asset)
        source_path = Path(str(asset.get("path") or ""))
        if source_path.exists() and source_path.is_file():
            images_dir.mkdir(parents=True, exist_ok=True)
            target = images_dir / source_path.name
            shutil.copy2(source_path, target)
            copied["path"] = str(target)
            copied["relative_path"] = target.relative_to(qa_dir).as_posix()
        copied_assets.append(copied)
    item["image_assets"] = copied_assets


def write_quiz_overview_md(path: Path, item: dict) -> None:
    lines = [
        f"# {item.get('title', '測驗或作業')}",
        "",
        f"- 單元：{item.get('section', '未分類')}",
        f"- 測驗首頁：{item.get('url', '')}",
        f"- 最終網址：{item.get('final_url', '')}",
        f"- 頁面標題：{item.get('visible_title', '')}",
        f"- 頁面按鈕：{', '.join(item.get('buttons') or []) or '未辨識'}",
        f"- 不會自動點擊的作答按鈕：{', '.join(item.get('blocked_attempt_buttons') or []) or '未偵測到'}",
        "",
        "## 可見頁面文字",
        "",
        "```text",
        item.get("overview_text", ""),
        "```",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_quiz_navigation_md(path: Path, item: dict) -> None:
    lines = [
        f"# {item.get('title', '測驗導覽 QA')}",
        "",
        f"- 單元：{item.get('section', '未分類')}",
        f"- 測驗首頁：{item.get('quiz_url', '')}",
        f"- 點擊前 URL：{item.get('before_url', '')}",
        f"- 點擊後 URL：{item.get('after_url', '')}",
        f"- 點擊按鈕：{item.get('clicked_label') or '未點擊'}",
        f"- 是否疑似題目頁：{item.get('suspected_question_page')}",
        f"- 點擊前標題：{item.get('before_title', '')}",
        f"- 點擊後標題：{item.get('after_title', '')}",
        "",
        "## 點擊後可見文字",
        "",
        "```text",
        item.get("after_text", ""),
        "```",
    ]
    if item.get("image_assets"):
        lines.extend(["", "## 題目圖片與截圖", ""])
        for asset in item.get("image_assets") or []:
            if not isinstance(asset, dict):
                continue
            if asset.get("kind") == "question_screenshot":
                lines.append(f"- 題目截圖：{asset.get('relative_path') or asset.get('path')}")
            else:
                detail = asset.get("alt") or asset.get("title") or asset.get("src") or "(未命名圖片)"
                lines.append(f"- 圖片：{detail} / {asset.get('src', '')}")
    path.write_text("\n".join(lines), encoding="utf-8")


def load_section_map(course_map: Path, week_keyword: str) -> dict[str, str]:
    if not course_map.exists():
        return {}
    section_by_url: dict[str, str] = {}
    current_section = ""
    for line in course_map.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            current_section = line.removeprefix("## ").strip()
            continue
        if week_keyword not in current_section:
            continue
        for url in re_find_video_urls(line):
            section_by_url[url] = current_section
    return section_by_url


def re_find_video_urls(line: str) -> list[str]:
    import re

    return re.findall(r"https://[^\)\]\s]+/mod/ewantvideo/view\.php\?id=\d+", line)


def write_video_source_md(path: Path, item: dict) -> None:
    lines = [
        f"# {item.get('title', '影片')}",
        "",
        f"- 單元：{item.get('section', '未分類')}",
        f"- ewant 頁面：{item.get('page_url', '')}",
        f"- 最終網址：{item.get('final_url', '')}",
    ]
    youtube_ids = item.get("youtube_ids") or []
    for youtube_id in youtube_ids:
        lines.append(f"- YouTube watch：https://www.youtube.com/watch?v={youtube_id}")
        lines.append(f"- YouTube embed：https://www.youtube.com/embed/{youtube_id}")
    path.write_text("\n".join(lines), encoding="utf-8")


def copy_if_exists(source: Path, target: Path) -> None:
    if source.exists():
        shutil.copy2(source, target)


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = clean_env_value(value.strip())
        if key and key not in os.environ:
            os.environ[key] = value


def clean_env_value(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def read_text(path: Path) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp950"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def normalize_text(text: str) -> str:
    import re

    text = text.replace("\ufeff", "")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def load_transcript_text(path: Path) -> str:
    text = read_text(path)
    if path.suffix.lower() != ".json":
        return text
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        return text
    if not isinstance(raw, dict):
        return text
    parts = []
    for key in ("title", "url", "text"):
        value = raw.get(key)
        if value:
            parts.append(str(value))
    return "\n\n".join(parts) if parts else text


def load_quiz_questions(path: Path) -> list[Question]:
    suffix = path.suffix.lower()
    if suffix == ".json":
        return load_json_questions(path)
    if suffix == ".csv":
        return load_csv_questions(path)
    if suffix in {".txt", ".md"}:
        return load_text_questions(path)
    raise ValueError(f"Unsupported question file format: {path.suffix}")


def load_json_questions(path: Path) -> list[Question]:
    raw = json.loads(read_text(path))
    if isinstance(raw, dict) and ("after_text" in raw or "overview_text" in raw):
        return load_ewant_quiz_questions(raw)
    if isinstance(raw, dict):
        raw = raw.get("questions", [])
    if not isinstance(raw, list):
        raise ValueError("JSON questions must be a list or an object with a 'questions' list.")
    questions: list[Question] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Question #{index} must be an object.")
        text = normalize_text(str(item.get("question") or item.get("text") or ""))
        options = item.get("options") or []
        if isinstance(options, dict):
            options = [f"{key}. {value}" for key, value in options.items()]
        if not text:
            raise ValueError(f"Question #{index} has no text.")
        questions.append(
            Question(
                id=str(item.get("id") or index),
                text=text,
                options=[normalize_text(str(option)) for option in options if normalize_text(str(option))],
                qtype=str(item.get("type") or "auto"),
                image_paths=[str(path) for path in item.get("image_paths") or []],
            )
        )
    return questions


def load_ewant_quiz_questions(raw: dict[str, Any]) -> list[Question]:
    import re

    text = str(raw.get("after_text") or raw.get("overview_text") or "")
    lines = [line.strip() for line in text.replace("\r", "\n").split("\n") if line.strip()]
    questions: list[Question] = []
    index = 0
    while index < len(lines):
        if lines[index] != "試題文字":
            index += 1
            continue
        qtext = lines[index + 1] if index + 1 < len(lines) else ""
        qid = str(len(questions) + 1)
        options: list[str] = []
        index += 2
        if index < len(lines):
            match = re.match(r"^試題\s*(\d+)$", lines[index])
            if match:
                qid = match.group(1)
                index += 1
        if index < len(lines) and "選" in lines[index]:
            index += 1
        while index < len(lines):
            line = lines[index]
            if line in {"清除我的選擇", "試題文字", "試題"}:
                break
            if re.fullmatch(r"[a-eA-E][\.\)、)]?", line) and index + 1 < len(lines):
                label = line[0].upper()
                option_text = lines[index + 1]
                options.append(f"{label}. {option_text}")
                index += 2
                continue
            index += 1
        if qtext:
            image_context, image_paths = quiz_image_context(raw, qid)
            question_text = normalize_text("\n".join(part for part in [qtext, image_context] if part))
            questions.append(
                Question(
                    id=qid,
                    text=question_text,
                    options=[normalize_text(option) for option in options],
                    image_paths=image_paths,
                )
            )
    if not questions:
        raise ValueError("Could not extract questions from ewant quiz JSON after_text/overview_text.")
    return questions


def quiz_image_context(raw: dict[str, Any], qid: str) -> tuple[str, list[str]]:
    assets = raw.get("image_assets") or []
    if not isinstance(assets, list):
        return "", []
    lines: list[str] = []
    image_paths: list[str] = []
    question_number = None
    try:
        question_number = int(qid)
    except ValueError:
        pass
    expected_filename = f"question_{question_number:02d}.png" if question_number is not None else ""

    for asset in assets:
        if not isinstance(asset, dict):
            continue
        kind = str(asset.get("kind") or "")
        if kind == "question_screenshot":
            filename = str(asset.get("filename") or Path(str(asset.get("path") or "")).name)
            if expected_filename and filename != expected_filename:
                continue
            path = asset.get("relative_path") or asset.get("path") or filename
            lines.append(f"[題目圖片截圖：{path}]")
            if asset.get("path"):
                image_paths.append(str(asset["path"]))
            continue
        if kind == "inline_image":
            detail = asset.get("alt") or asset.get("title") or asset.get("src")
            if detail:
                lines.append(f"[題目內含圖片：{detail}]")
    if not lines:
        return "", image_paths
    return "圖片資訊：\n" + "\n".join(lines), image_paths


def load_csv_questions(path: Path) -> list[Question]:
    rows = list(csv.DictReader(read_text(path).splitlines()))
    questions: list[Question] = []
    for index, row in enumerate(rows, start=1):
        qtext = normalize_text(row.get("question") or row.get("text") or "")
        if not qtext:
            raise ValueError(f"CSV row #{index} has no question/text column.")
        options = []
        if row.get("options"):
            options = [item.strip() for item in __import__("re").split(r"\s*\|\s*", row["options"]) if item.strip()]
        else:
            for key in ("A", "B", "C", "D", "E", "option_a", "option_b", "option_c", "option_d", "option_e"):
                if row.get(key):
                    options.append(row[key].strip())
        questions.append(Question(id=row.get("id") or str(index), text=qtext, options=options, qtype=row.get("type") or "auto"))
    return questions


def load_text_questions(path: Path) -> list[Question]:
    import re

    lines = [line.rstrip() for line in read_text(path).splitlines()]
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if line.strip():
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    questions: list[Question] = []
    option_re = re.compile(r"^\s*(?:[-*]\s*)?([A-Ea-e]|[1-5])[\.\)、)]\s*(.+)$")
    for index, block in enumerate(blocks, start=1):
        qtext_parts: list[str] = []
        options: list[str] = []
        for line in block:
            match = option_re.match(line)
            if match:
                options.append(f"{match.group(1).upper()}. {match.group(2).strip()}")
            else:
                cleaned = re.sub(r"^\s*(?:\d+[\.\)、)]|[-*])\s*", "", line).strip()
                if cleaned:
                    qtext_parts.append(cleaned)
        qtext = normalize_text(" ".join(qtext_parts))
        if qtext:
            questions.append(Question(id=str(index), text=qtext, options=options))
    return questions


def tokenize(text: str) -> list[str]:
    tokens = [token.lower() for token in TOKEN_RE.findall(text)]
    return [token for token in tokens if token not in STOPWORDS and len(token) > 1]


def chunk_transcript(text: str, max_chars: int = 900, overlap_chars: int = 120) -> list[str]:
    text = normalize_text(text)
    if not text:
        return []
    parts = [part.strip() for part in SENTENCE_SPLIT_RE.split(text) if part.strip()]
    chunks: list[str] = []
    current = ""
    for part in parts:
        if not current:
            current = part
        elif len(current) + len(part) + 1 <= max_chars:
            current = f"{current} {part}"
        else:
            chunks.append(current)
            tail = current[-overlap_chars:].strip() if overlap_chars > 0 else ""
            current = f"{tail} {part}".strip() if tail else part
    if current:
        chunks.append(current)
    return chunks


def cosine_similarity(left: list[str], right: list[str]) -> float:
    if not left or not right:
        return 0.0
    left_counts = Counter(left)
    right_counts = Counter(right)
    common = set(left_counts) & set(right_counts)
    numerator = sum(left_counts[token] * right_counts[token] for token in common)
    left_norm = math.sqrt(sum(value * value for value in left_counts.values()))
    right_norm = math.sqrt(sum(value * value for value in right_counts.values()))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return numerator / (left_norm * right_norm)


class TranscriptSolver:
    def __init__(self, transcript: str, max_chunk_chars: int = 900) -> None:
        self.chunks = chunk_transcript(transcript, max_chars=max_chunk_chars)
        self.chunk_tokens = [tokenize(chunk) for chunk in self.chunks]

    def answer_all(self, questions: list[Question], evidence_count: int = 3) -> list[Answer]:
        return [self.answer(question, evidence_count=evidence_count) for question in questions]

    def answer(self, question: Question, evidence_count: int = 3) -> Answer:
        evidence = self.retrieve(question, evidence_count=evidence_count)
        if question.options:
            return self.answer_choice(question, evidence)
        return self.answer_freeform(question, evidence)

    def retrieve(self, question: Question, evidence_count: int = 3) -> list[Evidence]:
        query = " ".join([question.text, *question.options])
        query_tokens = tokenize(query)
        scored = [
            Evidence(text=self.chunks[index], score=cosine_similarity(query_tokens, tokens), index=index)
            for index, tokens in enumerate(self.chunk_tokens)
        ]
        scored.sort(key=lambda item: item.score, reverse=True)
        return [item for item in scored[:evidence_count] if item.score > 0]

    def answer_choice(self, question: Question, evidence: list[Evidence]) -> Answer:
        evidence_text = " ".join(item.text for item in evidence)
        question_tokens = tokenize(question.text)
        is_negative = any(hint in question.text.lower() for hint in NEGATIVE_HINTS)
        option_scores: list[tuple[str, float]] = []
        for option in question.options:
            cleaned_option = strip_option_label(option)
            option_context_score = score_option(question.text, cleaned_option, evidence_text)
            exact_bonus = 0.25 if cleaned_option and cleaned_option in evidence_text else 0.0
            question_echo_penalty = 0.1 * cosine_similarity(tokenize(cleaned_option), question_tokens)
            score = option_context_score + exact_bonus - question_echo_penalty
            option_scores.append((option, score))
        if is_negative:
            selected, selected_score = min(option_scores, key=lambda item: item[1])
            rationale = "Negative question detected; selected the option least supported by transcript evidence."
            confidence = confidence_from_scores([score for _, score in option_scores], reverse=True)
        else:
            selected, selected_score = max(option_scores, key=lambda item: item[1])
            rationale = "Selected the option most supported by transcript evidence."
            confidence = confidence_from_scores([score for _, score in option_scores])
        if selected_score <= 0 and evidence:
            confidence = min(confidence, 0.35)
            rationale += " Direct overlap between the selected option and evidence is weak; review manually."
        if not evidence:
            confidence = 0.0
            rationale = "No relevant transcript evidence was found; answer is not reliable."
        return Answer(question=question, answer=selected, confidence=confidence, evidence=evidence, rationale=rationale)

    def answer_freeform(self, question: Question, evidence: list[Evidence]) -> Answer:
        if not evidence:
            return Answer(
                question=question,
                answer="No reliable answer found in the transcript; review manually.",
                confidence=0.0,
                evidence=[],
                rationale="No transcript chunk matched the question.",
            )
        best = evidence[0].text
        sentence = best_sentence(question.text, best) or best
        return Answer(
            question=question,
            answer=trim_answer(sentence, max_chars=220),
            confidence=min(0.95, max(0.2, evidence[0].score)),
            evidence=evidence,
            rationale="Extracted the most relevant sentence from transcript evidence.",
        )


def strip_option_label(option: str) -> str:
    return __import__("re").sub(r"^\s*(?:[A-Ea-e]|[1-5])[\.\)、)]\s*", "", option).strip()


def score_option(question: str, option: str, evidence_text: str) -> float:
    query_tokens = tokenize(f"{question} {option}")
    whole_context_score = cosine_similarity(tokenize(option), tokenize(evidence_text))
    sentence_score = 0.0
    for sentence in [normalize_text(item) for item in SENTENCE_SPLIT_RE.split(evidence_text) if normalize_text(item)]:
        score = cosine_similarity(query_tokens, tokenize(sentence))
        if option and option in sentence:
            score += 0.35
        sentence_score = max(sentence_score, score)
    return max(sentence_score, whole_context_score)


def confidence_from_scores(scores: list[float], reverse: bool = False) -> float:
    if not scores:
        return 0.0
    ordered = sorted(scores, reverse=not reverse)
    best = ordered[0]
    second = ordered[1] if len(ordered) > 1 else 0.0
    return min(0.95, max(0.2, 0.45 + abs(best - second)))


def best_sentence(question: str, text: str) -> str:
    candidates = [normalize_text(item) for item in SENTENCE_SPLIT_RE.split(text) if normalize_text(item)]
    if not candidates:
        return normalize_text(text)
    question_tokens = tokenize(question)
    return max(candidates, key=lambda item: cosine_similarity(question_tokens, tokenize(item)))


def trim_answer(text: str, max_chars: int) -> str:
    text = normalize_text(text)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "..."


class AiTranscriptSolver:
    def __init__(self, transcript: str, config: AiSolverConfig, max_chunk_chars: int = 1200) -> None:
        self.retriever = TranscriptSolver(transcript, max_chunk_chars=max_chunk_chars)
        self.config = config

    def answer_all(self, questions: list[Question]) -> list[Answer]:
        return [self.answer(question) for question in questions]

    def answer(self, question: Question) -> Answer:
        evidence = self.retriever.retrieve(question, evidence_count=self.config.evidence_count)
        result = call_ai_api(self.config, question, evidence)
        return answer_from_ai_result(question, evidence, result)


def config_from_env(model: str | None = None, evidence_count: int = 5) -> AiSolverConfig:
    load_dotenv(ROOT / ".env")
    api_type = normalize_ai_api_type(os.environ.get("AI_API_TYPE", DEFAULT_AI_API_TYPE))
    api_key = (os.environ.get("AI_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
    if api_type == "gemini":
        api_key = (os.environ.get("GEMINI_API_KEY") or "").strip() or api_key
    if not api_key:
        raise ValueError("AI API Key is not set. Put AI_API_KEY in ewant-helper\\.env. For Gemini, GEMINI_API_KEY is also supported.")
    api_key = validate_api_key(api_key)
    default_base_url = DEFAULT_GEMINI_BASE_URL if api_type == "gemini" else DEFAULT_OPENAI_BASE_URL
    return AiSolverConfig(
        api_key=api_key,
        model=model or os.environ.get("OPENAI_MODEL", DEFAULT_QUIZ_AI_MODEL),
        base_url=os.environ.get("OPENAI_BASE_URL", default_base_url).rstrip("/"),
        api_type=api_type,
        evidence_count=evidence_count,
    )


def normalize_ai_api_type(value: str) -> str:
    api_type = (value or DEFAULT_AI_API_TYPE).strip().lower().replace("-", "_")
    aliases = {
        "responses": "openai_responses",
        "response": "openai_responses",
        "chat": "openai_chat",
        "chat_completions": "openai_chat",
        "openai_chat_completions": "openai_chat",
        "google": "gemini",
        "google_ai": "gemini",
        "google_gemini": "gemini",
    }
    api_type = aliases.get(api_type, api_type)
    if api_type not in SUPPORTED_AI_API_TYPES:
        raise ValueError(f"Unsupported AI_API_TYPE: {value}. Use openai_responses, openai_chat, or gemini.")
    return api_type


def build_ai_prompt_parts(question: Question, evidence: list[Evidence]) -> tuple[str, str, list[str]]:
    evidence_text = "\n\n".join(
        f"[Evidence {index + 1}, score={item.score:.3f}]\n{item.text}"
        for index, item in enumerate(evidence)
    )
    options_text = "\n".join(question.options) if question.options else "(no options)"
    instructions = (
        "You answer course quiz questions using transcript evidence. Return only valid JSON. "
        "For multiple-choice questions, answer with the exact option label and text, for example 'A. ...'. "
        "If the question asks for an exception, not included, incorrect, or negative choice, choose the option that best matches that wording. "
        "Use transcript evidence first. If evidence is weak but the answer is clear from the options, answer and lower confidence. "
        "If the question includes images, inspect the attached images and use them together with the question text. "
        "Do not invent citations; cite only provided evidence numbers."
    )
    user_input = {
        "question_id": question.id,
        "question": question.text,
        "options": options_text,
        "transcript_evidence": evidence_text or "(no relevant evidence found)",
        "required_json_schema": {
            "answer": "exact answer string",
            "confidence": "number from 0 to 1",
            "rationale": "short Traditional Chinese explanation",
            "evidence_numbers": "array of evidence numbers used",
        },
    }
    user_text = json.dumps(user_input, ensure_ascii=False)
    image_urls: list[str] = []
    for image_path in question.image_paths[:4]:
        data_url = image_to_data_url(Path(image_path))
        if data_url:
            image_urls.append(data_url)
    return instructions, user_text, image_urls


def build_ai_payload(model: str, question: Question, evidence: list[Evidence]) -> dict[str, Any]:
    instructions, user_text, image_urls = build_ai_prompt_parts(question, evidence)
    user_content: str | list[dict[str, Any]] = user_text
    for data_url in image_urls:
        if isinstance(user_content, str):
            user_content = [{"type": "input_text", "text": user_text}]
        user_content.append({"type": "input_image", "image_url": data_url})
    return {
        "model": model,
        "input": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": user_content},
        ],
    }


def image_to_data_url(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    mime_type = mimetypes.guess_type(path.name)[0] or "image/png"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime_type};base64,{data}"


def call_ai_api(config: AiSolverConfig, question: Question, evidence: list[Evidence]) -> dict[str, Any]:
    if config.api_type == "openai_responses":
        return call_openai_responses_api(config, build_ai_payload(config.model, question, evidence))
    if config.api_type == "openai_chat":
        return call_openai_chat_api(config, build_openai_chat_payload(config.model, question, evidence))
    if config.api_type == "gemini":
        return call_gemini_api(config, build_gemini_payload(question, evidence))
    raise RuntimeError(f"Unsupported AI API type: {config.api_type}")


def build_openai_chat_payload(model: str, question: Question, evidence: list[Evidence]) -> dict[str, Any]:
    instructions, user_text, image_urls = build_ai_prompt_parts(question, evidence)
    user_content: str | list[dict[str, Any]] = user_text
    for data_url in image_urls:
        if isinstance(user_content, str):
            user_content = [{"type": "text", "text": user_text}]
        user_content.append({"type": "image_url", "image_url": {"url": data_url}})
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": user_content},
        ],
        "stream": False,
    }


def build_gemini_payload(question: Question, evidence: list[Evidence]) -> dict[str, Any]:
    instructions, user_text, image_urls = build_ai_prompt_parts(question, evidence)
    parts: list[dict[str, Any]] = [{"text": user_text}]
    for data_url in image_urls:
        image_part = data_url_to_gemini_part(data_url)
        if image_part:
            parts.append(image_part)
    return {
        "system_instruction": {"parts": [{"text": instructions}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "responseMimeType": "application/json",
        },
    }


def data_url_to_gemini_part(data_url: str) -> dict[str, Any] | None:
    if not data_url.startswith("data:") or ";base64," not in data_url:
        return None
    header, data = data_url.split(",", 1)
    mime_type = header.removeprefix("data:").split(";", 1)[0] or "image/png"
    return {"inline_data": {"mime_type": mime_type, "data": data}}


def call_openai_responses_api(config: AiSolverConfig, payload: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{config.base_url}/responses",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {config.api_key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            response_json = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"OpenAI API request failed: HTTP {error.code}: {detail}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"OpenAI API request failed: {error}") from error
    output_text = extract_json_text(extract_output_text(response_json))
    try:
        return json.loads(output_text)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"OpenAI response was not valid JSON: {output_text}") from error


def call_openai_chat_api(config: AiSolverConfig, payload: dict[str, Any]) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{config.base_url}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Authorization": f"Bearer {config.api_key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=90) as response:
            response_json = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"OpenAI-compatible chat request failed: HTTP {error.code}: {detail}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"OpenAI-compatible chat request failed: {error}") from error
    output_text = extract_json_text(extract_chat_output_text(response_json))
    try:
        return json.loads(output_text)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"OpenAI-compatible chat response was not valid JSON: {output_text}") from error


def call_gemini_api(config: AiSolverConfig, payload: dict[str, Any]) -> dict[str, Any]:
    model = urllib.parse.quote(config.model, safe="")
    url = f"{config.base_url}/models/{model}:generateContent?key={urllib.parse.quote(config.api_key, safe='')}"
    response_json: dict[str, Any] | None = None
    max_attempts = 5
    for attempt in range(1, max_attempts + 1):
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                response_json = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            if error.code == 429 and attempt < max_attempts:
                retry_seconds = gemini_retry_delay_seconds(detail)
                print(
                    f"Gemini API quota/rate limit reached. Waiting {retry_seconds}s before retry "
                    f"{attempt + 1}/{max_attempts}..."
                )
                time.sleep(retry_seconds)
                continue
            raise RuntimeError(f"Gemini API request failed: HTTP {error.code}: {detail}") from error
        except urllib.error.URLError as error:
            raise RuntimeError(f"Gemini API request failed: {error}") from error
    if response_json is None:
        raise RuntimeError("Gemini API request failed: no response")
    output_text = extract_json_text(extract_gemini_output_text(response_json))
    try:
        return json.loads(output_text)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Gemini response was not valid JSON: {output_text}") from error


def gemini_retry_delay_seconds(detail: str) -> int:
    try:
        raw = json.loads(detail)
        for item in raw.get("error", {}).get("details", []):
            retry_delay = item.get("retryDelay") if isinstance(item, dict) else None
            if isinstance(retry_delay, str):
                match = re.match(r"^(\d+(?:\.\d+)?)s$", retry_delay.strip())
                if match:
                    return max(1, min(300, math.ceil(float(match.group(1))) + 2))
    except Exception:
        pass
    match = re.search(r"retry in\s+(\d+(?:\.\d+)?)s", detail, flags=re.IGNORECASE)
    if match:
        return max(1, min(300, math.ceil(float(match.group(1))) + 2))
    return 45


def extract_output_text(response_json: dict[str, Any]) -> str:
    if isinstance(response_json.get("output_text"), str):
        return response_json["output_text"]
    parts: list[str] = []
    for item in response_json.get("output", []):
        for content in item.get("content", []):
            if content.get("type") in {"output_text", "text"} and isinstance(content.get("text"), str):
                parts.append(content["text"])
    if not parts:
        raise RuntimeError(f"OpenAI response did not contain output text: {response_json}")
    return "\n".join(parts).strip()


def extract_chat_output_text(response_json: dict[str, Any]) -> str:
    choices = response_json.get("choices")
    if not isinstance(choices, list) or not choices:
        raise RuntimeError(f"OpenAI-compatible chat response did not contain choices: {response_json}")
    message = choices[0].get("message", {})
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [item.get("text", "") for item in content if isinstance(item, dict)]
        text = "\n".join(part for part in parts if part).strip()
        if text:
            return text
    raise RuntimeError(f"OpenAI-compatible chat response did not contain message content: {response_json}")


def extract_gemini_output_text(response_json: dict[str, Any]) -> str:
    candidates = response_json.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise RuntimeError(f"Gemini response did not contain candidates: {response_json}")
    content = candidates[0].get("content", {})
    parts = content.get("parts", [])
    if not isinstance(parts, list):
        raise RuntimeError(f"Gemini response did not contain content parts: {response_json}")
    text_parts = [part.get("text", "") for part in parts if isinstance(part, dict) and isinstance(part.get("text"), str)]
    text = "\n".join(part for part in text_parts if part).strip()
    if not text:
        raise RuntimeError(f"Gemini response did not contain text: {response_json}")
    return text


def extract_json_text(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped, flags=re.IGNORECASE)
        stripped = re.sub(r"\s*```$", "", stripped)
    if stripped.startswith("{") and stripped.endswith("}"):
        return stripped
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end != -1 and end > start:
        return stripped[start : end + 1]
    return stripped


def answer_from_ai_result(question: Question, evidence: list[Evidence], result: dict[str, Any]) -> Answer:
    answer = str(result.get("answer") or "").strip() or "AI did not return an answer; review manually."
    try:
        confidence = float(result.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    rationale = str(result.get("rationale") or "AI-assisted answer based on retrieved transcript evidence.").strip()
    return Answer(question=question, answer=answer, confidence=confidence, evidence=evidence, rationale=rationale)


def answers_to_dict(answers: list[Answer]) -> dict[str, Any]:
    return {
        "answers": [
            {
                "id": answer.question.id,
                "question": answer.question.text,
                "image_paths": answer.question.image_paths,
                "answer": answer.answer,
                "confidence": round(answer.confidence, 3),
                "rationale": answer.rationale,
                "evidence": [{"score": round(item.score, 3), "text": item.text} for item in answer.evidence],
            }
            for answer in answers
        ]
    }


def answers_to_markdown(answers: list[Answer]) -> str:
    sections = ["# Answer Results"]
    for answer in answers:
        sections.extend(
            [
                "",
                f"## {answer.question.id}. {answer.question.text}",
                "",
                f"**Answer:** {answer.answer}",
                "",
                f"**Confidence:** {answer.confidence:.2f}",
                "",
                f"**Rationale:** {answer.rationale}",
            ]
        )
        if answer.question.image_paths:
            sections.append("")
            sections.append("**Question images:**")
            for image_path in answer.question.image_paths:
                sections.append(f"- {image_path}")
        if answer.evidence:
            sections.append("")
            sections.append("**Evidence:**")
            for item in answer.evidence:
                sections.append(f"- ({item.score:.2f}) {item.text}")
    return "\n".join(sections).strip() + "\n"


def safe_filename_part(value: str) -> str:
    cleaned = re.sub(r"[\\/:*?\"<>|]+", "-", value.strip())
    cleaned = re.sub(r"\s+", "-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-._")
    return cleaned or "unknown"


def infer_ai_provider(api_type: str, base_url: str, model: str, solver_name: str) -> tuple[str, str]:
    if solver_name != "ai":
        return "local", "Local"
    lowered_api_type = (api_type or "").lower()
    lowered_base_url = (base_url or "").lower()
    lowered_model = (model or "").lower()
    if lowered_api_type == "gemini" or "generativelanguage.googleapis.com" in lowered_base_url or lowered_model.startswith("gemini-"):
        return "gemini", "Google Gemini"
    if "deepseek" in lowered_base_url or lowered_model.startswith("deepseek-"):
        return "deepseek", "DeepSeek"
    if lowered_api_type == "openai_responses" or "api.openai.com" in lowered_base_url:
        return "openai", "OpenAI"
    return "custom", "Custom"


def answer_only_payload(
    answers: list[Answer],
    quiz_path: Path,
    provider_slug: str,
    provider_name: str,
    api_type: str,
    model_name: str,
    created_at: str,
) -> dict[str, Any]:
    return {
        "kind": "quiz_answer_only",
        "quiz_title": quiz_path.parent.name,
        "quiz_json": str(quiz_path),
        "provider": provider_name,
        "provider_slug": provider_slug,
        "api_type": api_type,
        "model": model_name,
        "created_at": created_at,
        "answers": [
            {
                "question_id": answer.question.id,
                "question_number": index,
                "answer": answer.answer,
            }
            for index, answer in enumerate(answers, start=1)
        ],
    }


def answer_only_to_markdown(payload: dict[str, Any]) -> str:
    lines = [
        "# 純答案輸出",
        "",
        f"- 測驗：{payload.get('quiz_title')}",
        f"- AI 服務：{payload.get('provider')}",
        f"- 模型：{payload.get('model')}",
        f"- 建立時間：{payload.get('created_at')}",
        "",
        "## 答案",
        "",
    ]
    for item in payload.get("answers", []):
        lines.append(f"{item.get('question_number')}. {item.get('answer')}")
    return "\n".join(lines).strip() + "\n"


def write_answer_only_outputs(
    quiz_path: Path,
    answers: list[Answer],
    provider_slug: str,
    provider_name: str,
    api_type: str,
    model_name: str,
    output_format: str,
) -> list[Path]:
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    model_slug = safe_filename_part(model_name)
    provider_file_slug = safe_filename_part(provider_slug)
    stem = f"quiz_answers_only_{provider_file_slug}_{model_slug}_{timestamp}"
    payload = answer_only_payload(answers, quiz_path, provider_slug, provider_name, api_type, model_name, created_at)
    written: list[Path] = []
    if output_format in {"json", "both"}:
        json_path = quiz_path.parent / f"{stem}.json"
        json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(json_path)
    if output_format in {"markdown", "both"}:
        md_path = quiz_path.parent / f"{stem}.md"
        md_path.write_text(answer_only_to_markdown(payload), encoding="utf-8")
        written.append(md_path)
    return written


def solve_quizzes_for_content(
    content_root: Path,
    solver_name: str,
    ai_model: str | None,
    evidence_count: int,
    output_format: str,
    export_answer_only: bool = False,
    answer_only_output_format: str = "both",
) -> None:
    load_dotenv(ROOT / ".env")

    quiz_paths = sorted(content_root.rglob("quiz_navigation_qa.json"), key=lambda path: str(path).lower())
    answer_index_lines = [
        f"# {content_root.name} Quiz Answer Suggestions",
        "",
        "These files are local answer suggestions only. They are not submitted to ewant.",
        "",
    ]

    for quiz_path in quiz_paths:
        section_dir = find_section_dir_for_quiz(quiz_path)
        transcript_paths = find_transcript_files(section_dir)
        if not transcript_paths:
            print(f"Skipping quiz without transcripts: {quiz_path}")
            rel = quiz_path.parent.relative_to(content_root).as_posix()
            failed_count = sum(1 for path in section_dir.rglob("transcript.json") if is_failed_transcript(path))
            if failed_count:
                reason = f"no usable transcripts ({failed_count} transcript file(s) are marked failed)"
            else:
                reason = "no transcript files found"
            answer_index_lines.append(f"- [{rel}] skipped: {reason}")
            continue

        print("")
        print(f"Solving quiz: {quiz_path}")
        print(f"Using transcripts: {len(transcript_paths)} file(s)")

        transcript = "\n\n".join(load_transcript_text(path) for path in transcript_paths)
        try:
            questions = load_quiz_questions(quiz_path)
        except ValueError as error:
            print(f"Skipping quiz without extractable questions: {quiz_path}")
            print(f"Reason: {error}")
            rel = quiz_path.parent.relative_to(content_root).as_posix()
            answer_index_lines.append(f"- [{rel}] skipped: no extractable questions")
            continue

        if solver_name == "ai":
            config = config_from_env(model=ai_model, evidence_count=evidence_count)
            solver = AiTranscriptSolver(transcript, config=config)
            answers = solver.answer_all(questions)
            model_name = config.model
            api_type = config.api_type
            base_url = config.base_url
        else:
            solver = TranscriptSolver(transcript)
            answers = solver.answer_all(questions, evidence_count=evidence_count)
            model_name = "local"
            api_type = "local"
            base_url = ""

        provider_slug, provider_name = infer_ai_provider(api_type, base_url, model_name, solver_name)

        if output_format in {"markdown", "both"}:
            md_path = quiz_path.parent / "quiz_answers.md"
            md_text = "# Quiz Answer Suggestions\n\n"
            md_text += "These are AI/local answer suggestions for manual review. They are not submitted to ewant.\n\n"
            md_text += answers_to_markdown(answers)
            md_path.write_text(md_text, encoding="utf-8")

        if output_format in {"json", "both"}:
            json_path = quiz_path.parent / "quiz_answers.json"
            payload = answers_to_dict(answers)
            payload.update(
                {
                    "kind": "quiz_answer_suggestions",
                    "solver": solver_name,
                    "model": model_name,
                    "quiz_json": str(quiz_path),
                    "transcripts": [str(path) for path in transcript_paths],
                    "submitted_to_ewant": False,
                }
            )
            json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        if export_answer_only:
            written = write_answer_only_outputs(
                quiz_path=quiz_path,
                answers=answers,
                provider_slug=provider_slug,
                provider_name=provider_name,
                api_type=api_type,
                model_name=model_name,
                output_format=answer_only_output_format,
            )
            for path in written:
                print(f"已輸出純答案檔: {path}")

        rel = quiz_path.parent.relative_to(content_root).as_posix()
        answer_index_lines.append(f"- [{rel}]({rel}/quiz_answers.md)")

    (content_root / "quiz_answers_index.md").write_text("\n".join(answer_index_lines), encoding="utf-8")


def find_section_dir_for_quiz(quiz_path: Path) -> Path:
    # content/<week>/<section>/quiz_navigation_qa/<quiz>/quiz_navigation_qa.json
    if len(quiz_path.parents) >= 3 and quiz_path.parent.parent.name == "quiz_navigation_qa":
        return quiz_path.parent.parent.parent
    return quiz_path.parent


def is_failed_transcript(path: Path) -> bool:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    source = str(raw.get("source") or "").lower()
    return source in {"needs_audio", "audio_download_failed", "audio_transcription_failed"} or source.endswith("_failed")


def find_transcript_files(section_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in section_dir.rglob("transcript.json"):
        lowered_parts = {part.lower() for part in path.parts}
        if "quiz_navigation_qa" in lowered_parts or "quizzes" in lowered_parts:
            continue
        if is_failed_transcript(path):
            continue
        files.append(path)
    return sorted(files, key=lambda path: str(path).lower())


def main() -> int:
    parser = argparse.ArgumentParser(description="Build categorized course content for one week.")
    parser.add_argument("--week-keyword", required=True, help="Week filter, e.g. 第一週.")
    parser.add_argument("--week-dir", type=Path, help="Existing week output folder. Defaults to latest.")
    parser.add_argument("--skip-fetch", action="store_true", help="Skip run_weekly.py --weekly.")
    parser.add_argument("--skip-video-sources", action="store_true", help="Skip inspect_week_videos.py.")
    parser.add_argument(
        "--fast-video-source-scan",
        action="store_true",
        help="Use fast DOM/HTML-only video source scanning. Recommended when the course videos are YouTube iframes.",
    )
    parser.add_argument("--video-source-workers", type=int, default=3, help="Number of video pages to inspect concurrently. Use 1 to disable parallel scanning.")
    parser.add_argument("--reuse-video-sources", action=argparse.BooleanOptionalAction, default=True, help="Reuse existing video_sources.json when it already covers the selected week. Default: true.")
    parser.add_argument("--skip-mark-complete", action="store_true", help="Skip marking available week activities as complete before reading quizzes.")
    parser.add_argument("--skip-quizzes", action="store_true", help="Skip inspect_week_quizzes.py.")
    parser.add_argument("--run-quiz-navigation-qa", action="store_true", help="Click quiz navigation buttons and capture landing pages for QA.")
    parser.add_argument("--capture-question-pages", action="store_true", help="Capture full text if quiz navigation lands on a question page.")
    parser.add_argument("--skip-transcribe", action="store_true", help="Skip transcribe_youtube.py.")
    parser.add_argument("--caption-languages", default="zh-Hant,zh-TW,zh,zh-Hans,en", help="Comma-separated YouTube caption language priority.")
    parser.add_argument("--skip-captions", action="store_true", help="Skip YouTube caption lookup and transcribe from downloaded audio directly.")
    parser.add_argument("--allow-audio-download", action=argparse.BooleanOptionalAction, default=True, help="Download YouTube audio and transcribe when captions are unavailable. Default: true.")
    parser.add_argument("--engine", choices=["openai", "gemini", "whisper"], default="openai")
    parser.add_argument("--model", default="gpt-4o-mini-transcribe")
    parser.add_argument("--language", default="zh")
    parser.add_argument("--wait-ms", default="500")
    parser.add_argument("--chunk-seconds", default="300")
    parser.add_argument("--solve-quizzes", action="store_true", help="Generate local quiz answer suggestion files after content organization.")
    parser.add_argument("--quiz-solver", choices=["local", "ai"], default="ai", help="Quiz answer solver backend.")
    parser.add_argument("--quiz-ai-model", help="Override OPENAI_MODEL for AI quiz solving.")
    parser.add_argument("--quiz-evidence-count", type=int, default=5, help="Evidence chunks per quiz answer.")
    parser.add_argument("--quiz-output-format", choices=["markdown", "json", "both"], default="both", help="Quiz answer output format.")
    parser.add_argument("--export-answer-only", action="store_true", help="Also write provider/model-specific answer-only files for AI comparison.")
    parser.add_argument("--answer-only-output-format", choices=["markdown", "json", "both"], default="both", help="Answer-only output format.")
    parser.add_argument("--compare-ai-answers", action="store_true", help="Compare local quiz_answers_only_*.json files after content organization.")
    parser.add_argument("--compare-only", action="store_true", help="Only compare local answer-only files. Do not fetch, transcribe, solve, or apply answers.")
    parser.add_argument("--compare-output-format", choices=["markdown", "json", "both"], default="both", help="AI answer comparison output format.")
    parser.add_argument("--apply-quiz-answers", action="store_true", help="Open quiz pages and assist selecting generated answer suggestions without submitting.")
    parser.add_argument("--apply-dry-run", action=argparse.BooleanOptionalAction, default=True, help="Only show intended answer clicks. Default: true.")
    parser.add_argument("--apply-require-confirm", action=argparse.BooleanOptionalAction, default=True, help="Ask before each real assisted click. Default: true.")
    parser.add_argument("--apply-pause-after-each-quiz", action=argparse.BooleanOptionalAction, default=True, help="Wait after each quiz so the user can manually submit. Default: true.")
    parser.add_argument("--apply-read-score-after-submit", action=argparse.BooleanOptionalAction, default=True, help="Automatically read score after the user manually submits. Default: true.")
    parser.add_argument("--apply-skip-open-ended", action=argparse.BooleanOptionalAction, default=True, help="Skip open-ended/non-choice questions while applying answers. Default: true.")
    parser.add_argument(
        "--apply-answer-source",
        choices=["quiz_answers", "answer_only_latest", "answer_only_provider"],
        default="quiz_answers",
        help="Which local answer file to use when applying answers.",
    )
    parser.add_argument("--apply-answer-provider", help="Provider/provider_slug to use with --apply-answer-source answer_only_provider.")
    parser.add_argument("--apply-answer-model", help="Model to use with --apply-answer-source answer_only_provider.")
    args = parser.parse_args()
    pipeline_started = time.perf_counter()

    config = load_config()
    if args.compare_only:
        week_dir = args.week_dir.resolve() if args.week_dir else latest_week_dir(config)
        content_root = week_dir / "content" / safe_slug(args.week_keyword)
        run_step(script_command(
            "compare_quiz_answers.py",
            "--week-keyword",
            args.week_keyword,
            "--content-root",
            str(content_root),
            "--output-format",
            args.compare_output_format,
        ))
        print(f"Total elapsed: {format_duration(time.perf_counter() - pipeline_started)}")
        return 0

    if not args.skip_fetch:
        if not configured_course_url(config):
            print("Error: config.json has not been configured yet.")
            print("")
            print("Please edit config.json before running the full pipeline:")
            print('  "course_url": "paste the ewant course map URL here"')
            print('  "course_name": "paste the full course name here"')
            print("")
            print("You can still run login first with:")
            print("  .\\.venv\\Scripts\\python.exe run_weekly.py --login")
            print(f"Total elapsed: {format_duration(time.perf_counter() - pipeline_started)}")
            return 1
        run_step(script_command("run_weekly.py", "--weekly"))

    week_dir = args.week_dir.resolve() if args.week_dir else latest_week_dir(config)
    course_map = week_dir / "course_map.md"

    if not args.skip_video_sources:
        command = script_command(
            "inspect_week_videos.py",
            "--course-map",
            str(course_map),
            "--week-keyword",
            args.week_keyword,
            "--wait-ms",
            str(args.wait_ms),
            "--video-source-workers",
            str(args.video_source_workers),
        )
        command.append("--reuse-video-sources" if args.reuse_video_sources else "--no-reuse-video-sources")
        if args.fast_video_source_scan:
            command.append("--fast-scan")
        run_step(command)

    if not args.skip_mark_complete and (not args.skip_quizzes or args.run_quiz_navigation_qa):
        run_step(script_command(
            "mark_week_complete.py",
            "--course-map",
            str(course_map),
            "--week-keyword",
            args.week_keyword,
        ))

    if not args.skip_quizzes:
        run_step(script_command(
            "inspect_week_quizzes.py",
            "--course-map",
            str(course_map),
            "--week-keyword",
            args.week_keyword,
        ))

    if args.run_quiz_navigation_qa:
        command = script_command(
            "qa_quiz_navigation.py",
            "--course-map",
            str(course_map),
            "--week-keyword",
            args.week_keyword,
        )
        if args.capture_question_pages:
            command.append("--capture-question-pages")
        run_step(command)

    video_sources = week_dir / "video_sources.json"
    transcripts_dir = week_dir / "transcripts_youtube"

    if not args.skip_transcribe:
        command = script_command(
            "transcribe_youtube.py",
            "--sources-json",
            str(video_sources),
            "--output-dir",
            str(transcripts_dir),
            "--caption-languages",
            args.caption_languages,
            "--engine",
            args.engine,
            "--model",
            args.model,
            "--language",
            args.language,
            "--chunk-seconds",
            str(args.chunk_seconds),
        )
        if args.skip_captions:
            command.append("--skip-captions")
        command.append("--allow-audio-download" if args.allow_audio_download else "--no-allow-audio-download")
        run_step(command)

    content_root = week_dir / "content" / safe_slug(args.week_keyword)
    needs_organize = (
        not args.skip_video_sources
        or not args.skip_quizzes
        or args.run_quiz_navigation_qa
        or not args.skip_transcribe
        or args.solve_quizzes
        or args.compare_ai_answers
    )
    if needs_organize:
        organize_started = time.perf_counter()
        content_root = organize_outputs(week_dir, transcripts_dir, args.week_keyword)
        print(f"Organize outputs elapsed: {format_duration(time.perf_counter() - organize_started)}")
    elif not content_root.exists():
        print(f"Error: content folder not found: {content_root}")
        print("Please run the first content collection / AI solving workflow before applying answers.")
        print(f"Total elapsed: {format_duration(time.perf_counter() - pipeline_started)}")
        return 1
    else:
        print(f"Using existing organized content: {content_root}")
    if args.solve_quizzes:
        solve_started = time.perf_counter()
        solve_quizzes_for_content(
            content_root=content_root,
            solver_name=args.quiz_solver,
            ai_model=args.quiz_ai_model,
            evidence_count=args.quiz_evidence_count,
            output_format=args.quiz_output_format,
            export_answer_only=args.export_answer_only,
            answer_only_output_format=args.answer_only_output_format,
        )
        print(f"Solve quizzes elapsed: {format_duration(time.perf_counter() - solve_started)}")
    if args.compare_ai_answers:
        run_step(script_command(
            "compare_quiz_answers.py",
            "--week-keyword",
            args.week_keyword,
            "--content-root",
            str(content_root),
            "--output-format",
            args.compare_output_format,
        ))
    if args.apply_quiz_answers:
        command = script_command(
            "apply_quiz_answers.py",
            "--week-keyword",
            args.week_keyword,
            "--week-dir",
            str(week_dir),
        )
        command.append("--dry-run" if args.apply_dry_run else "--no-dry-run")
        command.append("--require-confirm" if args.apply_require_confirm else "--no-require-confirm")
        command.append("--pause-after-each-quiz" if args.apply_pause_after_each_quiz else "--no-pause-after-each-quiz")
        command.append("--read-score-after-submit" if args.apply_read_score_after_submit else "--no-read-score-after-submit")
        command.append("--skip-open-ended" if args.apply_skip_open_ended else "--no-skip-open-ended")
        command.extend(["--answer-source", args.apply_answer_source])
        if args.apply_answer_provider:
            command.extend(["--answer-provider", args.apply_answer_provider])
        if args.apply_answer_model:
            command.extend(["--answer-model", args.apply_answer_model])
        run_step(command)
    print(f"Organized content written to: {content_root}")
    print(f"Index: {content_root / 'index.md'}")
    print(f"Total elapsed: {format_duration(time.perf_counter() - pipeline_started)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
