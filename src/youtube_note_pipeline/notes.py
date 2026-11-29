"""Markdown parsing and rendering."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from youtube_note_pipeline.captions import render_transcript
from youtube_note_pipeline.models import (
    RawCaptureManifest,
    TranscriptionProvenance,
    TranscriptSegment,
    VideoSource,
)
from youtube_note_pipeline.naming import path_to_file_uri
from youtube_note_pipeline.sections import section_headings
from youtube_note_pipeline.summary_resources import (
    SummaryProfile,
    render_summary_template,
)
from youtube_note_pipeline.thumbnails import standard_thumbnail_url
from youtube_note_pipeline.yaml_format import load_yaml, normalize_note, yaml_quote

SOURCE_NOTE_SCHEMA_VERSION = "1.0"
DESCRIPTION_MAX_CHARS = 240
# Optional source note fields, written only when the transcript came from speech recognition.
SPEECH_RECOGNITION = "speech-recognition"
TRANSCRIPTION_FIELDS = ("transcriptSource", "transcriber")
# After transcriber, only when generative AI corrected the recognized text: the
# connection (genai_profile, provider and model), for searching notes by it.
CORRECTION_FIELD = "transcriptCorrector"


def speech_recognition_notice(transcriber: str, corrector: str | None = None) -> str:
    notice = (
        "> [!NOTE]\n"
        f"> この文字起こしは、YouTube の字幕ではなく、音声認識（{transcriber}）から作りました。"
    )
    if corrector:
        notice += (
            f"固有名詞・用語の表記は、生成AI（{corrector}）が動画のタイトル・チャンネル名・"
            "概要欄を参考に直しました。"
        )
    return notice + "数字・固有名詞などの聞き取りの誤りを含むことがあります。"


def transcription_notice(transcription: TranscriptionProvenance) -> str:
    """The notice of a transcript note made from this speech recognition capture."""
    correction = transcription.correction
    return speech_recognition_notice(
        transcription.description(), correction.description() if correction else None,
    )


def compact_description(value: str, max_chars: int = DESCRIPTION_MAX_CHARS) -> str:
    normalized = " ".join(value.split())
    if len(normalized) <= max_chars:
        return normalized
    boundary = max(normalized.rfind(mark, 0, max_chars) for mark in "。！？.!?")
    if boundary >= max_chars // 2:
        return normalized[: boundary + 1]
    return normalized[: max_chars - 1].rstrip() + "…"


def split_note(text: str) -> tuple[dict[str, Any], str]:
    normalized = text.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        raise ValueError("note must start with YAML frontmatter")
    end = normalized.find("\n---\n", 4)
    if end < 0:
        raise ValueError("frontmatter closing delimiter is missing")
    try:
        metadata = load_yaml(normalized[4:end])
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid YAML frontmatter: {exc}") from exc
    if not isinstance(metadata, dict):
        raise ValueError("frontmatter must be a mapping")
    if "date" in metadata and "created" not in metadata:
        metadata["created"] = metadata.pop("date")
    return dict(metadata), normalized[end + 5 :]


def transcript_from_source(text: str) -> str:
    _, body = split_note(text)
    match = re.search(r"(?m)^## Transcript\s*$", body)
    if not match:
        raise ValueError("source note has no Transcript heading")
    transcript = body[match.end() :].strip()
    if not transcript:
        raise ValueError("source note Transcript is empty")
    return transcript


def summary_section(body: str, heading: str, next_heading: str | None = None) -> str:
    spans = section_headings(body)
    matching = [index for index, (_, _, name) in enumerate(spans) if name == heading]
    if not matching:
        raise ValueError(f"summary note has no {heading} heading")
    index = matching[0]
    start = spans[index][1]
    end = len(body)
    if next_heading:
        following = [offset for offset, _, name in spans[index + 1:] if name == next_heading]
        if not following:
            raise ValueError(f"summary note has no {next_heading} heading")
        end = following[0]
    elif index + 1 < len(spans):
        end = spans[index + 1][0]
    value = body[start:end].strip()
    if not value:
        raise ValueError(f"{heading} section is empty")
    return value


def update_source_description(text: str, description: str, updated: datetime) -> str:
    normalized = text.replace("\r\n", "\n")
    end = normalized.find("\n---\n", 4)
    if not normalized.startswith("---\n") or end < 0:
        raise ValueError("source note has invalid YAML frontmatter")
    lines = normalized[:end].splitlines()
    replacements = {
        "description": f"description: {yaml_quote(compact_description(description))}",
        "updated": f"updated: {yaml_quote(updated.isoformat(timespec='seconds'))}",
    }
    replaced: set[str] = set()
    for index, line in enumerate(lines):
        key = line.partition(":")[0]
        if key in replacements:
            lines[index] = replacements[key]
            replaced.add(key)
    missing = set(replacements) - replaced
    if missing:
        raise ValueError(f"source frontmatter is missing: {', '.join(sorted(missing))}")
    return normalize_note(("\n".join(lines) + normalized[end:]).encode("utf-8")).decode("utf-8")


def _cover_url(video: VideoSource) -> str:
    # Summaries inherit the source cover, including existing notes.
    return video.thumbnail or standard_thumbnail_url(video.video_id)


def render_source(
    manifest: RawCaptureManifest,
    segments: list[TranscriptSegment],
    now: datetime,
    note_id: str | None = None,
    created_at: datetime | str | None = None,
) -> str:
    video = manifest.video
    created = created_at or now
    created_text = created if isinstance(created, str) else created.isoformat(timespec="seconds")
    author_lines = ["author:"]
    if isinstance(video.author, str):
        author_lines = [f"author: {yaml_quote(video.author)}"]
    elif video.author:
        author_lines = ["author:", *(f"  - {yaml_quote(item)}" for item in video.author)]
    transcription_lines: list[str] = []
    notice: list[str] = []
    if manifest.transcription is not None:
        transcriber = manifest.transcription.description()
        transcription_lines = [
            f"transcriptSource: {SPEECH_RECOGNITION}",
            f"transcriber: {yaml_quote(transcriber)}",
        ]
        correction = manifest.transcription.correction
        if correction is not None:
            transcription_lines.append(
                f"{CORRECTION_FIELD}: {yaml_quote(correction.description())}"
            )
        notice = [transcription_notice(manifest.transcription), ""]
    frontmatter = [
        "---",
        "type: transcript",
        f"schemaVersion: {yaml_quote(SOURCE_NOTE_SCHEMA_VERSION)}",
        f"title: {yaml_quote(video.title)}",
        'description: ""',
        f"cover: {standard_thumbnail_url(video.video_id, video.thumbnail)}",
        f"url: {video.canonical_url}",
        "linkStatus: active",
        "domain: youtube.com",
        "favicon: https://www.youtube.com/favicon.ico",
        *author_lines,
        f"published: {yaml_quote(video.published)}",
        *transcription_lines,
        "generator: youtube-note-pipeline",
        f"created: {yaml_quote(created_text)}",
        f"updated: {yaml_quote(now.isoformat(timespec='seconds'))}",
        f"noteId: {note_id or uuid.uuid4()}",
        "---",
        "",
        f"# {video.title}",
        "",
        f"![]({video.canonical_url})",
        "",
        *notice,
        "---",
        "",
        "## Transcript",
        "",
        render_transcript(segments, segment_breaks=manifest.is_transcribed),
        "",
    ]
    return "\n".join(frontmatter)


def _timestamp(value: object) -> str:
    seconds = int(str(value))
    return f"{seconds // 60}:{seconds % 60:02d}"


def render_summary(
    video: VideoSource,
    source_path: Path,
    document: dict[str, Any],
    now: datetime,
    generator: str,
    profile: SummaryProfile,
    note_id: str | None = None,
    created_at: datetime | str | None = None,
) -> str:
    created = created_at or now
    created_text = created if isinstance(created, str) else created.isoformat(timespec="seconds")
    context: dict[str, object] = {
        "cover": _cover_url(video),
        "created": created_text,
        "document": document,
        "generator": generator,
        "note_id": note_id or str(uuid.uuid4()),
        "output_schema": profile.output_schema,
        "prompt": profile.prompt,
        "source_uri": path_to_file_uri(source_path),
        "template": profile.template,
        "updated": now.isoformat(timespec="seconds"),
        "video": video,
    }
    return render_summary_template(
        profile.template,
        context,
        {
            "compact_description": compact_description,
            "timestamp": _timestamp,
            "yaml_quote": yaml_quote,
        },
    )
