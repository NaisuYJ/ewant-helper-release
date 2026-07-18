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
class QuestionInputProfile:
    question_index: int
    choice_count: int
    open_input_count: int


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
    text = str(value or "").strip()
    if re.fullmatch(r"[a-eA-E]", text):
        return text.upper()
    match = re.match(r"^\s*([a-eA-E])[\.\)、):：\s]+", text)
    if not match:
        match = re.search(r"(?:答案|選項)\s*[:：]?\s*([a-eA-E])(?:\b|[\.\)、):：\s])", text)
    return match.group(1).upper() if match else ""


def answer_for_matching(value: str) -> str:
    text = str(value or "").strip()
    compact = re.sub(r"[\s,，、.。．;；]+", "", text)
    if re.fullmatch(r"[a-eA-E]+", compact):
        return compact.upper()
    return text


def compact_text(value: str) -> str:
    text = normalize_text(value)
    return re.sub(r"[\s,，、.。．;；:：!！?？()（）\[\]【】「」『』\"'“”‘’]+", "", text)


def similarity(left: str, right: str) -> float:
    left_norm = normalize_text(left)
    right_norm = normalize_text(right)
    if not left_norm or not right_norm:
        return 0.0
    scores: list[float] = []
    if left_norm == right_norm:
        return 1.0
    if left_norm in right_norm or right_norm in left_norm:
        shorter = min(len(left_norm), len(right_norm))
        longer = max(len(left_norm), len(right_norm))
        scores.append(max(0.86, shorter / longer))
    scores.append(SequenceMatcher(None, left_norm, right_norm).ratio())

    left_compact = compact_text(left)
    right_compact = compact_text(right)
    if left_compact and right_compact:
        if left_compact == right_compact:
            return 1.0
        if left_compact in right_compact or right_compact in left_compact:
            shorter = min(len(left_compact), len(right_compact))
            longer = max(len(left_compact), len(right_compact))
            scores.append(max(0.9, shorter / longer))
        scores.append(SequenceMatcher(None, left_compact, right_compact).ratio())

    return max(scores)


def latest_content_root(config: dict, week_keyword: str, week_dir: Path | None) -> Path:
    base_week_dir = week_dir.resolve() if week_dir else latest_week_dir(config)
    content_root = base_week_dir / "content" / slugify(week_keyword)
    if not content_root.exists():
        raise FileNotFoundError(f"Content folder not found: {content_root}")
    return content_root


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def load_answer_only_meta(path: Path) -> dict[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict) or raw.get("kind") != "quiz_answer_only":
        return {}
    return {
        "provider": str(raw.get("provider") or ""),
        "provider_slug": str(raw.get("provider_slug") or ""),
        "model": str(raw.get("model") or ""),
        "created_at": str(raw.get("created_at") or ""),
    }


def select_answer_only_file(files: list[Path], provider: str, model: str) -> Path | None:
    provider_norm = _norm(provider)
    model_norm = _norm(model)
    candidates: list[Path] = []
    for path in files:
        meta = load_answer_only_meta(path)
        if not meta:
            continue
        provider_matches = not provider_norm or provider_norm in {
            _norm(meta.get("provider", "")),
            _norm(meta.get("provider_slug", "")),
        }
        model_matches = not model_norm or model_norm == _norm(meta.get("model", ""))
        if provider_matches and model_matches:
            candidates.append(path)
    if not candidates:
        return None
    return sorted(candidates, key=lambda path: (path.stat().st_mtime, path.name), reverse=True)[0]


def find_answer_files(content_root: Path, args) -> list[Path]:
    if args.answer_source == "quiz_answers":
        return sorted(content_root.rglob("quiz_answers.json"), key=lambda path: str(path).lower())

    by_quiz: dict[Path, list[Path]] = {}
    for path in sorted(content_root.rglob("quiz_answers_only_*.json"), key=lambda path: str(path).lower()):
        by_quiz.setdefault(path.parent, []).append(path)

    selected: list[Path] = []
    for quiz_dir, files in by_quiz.items():
        if args.answer_source == "answer_only_latest":
            selected.append(sorted(files, key=lambda path: (path.stat().st_mtime, path.name), reverse=True)[0])
            continue
        chosen = select_answer_only_file(files, args.answer_provider or "", args.answer_model or "")
        if chosen is not None:
            selected.append(chosen)
        else:
            print(f"No matching answer-only file in {quiz_dir} for provider={args.answer_provider!r}, model={args.answer_model!r}")
    return sorted(selected, key=lambda path: str(path.parent).lower())


def load_answer_suggestions(path: Path) -> list[AnswerSuggestion]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    answers = raw.get("answers") if isinstance(raw, dict) else None
    if not isinstance(answers, list):
        raise ValueError(f"Invalid quiz answer file: {path}")
    is_answer_only = raw.get("kind") == "quiz_answer_only"
    provider = str(raw.get("provider") or "")
    model = str(raw.get("model") or "")
    results: list[AnswerSuggestion] = []
    for index, item in enumerate(answers, start=1):
        if not isinstance(item, dict):
            continue
        if is_answer_only:
            confidence = 1.0
            rationale = f"Selected from answer-only file generated by {provider} {model}.".strip()
            question = ""
        else:
            try:
                confidence = float(item.get("confidence", 0.0))
            except (TypeError, ValueError):
                confidence = 0.0
            rationale = str(item.get("rationale") or "")
            question = str(item.get("question") or "")
        results.append(
            AnswerSuggestion(
                id=str(item.get("id") or item.get("question_id") or item.get("question_number") or index),
                question=question,
                answer=str(item.get("answer") or ""),
                confidence=max(0.0, min(1.0, confidence)),
                rationale=rationale,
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


def extract_question_input_profiles(page) -> dict[int, QuestionInputProfile]:
    payload = page.evaluate(
        """
        () => {
          const roots = Array.from(document.querySelectorAll('.que, .question, [id^="question-"]'));
          const questionRoots = roots.length ? roots : [document.querySelector('main') || document.body];
          const openSelector = [
            'textarea',
            'input[type="text"]',
            'input[type="number"]',
            'input[type="email"]',
            'input[type="url"]',
            'input[type="search"]',
            'input:not([type])',
            '[contenteditable="true"]'
          ].join(',');
          return questionRoots.map((root, questionIndex) => {
            const choiceInputs = Array.from(root.querySelectorAll('input[type="radio"], input[type="checkbox"]'));
            const openInputs = Array.from(root.querySelectorAll(openSelector)).filter((input) => {
              const type = (input.getAttribute('type') || '').toLowerCase();
              return !['hidden', 'submit', 'button', 'reset'].includes(type);
            });
            return {
              question_index: questionIndex + 1,
              choice_count: choiceInputs.length,
              open_input_count: openInputs.length,
            };
          });
        }
        """
    )
    profiles: dict[int, QuestionInputProfile] = {}
    for item in payload or []:
        if not isinstance(item, dict):
            continue
        question_index = int(item.get("question_index") or 0)
        if not question_index:
            continue
        profiles[question_index] = QuestionInputProfile(
            question_index=question_index,
            choice_count=int(item.get("choice_count") or 0),
            open_input_count=int(item.get("open_input_count") or 0),
        )
    return profiles


def options_for_question(options: list[PageOption], question_id: str) -> list[PageOption]:
    try:
        question_index = int(question_id)
    except ValueError:
        return options
    scoped = [option for option in options if option.question_index == question_index]
    return scoped


def is_open_ended_question(question_id: str, profiles: dict[int, QuestionInputProfile]) -> bool:
    try:
        question_index = int(question_id)
    except ValueError:
        return False
    profile = profiles.get(question_index)
    if profile is None:
        return False
    return profile.open_input_count > 0 and profile.choice_count == 0


def choose_unique_match(
    suggestion: AnswerSuggestion,
    options: list[PageOption],
    min_confidence: float,
    match_threshold: float,
) -> tuple[PageOption | None, str]:
    if suggestion.confidence < min_confidence:
        return None, f"confidence {suggestion.confidence:.2f} is below threshold {min_confidence:.2f}"

    normalized_answer = answer_for_matching(suggestion.answer)
    label = option_label(normalized_answer)
    candidates = options_for_question(options, suggestion.id)
    scored: list[PageOption] = []
    for option in candidates:
        score = similarity(normalized_answer, option.text)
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

    if label:
        label_index = ord(label) - ord("A") + 1
        labeled_matches = [
            item
            for item in scored
            if option_label(item.text) == label or item.option_index == label_index
        ]
        if labeled_matches:
            labeled_best = sorted(labeled_matches, key=lambda item: item.score, reverse=True)[0]
            if labeled_best.score >= match_threshold:
                return labeled_best, ""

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
    target = locator.first
    target.click(timeout=10000)
    try:
        target.wait_for(state="attached", timeout=2000)
        if target.is_checked(timeout=2000):
            return
    except Exception:
        pass

    try:
        page.locator(f"label[for={json.dumps(option.input_id)}]").first.click(timeout=3000)
        if target.is_checked(timeout=2000):
            return
    except Exception:
        pass

    try:
        page.evaluate(
            """
            (inputId) => {
              const input = document.getElementById(inputId);
              if (!input) return false;
              input.click();
              input.dispatchEvent(new Event('input', { bubbles: true }));
              input.dispatchEvent(new Event('change', { bubbles: true }));
              return input.checked === true;
            }
            """,
            option.input_id,
        )
        if target.is_checked(timeout=2000):
            return
    except Exception:
        pass

    raise RuntimeError(f"Clicked option but it did not become selected: {option.input_id}")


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


def is_transient_navigation_error(message: str) -> bool:
    lowered = str(message or "").lower()
    return any(
        marker in lowered
        for marker in (
            "execution context was destroyed",
            "most likely because of a navigation",
            "target closed",
            "frame was detached",
        )
    )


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
        if is_transient_navigation_error(str(exc)):
            return "", "score_not_found"
        return "", f"score_read_failed: {exc}"
    if score:
        return str(score), "score_found"
    return "", "score_not_found"


def is_result_or_review_page(page) -> bool:
    lowered = page.url.lower()
    if any(marker in lowered for marker in ("review.php", "view.php")):
        return True
    try:
        text = page.locator("body").inner_text(timeout=1000)
    except Exception:
        return False
    return any(marker in text for marker in ("分數", "成績", "得分", "作答完成", "檢閱", "Score", "Grade"))


def wait_for_score_page(page, timeout_seconds: int, poll_seconds: int, start_url: str = "") -> tuple[str, str]:
    deadline = datetime.now().timestamp() + timeout_seconds
    last_status = "score_not_found"
    last_url = ""
    saw_submit_flow = False
    normalized_start_url = (start_url or "").strip()
    while datetime.now().timestamp() < deadline:
        try:
            page.wait_for_load_state("networkidle", timeout=1500)
        except PlaywrightTimeoutError:
            pass
        current_url = page.url
        lowered_url = current_url.lower()
        if current_url != last_url:
            last_url = current_url
            if normalized_start_url and current_url != normalized_start_url:
                saw_submit_flow = True
            if "summary.php" in lowered_url:
                saw_submit_flow = True
                print("偵測到測驗確認頁，請繼續在瀏覽器手動按「完成作答」並確認提交。")
        score, status = extract_score(page)
        if status == "score_found" and "summary.php" not in lowered_url and (
            saw_submit_flow or not normalized_start_url or current_url != normalized_start_url
        ):
            return score, status
        if status == "score_found":
            last_status = "score_found_before_submit"
        else:
            last_status = status
        if status.startswith("score_read_failed") and not is_transient_navigation_error(status):
            return "", status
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
        start_url = page.url
        score, score_status = wait_for_score_page(
            page,
            timeout_seconds=args.score_wait_seconds,
            poll_seconds=args.score_poll_seconds,
            start_url=start_url,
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


def apply_one_quiz(page, answers_path: Path, args) -> list[ApplyResult]:
    quiz_dir = answers_path.parent
    suggestions = load_answer_suggestions(answers_path)
    quiz_url = load_quiz_url(quiz_dir)
    print("")
    print(f"Using answer file: {answers_path.name}")
    print(f"Opening quiz page: {quiz_url}")
    goto_with_wait(page, quiz_url)
    try:
        page.wait_for_timeout(800)
    except Exception:
        pass

    options = extract_page_options(page)
    profiles = extract_question_input_profiles(page)
    print(f"Found {len(options)} selectable option(s) on page.")
    open_ended_count = sum(1 for profile in profiles.values() if profile.open_input_count > 0 and profile.choice_count == 0)
    if open_ended_count:
        print(f"Found {open_ended_count} open-ended/non-choice question(s). These will be skipped.")
    if contains_submit_controls(page):
        print("Submit controls are present on this page. This tool will not click them.")

    results: list[ApplyResult] = []
    skipped_open_ended = False
    applied_choice_answer = False
    for suggestion in suggestions:
        if args.skip_open_ended and is_open_ended_question(suggestion.id, profiles):
            print(f"Question {suggestion.id}: skipped open-ended/non-choice question.")
            skipped_open_ended = True
            results.append(
                ApplyResult(
                    quiz_dir=str(quiz_dir),
                    question_id=suggestion.id,
                    answer=suggestion.answer,
                    confidence=suggestion.confidence,
                    status="skipped_open_ended",
                    dry_run=args.dry_run,
                    rationale=suggestion.rationale,
                    note="Open-ended/non-choice question detected. The tool does not auto-fill free-response answers.",
                )
            )
            continue
        matched, note = choose_unique_match(
            suggestion,
            options,
            min_confidence=args.min_confidence,
            match_threshold=args.match_threshold,
        )
        if matched is None:
            print(f"Question {suggestion.id}: needs manual review ({note})")
            if args.skip_open_ended and "no selectable options" in note.lower():
                skipped_open_ended = True
                status = "skipped_open_ended"
                note = "No selectable options found; treated as open-ended/non-choice and skipped."
            else:
                status = "needs_manual_review"
            results.append(
                ApplyResult(
                    quiz_dir=str(quiz_dir),
                    question_id=suggestion.id,
                    answer=suggestion.answer,
                    confidence=suggestion.confidence,
                    status=status,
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
        if status in {"would_click", "clicked"}:
            applied_choice_answer = True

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
    if skipped_open_ended and args.skip_open_ended and not applied_choice_answer:
        print("")
        print("Skipped open-ended/non-choice question(s), and no selectable answers were applied. Continuing to next quiz.")
        results.append(
            ApplyResult(
                quiz_dir=str(quiz_dir),
                question_id="__quiz_skip_open_ended__",
                answer="",
                confidence=0.0,
                status="skipped_quiz_due_to_open_ended",
                dry_run=args.dry_run,
                note="Skipped waiting for manual submission because this quiz contains open-ended/non-choice questions.",
                final_url=page.url,
                score_status="score_read_skipped",
            )
        )
        return results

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
    parser.add_argument("--skip-open-ended", action=argparse.BooleanOptionalAction, default=True, help="Skip open-ended/non-choice questions and continue to the next quiz. Default: true.")
    parser.add_argument(
        "--answer-source",
        choices=["quiz_answers", "answer_only_latest", "answer_only_provider"],
        default="quiz_answers",
        help="Which local answer file to apply. Default: quiz_answers.",
    )
    parser.add_argument("--answer-provider", help="Provider/provider_slug to use with --answer-source answer_only_provider.")
    parser.add_argument("--answer-model", help="Model to use with --answer-source answer_only_provider.")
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

    answer_files = find_answer_files(content_root, args)
    if not answer_files:
        print(f"No matching quiz answer files found under: {content_root}")
        return 1

    print(f"Found {len(answer_files)} quiz answer file(s).")
    all_results: list[ApplyResult] = []
    with sync_playwright() as playwright:
        browser, context = launch_context(playwright, config, use_session=True)
        page = context.new_page()
        for answers_path in answer_files:
            try:
                all_results.extend(apply_one_quiz(page, answers_path, args))
                write_logs(content_root, all_results)
            except Exception as exc:
                quiz_dir = answers_path.parent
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
