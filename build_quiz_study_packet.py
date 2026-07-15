from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def transcript_files(section_dir: Path) -> list[Path]:
    files = []
    for path in section_dir.rglob("transcript.json"):
        if "quiz" in {part.lower() for part in path.parts}:
            continue
        files.append(path)
    return sorted(files, key=lambda path: str(path).lower())


def clean_text(text: str) -> str:
    lines = [line.strip() for line in str(text).replace("\r", "\n").split("\n")]
    return "\n".join(line for line in lines if line)


def compact_text(text: str, limit: int) -> str:
    text = clean_text(text)
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n\n[內容過長，已截斷。請打開原始 transcript.json 查看完整逐字稿。]"


def likely_question_lines(text: str) -> list[str]:
    markers = ["?", "？", "下列", "何者", "哪", "請問", "選擇", "填入", "說明", "為什麼", "如何"]
    lines = clean_text(text).splitlines()
    results = []
    for line in lines:
        if any(marker in line for marker in markers):
            results.append(line)
    return results[:80]


def build_packet(quiz_json: Path, section_dir: Path, output: Path, transcript_limit: int) -> None:
    quiz = read_json(quiz_json)
    transcripts = [read_json(path) for path in transcript_files(section_dir)]

    quiz_text = clean_text(quiz.get("after_text") or quiz.get("overview_text") or "")
    question_lines = likely_question_lines(quiz_text)

    lines = [
        "# 測驗答題輔助包",
        "",
        "用途：協助你用課程影片逐字稿理解測驗內容、定位相關概念與自行作答。",
        "",
        "限制：此檔不直接產生可提交答案；請你自行判斷、填寫與提交。",
        "",
        "## 測驗資訊",
        "",
        f"- 單元：{quiz.get('section', '')}",
        f"- 測驗：{quiz.get('title', '')}",
        f"- 測驗頁：{quiz.get('quiz_url') or quiz.get('url', '')}",
        f"- 點擊後頁：{quiz.get('after_url') or quiz.get('final_url', '')}",
        "",
        "## 測驗頁可見文字",
        "",
        "```text",
        compact_text(quiz_text, 12000),
        "```",
        "",
    ]

    if question_lines:
        lines.extend(["## 疑似題目或關鍵句", ""])
        for item in question_lines:
            lines.append(f"- {item}")
        lines.append("")

    lines.extend(["## 同單元影片逐字稿", ""])
    if not transcripts:
        lines.append("未在指定單元資料夾找到 transcript.json。")
    for index, transcript in enumerate(transcripts, start=1):
        title = Path(transcript.get("source_file") or transcript.get("title") or f"video-{index}").stem
        if transcript.get("title"):
            title = transcript["title"]
        lines.extend(
            [
                f"### {index}. {title}",
                "",
                f"- YouTube ID：{transcript.get('youtube_id', '')}",
                f"- 來源：{transcript.get('source', '')}",
                "",
                "```text",
                compact_text(transcript.get("text", ""), transcript_limit),
                "```",
                "",
            ]
        )

    lines.extend(
        [
            "## 給 AI 的安全提示詞",
            "",
            "```text",
            "請根據上方測驗頁可見文字與同單元影片逐字稿，協助我學習並自行完成作答。",
            "",
            "請輸出：",
            "1. 測驗可能涵蓋的觀念",
            "2. 每個疑似題目或關鍵句對應到哪些影片內容",
            "3. 相關逐字稿片段摘要",
            "4. 答題思路與排除錯誤選項的方法",
            "5. 我應該回到哪個影片或概念確認",
            "",
            "限制：",
            "- 不要直接給出可提交答案",
            "- 如果資訊不足，請指出需要我補充的題目或選項",
            "- 如果有多選題，請用概念解釋引導我自己判斷",
            "```",
            "",
        ]
    )

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote: {output}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a quiz study packet from quiz capture and section transcripts.")
    parser.add_argument("--quiz-json", type=Path, required=True, help="Path to quiz_navigation_qa.json or quiz_overview.json.")
    parser.add_argument("--section-dir", type=Path, required=True, help="Section folder containing transcript.json files.")
    parser.add_argument("--output", type=Path, help="Output markdown path. Defaults beside quiz JSON.")
    parser.add_argument("--transcript-limit", type=int, default=10000, help="Max characters per transcript in the packet.")
    args = parser.parse_args()

    output = args.output or (args.quiz_json.parent / "study_packet.md")
    build_packet(args.quiz_json.resolve(), args.section_dir.resolve(), output.resolve(), args.transcript_limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
