from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from tkinter import BooleanVar, StringVar, Tk, filedialog, messagebox, ttk
import tkinter as tk


IS_FROZEN = bool(getattr(sys, "frozen", False))
ROOT = Path(sys.executable).resolve().parent if IS_FROZEN else Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
ENV_PATH = ROOT / ".env"
DEFAULT_TRANSCRIBE_MODEL = "gpt-4o-mini-transcribe"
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


@dataclass(frozen=True)
class CommandSpec:
    name: str
    command: list[str]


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
    lines = [
        f"OPENAI_API_KEY={values.get('OPENAI_API_KEY', '')}",
        f"GEMINI_API_KEY={values.get('GEMINI_API_KEY', '')}",
        f"OPENAI_MODEL={values.get('OPENAI_MODEL', DEFAULT_QUIZ_MODEL)}",
        f"OPENAI_BASE_URL={values.get('OPENAI_BASE_URL', DEFAULT_OPENAI_BASE_URL)}",
        f"AI_API_TYPE={values.get('AI_API_TYPE', DEFAULT_AI_API_TYPE)}",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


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


class WorkflowOptions:
    def __init__(self) -> None:
        self.fetch_course = True
        self.video_sources = True
        self.mark_complete = True
        self.quizzes = True
        self.quiz_navigation = True
        self.question_pages = True
        self.transcribe = True
        self.solve_quizzes = True
        self.apply_answers = True
        self.apply_dry_run = False
        self.apply_require_confirm = False
        self.apply_pause_each_quiz = True
        self.apply_read_score = True
        self.skip_answer_clicking = False
        self.skip_score_reading = False


def build_full_workflow_command(
    week_keyword: str,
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
            "--engine",
            "openai",
            "--model",
            transcribe_model or DEFAULT_TRANSCRIBE_MODEL,
            "--language",
            "zh",
            "--chunk-seconds",
            "300",
        ]
    )
    if options.solve_quizzes:
        command.extend(["--solve-quizzes", "--quiz-solver", "ai", "--quiz-output-format", "both"])
    if options.apply_answers and not options.skip_answer_clicking:
        command.append("--apply-quiz-answers")
        command.append("--apply-dry-run" if options.apply_dry_run else "--no-apply-dry-run")
        command.append("--apply-require-confirm" if options.apply_require_confirm else "--no-apply-require-confirm")
        command.append("--apply-pause-after-each-quiz" if options.apply_pause_each_quiz else "--no-apply-pause-after-each-quiz")
        read_score = options.apply_read_score and not options.skip_score_reading
        command.append("--apply-read-score-after-submit" if read_score else "--no-apply-read-score-after-submit")
    return command


def default_full_workflow_command() -> list[str]:
    return build_full_workflow_command("第一週", DEFAULT_TRANSCRIBE_MODEL, DEFAULT_QUIZ_MODEL, WorkflowOptions())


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
        self.api_key = StringVar(value=self.env.get("OPENAI_API_KEY", ""))
        self.week_keyword = StringVar(value="第一週")
        self.transcribe_model = StringVar(value=DEFAULT_TRANSCRIBE_MODEL)
        self.quiz_model = StringVar(value=self.env.get("OPENAI_MODEL", DEFAULT_QUIZ_MODEL))
        self.openai_base_url = StringVar(value=self.env.get("OPENAI_BASE_URL", DEFAULT_OPENAI_BASE_URL))
        self.ai_api_type = StringVar(value=self.env.get("AI_API_TYPE", DEFAULT_AI_API_TYPE))
        self.ai_provider = StringVar(
            value=detect_ai_provider(self.openai_base_url.get(), self.ai_api_type.get(), self.quiz_model.get())
        )
        self.status_text = StringVar(value="尚未執行")
        self.output_dir = StringVar(value=str(ROOT / self.config.get("output_dir", "data/courses")))

        self.vars: dict[str, BooleanVar] = {}
        self._build_layout()
        self._poll_log_queue()

    def _build_layout(self) -> None:
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)
        outer.rowconfigure(0, weight=1)
        outer.columnconfigure(0, weight=0, minsize=455)
        outer.columnconfigure(1, weight=1)

        left_host = ttk.Frame(outer)
        left_host.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left_host.columnconfigure(0, weight=1)
        left_host.rowconfigure(0, weight=1)
        left_canvas = tk.Canvas(left_host, highlightthickness=0, width=440)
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

        right = ttk.Frame(outer)
        right.grid(row=0, column=1, sticky="nsew")
        right.rowconfigure(2, weight=1)
        right.columnconfigure(0, weight=1)

        self._settings_section(left)
        self._login_section(left)
        self._workflow_section(left)
        self._action_section(left)
        self._status_section(right)
        self._results_section(right)

    def _settings_section(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="初始設定", padding=10)
        box.pack(fill=tk.X, pady=(0, 10))
        self._entry(box, "課程網址", self.course_url, 0, show=None)
        self._entry(box, "課程名稱", self.course_name, 1, show=None)
        self._entry(box, "OpenAI API Key", self.api_key, 2, show="*")
        self._entry(box, "週次", self.week_keyword, 3, show=None)
        self._entry(box, "轉錄模型", self.transcribe_model, 4, show=None)
        self._combo(box, "AI 服務", self.ai_provider, 5, list(AI_PROVIDER_PRESETS.keys()), readonly=True)
        self.quiz_model_combo = self._combo(
            box,
            "解題模型",
            self.quiz_model,
            6,
            self.model_options_for_provider(self.ai_provider.get()),
            readonly=False,
        )
        self._entry(box, "AI Base URL", self.openai_base_url, 7, show=None)
        self.ai_api_type_combo = self._combo(box, "AI API 類型", self.ai_api_type, 8, AI_API_TYPE_OPTIONS, readonly=True)
        ttk.Label(box, text="輸出資料夾").grid(row=9, column=0, sticky="w", pady=3)
        ttk.Entry(box, textvariable=self.output_dir, width=34, state="readonly").grid(row=9, column=1, sticky="ew", pady=3)
        ttk.Button(box, text="儲存設定", command=lambda: self.save_settings(show_notice=True)).grid(row=10, column=1, sticky="e", pady=(8, 0))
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
        elif label in {"解題模型", "AI API 類型"}:
            combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh_command_preview())
        return combo

    def model_options_for_provider(self, provider: str) -> list[str]:
        return list(AI_PROVIDER_PRESETS.get(provider, AI_PROVIDER_PRESETS["Custom"])["models"])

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
        items = [
            ("fetch_course", "抓取課程資料", True),
            ("video_sources", "擷取影片來源", True),
            ("mark_complete", "自動標記該週活動完成", True),
            ("transcribe", "下載音訊並使用 OpenAI 轉錄", True),
            ("quizzes", "擷取測驗首頁", True),
            ("quiz_navigation", "擷取測驗題目頁", True),
            ("question_pages", "擷取圖片題與題目頁內容", True),
            ("solve_quizzes", "AI 解題", True),
            ("apply_answers", "輔助點選答案", True),
            ("apply_dry_run", "只模擬點選，不真的點答案", False),
            ("apply_require_confirm", "逐題確認後才點選", False),
            ("apply_pause_each_quiz", "每測驗完成後等待手動提交", True),
            ("apply_read_score", "自動偵測成績頁並讀取分數", True),
            ("skip_answer_clicking", "跳過輔助點選", False),
            ("skip_score_reading", "不讀取分數", False),
        ]
        for index, (key, text, default) in enumerate(items):
            var = BooleanVar(value=default)
            self.vars[key] = var
            ttk.Checkbutton(box, text=text, variable=var, command=self.refresh_command_preview).grid(
                row=index // 2,
                column=index % 2,
                sticky="w",
                padx=(0, 16),
                pady=2,
            )
        ttk.Label(box, text="安全提醒：本工具不會自動提交測驗；請在瀏覽器手動按下一步與完成作答。", foreground="#a80000").grid(
            row=(len(items) + 1) // 2,
            column=0,
            columnspan=2,
            sticky="w",
            pady=(8, 0),
        )

    def _action_section(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="執行控制", padding=10)
        box.pack(fill=tk.X)
        buttons = [
            ("開始完整流程", self.run_full_workflow),
            ("只登入", self.run_login),
            ("只抓課程資料", self.run_fetch_only),
            ("只轉錄影片", self.run_transcribe_only),
            ("只 AI 解題", self.run_solve_only),
            ("只輔助點選答案", self.run_apply_only),
            ("停止目前流程", self.stop_process),
        ]
        for index, (text, command) in enumerate(buttons):
            ttk.Button(box, text=text, command=command).grid(row=index // 2, column=index % 2, sticky="ew", padx=3, pady=3)
        box.columnconfigure(0, weight=1)
        box.columnconfigure(1, weight=1)

    def _status_section(self, parent: ttk.Frame) -> None:
        top = ttk.Frame(parent)
        top.grid(row=0, column=0, sticky="ew")
        ttk.Label(top, text="狀態：").pack(side=tk.LEFT)
        self.status_label = ttk.Label(top, textvariable=self.status_text)
        self.status_label.pack(side=tk.LEFT)

        self.command_preview = tk.Text(parent, height=4, wrap=tk.WORD)
        self.command_preview.grid(row=1, column=0, sticky="nsew", pady=(8, 8))

        self.log_text = tk.Text(parent, height=22, wrap=tk.WORD)
        self.log_text.grid(row=2, column=0, sticky="nsew")
        parent.rowconfigure(2, weight=1)
        self.refresh_command_preview()

    def _results_section(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="結果", padding=10)
        box.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(box, text="開啟課程內容資料夾", command=self.open_output_folder).pack(side=tk.LEFT)
        ttk.Button(box, text="開啟輔助點選 log", command=self.open_apply_log).pack(side=tk.LEFT, padx=6)
        ttk.Button(box, text="重新讀取分數", command=self.load_score_summary).pack(side=tk.LEFT)
        self.score_summary = StringVar(value="尚未讀取分數")
        ttk.Label(box, textvariable=self.score_summary).pack(anchor="w", pady=(8, 0))

    def session_exists(self) -> bool:
        session_dir = ROOT / self.config.get("session_dir", "data/session")
        session_file = self.config.get("session_file", "storage_state.json")
        return (session_dir / session_file).exists()

    def current_options(self) -> WorkflowOptions:
        options = WorkflowOptions()
        for key, var in self.vars.items():
            setattr(options, key, bool(var.get()))
        return options

    def full_command(self) -> list[str]:
        return build_full_workflow_command(
            self.week_keyword.get().strip() or "第一週",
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

    def set_status(self, message: str, color: str | None = None) -> None:
        self.status_text.set(message)
        if hasattr(self, "status_label"):
            self.status_label.configure(foreground=color or "")

    def save_settings(self, show_notice: bool = False) -> None:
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
                "OPENAI_API_KEY": self.api_key.get().strip(),
                "GEMINI_API_KEY": self.env.get("GEMINI_API_KEY", "").strip(),
                "OPENAI_MODEL": self.quiz_model.get().strip() or DEFAULT_QUIZ_MODEL,
                "OPENAI_BASE_URL": self.openai_base_url.get().strip() or DEFAULT_OPENAI_BASE_URL,
                "AI_API_TYPE": self.ai_api_type.get().strip() or DEFAULT_AI_API_TYPE,
            },
        )
        self.config = config
        if show_notice:
            self.set_status("設定已儲存到 config.json 與 .env。", "#168a16")
            self.log("設定已儲存。")

    def run_login(self) -> None:
        self.save_settings()
        self.start_process(CommandSpec("第一次登入 ewant", script_command("run_weekly.py", "--login")))

    def run_full_workflow(self) -> None:
        self.save_settings()
        self.start_process(CommandSpec("完整流程", self.full_command()))

    def run_fetch_only(self) -> None:
        self.save_settings()
        self.start_process(CommandSpec("只抓課程資料", script_command("run_weekly.py", "--weekly")))

    def run_transcribe_only(self) -> None:
        self.save_settings()
        self.start_process(
            CommandSpec(
                "只轉錄影片",
                script_command(
                    "transcribe_youtube.py",
                    "--sources-json",
                    str(self.latest_week_dir() / "video_sources.json"),
                    "--output-dir",
                    str(self.latest_week_dir() / "transcripts_youtube"),
                    "--engine",
                    "openai",
                    "--model",
                    self.transcribe_model.get().strip() or DEFAULT_TRANSCRIBE_MODEL,
                    "--language",
                    "zh",
                    "--chunk-seconds",
                    "300",
                ),
            )
        )

    def run_solve_only(self) -> None:
        self.save_settings()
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
        )
        self.start_process(CommandSpec("只 AI 解題", command))

    def run_apply_only(self) -> None:
        self.save_settings()
        command = script_command(
            "apply_quiz_answers.py",
            "--week-keyword",
            self.week_keyword.get().strip() or "第一週",
            "--no-dry-run",
            "--no-require-confirm",
            "--pause-after-each-quiz",
            "--read-score-after-submit",
        )
        self.start_process(CommandSpec("只輔助點選答案", command))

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
        self.log(f"$ {quote_command(spec.command)}")
        thread = threading.Thread(target=self._run_process, args=(spec,), daemon=True)
        thread.start()

    def _run_process(self, spec: CommandSpec) -> None:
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
            self.log_queue.put(f"[流程結束] {spec.name} exit code={exit_code}")
            self.log_queue.put("__LOAD_RESULTS__")
            self.log_queue.put(f"__STATUS__{'完成' if exit_code == 0 else f'失敗：exit code {exit_code}'}")
        except Exception as exc:
            self.log_queue.put(f"[錯誤] {exc}")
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
                if message == "__LOAD_RESULTS__":
                    self.load_score_summary()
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
        self.log_text.insert(tk.END, message + "\n")
        self.log_text.see(tk.END)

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
        manual = [item for item in results if isinstance(item, dict) and item.get("status") == "needs_manual_review"]
        summary = f"分數紀錄：{len(found)}/{len(scores)}，需人工檢查：{len(manual)} 題"
        if found:
            summary += "；" + "；".join(str(item.get("score")) for item in found[:4] if item.get("score"))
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
