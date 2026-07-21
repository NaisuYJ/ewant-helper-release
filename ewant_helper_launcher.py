from __future__ import annotations

import os
from pathlib import Path
import sys


TOOL_MODULES = {
    "gui": "gui_app",
    "run_weekly": "run_weekly",
    "build_week_content": "build_week_content",
    "inspect_week_videos": "inspect_week_videos",
    "mark_week_complete": "mark_week_complete",
    "inspect_week_quizzes": "inspect_week_quizzes",
    "qa_quiz_navigation": "qa_quiz_navigation",
    "transcribe_youtube": "transcribe_youtube",
    "compare_quiz_answers": "compare_quiz_answers",
    "apply_quiz_answers": "apply_quiz_answers",
}


def configure_playwright_browsers() -> None:
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        return

    exe_dir = Path(sys.executable).resolve().parent
    candidates = [
        exe_dir / "ms-playwright",
        exe_dir / "_internal" / "ms-playwright",
    ]
    for candidate in candidates:
        if candidate.exists():
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(candidate)
            return


def main() -> int:
    configure_playwright_browsers()

    if len(sys.argv) >= 3 and sys.argv[1] == "--tool":
        tool_name = sys.argv[2]
        module_name = TOOL_MODULES.get(tool_name)
        if module_name is None:
            print(f"Unknown tool: {tool_name}", file=sys.stderr)
            return 2
        sys.argv = [f"{tool_name}.exe", *sys.argv[3:]]
        module = __import__(module_name)
        return int(module.main())

    from gui_app import main as gui_main

    return int(gui_main())


if __name__ == "__main__":
    raise SystemExit(main())
