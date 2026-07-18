from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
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
DEFAULT_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a"}
VIDEO_EXTENSIONS = {".mp4", ".mov"}
SUPPORTED_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS


def looks_like_local_path(value: str) -> bool:
    text = str(value or "").strip().strip('"').strip("'")
    if not text:
        return False
    if re.match(r"^[A-Za-z]:[\\/]", text):
        return True
    if text.startswith(("/", "\\")):
        return True
    return "\\" in text or ("/" in text and not text.startswith(("http://", "https://")))


def validate_api_key(value: str, provider: str) -> str:
    api_key = str(value or "").strip()
    if looks_like_local_path(api_key):
        raise RuntimeError(f"{provider} API key looks like a local file path. Please replace AI_API_KEY in .env with a real API key.")
    return api_key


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

    api_key = os.getenv("AI_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("AI API Key is not set. Put AI_API_KEY in .env before using --engine openai.")
    api_key = validate_api_key(api_key, "OpenAI")

    client = OpenAI(api_key=api_key)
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


def gemini_api_key() -> str:
    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("AI_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("AI API Key is not set. Put GEMINI_API_KEY or AI_API_KEY in .env for Gemini.")
    return validate_api_key(api_key, "Gemini")


def gemini_base_url() -> str:
    return os.getenv("GEMINI_BASE_URL") or DEFAULT_GEMINI_BASE_URL


def gemini_upload_base_url(base_url: str) -> str:
    parsed = urllib.parse.urlparse(base_url)
    if not parsed.scheme or not parsed.netloc:
        return "https://generativelanguage.googleapis.com"
    return f"{parsed.scheme}://{parsed.netloc}"


def http_json_request(url: str, payload: dict, headers: dict[str, str] | None = None, timeout: int = 180) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Gemini API request failed: HTTP {error.code}: {detail}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"Gemini API request failed: {error}") from error


def upload_file_to_gemini(audio_path: Path, api_key: str, base_url: str) -> dict:
    mime_type = mimetypes.guess_type(audio_path.name)[0] or "audio/mpeg"
    num_bytes = audio_path.stat().st_size
    start_url = f"{gemini_upload_base_url(base_url)}/upload/v1beta/files"
    metadata = json.dumps({"file": {"display_name": audio_path.name}}, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        start_url,
        data=metadata,
        headers={
            "x-goog-api-key": api_key,
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(num_bytes),
            "X-Goog-Upload-Header-Content-Type": mime_type,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            upload_url = response.headers.get("x-goog-upload-url")
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Gemini file upload start failed: HTTP {error.code}: {detail}") from error
    if not upload_url:
        raise RuntimeError("Gemini file upload did not return x-goog-upload-url.")

    upload_request = urllib.request.Request(
        upload_url,
        data=audio_path.read_bytes(),
        headers={
            "Content-Length": str(num_bytes),
            "X-Goog-Upload-Offset": "0",
            "X-Goog-Upload-Command": "upload, finalize",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(upload_request, timeout=300) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Gemini file upload failed: HTTP {error.code}: {detail}") from error
    file_info = result.get("file") or result
    if not file_info.get("uri"):
        raise RuntimeError(f"Gemini file upload response did not contain file.uri: {result}")
    file_info.setdefault("mime_type", mime_type)
    return file_info


def extract_gemini_text(response_json: dict) -> str:
    if isinstance(response_json.get("output_text"), str):
        return response_json["output_text"]
    outputs = response_json.get("outputs")
    if isinstance(outputs, list):
        texts = [item.get("text", "") for item in outputs if isinstance(item, dict) and item.get("type") == "text"]
        if texts:
            return "\n".join(texts)
    candidates = response_json.get("candidates")
    if isinstance(candidates, list):
        parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
        texts = [part.get("text", "") for part in parts if isinstance(part, dict) and part.get("text")]
        if texts:
            return "\n".join(texts)
    steps = response_json.get("steps")
    if isinstance(steps, list):
        texts: list[str] = []
        for step in steps:
            for part in step.get("content", []) if isinstance(step, dict) else []:
                if isinstance(part, dict) and part.get("type") == "text" and part.get("text"):
                    texts.append(part["text"])
        if texts:
            return "\n".join(texts)
    raise RuntimeError(f"Gemini response did not contain text: {response_json}")


def parse_transcript_json(output_text: str) -> tuple[str, list[dict]]:
    cleaned = output_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        return output_text.strip(), []
    if isinstance(data, dict):
        text = str(data.get("text") or data.get("transcript") or "").strip()
        segments = data.get("segments") if isinstance(data.get("segments"), list) else []
        normalized: list[dict] = []
        for item in segments:
            if not isinstance(item, dict):
                continue
            segment_text = str(item.get("text") or item.get("content") or "").strip()
            normalized.append(
                {
                    "start": item.get("start"),
                    "end": item.get("end"),
                    "text": segment_text,
                }
            )
        if not text:
            text = "\n".join(segment.get("text", "") for segment in normalized if segment.get("text")).strip()
        return text, normalized
    return output_text.strip(), []


def transcribe_with_gemini(audio_path: Path, model: str, language: str | None) -> tuple[str, list[dict]]:
    api_key = gemini_api_key()
    base_url = gemini_base_url().rstrip("/")
    file_info = upload_file_to_gemini(audio_path, api_key, base_url)
    language_hint = f"Language hint: {language}." if language else "Detect the language automatically."
    prompt = (
        "Generate an accurate transcript for this course audio. "
        f"{language_hint} Return only valid JSON with this shape: "
        '{"text":"full transcript","segments":[{"start":0,"end":12.3,"text":"segment text"}]}. '
        "Use seconds for start/end. If exact timestamps are uncertain, estimate them."
    )
    payload = {
        "model": model,
        "input": [
            {"type": "text", "text": prompt},
            {
                "type": "audio",
                "uri": file_info["uri"],
                "mime_type": file_info.get("mime_type") or file_info.get("mimeType") or "audio/mpeg",
            },
        ],
    }
    response_json = http_json_request(
        f"{base_url}/interactions",
        payload,
        headers={"x-goog-api-key": api_key},
        timeout=300,
    )
    return parse_transcript_json(extract_gemini_text(response_json))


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
    elif args.engine == "gemini":
        text, segments = transcribe_with_gemini(audio_path, args.model, args.language)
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
    parser.add_argument("--engine", choices=["openai", "gemini", "whisper"], default="openai")
    parser.add_argument("--model", default="gpt-4o-mini-transcribe", help="OpenAI, Gemini, or local Whisper model name.")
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
