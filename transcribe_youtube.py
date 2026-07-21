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

from transcribe_videos import (
    ROOT,
    format_seconds,
    transcribe_with_gemini,
    transcribe_with_local_whisper,
    transcribe_with_openai,
)


try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except AttributeError:
    pass


DEFAULT_OUTPUT_DIR = ROOT / "transcripts_youtube"
DEFAULT_LANGUAGES = ["zh-Hant", "zh-TW", "zh", "zh-Hans", "en"]
@dataclass(frozen=True)
class YoutubeTranscriptResult:
    section: str | None
    title: str
    youtube_id: str
    url: str
    output_dir: str
    source: str
    engine: str | None
    model: str | None
    language: str | None
    text: str
    segments: list[dict]
    created_at: str


def extract_youtube_id(value: str) -> str:
    value = value.strip()
    patterns = [
        r"youtube\.com/watch\?v=([A-Za-z0-9_-]{6,})",
        r"youtube\.com/embed/([A-Za-z0-9_-]{6,})",
        r"youtu\.be/([A-Za-z0-9_-]{6,})",
        r"^[A-Za-z0-9_-]{6,}$",
    ]
    for pattern in patterns:
        match = re.search(pattern, value)
        if match:
            return match.group(1) if match.groups() else value
    raise ValueError(f"Could not extract YouTube ID from: {value}")


def youtube_watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def slugify(value: str) -> str:
    value = value.strip()
    value = re.sub(r"[\\/:*?\"<>|]+", "-", value)
    value = re.sub(r"\s+", "-", value)
    value = re.sub(r"-{2,}", "-", value).strip("-")
    return value or "youtube-video"


def read_video_sources(path: Path) -> list[tuple[str | None, str, str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    results: list[tuple[str | None, str, str]] = []
    for item in data:
        section = item.get("section")
        title = item.get("title") or item.get("page_url") or "youtube-video"
        for youtube_id in item.get("youtube_ids") or []:
            results.append((section, title, youtube_id))
    return dedupe_sources(results)


def dedupe_sources(items: list[tuple[str | None, str, str]]) -> list[tuple[str | None, str, str]]:
    seen: set[str] = set()
    result: list[tuple[str | None, str, str]] = []
    for section, title, youtube_id in items:
        if youtube_id in seen:
            continue
        seen.add(youtube_id)
        result.append((section, title, youtube_id))
    return result


def fetch_youtube_caption(video_id: str, languages: list[str]) -> tuple[str, list[dict], str] | None:
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError as exc:
        raise RuntimeError("youtube-transcript-api is not installed. Run: pip install -r requirements.txt") from exc

    try:
        if hasattr(YouTubeTranscriptApi, "get_transcript"):
            transcript = YouTubeTranscriptApi.get_transcript(video_id, languages=languages)
        else:
            transcript = YouTubeTranscriptApi().fetch(video_id, languages=languages).to_raw_data()
    except Exception as exc:
        print(f"No YouTube caption fetched for {video_id}: {exc}")
        return None

    segments: list[dict] = []
    text_parts: list[str] = []
    for segment in transcript:
        text = str(segment.get("text", "")).replace("\n", " ").strip()
        start = float(segment.get("start", 0))
        duration = float(segment.get("duration", 0))
        end = start + duration
        if text:
            text_parts.append(text)
        segments.append({"start": start, "end": end, "text": text})
    return "\n".join(text_parts), segments, ",".join(languages)


def download_audio_with_ytdlp(url: str, output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    template = output_dir / "audio.%(ext)s"
    try:
        from yt_dlp import YoutubeDL

        options = {
            "format": "bestaudio[ext=m4a]/bestaudio[ext=webm]/bestaudio/best",
            "noplaylist": True,
            "outtmpl": str(template),
        }
        with YoutubeDL(options) as downloader:
            downloader.download([url])
    except Exception as exc:
        raise RuntimeError(
            "yt-dlp audio download failed. YouTube may be blocking this video "
            "(for example HTTP 403), or yt-dlp may need to be updated."
        ) from exc
    candidates = sorted(output_dir.glob("audio.*"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not candidates:
        raise RuntimeError(f"yt-dlp finished but no audio file was found in {output_dir}")
    return candidates[0]


def ffmpeg_executable() -> str:
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg
    except ImportError as exc:
        raise RuntimeError("ffmpeg was not found. Run: pip install -r requirements.txt") from exc
    return imageio_ffmpeg.get_ffmpeg_exe()


def split_audio(audio_path: Path, output_dir: Path, chunk_seconds: int) -> list[Path]:
    chunks_dir = output_dir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(chunks_dir.glob("chunk_*.mp3"))
    if existing:
        return existing

    ffmpeg = ffmpeg_executable()
    pattern = chunks_dir / "chunk_%03d.mp3"
    command = [
        ffmpeg,
        "-y",
        "-i",
        str(audio_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "segment",
        "-segment_time",
        str(chunk_seconds),
        "-reset_timestamps",
        "1",
        str(pattern),
    ]
    subprocess.run(command, check=True)
    chunks = sorted(chunks_dir.glob("chunk_*.mp3"))
    if not chunks:
        raise RuntimeError(f"ffmpeg did not create audio chunks in {chunks_dir}")
    return chunks


def transcribe_audio_chunks(audio_path: Path, output_dir: Path, args) -> tuple[str, list[dict], list[Path]]:
    chunks = split_audio(audio_path, output_dir, args.chunk_seconds)
    texts: list[str] = []
    all_segments: list[dict] = []
    offset = 0.0
    for index, chunk in enumerate(chunks, start=1):
        print(f"Transcribing chunk {index}/{len(chunks)}: {chunk.name}")
        if args.engine == "openai":
            text, segments = transcribe_with_openai(chunk, args.model, args.language)
        elif args.engine == "gemini":
            text, segments = transcribe_with_gemini(chunk, args.model, args.language)
        elif args.engine == "whisper":
            text, segments = transcribe_with_local_whisper(chunk, args.model, args.language)
        else:
            raise ValueError(f"Unsupported engine: {args.engine}")

        texts.append(text.strip())
        for segment in segments:
            copied = dict(segment)
            if "start" in copied:
                copied["start"] = float(copied["start"]) + offset
            if "end" in copied:
                copied["end"] = float(copied["end"]) + offset
            all_segments.append(copied)
        offset += float(args.chunk_seconds)
    return "\n\n".join(text for text in texts if text), all_segments, chunks


def is_input_too_large_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return "input_too_large" in message or "too large" in message or "tokens" in message


def transcribe_from_audio(url: str, output_dir: Path, args) -> tuple[str, list[dict], Path]:
    audio_path = download_audio_with_ytdlp(url, output_dir)
    try:
        if args.engine == "openai":
            text, segments = transcribe_with_openai(audio_path, args.model, args.language)
        elif args.engine == "gemini":
            text, segments = transcribe_with_gemini(audio_path, args.model, args.language)
        elif args.engine == "whisper":
            text, segments = transcribe_with_local_whisper(audio_path, args.model, args.language)
        else:
            raise ValueError(f"Unsupported engine: {args.engine}")
    except Exception as exc:
        if not args.auto_chunk or not is_input_too_large_error(exc):
            raise
        print("Audio is too large for one transcription request. Splitting into chunks...")
        text, segments, _chunks = transcribe_audio_chunks(audio_path, output_dir, args)
    return text, segments, audio_path


def failed_transcript_result(
    section: str | None,
    title: str,
    youtube_id: str,
    url: str,
    output_dir: Path,
    args,
    exc: Exception,
) -> YoutubeTranscriptResult:
    message = str(exc).strip() or exc.__class__.__name__
    source = "audio_download_failed" if "yt-dlp" in message.lower() else "audio_transcription_failed"
    text = (
        "此影片無法完成逐字稿轉錄，因此完整流程已略過這支影片並繼續處理其他內容。\n\n"
        f"失敗原因：{message}\n\n"
        "可嘗試稍後重跑，或更新 yt-dlp 後再執行。"
    )
    return YoutubeTranscriptResult(
        section=section,
        title=title,
        youtube_id=youtube_id,
        url=url,
        output_dir=str(output_dir),
        source=source,
        engine=args.engine,
        model=args.model,
        language=args.language,
        text=text,
        segments=[],
        created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )


def write_result(result: YoutubeTranscriptResult) -> None:
    output_dir = Path(result.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "transcript.json").write_text(
        json.dumps(asdict(result), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    lines = [
        f"# {result.title}",
        "",
        f"- YouTube ID：{result.youtube_id}",
        f"- 單元：{result.section or '未分類'}",
        f"- URL：{result.url}",
        f"- 來源：{result.source}",
        f"- 引擎：{result.engine or 'none'}",
        f"- 模型：{result.model or 'none'}",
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


def write_index(results: list[YoutubeTranscriptResult], output_dir: Path) -> None:
    lines = [
        "# YouTube 逐字稿索引",
        "",
        f"產生時間：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"影片數：{len(results)}",
        "",
    ]
    for index, result in enumerate(results, start=1):
        rel_md = Path(result.output_dir).relative_to(ROOT) / "transcript.md"
        lines.append(f"{index}. [{result.title}]({rel_md.as_posix()})")
    (output_dir / "transcripts_index.md").write_text("\n".join(lines), encoding="utf-8")


def transcribe_one(section: str | None, title: str, youtube_id: str, args) -> YoutubeTranscriptResult:
    url = youtube_watch_url(youtube_id)
    output_dir = args.output_dir / f"{slugify(title)}-{youtube_id}"
    languages = [language.strip() for language in args.caption_languages.split(",") if language.strip()]

    if not args.skip_captions:
        caption = fetch_youtube_caption(youtube_id, languages)
        if caption is not None:
            text, segments, caption_language = caption
            result = YoutubeTranscriptResult(
                section=section,
                title=title,
                youtube_id=youtube_id,
                url=url,
                output_dir=str(output_dir),
                source="youtube_caption",
                engine=None,
                model=None,
                language=caption_language,
                text=text,
                segments=segments,
                created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            )
            write_result(result)
            return result

    if not args.allow_audio_download:
        reason = "Caption lookup was skipped." if args.skip_captions else "No YouTube caption was available."
        result = YoutubeTranscriptResult(
            section=section,
            title=title,
            youtube_id=youtube_id,
            url=url,
            output_dir=str(output_dir),
            source="needs_audio",
            engine=None,
            model=None,
            language=args.language,
            text=f"{reason} Audio download transcription is disabled.",
            segments=[],
            created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
        write_result(result)
        return result

    try:
        text, segments, audio_path = transcribe_from_audio(url, output_dir, args)
    except Exception as exc:
        if args.stop_on_transcribe_error:
            raise
        result = failed_transcript_result(section, title, youtube_id, url, output_dir, args, exc)
        write_result(result)
        print(f"Warning: failed to transcribe {title} ({youtube_id}): {exc}")
        return result

    result = YoutubeTranscriptResult(
        section=section,
        title=title,
        youtube_id=youtube_id,
        url=url,
        output_dir=str(output_dir),
        source=f"audio_download:{audio_path.name}",
        engine=args.engine,
        model=args.model,
        language=args.language,
        text=text,
        segments=segments,
        created_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )
    write_result(result)
    return result


def main() -> int:
    load_dotenv(ROOT / ".env")
    parser = argparse.ArgumentParser(description="Transcribe YouTube URLs or IDs to local Markdown files.")
    parser.add_argument("urls", nargs="*", help="YouTube URLs or IDs.")
    parser.add_argument("--sources-json", type=Path, help="video_sources.json generated by inspect_week_videos.py.")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--caption-languages", default=",".join(DEFAULT_LANGUAGES), help="Comma-separated YouTube caption language priority.")
    parser.add_argument("--skip-captions", action="store_true", help="Skip YouTube caption lookup and transcribe from downloaded audio directly.")
    parser.add_argument("--allow-audio-download", action=argparse.BooleanOptionalAction, default=True, help="Download YouTube audio and transcribe when captions are unavailable. Default: true.")
    parser.add_argument("--engine", choices=["openai", "gemini", "whisper"], default="openai")
    parser.add_argument("--model", default="gpt-4o-mini-transcribe")
    parser.add_argument("--language", default="zh")
    parser.add_argument("--auto-chunk", action=argparse.BooleanOptionalAction, default=True, help="Split audio and retry when a transcription request is too large.")
    parser.add_argument("--chunk-seconds", type=int, default=600, help="Chunk length used by --auto-chunk.")
    parser.add_argument("--stop-on-transcribe-error", action="store_true", help="Stop the whole run if one video cannot be transcribed.")
    args = parser.parse_args()

    args.output_dir = args.output_dir.resolve()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    args.language = args.language or None

    sources: list[tuple[str | None, str, str]] = []
    if args.sources_json:
        sources.extend(read_video_sources(args.sources_json))
    for value in args.urls:
        youtube_id = extract_youtube_id(value)
        sources.append((None, youtube_id, youtube_id))
    sources = dedupe_sources(sources)

    if not sources:
        print("No YouTube URLs/IDs were provided.")
        print("Examples:")
        print("  .\\.venv\\Scripts\\python.exe transcribe_youtube.py https://www.youtube.com/watch?v=yZqcBikIf9Q")
        print("  .\\.venv\\Scripts\\python.exe transcribe_youtube.py --sources-json data\\courses\\...\\video_sources.json")
        return 1

    results: list[YoutubeTranscriptResult] = []
    for section, title, youtube_id in sources:
        print(f"Transcribing YouTube video: {title} ({youtube_id})")
        result = transcribe_one(section, title, youtube_id, args)
        results.append(result)
        write_index(results, args.output_dir)
        print(f"Wrote: {Path(result.output_dir) / 'transcript.md'}")

    write_index(results, args.output_dir)
    print(f"Wrote: {args.output_dir / 'transcripts_index.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
