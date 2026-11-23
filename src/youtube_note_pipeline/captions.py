"""Caption selection, JSON3 normalization, and transcript validation."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qs, urlsplit

from youtube_note_pipeline.models import CaptionSelection, TranscriptSegment

SENTENCE_ENDINGS = frozenset("。！？!?.")
SENTENCE_CLOSERS = frozenset("」』）)]\"'")
TARGET_CHARS = 140
MAX_SPAN_SECONDS = 35
MAX_PARAGRAPH_CHARS = 220
# A number split across caption segments ("22." + "9%") has no pause between the segments.
DECIMAL_JOIN_GAP_MS = 1000
TRANSCRIPT_LINE = re.compile(
    r"(?m)^\*\*(?P<timestamp>(?:\d+:)?\d{1,2}:\d{2})\*\* · (?P<text>\S.*)$"
)


def _language_match(candidate: str, preferred: str) -> bool:
    return candidate == preferred or candidate.split("-")[0] == preferred.split("-")[0]


def _is_translated(track: dict[str, Any]) -> bool:
    return "tlang" in parse_qs(urlsplit(str(track["url"])).query, keep_blank_values=True)


def select_caption(
    info: dict[str, Any], fallback_languages: list[str]
) -> tuple[CaptionSelection, dict[str, Any]] | None:
    manual = info.get("subtitles") or {}
    automatic = info.get("automatic_captions") or {}
    original = str(info.get("language") or info.get("original_language") or "").strip()

    def find(
        tracks: dict[str, Any],
        language: str,
        source_kind: str,
        selection_kind: str,
        untranslated_only: bool = False,
    ) -> tuple[CaptionSelection, dict[str, Any]] | None:
        candidates: list[tuple[str, dict[str, Any]]] = []
        for code, formats in tracks.items():
            if not _language_match(str(code), language):
                continue
            for track in formats or []:
                if track.get("ext") == "json3" and track.get("url"):
                    if untranslated_only and _is_translated(track):
                        continue
                    candidates.append((str(code), track))
        if not candidates:
            return None
        # YouTube can list translated and original tracks under the same language,
        # or put the original in a later "-orig" entry. Inspect every matching track.
        # A tlang parameter requests translation; preserve source order for ties.
        code, selected = min(
            candidates,
            key=lambda candidate: _is_translated(candidate[1]),
        )
        selection = CaptionSelection(
            language=code,
            kind=selection_kind,  # type: ignore[arg-type]
            source_kind=source_kind,  # type: ignore[arg-type]
        )
        return selection, dict(selected)

    # Metadata can describe a dubbed audio language. Prefer real caption tracks
    # in that language, then usable yt-dlp original-language markers, before any
    # translated metadata-language track. Never infer an original from any random
    # untranslated subtitle: it could be a manually supplied translation.
    original_languages = [original] if original else []
    for code, formats in automatic.items():
        code = str(code)
        if code.endswith("-orig") and any(
            track.get("ext") == "json3" and track.get("url") and not _is_translated(track)
            for track in formats or []
        ):
            language = code.removesuffix("-orig")
            if language and language not in original_languages:
                original_languages.append(language)
    for language in original_languages:
        result = find(manual, language, "subtitles", "manual", untranslated_only=True)
        if result:
            return result
        result = find(
            automatic, language, "automatic_captions", "automatic", untranslated_only=True,
        )
        if result:
            return result

    if original:
        result = find(manual, original, "subtitles", "manual")
        if result:
            return result
        result = find(automatic, original, "automatic_captions", "automatic")
        if result:
            return result
    for language in fallback_languages:
        result = find(manual, language, "subtitles", "fallback")
        if result:
            return result
        result = find(automatic, language, "automatic_captions", "fallback")
        if result:
            return result
    return None


def parse_json3(data: bytes | str) -> list[TranscriptSegment]:
    try:
        payload = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, RecursionError) as exc:
        # RecursionError: JSON nested too deeply to decode.
        raise ValueError(f"invalid captions JSON3: {exc}") from exc
    # A JSON value of another shape is invalid captions too: callers treat ValueError
    # as broken captions, so it must not surface as AttributeError or TypeError.
    if not isinstance(payload, dict):
        raise ValueError("invalid captions JSON3: the top level must be an object")
    events = payload.get("events", [])
    if not isinstance(events, list):
        raise ValueError("invalid captions JSON3: events must be a list")
    segments: list[TranscriptSegment] = []
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("invalid captions JSON3: each event must be an object")
        parts = event.get("segs", [])
        if not isinstance(parts, list) or not all(isinstance(part, dict) for part in parts):
            raise ValueError("invalid captions JSON3: segs must be a list of objects")
        texts = [part.get("utf8", "") for part in parts]
        if not all(isinstance(value, str) for value in texts):
            raise ValueError("invalid captions JSON3: utf8 must be text")
        text = re.sub(r"\s+", " ", "".join(texts)).strip()
        if not text:
            continue
        # int() would read true and false as 1 and 0.
        if any(isinstance(event.get(key), bool) for key in ("tStartMs", "dDurationMs")):
            raise ValueError("text event has invalid timing")
        try:
            start_ms = int(event["tStartMs"])
            end_ms = start_ms + max(0, int(event.get("dDurationMs", 0)))
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            # OverflowError: JSON allows Infinity, which int() cannot convert.
            raise ValueError("text event has invalid timing") from exc
        segments.append(TranscriptSegment(start_ms=start_ms, end_ms=end_ms, text=text))
    if not segments:
        raise ValueError("captions JSON3 contains no text segments")
    if any(
        current.start_ms < previous.start_ms
        for previous, current in zip(segments, segments[1:], strict=False)
    ):
        raise ValueError("captions JSON3 timestamps are not chronological")
    return segments


def normalized_stream(texts: Iterable[str]) -> str:
    return re.sub(r"\s+", "", "".join(texts))


def transcript_hash(segments: list[TranscriptSegment]) -> str:
    return hashlib.sha256(normalized_stream(item.text for item in segments).encode()).hexdigest()


def _join(left: str, right: str) -> str:
    # Joining separate sentences keeps them apart: "2." + "3 more" is not "2.3 more".
    separator = (
        " " if re.search(r"[A-Za-z0-9.!?]$", left) and re.match(r"[A-Za-z0-9]", right) else ""
    )
    return f"{left}{separator}{right}"


def _sentences(
    segments: list[TranscriptSegment], segment_breaks: bool = False,
) -> list[TranscriptSegment]:
    """Split text into sentences at sentence-ending marks.

    A period between digits (22.9%) is a decimal point, also across segments that follow
    each other without a pause (at most DECIMAL_JOIN_GAP_MS). With
    segment_breaks, every segment end is also a sentence end: speech recognition output
    has few punctuation marks, and its segment starts are the only measured timestamps.
    """
    result: list[TranscriptSegment] = []
    buffer = ""
    start: int | None = None
    end = 0
    pending_end = False
    # The pending end is a period right after a digit; a following digit continues it.
    decimal_candidate = False

    def flush() -> None:
        nonlocal buffer, start, end, pending_end, decimal_candidate
        text = buffer.strip()
        if text and start is not None:
            result.append(TranscriptSegment(start_ms=start, end_ms=end, text=text))
        buffer, start, end, pending_end, decimal_candidate = "", None, 0, False, False

    for segment in segments:
        if decimal_candidate and segment.start_ms - end > DECIMAL_JOIN_GAP_MS:
            # "2." and a later "3 more" are separate sentences, not 2.3.
            decimal_candidate = False
        if buffer and re.search(r"[A-Za-z0-9]$", buffer) and re.match(r"[A-Za-z0-9]", segment.text):
            buffer += " "
        for character in segment.text:
            if pending_end and character not in SENTENCE_CLOSERS:
                if decimal_candidate and character.isdigit():
                    pending_end = decimal_candidate = False
                else:
                    flush()
            if start is None:
                start = segment.start_ms
            end = max(end, segment.end_ms)
            if character in SENTENCE_ENDINGS:
                pending_end = True
                decimal_candidate = character == "." and buffer[-1:].isdigit()
            buffer += character
        if segment_breaks and buffer.strip() and not pending_end:
            pending_end = True
            decimal_candidate = False
    flush()
    return result


def _split_long_segment(segment: TranscriptSegment) -> list[TranscriptSegment]:
    text = segment.text.strip()
    if len(text) <= TARGET_CHARS:
        return [segment.model_copy(update={"text": text})]

    chunks: list[tuple[int, int, str]] = []
    offset = 0
    while offset < len(text):
        limit = min(offset + TARGET_CHARS, len(text))
        end = limit
        if limit < len(text):
            boundary = text.rfind(" ", offset, limit + 1)
            if boundary > offset:
                end = boundary
        chunk = text[offset:end].strip()
        if chunk:
            chunks.append((offset, end, chunk))
        offset = end
        while offset < len(text) and text[offset].isspace():
            offset += 1

    duration = max(0, segment.end_ms - segment.start_ms)
    text_length = len(text)
    return [
        TranscriptSegment(
            start_ms=segment.start_ms + round(duration * start / text_length),
            end_ms=segment.start_ms + round(duration * end / text_length),
            text=chunk,
        )
        for start, end, chunk in chunks
    ]


def group_segments(
    segments: list[TranscriptSegment], segment_breaks: bool = False,
) -> list[TranscriptSegment]:
    grouped: list[TranscriptSegment] = []
    current: TranscriptSegment | None = None
    whole = _sentences(segments, segment_breaks)
    sentences: list[TranscriptSegment] = []
    for index, sentence in enumerate(whole):
        chunks = _split_long_segment(sentence)
        if segment_breaks and index + 1 < len(whole):
            # Recognized segments can overlap; estimated chunk times must not pass the
            # next measured start, so timestamps never go backwards.
            limit = max(sentence.start_ms, whole[index + 1].start_ms)
            chunks = [
                chunk.model_copy(update={"start_ms": min(chunk.start_ms, limit)})
                for chunk in chunks
            ]
        sentences.extend(chunks)
    for sentence in sentences:
        if current:
            candidate = _join(current.text, sentence.text)
            span = (max(current.end_ms, sentence.end_ms) - current.start_ms) / 1000
            if len(candidate) > TARGET_CHARS or span > MAX_SPAN_SECONDS:
                grouped.append(current)
                current = None
        if current is None:
            current = sentence
        else:
            current = TranscriptSegment(
                start_ms=current.start_ms,
                end_ms=max(current.end_ms, sentence.end_ms),
                text=_join(current.text, sentence.text),
            )
    if current:
        grouped.append(current)
    return grouped


def timestamp(milliseconds: int) -> str:
    seconds = max(0, milliseconds // 1000)
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def render_transcript(segments: list[TranscriptSegment], segment_breaks: bool = False) -> str:
    return "\n\n".join(
        f"**{timestamp(item.start_ms)}** · {item.text}"
        for item in group_segments(segments, segment_breaks)
    )


def validate_transcript(
    transcript: str,
    expected: list[TranscriptSegment],
    duration_seconds: float | None = None,
    max_tail_gap_seconds: float = 120,
) -> list[str]:
    errors: list[str] = []
    matches = list(TRANSCRIPT_LINE.finditer(transcript))
    invalid = [
        line
        for line in transcript.splitlines()
        if line.strip() and not TRANSCRIPT_LINE.fullmatch(line)
    ]
    if not matches:
        return ["Transcript has no timestamped segments"]
    if invalid:
        errors.append(f"Transcript contains {len(invalid)} non-segment line(s)")
    actual = [match.group("text") for match in matches]
    if normalized_stream(actual) != normalized_stream(item.text for item in expected):
        errors.append("Transcript text does not completely match captions JSON3")
    if max(len(re.sub(r"\s+", "", text)) for text in actual) > MAX_PARAGRAPH_CHARS:
        errors.append(f"Transcript paragraphs must be at most {MAX_PARAGRAPH_CHARS} characters")
    if duration_seconds is not None:
        tail_gap = duration_seconds - expected[-1].end_ms / 1000
        if tail_gap > max_tail_gap_seconds:
            errors.append(f"captions end too far before video end (gap={tail_gap:.1f}s)")
    return errors
