from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


ROOT = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
MEDIA_DIR = ROOT / "media"
TRANSCRIPTS_DIR = ROOT / "transcripts"
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a"}
VIDEO_EXTENSIONS = {".mp4", ".mov"}
SUPPORTED_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS


@dataclass(frozen=True)
class TranscriptResult:
    source_file: str
    audio_file: str
    output_dir: str
    engine: str
    model: str
    language: str | None
    text: str
    segments: list[dict]
    created_at: str


def slugify(value: str) -> str:
    value = value.strip()
    value = re.sub(r"[\\/:*?\"<>|]+", "-", value)
    value = re.sub(r"\s+", "-", value)
    value = re.sub(r"-{2,}", "-", value).strip("-")
    return value or "transcript"


def find_media_files(media_dir: Path) -> list[Path]:
    if not media_dir.exists():
        media_dir.mkdir(parents=True, exist_ok=True)
        return []
    files = [
        path
        for path in media_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
    ]
    return sorted(files, key=lambda path: str(path).lower())


def ensure_audio(source: Path, work_dir: Path, force: bool) -> Path:
    suffix = source.suffix.lower()
    if suffix in AUDIO_EXTENSIONS:
        return source
    if suffix not in VIDEO_EXTENSIONS:
        raise ValueError(f"Unsupported file type: {source}")

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg was not found on PATH. Install ffmpeg or provide audio files directly.")

    audio_path = work_dir / "audio.wav"
    if audio_path.exists() and not force:
        return audio_path

    command = [
        ffmpeg,
        "-y",
        "-i",
        str(source),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        str(audio_path),
    ]
    subprocess.run(command, check=True)
    return audio_path


def transcribe_with_openai(audio_path: Path, model: str, language: str | None) -> tuple[str, list[dict]]:
    try:
        from openai import OpenAI
        from openai import BadRequestError
    except ImportError as exc:
        raise RuntimeError("The openai package is not installed. Run: pip install -r requirements.txt") from exc

    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY is not set. Set it before using --engine openai.")

    client = OpenAI()
    base_kwargs = {
        "model": model,
    }
    if language:
        base_kwargs["language"] = language

    def call_openai(response_format: str):
        with audio_path.open("rb") as audio_file:
            return client.audio.transcriptions.create(
                **base_kwargs,
                file=audio_file,
                response_format=response_format,
            )

    try:
        response = call_openai("verbose_json")
    except BadRequestError as exc:
        message = str(exc)
        if "response_format" not in message or "verbose_json" not in message:
            raise
        response = call_openai("json")

    data = response.model_dump() if hasattr(response, "model_dump") else dict(response)
    text = data.get("text", "")
    segments = data.get("segments") or []
    return text, segments


def transcribe_with_local_whisper(audio_path: Path, model: str, language: str | None) -> tuple[str, list[dict]]:
    try:
        import whisper
    except ImportError as exc:
        raise RuntimeError(
            "The local whisper package is not installed. Install it with: pip install openai-whisper"
        ) from exc

    whisper_model = whisper.load_model(model)
    options = {}
    if language:
        options["language"] = language
    result = whisper_model.transcribe(str(audio_path), **options)
    return result.get("text", ""), result.get("segments", [])


def write_transcript(result: TranscriptResult) -> None:
    output_dir = Path(result.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    (output_dir / "transcript.json").write_text(
        json.dumps(asdict(result), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    lines = [
        f"# {Path(result.source_file).stem}",
        "",
        f"- 來源檔案：{result.source_file}",
        f"- 音訊檔案：{result.audio_file}",
        f"- 引擎：{result.engine}",
        f"- 模型：{result.model}",
        f"- 語言：{result.language or 'auto'}",
        f"- 產生時間：{result.created_at}",
        "",
        "## 逐字稿",
        "",
        result.text.strip() or "(無辨識文字)",
        "",
    ]

    if result.segments:
        lines.extend(["## 分段", ""])
        for segment in result.segments:
            start = segment.get("start")
            end = segment.get("end")
            text = str(segment.get("text", "")).strip()
            if start is None or end is None:
                lines.append(f"- {text}")
            else:
                lines.append(f"- [{format_seconds(start)} - {format_seconds(end)}] {text}")

    (output_dir / "transcript.md").write_text("\n".join(lines), encoding="utf-8")


def format_seconds(value) -> str:
    try:
        total = int(float(value))
    except (TypeError, ValueError):
        return str(value)
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def write_index(results: list[TranscriptResult], transcripts_dir: Path) -> None:
    lines = [
        "# 逐字稿索引",
        "",
        f"產生時間：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"檔案數：{len(results)}",
        "",
    ]
    for index, result in enumerate(results, start=1):
        output_dir = Path(result.output_dir)
        rel_md = output_dir.relative_to(ROOT) / "transcript.md"
        source_name = Path(result.source_file).name
        lines.append(f"{index}. [{source_name}]({rel_md.as_posix()})")
    (transcripts_dir / "transcripts_index.md").write_text("\n".join(lines), encoding="utf-8")


def transcribe_file(source: Path, args) -> TranscriptResult:
    relative_parent = source.parent.relative_to(args.media_dir)
    output_dir = args.output_dir / relative_parent / slugify(source.stem)
    output_dir.mkdir(parents=True, exist_ok=True)
    audio_path = ensure_audio(source, output_dir, args.force)

    if args.engine == "openai":
        text, segments = transcribe_with_openai(audio_path, args.model, args.language)
    elif args.engine == "whisper":
        text, segments = transcribe_with_local_whisper(audio_path, args.model, args.language)
    else:
        raise ValueError(f"Unsupported engine: {args.engine}")

    result = TranscriptResult(
        source_file=str(source),
        audio_file=str(audio_path),
        output_dir=str(output_dir),
        engine=args.engine,
        model=args.model,
        language=args.language,
        text=text,
        segments=segments,
        created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )
    write_transcript(result)
    return result


def main() -> int:
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="Transcribe local audio/video files from media/.")
    parser.add_argument("--media-dir", type=Path, default=MEDIA_DIR, help="Folder containing local media files.")
    parser.add_argument("--output-dir", type=Path, default=TRANSCRIPTS_DIR, help="Folder for transcript outputs.")
    parser.add_argument("--engine", choices=["openai", "whisper"], default="openai")
    parser.add_argument("--model", default="gpt-4o-mini-transcribe", help="OpenAI or local Whisper model name.")
    parser.add_argument("--language", default="zh", help="Language hint, e.g. zh, en. Use empty string for auto.")
    parser.add_argument("--force", action="store_true", help="Recreate extracted audio and overwrite transcripts.")
    args = parser.parse_args()

    args.media_dir = args.media_dir.resolve()
    args.output_dir = args.output_dir.resolve()
    args.language = args.language or None

    files = find_media_files(args.media_dir)
    if not files:
        print(f"No supported media files found under: {args.media_dir}")
        print("Put .mp3, .wav, .m4a, .mp4, or .mov files in media/, then run again.")
        return 1

    args.output_dir.mkdir(parents=True, exist_ok=True)
    results: list[TranscriptResult] = []
    for source in files:
        print(f"Transcribing: {source}")
        result = transcribe_file(source, args)
        results.append(result)
        write_index(results, args.output_dir)
        print(f"Wrote: {Path(result.output_dir) / 'transcript.md'}")

    write_index(results, args.output_dir)
    print(f"Wrote: {args.output_dir / 'transcripts_index.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
