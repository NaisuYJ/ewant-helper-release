from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

from build_week_content import latest_week_dir
from run_weekly import ROOT, goto_with_wait, launch_context, load_config, save_session, session_path, slugify


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


BLOCKED_SUBMIT_LABELS = (
    "提交",
    "送出",
    "完成作答",
    "全部提交並完成",
    "Submit",
    "Finish attempt",
    "Submit all and finish",
)


@dataclass(frozen=True)
class AnswerSuggestion:
    id: str
    question: str
    answer: str
    confidence: float
    rationale: str


@dataclass(frozen=True)
class PageOption:
    question_index: int
    option_index: int
    input_id: str
    input_type: str
    text: str
    score: float = 0.0


@dataclass(frozen=True)
class ApplyResult:
    quiz_dir: str
    question_id: str
    answer: str
    confidence: float
    status: str
    dry_run: bool
    matched_option_text: str = ""
    matched_input_id: str = ""
    match_score: float = 0.0
    rationale: str = ""
    note: str = ""
    final_url: str = ""
    score: str = ""
    score_status: str = ""


def normalize_text(value: str) -> str:
    text = str(value or "").lower()
    text = re.sub(r"^[\s\(（]*[a-e][\.\)、):：\s]+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def option_label(value: str) -> str:
    match = re.match(r"^\s*([a-eA-E])[\.\)、):：\s]+", str(value or ""))
    return match.group(1).upper() if match else ""


def similarity(left: str, right: str) -> float:
    left_norm = normalize_text(left)
    right_norm = normalize_text(right)
    if not left_norm or not right_norm:
        return 0.0
    if left_norm == right_norm:
        return 1.0
    if left_norm in right_norm or right_norm in left_norm:
        shorter = min(len(left_norm), len(right_norm))
        longer = max(len(left_norm), len(right_norm))
        return max(0.86, shorter / longer)
    return SequenceMatcher(None, left_norm, right_norm).ratio()


def latest_content_root(config: dict, week_keyword: str, week_dir: Path | None) -> Path:
    base_week_dir = week_dir.resolve() if week_dir else latest_week_dir(config)
    content_root = base_week_dir / "content" / slugify(week_keyword)
    if not content_root.exists():
        raise FileNotFoundError(f"Content folder not found: {content_root}")
    return content_root


def find_answer_files(content_root: Path) -> list[Path]:
    return sorted(content_root.rglob("quiz_answers.json"), key=lambda path: str(path).lower())


def load_answer_suggestions(path: Path) -> list[AnswerSuggestion]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    answers = raw.get("answers") if isinstance(raw, dict) else None
    if not isinstance(answers, list):
        raise ValueError(f"Invalid quiz_answers.json: {path}")
    results: list[AnswerSuggestion] = []
    for index, item in enumerate(answers, start=1):
        if not isinstance(item, dict):
            continue
        try:
            confidence = float(item.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        results.append(
            AnswerSuggestion(
                id=str(item.get("id") or index),
                question=str(item.get("question") or ""),
                answer=str(item.get("answer") or ""),
                confidence=max(0.0, min(1.0, confidence)),
                rationale=str(item.get("rationale") or ""),
            )
        )
    return results


def load_quiz_url(quiz_dir: Path) -> str:
    path = quiz_dir / "quiz_navigation_qa.json"
    if not path.exists():
        raise FileNotFoundError(f"Missing quiz navigation file: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    url = str(raw.get("after_url") or raw.get("quiz_url") or "").strip()
    if not url:
        raise ValueError(f"No after_url or quiz_url in {path}")
    return url


def extract_page_options(page) -> list[PageOption]:
    payload = page.evaluate(
        """
        () => {
          const roots = Array.from(document.querySelectorAll('.que, .question, [id^="question-"]'));
          const questionRoots = roots.length ? roots : [document.querySelector('main') || document.body];
          return questionRoots.map((root, questionIndex) => {
            const inputs = Array.from(root.querySelectorAll('input[type="radio"], input[type="checkbox"]'));
            return inputs.map((input, optionIndex) => {
              let label = '';
              if (input.id && window.CSS && CSS.escape) {
                const labelNode = document.querySelector(`label[for="${CSS.escape(input.id)}"]`);
                if (labelNode) label = labelNode.innerText || labelNode.textContent || '';
              }
              const container = input.closest('.r0, .r1, .answer, label, div, p');
              const containerText = container ? (container.innerText || container.textContent || '') : '';
              const text = (label || containerText || input.getAttribute('aria-label') || input.value || '').trim();
              return {
                question_index: questionIndex + 1,
                option_index: optionIndex + 1,
                input_id: input.id || '',
                input_type: input.type || '',
                text,
              };
            });
          }).flat();
        }
        """
    )
    options: list[PageOption] = []
    for item in payload or []:
        if not isinstance(item, dict):
            continue
        options.append(
            PageOption(
                question_index=int(item.get("question_index") or 0),
                option_index=int(item.get("option_index") or 0),
                input_id=str(item.get("input_id") or ""),
                input_type=str(item.get("input_type") or ""),
                text=str(item.get("text") or ""),
            )
        )
    return options


def options_for_question(options: list[PageOption], question_id: str) -> list[PageOption]:
    try:
        question_index = int(question_id)
    except ValueError:
        return options
    scoped = [option for option in options if option.question_index == question_index]
    return scoped or options


def choose_unique_match(
    suggestion: AnswerSuggestion,
    options: list[PageOption],
    min_confidence: float,
    match_threshold: float,
) -> tuple[PageOption | None, str]:
    if suggestion.confidence < min_confidence:
        return None, f"confidence {suggestion.confidence:.2f} is below threshold {min_confidence:.2f}"

    label = option_label(suggestion.answer)
    candidates = options_for_question(options, suggestion.id)
    scored: list[PageOption] = []
    for option in candidates:
        score = similarity(suggestion.answer, option.text)
        if label:
            page_label = option_label(option.text)
            if page_label and page_label == label:
                score = max(score, 0.98)
            elif option.option_index == (ord(label) - ord("A") + 1):
                score = max(score, 0.92)
        scored.append(
            PageOption(
                question_index=option.question_index,
                option_index=option.option_index,
                input_id=option.input_id,
                input_type=option.input_type,
                text=option.text,
                score=score,
            )
        )
    scored.sort(key=lambda item: item.score, reverse=True)
    if not scored:
        return None, "no selectable options found on page"
    best = scored[0]
    second_score = scored[1].score if len(scored) > 1 else 0.0
    if best.score < match_threshold:
        return None, f"best match score {best.score:.2f} is below threshold {match_threshold:.2f}"
    if len(scored) > 1 and best.score - second_score < 0.08:
        return None, f"ambiguous match: best {best.score:.2f}, second {second_score:.2f}"
    return best, ""


def click_option(page, option: PageOption) -> None:
    if not option.input_id:
        raise RuntimeError("Matched option has no input id; refusing to click an unstable target.")
    locator = page.locator(f"input[id={json.dumps(option.input_id)}]")
    if locator.count() == 0:
        raise RuntimeError(f"Matched input not found on page: {option.input_id}")
    locator.first.click(timeout=10000)


def confirm_click(suggestion: AnswerSuggestion, option: PageOption) -> bool:
    print("")
    print(f"Question {suggestion.id}")
    print(f"AI answer: {suggestion.answer}")
    print(f"Confidence: {suggestion.confidence:.2f}")
    print(f"Rationale: {suggestion.rationale}")
    print(f"Matched option: {option.text}")
    print(f"Match score: {option.score:.2f}")
    value = input("Click this option? Type y to click, anything else to skip: ").strip().lower()
    return value == "y"


def contains_submit_controls(page) -> bool:
    for label in BLOCKED_SUBMIT_LABELS:
        try:
            if page.get_by_role("button", name=re.compile(re.escape(label), re.IGNORECASE)).count() > 0:
                return True
        except Exception:
            continue
    return False


def extract_score(page) -> tuple[str, str]:
    try:
        score = page.evaluate(
            """
            () => {
              const normalize = (value) => (value || '').replace(/\\s+/g, ' ').trim();
              const rows = Array.from(document.querySelectorAll('tr'));
              for (const row of rows) {
                const header = row.querySelector('th, td');
                if (!header) continue;
                const headerText = normalize(header.innerText || header.textContent);
                if (!/(分數|成績|得分|grade|score)/i.test(headerText)) continue;
                const cells = Array.from(row.querySelectorAll('td, th')).slice(1);
                const value = cells.map((cell) => normalize(cell.innerText || cell.textContent)).filter(Boolean).join(' ');
                if (value) return value;
              }
              const bodyText = normalize(document.body ? document.body.innerText : '');
              const match = bodyText.match(/(?:分數|成績|得分|Grade|Score)\\s*[:：]?\\s*([^\\n]+?)(?:\\s{2,}|$)/i);
              return match ? match[1].trim() : '';
            }
            """
        )
    except Exception as exc:
        return "", f"score_read_failed: {exc}"
    if score:
        return str(score), "score_found"
    return "", "score_not_found"


def is_result_or_review_page(page) -> bool:
    lowered = page.url.lower()
    if any(marker in lowered for marker in ("review.php", "view.php", "summary.php")):
        return True
    try:
        text = page.locator("body").inner_text(timeout=1000)
    except Exception:
        return False
    return any(marker in text for marker in ("分數", "成績", "得分", "作答完成", "檢閱", "Score", "Grade"))


def wait_for_score_page(page, timeout_seconds: int, poll_seconds: int) -> tuple[str, str]:
    deadline = datetime.now().timestamp() + timeout_seconds
    last_status = "score_not_found"
    while datetime.now().timestamp() < deadline:
        try:
            page.wait_for_load_state("networkidle", timeout=1500)
        except PlaywrightTimeoutError:
            pass
        score, status = extract_score(page)
        if status == "score_found":
            return score, status
        last_status = status
        if is_result_or_review_page(page):
            return "", "score_not_found"
        try:
            page.wait_for_timeout(max(1, poll_seconds) * 1000)
        except Exception:
            pass
    return "", "score_wait_timeout" if last_status == "score_not_found" else last_status


def wait_for_manual_submit_and_score(page, quiz_dir: Path, args) -> ApplyResult | None:
    if args.dry_run or not args.pause_after_each_quiz:
        return None

    print("")
    print("已自動填寫本測驗答案。若要繳交，請在瀏覽器中手動按下一步、完成作答，並確認完成作答。")
    print("程式會自動偵測成績頁；偵測到分數後會記錄並繼續下一個測驗。")

    score = ""
    score_status = "score_read_skipped"
    if args.read_score_after_submit:
        score, score_status = wait_for_score_page(
            page,
            timeout_seconds=args.score_wait_seconds,
            poll_seconds=args.score_poll_seconds,
        )
        if score_status == "score_found":
            print(f"本測驗分數：{score}")
        elif score_status == "score_wait_timeout":
            print("等待成績頁逾時，未讀取到分數。程式將記錄狀態並繼續下一個測驗。")
        else:
            print("無法自動讀取本測驗分數，請人工查看目前瀏覽器頁面。")

    return ApplyResult(
        quiz_dir=str(quiz_dir),
        question_id="__quiz_submission__",
        answer="",
        confidence=0.0,
        status="manual_submit_checked",
        dry_run=args.dry_run,
        note="User was prompted to manually submit the quiz. The tool waited for the score page automatically.",
        final_url=page.url,
        score=score,
        score_status=score_status,
    )


def apply_one_quiz(page, quiz_dir: Path, args) -> list[ApplyResult]:
    answers_path = quiz_dir / "quiz_answers.json"
    suggestions = load_answer_suggestions(answers_path)
    quiz_url = load_quiz_url(quiz_dir)
    print("")
    print(f"Opening quiz page: {quiz_url}")
    goto_with_wait(page, quiz_url)
    try:
        page.wait_for_timeout(800)
    except Exception:
        pass

    options = extract_page_options(page)
    print(f"Found {len(options)} selectable option(s) on page.")
    if contains_submit_controls(page):
        print("Submit controls are present on this page. This tool will not click them.")

    results: list[ApplyResult] = []
    for suggestion in suggestions:
        matched, note = choose_unique_match(
            suggestion,
            options,
            min_confidence=args.min_confidence,
            match_threshold=args.match_threshold,
        )
        if matched is None:
            print(f"Question {suggestion.id}: needs manual review ({note})")
            results.append(
                ApplyResult(
                    quiz_dir=str(quiz_dir),
                    question_id=suggestion.id,
                    answer=suggestion.answer,
                    confidence=suggestion.confidence,
                    status="needs_manual_review",
                    dry_run=args.dry_run,
                    rationale=suggestion.rationale,
                    note=note,
                )
            )
            continue

        print("")
        print(f"Question {suggestion.id}")
        print(f"AI answer: {suggestion.answer}")
        print(f"Confidence: {suggestion.confidence:.2f}")
        print(f"Rationale: {suggestion.rationale}")
        print(f"Matched option: {matched.text}")
        print(f"Match score: {matched.score:.2f}")

        status = "would_click"
        note = ""
        if not args.dry_run:
            if args.require_confirm and not confirm_click(suggestion, matched):
                status = "skipped_by_user"
                note = "user did not confirm"
            else:
                try:
                    click_option(page, matched)
                    status = "clicked"
                except Exception as exc:
                    status = "click_failed"
                    note = str(exc)
                    print(f"Click failed: {exc}")

        results.append(
            ApplyResult(
                quiz_dir=str(quiz_dir),
                question_id=suggestion.id,
                answer=suggestion.answer,
                confidence=suggestion.confidence,
                status=status,
                dry_run=args.dry_run,
                matched_option_text=matched.text,
                matched_input_id=matched.input_id,
                match_score=matched.score,
                rationale=suggestion.rationale,
                note=note,
            )
        )
    submission_result = wait_for_manual_submit_and_score(page, quiz_dir, args)
    if submission_result is not None:
        results.append(submission_result)
    return results


def write_logs(content_root: Path, results: list[ApplyResult]) -> None:
    json_path = content_root / "apply_quiz_answers_log.json"
    md_path = content_root / "apply_quiz_answers_log.md"
    json_payload = {
        "kind": "apply_quiz_answers_log",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "submitted_to_ewant": False,
        "results": [asdict(result) for result in results],
    }
    json_path.write_text(json.dumps(json_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# Apply Quiz Answers Log",
        "",
        f"Created at: {json_payload['created_at']}",
        "",
        "This log records local assisted selection only. It does not submit answers to ewant.",
        "",
    ]
    for result in results:
        lines.extend(
            [
                f"## Question {result.question_id}",
                "",
                f"- Quiz folder: {result.quiz_dir}",
                f"- Status: {result.status}",
                f"- Dry run: {result.dry_run}",
                f"- AI answer: {result.answer}",
                f"- Confidence: {result.confidence:.2f}",
                f"- Matched option: {result.matched_option_text or '(none)'}",
                f"- Match score: {result.match_score:.2f}",
                f"- Final URL: {result.final_url or '(none)'}",
                f"- Score status: {result.score_status or '(none)'}",
                f"- Score: {result.score or '(none)'}",
                f"- Note: {result.note or '(none)'}",
                "",
            ]
        )
    md_path.write_text("\n".join(lines), encoding="utf-8")
    print("")
    print(f"Wrote: {md_path}")
    print(f"Wrote: {json_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Open ewant quiz pages and optionally click AI answer suggestions without submitting.")
    parser.add_argument("--week-keyword", required=True, help="Week filter, e.g. 第一週.")
    parser.add_argument("--week-dir", type=Path, help="Existing week output folder. Defaults to latest.")
    parser.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True, help="Show intended clicks without clicking. Default: true.")
    parser.add_argument("--require-confirm", action=argparse.BooleanOptionalAction, default=True, help="Ask before each real click. Default: true.")
    parser.add_argument("--pause-after-each-quiz", action=argparse.BooleanOptionalAction, default=True, help="Wait after each quiz so the user can manually submit. Default: true.")
    parser.add_argument("--read-score-after-submit", action=argparse.BooleanOptionalAction, default=True, help="Automatically read score after the user manually submits. Default: true.")
    parser.add_argument("--score-wait-seconds", type=int, default=900, help="Maximum seconds to wait for a score page after assisted selection.")
    parser.add_argument("--score-poll-seconds", type=int, default=3, help="Seconds between score-page checks.")
    parser.add_argument("--min-confidence", type=float, default=0.6, help="Minimum AI confidence required before matching.")
    parser.add_argument("--match-threshold", type=float, default=0.62, help="Minimum text match score required before clicking.")
    args = parser.parse_args()

    config = load_config()
    storage = session_path(config)
    if not storage.exists():
        print("No saved session found. Run:")
        print("  .\\.venv\\Scripts\\python.exe run_weekly.py --login")
        return 1

    try:
        content_root = latest_content_root(config, args.week_keyword, args.week_dir)
    except FileNotFoundError as exc:
        print(str(exc))
        return 1

    answer_files = find_answer_files(content_root)
    if not answer_files:
        print(f"No quiz_answers.json files found under: {content_root}")
        return 1

    print(f"Found {len(answer_files)} quiz answer file(s).")
    all_results: list[ApplyResult] = []
    with sync_playwright() as playwright:
        browser, context = launch_context(playwright, config, use_session=True)
        page = context.new_page()
        for answers_path in answer_files:
            quiz_dir = answers_path.parent
            try:
                all_results.extend(apply_one_quiz(page, quiz_dir, args))
                write_logs(content_root, all_results)
            except Exception as exc:
                print(f"Skipping quiz due to error: {quiz_dir}")
                print(f"Reason: {exc}")
                all_results.append(
                    ApplyResult(
                        quiz_dir=str(quiz_dir),
                        question_id="",
                        answer="",
                        confidence=0.0,
                        status="quiz_failed",
                        dry_run=args.dry_run,
                        note=str(exc),
                    )
                )
                write_logs(content_root, all_results)
        save_session(context, config)
        browser.close()

    write_logs(content_root, all_results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
