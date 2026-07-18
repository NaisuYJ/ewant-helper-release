from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from run_weekly import ROOT, load_config, slugify


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


UNCOMPARABLE_MESSAGE = "只有一個 AI 的答案，無法進行比較。"
NO_ANSWER_FILES_MESSAGE = "沒有可比較的 AI 答案檔。"
OPTION_LETTERS_RE = __import__("re").compile(r"^[A-Z]+$")


@dataclass(frozen=True)
class AnswerSource:
    path: Path
    provider: str
    api_type: str
    model: str
    created_at: str
    answers: dict[str, str]


def latest_week_dir(config: dict[str, Any]) -> Path:
    course = slugify(config.get("course_name", "ewant-course"))
    root = ROOT / config.get("output_dir", "data/courses") / course
    candidates = sorted(root.glob("week-*"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not candidates:
        raise FileNotFoundError("No week output folder found. Run run_weekly.py --weekly first.")
    return candidates[0]


def content_root_from_args(args: argparse.Namespace) -> Path:
    if args.content_root:
        return args.content_root.resolve()
    config = load_config()
    week_dir = args.week_dir.resolve() if args.week_dir else latest_week_dir(config)
    return week_dir / "content" / slugify(args.week_keyword)


def load_answer_source(path: Path) -> AnswerSource:
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    answers: dict[str, str] = {}
    for index, item in enumerate(raw.get("answers", []), start=1):
        if not isinstance(item, dict):
            continue
        number = str(item.get("question_number") or item.get("question_id") or index)
        answers[number] = str(item.get("answer") or "").strip()
    return AnswerSource(
        path=path,
        provider=str(raw.get("provider") or "Unknown AI"),
        api_type=str(raw.get("api_type") or ""),
        model=str(raw.get("model") or ""),
        created_at=str(raw.get("created_at") or ""),
        answers=answers,
    )


def normalize_answer_for_compare(answer: str) -> str:
    text = str(answer or "").strip()
    compact = "".join(text.split())
    letters_only = compact.replace(",", "").replace("，", "").replace("、", "").replace(";", "").replace("；", "")
    letters_upper = letters_only.upper()
    if OPTION_LETTERS_RE.fullmatch(letters_upper):
        return "".join(sorted(letters_upper))
    return " ".join(text.casefold().split())


def source_label(source: AnswerSource) -> str:
    label = source.provider
    if source.model:
        label += f" / {source.model}"
    return label


def compare_quiz_folder(quiz_dir: Path) -> dict[str, Any]:
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    files = sorted(quiz_dir.glob("quiz_answers_only_*.json"), key=lambda path: path.name.lower())
    sources = [load_answer_source(path) for path in files]
    base_payload: dict[str, Any] = {
        "created_at": created_at,
        "quiz_path": str(quiz_dir),
        "answer_file_count": len(files),
        "answer_files": [str(path) for path in files],
    }

    if len(files) == 0:
        return {
            **base_payload,
            "status": "no_answer_files",
            "message": NO_ANSWER_FILES_MESSAGE,
            "summary": {"total_questions": 0, "consistent_questions": 0, "inconsistent_questions": 0},
            "items": [],
        }
    if len(files) == 1:
        return {
            **base_payload,
            "status": "not_enough_answers",
            "message": UNCOMPARABLE_MESSAGE,
            "summary": {"total_questions": len(sources[0].answers), "consistent_questions": 0, "inconsistent_questions": 0},
            "items": [],
        }

    question_numbers = sorted({number for source in sources for number in source.answers}, key=question_sort_key)
    items: list[dict[str, Any]] = []
    consistent_count = 0
    inconsistent_count = 0
    for number in question_numbers:
        answer_items = [
            {
                "provider": source.provider,
                "api_type": source.api_type,
                "model": source.model,
                "created_at": source.created_at,
                "answer": source.answers.get(number, ""),
                "normalized_answer": normalize_answer_for_compare(source.answers.get(number, "")),
                "source_file": str(source.path),
            }
            for source in sources
        ]
        distinct_answers = {item["normalized_answer"] for item in answer_items}
        if len(distinct_answers) == 1:
            status = "consistent"
            message = "全部一致"
            consistent_count += 1
        else:
            status = "inconsistent"
            message = "答案不一致，建議人工檢查。"
            inconsistent_count += 1
        items.append(
            {
                "question_number": int(number) if number.isdigit() else number,
                "status": status,
                "message": message,
                "answers": answer_items,
            }
        )

    all_consistent = inconsistent_count == 0
    return {
        **base_payload,
        "status": "compared",
        "message": "所有 AI 答案完全一致。" if all_consistent else "以下題目答案不一致，建議人工檢查。",
        "summary": {
            "total_questions": len(question_numbers),
            "consistent_questions": consistent_count,
            "inconsistent_questions": inconsistent_count,
        },
        "items": items,
    }


def question_sort_key(value: str) -> tuple[int, str]:
    return (int(value), value) if value.isdigit() else (10**9, value)


def compare_to_markdown(payload: dict[str, Any]) -> str:
    lines = [
        "# AI 答案比較結果",
        "",
        f"- 建立時間：{payload.get('created_at')}",
        f"- 測驗資料夾：{payload.get('quiz_path')}",
        f"- 純答案檔數量：{payload.get('answer_file_count')}",
        f"- 狀態：{payload.get('message')}",
        "",
    ]
    summary = payload.get("summary") or {}
    if payload.get("status") == "compared":
        lines.extend(
            [
                "## 摘要",
                "",
                f"- 題目數：{summary.get('total_questions', 0)}",
                f"- 全部一致：{summary.get('consistent_questions', 0)}",
                f"- 答案不一致：{summary.get('inconsistent_questions', 0)}",
                "",
            ]
        )
        for item in payload.get("items", []):
            lines.extend(
                [
                    f"## 第 {item.get('question_number')} 題",
                    "",
                    f"- 狀態：{item.get('message')}",
                    "",
                ]
            )
            for answer in item.get("answers", []):
                label = answer.get("provider") or "Unknown AI"
                model = answer.get("model")
                if model:
                    label += f" / {model}"
                lines.append(f"- {label}：{answer.get('answer')}")
            lines.append("")
    else:
        lines.append(payload.get("message") or "")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def write_compare_outputs(payload: dict[str, Any], quiz_dir: Path, output_format: str) -> None:
    if output_format in {"json", "both"}:
        (quiz_dir / "quiz_answers_compare.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    if output_format in {"markdown", "both"}:
        (quiz_dir / "quiz_answers_compare.md").write_text(compare_to_markdown(payload), encoding="utf-8")


def write_index(content_root: Path, results: list[dict[str, Any]]) -> None:
    lines = [
        f"# {content_root.name} AI 答案比較索引",
        "",
        "比較模式只讀取本機純答案檔，不會開啟 ewant、不會點選答案、不會提交測驗。",
        "",
    ]
    for result in results:
        quiz_dir = Path(result["quiz_path"])
        try:
            rel = quiz_dir.relative_to(content_root).as_posix()
        except ValueError:
            rel = quiz_dir.as_posix()
        message = result.get("message", "")
        if result.get("status") == "compared":
            summary = result.get("summary") or {}
            message = (
                f"{message} 一致 {summary.get('consistent_questions', 0)} 題，"
                f"不一致 {summary.get('inconsistent_questions', 0)} 題。"
            )
        lines.append(f"- [{rel}]({rel}/quiz_answers_compare.md)：{message}")
    (content_root / "quiz_answers_compare_index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def compare_content_root(content_root: Path, output_format: str = "both") -> list[dict[str, Any]]:
    quiz_dirs = sorted(
        {path.parent for path in content_root.rglob("quiz_navigation_qa.json")},
        key=lambda path: str(path).lower(),
    )
    results: list[dict[str, Any]] = []
    for quiz_dir in quiz_dirs:
        payload = compare_quiz_folder(quiz_dir)
        write_compare_outputs(payload, quiz_dir, output_format)
        results.append(payload)
        print(f"Compared quiz answers: {quiz_dir}")
        print(payload.get("message", ""))
    write_index(content_root, results)
    print(f"Wrote comparison index: {content_root / 'quiz_answers_compare_index.md'}")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare local AI answer-only files for ewant quizzes.")
    parser.add_argument("--week-keyword", required=True, help="Week filter, e.g. 第一週.")
    parser.add_argument("--week-dir", type=Path, help="Existing week output folder. Defaults to latest.")
    parser.add_argument("--content-root", type=Path, help="Existing content/<week> folder.")
    parser.add_argument("--output-format", choices=["markdown", "json", "both"], default="both")
    args = parser.parse_args()

    content_root = content_root_from_args(args)
    if not content_root.exists():
        raise FileNotFoundError(f"Content root does not exist: {content_root}")
    compare_content_root(content_root, output_format=args.output_format)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
