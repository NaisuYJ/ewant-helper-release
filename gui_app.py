from __future__ import annotations

import argparse
import json
import os
import queue
import re
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import perf_counter
from tkinter import BooleanVar, StringVar, Tk, filedialog, messagebox, ttk
import tkinter as tk


IS_FROZEN = bool(getattr(sys, "frozen", False))
ROOT = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
ENV_PATH = ROOT / ".env"
DEFAULT_TRANSCRIBE_MODEL = "gpt-4o-mini-transcribe"
DEFAULT_TRANSCRIBE_ENGINE = "openai"
DEFAULT_QUIZ_MODEL = "gpt-4.1-mini"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_AI_API_TYPE = "openai_responses"
AI_PROVIDER_PRESETS = {
    "OpenAI": {
        "api_type": "openai_responses",
        "base_url": DEFAULT_OPENAI_BASE_URL,
        "models": ["gpt-4.1-mini", "gpt-4o-mini", "gpt-5.6-terra"],
    },
    "DeepSeek": {
        "api_type": "openai_chat",
        "base_url": "https://api.deepseek.com",
        "models": ["deepseek-v4-flash", "deepseek-v4-pro"],
    },
    "Google Gemini": {
        "api_type": "gemini",
        "base_url": DEFAULT_GEMINI_BASE_URL,
        "models": ["gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite"],
    },
    "Custom": {
        "api_type": DEFAULT_AI_API_TYPE,
        "base_url": DEFAULT_OPENAI_BASE_URL,
        "models": [DEFAULT_QUIZ_MODEL],
    },
}
AI_API_TYPE_OPTIONS = ["openai_responses", "openai_chat", "gemini"]
TRANSCRIBE_PROVIDER_PRESETS = {
    "OpenAI": {
        "engine": "openai",
        "models": ["gpt-4o-mini-transcribe", "gpt-4o-transcribe", "whisper-1"],
    },
    "Google Gemini": {
        "engine": "gemini",
        "models": ["gemini-3.5-flash", "gemini-3.1-flash-lite", "gemini-2.5-flash", "gemini-2.5-flash-lite"],
    },
    "Local Whisper": {
        "engine": "whisper",
        "models": ["base", "small", "medium", "large"],
    },
}
TRANSCRIBE_ENGINE_OPTIONS = ["openai", "gemini", "whisper"]


@dataclass(frozen=True)
class CommandSpec:
    name: str
    command: list[str]
    load_score_after: bool = True
    load_compare_after: bool = False


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def save_env(path: Path, values: dict[str, str]) -> None:
    api_key = values.get("AI_API_KEY", values.get("OPENAI_API_KEY", ""))
    lines = [
        f"AI_API_KEY={api_key}",
        f"GEMINI_API_KEY={values.get('GEMINI_API_KEY', '')}",
        f"GEMINI_BASE_URL={values.get('GEMINI_BASE_URL', DEFAULT_GEMINI_BASE_URL)}",
        f"TRANSCRIBE_ENGINE={values.get('TRANSCRIBE_ENGINE', DEFAULT_TRANSCRIBE_ENGINE)}",
        f"TRANSCRIBE_MODEL={values.get('TRANSCRIBE_MODEL', DEFAULT_TRANSCRIBE_MODEL)}",
        f"OPENAI_MODEL={values.get('OPENAI_MODEL', DEFAULT_QUIZ_MODEL)}",
        f"OPENAI_BASE_URL={values.get('OPENAI_BASE_URL', DEFAULT_OPENAI_BASE_URL)}",
        f"AI_API_TYPE={values.get('AI_API_TYPE', DEFAULT_AI_API_TYPE)}",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def looks_like_local_path(value: str) -> bool:
    text = (value or "").strip().strip('"').strip("'")
    if not text:
        return False
    if re.match(r"^[A-Za-z]:[\\/]", text):
        return True
    if text.startswith(("/", "\\")):
        return True
    return "\\" in text or ("/" in text and not text.startswith(("http://", "https://")))


def detect_ai_provider(base_url: str, api_type: str, model: str) -> str:
    base_url_lower = base_url.lower()
    model_lower = model.lower()
    api_type = api_type.strip().lower()
    if api_type == "gemini" or "generativelanguage.googleapis.com" in base_url_lower or model_lower.startswith("gemini-"):
        return "Google Gemini"
    if "deepseek.com" in base_url_lower or model_lower.startswith("deepseek-"):
        return "DeepSeek"
    if api_type == "openai_responses" and "api.openai.com" in base_url_lower:
        return "OpenAI"
    return "Custom"


def detect_transcribe_provider(engine: str, model: str) -> str:
    engine = (engine or DEFAULT_TRANSCRIBE_ENGINE).strip().lower()
    model = (model or DEFAULT_TRANSCRIBE_MODEL).strip().lower()
    if engine == "gemini" or model.startswith("gemini-"):
        return "Google Gemini"
    if engine == "whisper":
        return "Local Whisper"
    return "OpenAI"


def python_executable() -> str:
    if IS_FROZEN:
        return sys.executable
    venv_python = ROOT / ".venv" / "Scripts" / "python.exe"
    if venv_python.exists():
        return str(venv_python)
    return sys.executable


def script_command(script_name: str, *args: str) -> list[str]:
    if IS_FROZEN:
        runner = ROOT / "ewant-helper-runner.exe"
        executable = runner if runner.exists() else Path(sys.executable)
        return [str(executable), "--tool", Path(script_name).stem, *args]
    return [python_executable(), script_name, *args]


def quote_command(command: list[str]) -> str:
    return subprocess.list2cmdline(command)


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


class WorkflowOptions:
    def __init__(self) -> None:
        self.fetch_course = True
        self.video_sources = True
        self.fast_video_source_scan = True
        self.reuse_video_sources = True
        self.video_source_workers = 3
        self.mark_complete = True
        self.quizzes = True
        self.quiz_navigation = True
        self.question_pages = True
        self.transcribe = True
        self.prefer_youtube_captions = True
        self.allow_audio_download = True
        self.solve_quizzes = True
        self.export_answer_only = True
        self.compare_ai_answers = False
        self.compare_only = False
        self.apply_answers = True
        self.apply_dry_run = False
        self.apply_require_confirm = False
        self.apply_pause_each_quiz = True
        self.apply_read_score = True
        self.apply_skip_open_ended = True
        self.apply_answer_source = "quiz_answers"
        self.apply_answer_provider = ""
        self.apply_answer_model = ""


def build_full_workflow_command(
    week_keyword: str,
    transcribe_engine: str,
    transcribe_model: str,
    quiz_model: str,
    options: WorkflowOptions,
) -> list[str]:
    command = script_command(
        "build_week_content.py",
        "--week-keyword",
        week_keyword,
    )
    if not options.fetch_course:
        command.append("--skip-fetch")
    if not options.video_sources:
        command.append("--skip-video-sources")
    else:
        command.extend(["--video-source-workers", str(max(1, int(options.video_source_workers or 3)))])
        command.append("--reuse-video-sources" if options.reuse_video_sources else "--no-reuse-video-sources")
        if options.fast_video_source_scan:
            command.extend(["--fast-video-source-scan", "--wait-ms", "500"])
    if not options.mark_complete:
        command.append("--skip-mark-complete")
    if not options.quizzes:
        command.append("--skip-quizzes")
    if options.quiz_navigation:
        command.append("--run-quiz-navigation-qa")
    if options.question_pages:
        command.append("--capture-question-pages")
    if not options.transcribe:
        command.append("--skip-transcribe")
    command.extend(
        [
            "--caption-languages",
            "zh-Hant,zh-TW,zh,zh-Hans,en",
            "--engine",
            transcribe_engine or DEFAULT_TRANSCRIBE_ENGINE,
            "--model",
            transcribe_model or DEFAULT_TRANSCRIBE_MODEL,
            "--language",
            "zh",
            "--chunk-seconds",
            "300",
        ]
    )
    if not options.prefer_youtube_captions:
        command.append("--skip-captions")
    command.append("--allow-audio-download" if options.allow_audio_download else "--no-allow-audio-download")
    if options.solve_quizzes:
        command.extend(["--solve-quizzes", "--quiz-solver", "ai", "--quiz-output-format", "both"])
    if options.export_answer_only:
        command.extend(["--export-answer-only", "--answer-only-output-format", "both"])
    if options.compare_ai_answers:
        command.extend(["--compare-ai-answers", "--compare-output-format", "both"])
    if options.compare_only:
        return script_command(
            "build_week_content.py",
            "--week-keyword",
            week_keyword,
            "--compare-only",
            "--compare-output-format",
            "both",
        )
    if options.apply_answers:
        command.append("--apply-quiz-answers")
        command.append("--apply-dry-run" if options.apply_dry_run else "--no-apply-dry-run")
        command.append("--apply-require-confirm" if options.apply_require_confirm else "--no-apply-require-confirm")
        command.append("--apply-pause-after-each-quiz" if options.apply_pause_each_quiz else "--no-apply-pause-after-each-quiz")
        command.append("--apply-read-score-after-submit" if options.apply_read_score else "--no-apply-read-score-after-submit")
        command.append("--apply-skip-open-ended" if options.apply_skip_open_ended else "--no-apply-skip-open-ended")
        command.extend(["--apply-answer-source", options.apply_answer_source])
        if options.apply_answer_provider:
            command.extend(["--apply-answer-provider", options.apply_answer_provider])
        if options.apply_answer_model:
            command.extend(["--apply-answer-model", options.apply_answer_model])
    return command


def default_full_workflow_command() -> list[str]:
    return build_full_workflow_command("第一週", DEFAULT_TRANSCRIBE_ENGINE, DEFAULT_TRANSCRIBE_MODEL, DEFAULT_QUIZ_MODEL, WorkflowOptions())


class EwantHelperGui:
    def __init__(self, root: Tk) -> None:
        self.root = root
        self.root.title("ewant-helper 桌面工具")
        self.root.geometry("1180x760")
        self.root.minsize(920, 560)
        self.log_queue: queue.Queue[str] = queue.Queue()
        self.process: subprocess.Popen[str] | None = None
        self.config = load_json(CONFIG_PATH)
        self.env = load_env(ENV_PATH)

        self.course_url = StringVar(value=str(self.config.get("course_url", "")))
        self.course_name = StringVar(value=str(self.config.get("course_name", "")))
        self.api_key = StringVar(value=self.env.get("AI_API_KEY", self.env.get("OPENAI_API_KEY", "")))
        self.week_keyword = StringVar(value="第一週")
        self.transcribe_engine = StringVar(value=self.env.get("TRANSCRIBE_ENGINE", DEFAULT_TRANSCRIBE_ENGINE))
        self.transcribe_model = StringVar(value=self.env.get("TRANSCRIBE_MODEL", DEFAULT_TRANSCRIBE_MODEL))
        self.transcribe_provider = StringVar(
            value=detect_transcribe_provider(self.transcribe_engine.get(), self.transcribe_model.get())
        )
        self.quiz_model = StringVar(value=self.env.get("OPENAI_MODEL", DEFAULT_QUIZ_MODEL))
        self.openai_base_url = StringVar(value=self.env.get("OPENAI_BASE_URL", DEFAULT_OPENAI_BASE_URL))
        self.ai_api_type = StringVar(value=self.env.get("AI_API_TYPE", DEFAULT_AI_API_TYPE))
        self.ai_provider = StringVar(
            value=detect_ai_provider(self.openai_base_url.get(), self.ai_api_type.get(), self.quiz_model.get())
        )
        self.status_text = StringVar(value="尚未執行")
        self.output_dir = StringVar(value=str(ROOT / self.config.get("output_dir", "data/courses")))
        self.elapsed_summary = StringVar(value="尚未執行流程")
        self.answer_source_label = StringVar(value="一般 quiz_answers.json（最後一次完整答案）")
        self.video_source_workers = StringVar(value="3")
        self.workflow_options_expanded = False
        self.workflow_options_toggle_text = StringVar(value="顯示勾選功能 ▼")
        self.answer_source_map: dict[str, tuple[str, str, str]] = {
            self.answer_source_label.get(): ("quiz_answers", "", "")
        }

        self.vars: dict[str, BooleanVar] = {}
        self.option_checks: dict[str, ttk.Checkbutton] = {}
        self._build_layout()
        self._poll_log_queue()

    def _build_layout(self) -> None:
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)
        outer.rowconfigure(0, weight=1)
        outer.columnconfigure(0, weight=1)

        paned = tk.PanedWindow(outer, orient=tk.HORIZONTAL, sashwidth=8, sashrelief=tk.RAISED, bd=0)
        paned.grid(row=0, column=0, sticky="nsew")

        left_host = ttk.Frame(paned)
        left_host.columnconfigure(0, weight=1)
        left_host.rowconfigure(0, weight=1)
        left_canvas = tk.Canvas(left_host, highlightthickness=0, width=540)
        left_scroll = ttk.Scrollbar(left_host, orient=tk.VERTICAL, command=left_canvas.yview)
        left_canvas.grid(row=0, column=0, sticky="nsew")
        left_scroll.grid(row=0, column=1, sticky="ns")
        left = ttk.Frame(left_canvas)
        left_host_window = left_canvas.create_window((0, 0), window=left, anchor="nw")
        left_canvas.configure(yscrollcommand=left_scroll.set)
        left.bind("<Configure>", lambda event: left_canvas.configure(scrollregion=left_canvas.bbox("all")))
        left_canvas.bind("<Configure>", lambda event: left_canvas.itemconfigure(left_host_window, width=event.width))

        def scroll_left(event: tk.Event) -> str:
            if getattr(event, "num", None) == 4:
                left_canvas.yview_scroll(-3, "units")
            elif getattr(event, "num", None) == 5:
                left_canvas.yview_scroll(3, "units")
            else:
                delta = getattr(event, "delta", 0)
                if delta:
                    left_canvas.yview_scroll(int(-1 * (delta / 120)), "units")
            return "break"

        def bind_left_scroll(_event: tk.Event) -> None:
            self.root.bind_all("<MouseWheel>", scroll_left)
            self.root.bind_all("<Button-4>", scroll_left)
            self.root.bind_all("<Button-5>", scroll_left)

        def unbind_left_scroll(_event: tk.Event) -> None:
            self.root.unbind_all("<MouseWheel>")
            self.root.unbind_all("<Button-4>")
            self.root.unbind_all("<Button-5>")

        left_host.bind("<Enter>", bind_left_scroll)
        left_host.bind("<Leave>", unbind_left_scroll)

        right = ttk.Frame(paned)
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)
        paned.add(left_host, minsize=380, stretch="always")
        paned.add(right, minsize=430, stretch="always")
        self.root.after(100, lambda: paned.sash_place(0, 540, 0))

        right_paned = tk.PanedWindow(right, orient=tk.VERTICAL, sashwidth=8, sashrelief=tk.RAISED, bd=0)
        right_paned.grid(row=0, column=0, sticky="nsew")
        right_top = ttk.Frame(right_paned)
        right_top.rowconfigure(2, weight=1)
        right_top.columnconfigure(0, weight=1)
        right_bottom = ttk.Frame(right_paned)
        right_bottom.rowconfigure(0, weight=1)
        right_bottom.columnconfigure(0, weight=1)
        right_paned.add(right_top, minsize=220, stretch="always")
        right_paned.add(right_bottom, minsize=160, stretch="never")
        self.root.after(150, lambda: right_paned.sash_place(0, 0, 500))

        self._settings_section(left)
        self._login_section(left)
        self._workflow_section(left)
        self._action_section(left)
        self._status_section(right_top)
        self._results_section(right_bottom)
        self.refresh_answer_sources()

    def _settings_section(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="初始設定", padding=10)
        box.pack(fill=tk.X, pady=(0, 10))
        self._entry(box, "課程網址", self.course_url, 0, show=None)
        self._entry(box, "課程名稱", self.course_name, 1, show=None)
        self._entry(box, "AI API Key", self.api_key, 2, show="*")
        self._entry(box, "週次", self.week_keyword, 3, show=None)
        self._combo(box, "轉錄服務", self.transcribe_provider, 4, list(TRANSCRIBE_PROVIDER_PRESETS.keys()), readonly=True)
        self.transcribe_model_combo = self._combo(
            box,
            "轉錄模型",
            self.transcribe_model,
            5,
            self.transcribe_model_options_for_provider(self.transcribe_provider.get()),
            readonly=False,
        )
        self.transcribe_engine_combo = self._combo(box, "轉錄 API 類型", self.transcribe_engine, 6, TRANSCRIBE_ENGINE_OPTIONS, readonly=True)
        self._combo(box, "AI 服務", self.ai_provider, 7, list(AI_PROVIDER_PRESETS.keys()), readonly=True)
        self.quiz_model_combo = self._combo(
            box,
            "解題模型",
            self.quiz_model,
            8,
            self.model_options_for_provider(self.ai_provider.get()),
            readonly=False,
        )
        self._entry(box, "AI Base URL", self.openai_base_url, 9, show=None)
        self.ai_api_type_combo = self._combo(box, "AI API 類型", self.ai_api_type, 10, AI_API_TYPE_OPTIONS, readonly=True)
        ttk.Label(box, text="輸出資料夾").grid(row=11, column=0, sticky="w", pady=3)
        ttk.Entry(box, textvariable=self.output_dir, width=34, state="readonly").grid(row=11, column=1, sticky="ew", pady=3)
        ttk.Button(box, text="儲存設定", command=lambda: self.save_settings(show_notice=True)).grid(row=12, column=1, sticky="e", pady=(8, 0))
        box.columnconfigure(1, weight=1)

    def _entry(self, parent: ttk.Frame, label: str, variable: StringVar, row: int, show: str | None) -> None:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        ttk.Entry(parent, textvariable=variable, width=34, show=show).grid(row=row, column=1, sticky="ew", pady=3)

    def _combo(
        self,
        parent: ttk.Frame,
        label: str,
        variable: StringVar,
        row: int,
        values: list[str],
        readonly: bool,
    ) -> ttk.Combobox:
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        combo = ttk.Combobox(parent, textvariable=variable, values=values, width=32, state="readonly" if readonly else "normal")
        combo.grid(row=row, column=1, sticky="ew", pady=3)
        if label == "AI 服務":
            combo.bind("<<ComboboxSelected>>", self.on_ai_provider_changed)
        elif label == "轉錄服務":
            combo.bind("<<ComboboxSelected>>", self.on_transcribe_provider_changed)
        elif label in {"解題模型", "AI API 類型"}:
            combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh_command_preview())
        elif label in {"轉錄模型", "轉錄 API 類型"}:
            combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh_command_preview())
        return combo

    def model_options_for_provider(self, provider: str) -> list[str]:
        return list(AI_PROVIDER_PRESETS.get(provider, AI_PROVIDER_PRESETS["Custom"])["models"])

    def transcribe_model_options_for_provider(self, provider: str) -> list[str]:
        return list(TRANSCRIBE_PROVIDER_PRESETS.get(provider, TRANSCRIBE_PROVIDER_PRESETS["OpenAI"])["models"])

    def on_transcribe_provider_changed(self, _event: tk.Event | None = None) -> None:
        preset = TRANSCRIBE_PROVIDER_PRESETS.get(self.transcribe_provider.get(), TRANSCRIBE_PROVIDER_PRESETS["OpenAI"])
        self.transcribe_engine.set(str(preset["engine"]))
        models = list(preset["models"])
        if hasattr(self, "transcribe_model_combo"):
            self.transcribe_model_combo.configure(values=models)
        if self.transcribe_model.get() not in models:
            self.transcribe_model.set(models[0])
        self.refresh_command_preview()

    def on_ai_provider_changed(self, _event: tk.Event | None = None) -> None:
        preset = AI_PROVIDER_PRESETS.get(self.ai_provider.get(), AI_PROVIDER_PRESETS["Custom"])
        self.ai_api_type.set(str(preset["api_type"]))
        self.openai_base_url.set(str(preset["base_url"]))
        models = list(preset["models"])
        if hasattr(self, "quiz_model_combo"):
            self.quiz_model_combo.configure(values=models)
        if self.quiz_model.get() not in models:
            self.quiz_model.set(models[0])
        self.refresh_command_preview()

    def _login_section(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="登入", padding=10)
        box.pack(fill=tk.X, pady=(0, 10))
        state = "已儲存登入狀態" if self.session_exists() else "尚未登入"
        ttk.Label(box, text=f"登入狀態：{state}").pack(anchor="w")
        ttk.Label(box, text="瀏覽器開啟後請手動登入；登入完成後會自動偵測並儲存登入狀態。").pack(anchor="w", pady=(4, 8))
        row = ttk.Frame(box)
        row.pack(fill=tk.X)
        ttk.Button(row, text="第一次登入 ewant", command=self.run_login).pack(side=tk.LEFT)
        ttk.Button(row, text="重新登入", command=self.run_login).pack(side=tk.LEFT, padx=6)
        ttk.Button(row, text="人工確認 / 繼續（備用）", command=self.send_enter_to_process).pack(side=tk.LEFT)

    def _workflow_section(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="完整流程功能勾選", padding=10)
        box.pack(fill=tk.X, pady=(0, 10))
        box.columnconfigure(0, weight=1)
        box.columnconfigure(1, weight=1)

        preset_row = ttk.Frame(box)
        preset_row.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        preset_row.columnconfigure(0, weight=1)
        preset_row.columnconfigure(1, weight=1)
        ttk.Button(preset_row, text="套用：第一次取得課程資料", command=self.apply_first_fetch_preset).grid(row=0, column=0, sticky="ew", padx=(0, 3), pady=2)
        ttk.Button(preset_row, text="套用：只換第二個 AI 解題", command=self.apply_second_ai_preset).grid(row=0, column=1, sticky="ew", padx=(3, 0), pady=2)
        ttk.Button(preset_row, text="套用：選定 AI 答案並輔助點選", command=self.apply_selected_answer_preset).grid(row=1, column=0, columnspan=2, sticky="ew", pady=2)
        ttk.Label(preset_row, text="按下後會自動調整下方勾選項。", foreground="#555555").grid(row=2, column=0, columnspan=2, sticky="w", pady=(3, 0))

        answer_row = ttk.Frame(box)
        answer_row.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        answer_row.columnconfigure(1, weight=1)
        ttk.Label(answer_row, text="要套用的答案來源").grid(row=0, column=0, sticky="w")
        self.answer_source_combo = ttk.Combobox(
            answer_row,
            textvariable=self.answer_source_label,
            values=list(self.answer_source_map.keys()),
            state="readonly",
            width=42,
        )
        self.answer_source_combo.grid(row=0, column=1, sticky="ew", padx=6)
        self.answer_source_combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh_command_preview())
        ttk.Button(answer_row, text="重新整理答案來源", command=self.refresh_answer_sources).grid(row=0, column=2, sticky="e")

        primary_items = [
            ("fetch_course", "抓取課程資料", True),
            ("video_sources", "擷取影片來源", True),
            ("fast_video_source_scan", "快速擷取影片來源（YouTube iframe）", True),
            ("reuse_video_sources", "已有影片來源時直接重用", True),
            ("mark_complete", "自動標記該週活動完成", True),
            ("transcribe", "產生影片逐字稿", True),
            ("prefer_youtube_captions", "優先使用 YouTube 內建字幕", True),
            ("allow_audio_download", "找不到字幕時下載音訊轉錄", True),
            ("quizzes", "擷取測驗首頁", True),
            ("quiz_navigation", "擷取測驗題目頁", True),
            ("question_pages", "擷取圖片題與題目頁內容", True),
            ("solve_quizzes", "AI 解題", True),
            ("export_answer_only", "產生純答案檔", True),
            ("compare_ai_answers", "比較不同 AI 答案", False),
            ("compare_only", "只比較答案，不執行完整流程", False),
            ("apply_answers", "輔助點選答案", True),
        ]
        apply_option_items = [
            ("apply_dry_run", "只模擬點選，不真的點答案", False),
            ("apply_require_confirm", "逐題確認後才點選", False),
            ("apply_pause_each_quiz", "每測驗完成後等待手動提交", True),
            ("apply_read_score", "自動偵測成績頁並讀取分數", True),
            ("apply_skip_open_ended", "遇到開放式題目自動跳過並接續下一個測驗", True),
        ]
        video_worker_row = ttk.Frame(box)
        video_worker_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        video_worker_row.columnconfigure(1, weight=1)
        ttk.Label(video_worker_row, text="影片來源並行數").grid(row=0, column=0, sticky="w")
        worker_spin = ttk.Spinbox(
            video_worker_row,
            from_=1,
            to=6,
            increment=1,
            textvariable=self.video_source_workers,
            width=8,
            command=self.refresh_command_preview,
        )
        worker_spin.grid(row=0, column=1, sticky="w", padx=6)
        worker_spin.bind("<KeyRelease>", lambda _event: self.refresh_command_preview())
        ttk.Label(video_worker_row, text="建議 3；不穩時改 1。", foreground="#555555").grid(row=0, column=2, sticky="w")

        self.workflow_checks_body = ttk.Frame(box)
        self.workflow_checks_body.grid(row=3, column=0, columnspan=2, sticky="ew")
        self.workflow_checks_body.columnconfigure(0, weight=1)
        self.workflow_checks_body.columnconfigure(1, weight=1)
        checks_body = self.workflow_checks_body

        row = 0
        for index, (key, text, default) in enumerate(primary_items):
            var = BooleanVar(value=default)
            self.vars[key] = var
            command = self.on_apply_options_changed if key == "apply_answers" else self.refresh_command_preview
            check = ttk.Checkbutton(checks_body, text=text, variable=var, command=command)
            check.grid(
                row=row + index,
                column=0,
                columnspan=2,
                sticky="ew",
                padx=(0, 16),
                pady=2,
            )
            self.option_checks[key] = check
        row += len(primary_items)
        ttk.Label(checks_body, text="輔助點選答案設定", foreground="#555555").grid(
            row=row,
            column=0,
            columnspan=2,
            sticky="w",
            pady=(8, 2),
        )
        row += 1
        for index, (key, text, default) in enumerate(apply_option_items):
            var = BooleanVar(value=default)
            self.vars[key] = var
            check = ttk.Checkbutton(checks_body, text=f"  {text}", variable=var, command=self.refresh_command_preview)
            check.grid(
                row=row + index,
                column=0,
                columnspan=2,
                sticky="ew",
                padx=(18, 16),
                pady=2,
            )
            self.option_checks[key] = check
        row += len(apply_option_items)
        ttk.Label(checks_body, text="安全提醒：本工具不會自動提交測驗；請在瀏覽器手動按下一步與完成作答。", foreground="#a80000").grid(
            row=row,
            column=0,
            columnspan=2,
            sticky="w",
            pady=(8, 0),
        )
        self.workflow_toggle_label = ttk.Label(
            box,
            textvariable=self.workflow_options_toggle_text,
            anchor="center",
            cursor="hand2",
            foreground="#444444",
        )
        self.workflow_toggle_label.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self.workflow_toggle_label.bind("<Button-1>", lambda _event: self.toggle_workflow_options())
        self.workflow_checks_body.grid_remove()
        self.sync_apply_option_state()

    def _action_section(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="執行", padding=10)
        box.pack(fill=tk.X)
        ttk.Button(box, text="執行目前勾選流程", command=self.run_full_workflow).grid(
            row=0,
            column=0,
            columnspan=2,
            sticky="ew",
            padx=3,
            pady=(0, 6),
        )
        ttk.Label(box, text="先按上方套用模式，再按這個按鈕執行。", foreground="#555555").grid(
            row=1,
            column=0,
            columnspan=2,
            sticky="w",
            padx=3,
            pady=(0, 8),
        )
        ttk.Separator(box).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(box, text="進階單步執行", foreground="#555555").grid(row=3, column=0, columnspan=2, sticky="w", padx=3)
        buttons = [
            ("只登入", self.run_login),
            ("只抓課程資料", self.run_fetch_only),
            ("只轉錄影片", self.run_transcribe_only),
            ("只 AI 解題", self.run_solve_only),
            ("只比較答案", self.run_compare_only),
            ("只輔助點選答案", self.run_apply_only),
            ("停止目前流程", self.stop_process),
        ]
        for index, (text, command) in enumerate(buttons):
            ttk.Button(box, text=text, command=command).grid(row=4 + index // 2, column=index % 2, sticky="ew", padx=3, pady=3)
        box.columnconfigure(0, weight=1)
        box.columnconfigure(1, weight=1)

    def _status_section(self, parent: ttk.Frame) -> None:
        top = ttk.Frame(parent)
        top.grid(row=0, column=0, sticky="ew")
        ttk.Label(top, text="狀態：").pack(side=tk.LEFT)
        self.status_label = ttk.Label(top, textvariable=self.status_text)
        self.status_label.pack(side=tk.LEFT)

        preview_frame = ttk.Frame(parent)
        preview_frame.grid(row=1, column=0, sticky="nsew", pady=(8, 8))
        preview_frame.rowconfigure(0, weight=1)
        preview_frame.columnconfigure(0, weight=1)
        self.command_preview = tk.Text(preview_frame, height=4, wrap=tk.WORD)
        self.command_preview.grid(row=0, column=0, sticky="nsew")
        command_scroll = ttk.Scrollbar(preview_frame, orient=tk.VERTICAL, command=self.command_preview.yview)
        command_scroll.grid(row=0, column=1, sticky="ns")
        self.command_preview.configure(yscrollcommand=command_scroll.set)

        log_frame = ttk.Frame(parent)
        log_frame.grid(row=2, column=0, sticky="nsew")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        self.log_text = tk.Text(log_frame, height=22, wrap=tk.WORD)
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        log_scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=log_scroll.set)
        parent.rowconfigure(2, weight=1)
        self.refresh_command_preview()

    def _results_section(self, parent: ttk.Frame) -> None:
        result_canvas = tk.Canvas(parent, highlightthickness=0)
        result_scroll = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=result_canvas.yview)
        result_canvas.grid(row=0, column=0, sticky="nsew")
        result_scroll.grid(row=0, column=1, sticky="ns")
        result_canvas.configure(yscrollcommand=result_scroll.set)

        box = ttk.LabelFrame(result_canvas, text="結果", padding=10)
        result_window = result_canvas.create_window((0, 0), window=box, anchor="nw")
        box.columnconfigure(0, weight=1)

        box.bind("<Configure>", lambda event: result_canvas.configure(scrollregion=result_canvas.bbox("all")))
        result_canvas.bind("<Configure>", lambda event: result_canvas.itemconfigure(result_window, width=event.width))

        def scroll_results(event: tk.Event) -> str:
            if getattr(event, "num", None) == 4:
                result_canvas.yview_scroll(-3, "units")
            elif getattr(event, "num", None) == 5:
                result_canvas.yview_scroll(3, "units")
            else:
                delta = getattr(event, "delta", 0)
                if delta:
                    result_canvas.yview_scroll(int(-1 * (delta / 120)), "units")
            return "break"

        def bind_result_scroll(_event: tk.Event) -> None:
            self.root.bind_all("<MouseWheel>", scroll_results)
            self.root.bind_all("<Button-4>", scroll_results)
            self.root.bind_all("<Button-5>", scroll_results)

        def unbind_result_scroll(_event: tk.Event) -> None:
            self.root.unbind_all("<MouseWheel>")
            self.root.unbind_all("<Button-4>")
            self.root.unbind_all("<Button-5>")

        parent.bind("<Enter>", bind_result_scroll)
        parent.bind("<Leave>", unbind_result_scroll)

        button_grid = ttk.Frame(box)
        button_grid.grid(row=0, column=0, sticky="ew")
        button_grid.columnconfigure(0, weight=1)
        button_grid.columnconfigure(1, weight=1)
        result_buttons = [
            ("開啟課程內容資料夾", self.open_output_folder),
            ("開啟輔助點選 log", self.open_apply_log),
            ("開啟答案比較索引", self.open_compare_index),
            ("重新讀取比較結果", self.load_compare_summary),
            ("重新讀取分數", self.load_score_summary),
        ]
        for index, (text, command) in enumerate(result_buttons):
            ttk.Button(button_grid, text=text, command=command).grid(
                row=index // 2,
                column=index % 2,
                sticky="ew",
                padx=3,
                pady=3,
            )

        self.score_summary = StringVar(value="尚未讀取分數")
        self.score_summary_label = ttk.Label(box, textvariable=self.score_summary, wraplength=360, justify=tk.LEFT)
        self.score_summary_label.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        self.elapsed_summary_label = ttk.Label(box, textvariable=self.elapsed_summary, wraplength=360, justify=tk.LEFT)
        self.elapsed_summary_label.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        box.bind("<Configure>", self.update_result_wraplength, add="+")

    def update_result_wraplength(self, event: tk.Event) -> None:
        wraplength = max(180, int(getattr(event, "width", 360)) - 24)
        for label_name in ("score_summary_label", "elapsed_summary_label"):
            label = getattr(self, label_name, None)
            if label is not None:
                label.configure(wraplength=wraplength)

    def session_exists(self) -> bool:
        session_dir = ROOT / self.config.get("session_dir", "data/session")
        session_file = self.config.get("session_file", "storage_state.json")
        return (session_dir / session_file).exists()

    def current_options(self) -> WorkflowOptions:
        options = WorkflowOptions()
        for key, var in self.vars.items():
            setattr(options, key, bool(var.get()))
        try:
            options.video_source_workers = max(1, min(6, int(self.video_source_workers.get().strip() or "3")))
        except ValueError:
            options.video_source_workers = 3
        source, provider, model = self.selected_answer_source()
        options.apply_answer_source = source
        options.apply_answer_provider = provider
        options.apply_answer_model = model
        return options

    def full_command(self) -> list[str]:
        return build_full_workflow_command(
            self.week_keyword.get().strip() or "第一週",
            self.transcribe_engine.get().strip() or DEFAULT_TRANSCRIBE_ENGINE,
            self.transcribe_model.get().strip() or DEFAULT_TRANSCRIBE_MODEL,
            self.quiz_model.get().strip() or DEFAULT_QUIZ_MODEL,
            self.current_options(),
        )

    def refresh_command_preview(self) -> None:
        if not hasattr(self, "command_preview"):
            return
        self.command_preview.configure(state=tk.NORMAL)
        self.command_preview.delete("1.0", tk.END)
        self.command_preview.insert(tk.END, quote_command(self.full_command()))
        self.command_preview.configure(state=tk.DISABLED)

    def selected_answer_source(self) -> tuple[str, str, str]:
        return self.answer_source_map.get(
            self.answer_source_label.get(),
            ("quiz_answers", "", ""),
        )

    def refresh_answer_sources(self) -> None:
        sources: dict[str, tuple[str, str, str]] = {
            "一般 quiz_answers.json（最後一次完整答案）": ("quiz_answers", "", ""),
            "最新純答案檔（每個測驗各自取最新）": ("answer_only_latest", "", ""),
        }
        content_root = self.content_root()
        if content_root.exists():
            seen: set[tuple[str, str]] = set()
            for path in sorted(content_root.rglob("quiz_answers_only_*.json"), key=lambda item: item.name.lower()):
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(raw, dict) or raw.get("kind") != "quiz_answer_only":
                    continue
                provider = str(raw.get("provider_slug") or raw.get("provider") or "").strip()
                provider_name = str(raw.get("provider") or provider or "AI").strip()
                model = str(raw.get("model") or "").strip()
                if not provider or not model:
                    continue
                key = (provider.lower(), model.lower())
                if key in seen:
                    continue
                seen.add(key)
                label = f"{provider_name} / {model}"
                sources[label] = ("answer_only_provider", provider, model)
        self.answer_source_map = sources
        labels = list(sources.keys())
        if hasattr(self, "answer_source_combo"):
            self.answer_source_combo.configure(values=labels)
        if self.answer_source_label.get() not in sources:
            self.answer_source_label.set(labels[0])
        self.refresh_command_preview()

    def toggle_workflow_options(self) -> None:
        self.workflow_options_expanded = not self.workflow_options_expanded
        body = getattr(self, "workflow_checks_body", None)
        if body is None:
            return
        if self.workflow_options_expanded:
            body.grid(row=3, column=0, columnspan=2, sticky="ew")
            self.workflow_options_toggle_text.set("收合勾選功能 ▲")
        else:
            body.grid_remove()
            self.workflow_options_toggle_text.set("顯示勾選功能 ▼")

    def sync_apply_option_state(self) -> None:
        apply_var = self.vars.get("apply_answers")
        apply_enabled = bool(apply_var.get()) if apply_var is not None else True
        state = tk.NORMAL if apply_enabled else tk.DISABLED
        for key in ("apply_dry_run", "apply_require_confirm", "apply_pause_each_quiz", "apply_read_score", "apply_skip_open_ended"):
            check = self.option_checks.get(key)
            if check is not None:
                check.configure(state=state)

    def on_apply_options_changed(self) -> None:
        self.sync_apply_option_state()
        self.refresh_command_preview()

    def set_workflow_options(self, values: dict[str, bool]) -> None:
        for key, value in values.items():
            var = self.vars.get(key)
            if var is not None:
                var.set(value)
        self.sync_apply_option_state()
        self.refresh_command_preview()

    def apply_first_fetch_preset(self) -> None:
        self.set_workflow_options(
            {
                "fetch_course": True,
                "video_sources": True,
                "fast_video_source_scan": True,
                "reuse_video_sources": True,
                "mark_complete": True,
                "transcribe": True,
                "quizzes": True,
                "quiz_navigation": True,
                "question_pages": True,
                "solve_quizzes": True,
                "prefer_youtube_captions": True,
                "allow_audio_download": True,
                "export_answer_only": True,
                "compare_ai_answers": False,
                "compare_only": False,
                "apply_answers": False,
                "apply_dry_run": False,
                "apply_require_confirm": False,
                "apply_pause_each_quiz": True,
                "apply_read_score": True,
                "apply_skip_open_ended": True,
            }
        )
        self.set_status("已套用：第一次取得課程資料。會產生答案檔，但不會輔助點選答案。", "#168a16")

    def apply_second_ai_preset(self) -> None:
        self.set_workflow_options(
            {
                "fetch_course": False,
                "video_sources": False,
                "fast_video_source_scan": True,
                "reuse_video_sources": True,
                "mark_complete": False,
                "transcribe": False,
                "quizzes": False,
                "quiz_navigation": False,
                "question_pages": False,
                "solve_quizzes": True,
                "prefer_youtube_captions": True,
                "allow_audio_download": True,
                "export_answer_only": True,
                "compare_ai_answers": False,
                "compare_only": False,
                "apply_answers": False,
                "apply_dry_run": False,
                "apply_require_confirm": False,
                "apply_pause_each_quiz": True,
                "apply_read_score": True,
                "apply_skip_open_ended": True,
            }
        )
        self.set_status("已套用：只換第二個 AI 解題。請先在上方切換 AI 服務與解題模型。", "#168a16")

    def apply_selected_answer_preset(self) -> None:
        self.refresh_answer_sources()
        self.set_workflow_options(
            {
                "fetch_course": False,
                "video_sources": False,
                "fast_video_source_scan": True,
                "reuse_video_sources": True,
                "mark_complete": False,
                "transcribe": False,
                "quizzes": False,
                "quiz_navigation": False,
                "question_pages": False,
                "solve_quizzes": False,
                "prefer_youtube_captions": True,
                "allow_audio_download": True,
                "export_answer_only": False,
                "compare_ai_answers": False,
                "compare_only": False,
                "apply_answers": True,
                "apply_dry_run": False,
                "apply_require_confirm": False,
                "apply_pause_each_quiz": True,
                "apply_read_score": True,
                "apply_skip_open_ended": True,
            }
        )
        self.set_status("已套用：選定 AI 答案並輔助點選。請確認上方答案來源後開始流程。", "#168a16")

    def set_status(self, message: str, color: str | None = None) -> None:
        self.status_text.set(message)
        if hasattr(self, "status_label"):
            self.status_label.configure(foreground=color or "")

    def save_settings(self, show_notice: bool = False) -> bool:
        api_key = self.api_key.get().strip()
        if api_key and looks_like_local_path(api_key):
            self.set_status("AI API Key 看起來像本機路徑，請改填正確的 API Key。", "#b00020")
            self.log("設定未儲存：AI API Key 看起來像本機路徑，請檢查初始設定。")
            return False
        if self.ai_provider.get() != "Custom":
            preset = AI_PROVIDER_PRESETS.get(self.ai_provider.get(), AI_PROVIDER_PRESETS["Custom"])
            self.ai_api_type.set(str(preset["api_type"]))
            self.openai_base_url.set(str(preset["base_url"]))
        config = load_json(CONFIG_PATH)
        config["course_url"] = self.course_url.get().strip()
        config["course_name"] = self.course_name.get().strip()
        config["target_course_name"] = self.course_name.get().strip()
        save_json(CONFIG_PATH, config)
        save_env(
            ENV_PATH,
            {
                "AI_API_KEY": api_key,
                "GEMINI_API_KEY": self.env.get("GEMINI_API_KEY", "").strip(),
                "GEMINI_BASE_URL": self.env.get("GEMINI_BASE_URL", DEFAULT_GEMINI_BASE_URL).strip(),
                "TRANSCRIBE_ENGINE": self.transcribe_engine.get().strip() or DEFAULT_TRANSCRIBE_ENGINE,
                "TRANSCRIBE_MODEL": self.transcribe_model.get().strip() or DEFAULT_TRANSCRIBE_MODEL,
                "OPENAI_MODEL": self.quiz_model.get().strip() or DEFAULT_QUIZ_MODEL,
                "OPENAI_BASE_URL": self.openai_base_url.get().strip() or DEFAULT_OPENAI_BASE_URL,
                "AI_API_TYPE": self.ai_api_type.get().strip() or DEFAULT_AI_API_TYPE,
            },
        )
        self.config = config
        if show_notice:
            self.set_status("設定已儲存到 config.json 與 .env。", "#168a16")
            self.log("設定已儲存。")
        return True

    def run_login(self) -> None:
        if not self.save_settings():
            return
        self.start_process(CommandSpec("第一次登入 ewant", script_command("run_weekly.py", "--login"), load_score_after=False))

    def run_full_workflow(self) -> None:
        if not self.save_settings():
            return
        options = self.current_options()
        self.start_process(
            CommandSpec(
                "目前勾選流程",
                self.full_command(),
                load_score_after=options.apply_answers,
                load_compare_after=options.compare_ai_answers or options.compare_only,
            )
        )

    def run_fetch_only(self) -> None:
        if not self.save_settings():
            return
        self.start_process(CommandSpec("只抓課程資料", script_command("run_weekly.py", "--weekly"), load_score_after=False))

    def run_transcribe_only(self) -> None:
        if not self.save_settings():
            return
        options = self.current_options()
        command = script_command(
            "transcribe_youtube.py",
            "--sources-json",
            str(self.latest_week_dir() / "video_sources.json"),
            "--output-dir",
            str(self.latest_week_dir() / "transcripts_youtube"),
            "--caption-languages",
            "zh-Hant,zh-TW,zh,zh-Hans,en",
            "--engine",
            self.transcribe_engine.get().strip() or DEFAULT_TRANSCRIBE_ENGINE,
            "--model",
            self.transcribe_model.get().strip() or DEFAULT_TRANSCRIBE_MODEL,
            "--language",
            "zh",
            "--chunk-seconds",
            "300",
        )
        if not options.prefer_youtube_captions:
            command.append("--skip-captions")
        command.append("--allow-audio-download" if options.allow_audio_download else "--no-allow-audio-download")
        self.start_process(
            CommandSpec(
                "只轉錄影片",
                command,
                load_score_after=False,
            )
        )

    def run_solve_only(self) -> None:
        if not self.save_settings():
            return
        command = script_command(
            "build_week_content.py",
            "--week-keyword",
            self.week_keyword.get().strip() or "第一週",
            "--skip-fetch",
            "--skip-video-sources",
            "--skip-quizzes",
            "--skip-transcribe",
            "--solve-quizzes",
            "--quiz-solver",
            "ai",
            "--quiz-output-format",
            "both",
            "--export-answer-only",
            "--answer-only-output-format",
            "both",
        )
        self.start_process(CommandSpec("只 AI 解題", command, load_score_after=False))

    def run_compare_only(self) -> None:
        config = load_json(CONFIG_PATH)
        config["course_url"] = self.course_url.get().strip()
        config["course_name"] = self.course_name.get().strip()
        config["target_course_name"] = self.course_name.get().strip()
        save_json(CONFIG_PATH, config)
        self.config = config
        command = script_command(
            "compare_quiz_answers.py",
            "--week-keyword",
            self.week_keyword.get().strip() or "第一週",
            "--content-root",
            str(self.content_root()),
            "--output-format",
            "both",
        )
        self.start_process(CommandSpec("只比較答案", command, load_score_after=False, load_compare_after=True))

    def run_apply_only(self) -> None:
        config = load_json(CONFIG_PATH)
        config["course_url"] = self.course_url.get().strip()
        config["course_name"] = self.course_name.get().strip()
        config["target_course_name"] = self.course_name.get().strip()
        save_json(CONFIG_PATH, config)
        self.config = config
        source, provider, model = self.selected_answer_source()
        command = script_command(
            "apply_quiz_answers.py",
            "--week-keyword",
            self.week_keyword.get().strip() or "第一週",
            "--no-dry-run",
            "--no-require-confirm",
            "--pause-after-each-quiz",
            "--read-score-after-submit",
            "--skip-open-ended",
            "--answer-source",
            source,
        )
        if provider:
            command.extend(["--answer-provider", provider])
        if model:
            command.extend(["--answer-model", model])
        self.start_process(CommandSpec("只輔助點選答案", command, load_score_after=True, load_compare_after=False))

    def latest_week_dir(self) -> Path:
        output_root = ROOT / self.config.get("output_dir", "data/courses")
        course_name = self.slugify(self.course_name.get().strip() or self.config.get("course_name", "ewant-course"))
        course_root = output_root / course_name
        candidates = sorted(course_root.glob("week-*"), key=lambda path: path.stat().st_mtime, reverse=True)
        return candidates[0] if candidates else course_root / "week-latest"

    @staticmethod
    def slugify(value: str) -> str:
        import re

        value = value.strip().lower()
        value = re.sub(r"[\\/:*?\"<>|]+", "-", value)
        value = re.sub(r"\s+", "-", value)
        value = re.sub(r"-{2,}", "-", value).strip("-")
        return value or "ewant-course"

    def start_process(self, spec: CommandSpec) -> None:
        if self.process and self.process.poll() is None:
            messagebox.showwarning("執行中", "已有流程正在執行。")
            return
        self.set_status(f"執行中：{spec.name}")
        started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.elapsed_summary.set(f"執行中：{spec.name}，開始時間 {started_at}")
        self.log(f"[計時] {spec.name} 開始：{started_at}")
        self.log(f"$ {quote_command(spec.command)}")
        thread = threading.Thread(target=self._run_process, args=(spec,), daemon=True)
        thread.start()

    def _run_process(self, spec: CommandSpec) -> None:
        started = perf_counter()
        started_at = datetime.now()
        try:
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"
            self.process = subprocess.Popen(
                spec.command,
                cwd=ROOT,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" and IS_FROZEN else 0,
            )
            assert self.process.stdout is not None
            for line in self.process.stdout:
                self.log_queue.put(line.rstrip())
            exit_code = self.process.wait()
            elapsed = perf_counter() - started
            finished_at = datetime.now()
            self.log_queue.put(f"[流程結束] {spec.name} exit code={exit_code}")
            self.log_queue.put(
                f"__ELAPSED__{spec.name}|{format_duration(elapsed)}|{started_at.strftime('%Y-%m-%d %H:%M:%S')}|{finished_at.strftime('%Y-%m-%d %H:%M:%S')}|{exit_code}"
            )
            self.log_queue.put(f"__LOAD_RESULTS__{int(spec.load_score_after)}|{int(spec.load_compare_after)}")
            self.log_queue.put(f"__STATUS__{'完成' if exit_code == 0 else f'失敗：exit code {exit_code}'}")
        except Exception as exc:
            elapsed = perf_counter() - started
            finished_at = datetime.now()
            self.log_queue.put(f"[錯誤] {exc}")
            self.log_queue.put(
                f"__ELAPSED__{spec.name}|{format_duration(elapsed)}|{started_at.strftime('%Y-%m-%d %H:%M:%S')}|{finished_at.strftime('%Y-%m-%d %H:%M:%S')}|error"
            )
            self.log_queue.put("__STATUS__執行失敗")
        finally:
            self.process = None

    def stop_process(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.log("已要求停止目前流程。")
        else:
            self.log("目前沒有執行中的流程。")

    def send_enter_to_process(self) -> None:
        if self.process and self.process.poll() is None and self.process.stdin:
            try:
                self.process.stdin.write("\n")
                self.process.stdin.flush()
                self.log("已送出人工確認給目前流程。")
            except Exception as exc:
                self.log(f"送出 Enter 失敗：{exc}")
        else:
            self.log("目前沒有等待輸入的流程。")

    def _poll_log_queue(self) -> None:
        try:
            while True:
                message = self.log_queue.get_nowait()
                if message.startswith("__LOAD_RESULTS__"):
                    self.load_requested_results(message.removeprefix("__LOAD_RESULTS__"))
                elif message.startswith("__ELAPSED__"):
                    self.update_elapsed_summary(message.removeprefix("__ELAPSED__"))
                elif message.startswith("__STATUS__"):
                    self.set_status(message.removeprefix("__STATUS__"))
                else:
                    self.log(message)
        except queue.Empty:
            pass
        self.root.after(150, self._poll_log_queue)

    def log(self, message: str) -> None:
        if not hasattr(self, "log_text"):
            return
        _, end = self.log_text.yview()
        should_autoscroll = end >= 0.999
        self.log_text.insert(tk.END, message + "\n")
        if should_autoscroll:
            self.log_text.see(tk.END)

    def load_requested_results(self, payload: str) -> None:
        try:
            load_score, load_compare = payload.split("|", 1)
        except ValueError:
            load_score, load_compare = "1", "0"
        if load_score == "1":
            self.load_score_summary()
        if load_compare == "1":
            self.load_compare_summary()

    def update_elapsed_summary(self, payload: str) -> None:
        try:
            name, elapsed, started_at, finished_at, exit_code = payload.split("|", 4)
        except ValueError:
            self.log(f"[計時] {payload}")
            return
        status = "完成" if exit_code == "0" else f"結束狀態 {exit_code}"
        summary = f"最近流程耗時：{name}，{elapsed}（{status}）"
        self.elapsed_summary.set(summary)
        self.log(f"[計時] {name} 耗時：{elapsed}")
        self.log(f"[計時] 開始：{started_at}；結束：{finished_at}")

    def content_root(self) -> Path:
        return self.latest_week_dir() / "content" / self.slugify(self.week_keyword.get().strip() or "第一週")

    def open_output_folder(self) -> None:
        path = self.content_root()
        if not path.exists():
            path = ROOT
        os.startfile(path)

    def open_apply_log(self) -> None:
        path = self.content_root() / "apply_quiz_answers_log.md"
        if path.exists():
            os.startfile(path)
        else:
            messagebox.showinfo("尚無 log", f"找不到：{path}")

    def open_compare_index(self) -> None:
        path = self.content_root() / "quiz_answers_compare_index.md"
        if path.exists():
            os.startfile(path)
        else:
            messagebox.showinfo("沒有比較結果", f"找不到：{path}")

    def load_compare_summary(self) -> None:
        path = self.content_root() / "quiz_answers_compare_index.md"
        if not path.exists():
            self.log("尚未找到答案比較結果。")
            return
        try:
            text = path.read_text(encoding="utf-8").strip()
        except Exception as exc:
            self.log(f"讀取答案比較結果失敗：{exc}")
            return
        max_chars = 6000
        preview = text if len(text) <= max_chars else text[:max_chars].rstrip() + "\n\n...內容較長，請按「開啟答案比較索引」查看完整結果。"
        self.log("")
        self.log("========== 答案比較結果 ==========")
        self.log(preview)
        self.log("================================")

    def load_score_summary(self) -> None:
        path = self.content_root() / "apply_quiz_answers_log.json"
        if not path.exists():
            self.score_summary.set("尚未找到輔助點選 log")
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            self.score_summary.set(f"讀取 log 失敗：{exc}")
            return
        results = raw.get("results", [])
        scores = [item for item in results if isinstance(item, dict) and item.get("score_status")]
        found = [item for item in scores if item.get("score_status") == "score_found"]
        skipped = [item for item in scores if item.get("score_status") == "score_read_skipped"]
        failed = [item for item in scores if str(item.get("score_status", "")).startswith("score_read_failed")]
        timeout = [item for item in scores if item.get("score_status") == "score_wait_timeout"]
        manual = [item for item in results if isinstance(item, dict) and item.get("status") == "needs_manual_review"]
        summary = f"分數紀錄：{len(found)}/{len(scores)}，需人工檢查：{len(manual)} 題"
        if found:
            score_parts = []
            for item in found[:4]:
                quiz_name = Path(str(item.get("quiz_dir") or "")).name
                score = str(item.get("score") or "")
                score_parts.append(f"{quiz_name}: {score}" if quiz_name else score)
            summary += "；" + "；".join(part for part in score_parts if part)
        details = []
        if failed:
            details.append(f"讀取失敗：{len(failed)}")
        if timeout:
            details.append(f"等待逾時：{len(timeout)}")
        if skipped:
            details.append(f"略過讀分：{len(skipped)}")
        if details:
            summary += "；" + "，".join(details)
        self.score_summary.set(summary)


def main() -> int:
    parser = argparse.ArgumentParser(description="ewant-helper desktop GUI wrapper.")
    parser.add_argument("--print-default-command", action="store_true", help="Print the default full workflow command and exit.")
    parser.add_argument("--check-config", action="store_true", help="Validate config/env files can be read and exit.")
    parser.add_argument("--self-test", action="store_true", help="Create the GUI once, update it, then close.")
    args = parser.parse_args()
    if args.print_default_command:
        print(quote_command(default_full_workflow_command()))
        return 0
    if args.check_config:
        load_json(CONFIG_PATH)
        load_env(ENV_PATH)
        print("config/env readable")
        return 0
    root = Tk()
    EwantHelperGui(root)
    if args.self_test:
        root.update_idletasks()
        root.update()
        root.destroy()
        print("gui self-test ok")
        return 0
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
