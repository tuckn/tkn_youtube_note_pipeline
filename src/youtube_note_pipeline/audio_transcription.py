"""Speech recognition instead of YouTube captions.

It is used for videos that have no allowed caption track, or for every video when
audio_transcription.when is always.

The audio is downloaded with the bundled yt-dlp and recognized by the separate
tkn-audio-transcriber CLI; its segments become captions JSON3, so the rest of the
pipeline treats them like YouTube captions. Recognition itself is never reimplemented here.

With audio_transcription.correction enabled, the same CLI (transcribe --correct) also
corrects proper nouns and terms with generative AI, given the video's title, channel and
description as reference text. Its segments keep the recognized text; the replacements in
its corrections log are applied here to make the captions.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeGuard

from youtube_note_pipeline.config import AudioTranscription, user_cache_root
from youtube_note_pipeline.io import sha256_file
from youtube_note_pipeline.models import (
    AudioDownload,
    CorrectionProvenance,
    TranscriptionProvenance,
)

logger = logging.getLogger(__name__)

TRANSCRIBER_TOOL = "tkn-audio-transcriber"
AUDIO_FORMAT = "bestaudio[ext=m4a]/bestaudio"
_AUDIO_RECORD = "audio.json"
_CORRECTION_CONTEXT = "correction-context.txt"
# Which settings made the correction in effect, for a retry after a later failure.
_CORRECTION_RECORD = "correction.json"
# Same allowance as the caption tail check: silence or music after the last speech.
MAX_AUDIO_GAP_SECONDS = 120
# tkn-audio-transcriber genai_profiles fields that never change the corrections.
_IGNORED_CONNECTION_FIELDS = ("timeout_seconds", "pricing")
# tkn-audio-transcriber settings (config list values) that change the recognized text.
_RECOGNITION_SETTINGS = (
    "provider", "model", "language", "beam_size", "compute_type", "chunk_seconds",
    "azure_speech_api_version", "azure_speech_endpoint", "azure_speech_region",
    "azure_speech_locale", "azure_speech_diarization_enabled",
    "azure_speech_max_speakers", "azure_speech_phrases", "azure_speech_phrase_files",
    "azure_speech_profanity_filter_mode",
)


class TranscriptionError(RuntimeError):
    """Speech recognition could not produce captions; the reason is the message."""


@dataclass(frozen=True)
class TranscriptionResult:
    captions: bytes
    segments: bytes
    manifest: bytes
    provenance: TranscriptionProvenance
    # The transcriber's corrections log; None when the text was not corrected.
    corrections: bytes | None = None


@dataclass(frozen=True)
class TranscriberSettings:
    """What tkn-audio-transcriber would use, read from its config without any audio."""

    # The profile settings that change the recognized text.
    recognition: dict[str, Any]
    # The connection that corrects the text: genai_profile and its genai_profiles entry
    # as written (connection); None when correction is disabled.
    correction: dict[str, Any] | None


def work_directory(video_id: str) -> Path:
    """Downloaded audio and transcriber outputs; removed after the capture is saved."""
    return user_cache_root() / "audio" / video_id


def find_executable(executable: str) -> str | None:
    path = Path(executable).expanduser()
    if path.is_file():
        return str(path)
    return shutil.which(executable)


def resolved_language(
    options: AudioTranscription, info: dict[str, Any], audio_language: str | None = None,
) -> str | None:
    """The --language passed to the transcriber; None leaves it to the profile.

    Only local (Whisper) profiles take --language, as a base code such as ja or en;
    a cloud profile's locale is part of the profile and is never overridden here.
    The downloaded audio track's own language wins over the video metadata, which can
    describe another (dubbed) track.
    """
    if options.mode != "local":
        return None
    language = (
        options.language or audio_language
        or info.get("language") or info.get("original_language")
    )
    if not language:
        return None
    return str(language).replace("_", "-").split("-")[0].lower() or None


def require_executable(options: AudioTranscription) -> str:
    executable = find_executable(options.executable)
    if executable is None:
        raise TranscriptionError(
            f"{options.executable} was not found; install tkn-audio-transcriber or set "
            "audio_transcription.executable"
        )
    return executable


def transcriber_settings(
    executable: str, options: AudioTranscription, directory: Path,
) -> TranscriberSettings:
    """The settings that change the recognized and corrected text, read without any audio.

    A saved result is reused only while these match, so editing the profile (its model,
    locale or Azure resource, say) or the AI connection in tkn-audio-transcriber's config
    is not hidden by an old capture. The --language this CLI adds is recorded separately
    (requested_language).
    """
    arguments = [executable, "--json", "--quiet", "config", "list", "--profile", options.profile]
    if options.config:
        arguments += ["--config", options.config]
    directory.mkdir(parents=True, exist_ok=True)
    payload = _invoke(arguments, directory)
    if f"{payload.get('active_mode')}/{payload.get('active_profile')}" != options.profile:
        raise TranscriptionError(
            f"tkn-audio-transcriber resolved {payload.get('active_mode')}/"
            f"{payload.get('active_profile')} instead of audio_transcription.profile "
            f"{options.profile}"
        )
    values = payload.get("values")
    if not isinstance(values, dict):
        raise TranscriptionError("tkn-audio-transcriber config list did not report values")
    settings = {
        key: values[key].get("value")
        for key in _RECOGNITION_SETTINGS
        if isinstance(values.get(key), dict)
    }
    return TranscriberSettings(settings, _correction_settings(payload, options))


def _correction_settings(
    payload: dict[str, Any], options: AudioTranscription,
) -> dict[str, Any] | None:
    """The genai_profiles entry that will correct the text, from config list."""
    if not options.correction.enabled:
        return None
    generation = payload.get("generation")
    profiles = payload.get("genai_profiles")
    if not isinstance(generation, dict) or not isinstance(profiles, dict):
        raise TranscriptionError(
            "tkn-audio-transcriber config list did not report genai_profiles; update "
            "tkn-audio-transcriber to a version with the correct command"
        )
    name = options.correction.genai_profile or generation.get("genai_profile")
    if not isinstance(name, str) or not name:
        raise TranscriptionError(
            "tkn-audio-transcriber has no generation.genai_profile; set "
            "audio_transcription.correction.genai_profile"
        )
    profile = profiles.get(name)
    if not isinstance(profile, dict):
        raise TranscriptionError(
            f"genai_profiles.{name} is not defined in tkn-audio-transcriber's config "
            f"(available: {', '.join(profiles) or '(none)'})"
        )
    # As written: an omitted field is the same default each time. Endpoints, executables
    # and the like count, so another Azure resource of the same name is not reused.
    connection = {
        key: value for key, value in profile.items() if key not in _IGNORED_CONNECTION_FIELDS
    }
    return {"genai_profile": name, "connection": connection}


def correction_context(info: dict[str, Any]) -> bytes:
    """The reference text for the correction: the video's title, channel and description."""
    channel = info.get("channel") or info.get("uploader")
    lines = [f"動画のタイトル: {info.get('title') or ''}".rstrip()]
    if channel:
        lines.append(f"チャンネル: {channel}")
    description = str(info.get("description") or "").strip()
    lines += ["概要欄:", description] if description else ["概要欄: （なし）"]
    return ("\n".join(lines) + "\n").encode("utf-8")


def applied_run(log: Any, run_id: str | None = None) -> dict[str, Any]:
    """The run of a corrections log whose replacements are in effect (or ``run_id``)."""
    runs = log.get("runs") if isinstance(log, dict) else None
    if not isinstance(runs, list):
        raise TranscriptionError("the corrections log has no runs")
    for run in runs:
        if not isinstance(run, dict):
            continue
        if run_id is not None and run.get("run_id") == run_id:
            return run
        if run_id is None and run.get("status") == "applied":
            return run
    raise TranscriptionError(
        f"the corrections log has no run {run_id}" if run_id is not None
        else "the corrections log has no applied run"
    )


def apply_corrections(segments: bytes, run: dict[str, Any]) -> bytes:
    """The JSONL segments with the run's replacements, as tkn-audio-transcriber applies them.

    Each change names a segment index, the offsets of ``before`` in its text, and ``after``.
    The run must have been made from exactly these segments.
    """
    if run.get("base_jsonl_sha256") != hashlib.sha256(segments).hexdigest():
        raise TranscriptionError("the corrections were made from other segments")
    changes = run.get("changes")
    if not isinstance(changes, list):
        raise TranscriptionError("the corrections run has no list of changes")
    edits: dict[int, list[tuple[int, str, str]]] = {}
    for change in changes:
        # The types tkn-audio-transcriber writes; nothing is converted (True is not 1).
        index = change.get("segment_index") if isinstance(change, dict) else None
        offsets = change.get("offsets") if isinstance(change, dict) else None
        before = change.get("before") if isinstance(change, dict) else None
        after = change.get("after") if isinstance(change, dict) else None
        if not (
            _whole_number(index) and isinstance(offsets, list) and offsets
            and all(_whole_number(offset) for offset in offsets)
            and isinstance(before, str) and before and isinstance(after, str)
        ):
            raise TranscriptionError("a correction has an invalid index, offsets or text")
        for offset in offsets:
            edits.setdefault(index, []).append((offset, before, after))
    rows = _segment_rows(segments)
    for row in rows:
        text = row.get("text")
        if not isinstance(text, str):
            raise TranscriptionError("a recognized segment has no text")
        # From the end, so earlier offsets still point into the original text.
        row_index = row.get("index")
        row_edits = sorted(edits.pop(row_index, []) if _whole_number(row_index) else [])
        # Every range is checked on the original text, and no two ranges overlap.
        end = 0
        for start, before, _ in row_edits:
            if start < end:
                raise TranscriptionError("two corrections overlap in one segment")
            if text[start:start + len(before)] != before:
                raise TranscriptionError("a correction does not match its segment text")
            end = start + len(before)
        for start, before, after in reversed(row_edits):
            text = text[:start] + after + text[start + len(before):]
        row["text"] = text
    if edits:
        raise TranscriptionError("a correction names a segment that does not exist")
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")


def _whole_number(value: object) -> TypeGuard[int]:
    return type(value) is int and value >= 0


def _segment_rows(data: bytes) -> list[dict[str, Any]]:
    """The JSONL records; only "\n" ends one, as in tkn-audio-transcriber (U+2028 can be in
    a text)."""
    try:
        rows = [json.loads(line) for line in data.decode("utf-8").split("\n") if line.strip()]
    except (UnicodeError, ValueError) as exc:
        raise TranscriptionError(f"cannot read the transcriber segments: {exc}") from exc
    if not all(isinstance(row, dict) for row in rows):
        raise TranscriptionError("a transcriber segment is not a JSON object")
    return rows


def coverage_error(video_seconds: float | None, audio_seconds: float | None) -> str | None:
    """Recognized audio must reach the end of the video, give or take trailing silence."""
    if video_seconds is None or audio_seconds is None:
        return None
    gap = video_seconds - audio_seconds
    if gap <= MAX_AUDIO_GAP_SECONDS:
        return None
    return f"transcribed audio ends too far before video end (gap={gap:.1f}s)"


def check_before_download(
    options: AudioTranscription, info: dict[str, Any], allow_cloud_upload: bool,
) -> None:
    """Refuse before any audio is downloaded."""
    if options.mode == "cloud" and not allow_cloud_upload:
        raise TranscriptionError(
            f"audio_transcription.profile {options.profile} uploads audio to a cloud service; "
            "approve this run with --allow-cloud-upload or use a local/NAME profile"
        )
    duration = info.get("duration")
    if duration is None:
        raise TranscriptionError(
            "the video duration is unknown, so audio_transcription.max_duration_seconds "
            "cannot be checked"
        )
    if float(duration) > options.max_duration_seconds:
        raise TranscriptionError(
            f"the video is {float(duration):.0f} seconds long, longer than "
            f"audio_transcription.max_duration_seconds ({options.max_duration_seconds})"
        )


def _downloaded_audio(directory: Path) -> tuple[Path, AudioDownload] | None:
    """A complete earlier download of a failed run, verified by size and SHA-256."""
    try:
        record = json.loads((directory / _AUDIO_RECORD).read_text(encoding="utf-8"))
        audio = AudioDownload.model_validate(record["audio"])
        path = directory / str(record["filename"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if path.parent != directory or not path.is_file():
        return None
    if path.stat().st_size != audio.bytes or sha256_file(path) != audio.sha256:
        return None
    return path, audio


def download_audio(info: dict[str, Any], directory: Path) -> tuple[Path, AudioDownload]:
    """Download only the audio stream of an already extracted video."""
    previous = _downloaded_audio(directory)
    if previous is not None:
        logger.info("Reusing downloaded audio: %s", previous[0])
        return previous
    import yt_dlp  # type: ignore[import-untyped]

    directory.mkdir(parents=True, exist_ok=True)
    options = {
        "cachedir": str(user_cache_root() / "yt-dlp"),
        "format": AUDIO_FORMAT,
        "outtmpl": {"default": str(directory / "audio.%(ext)s")},
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "noprogress": True,
        "socket_timeout": 60,
        "overwrites": True,
    }
    logger.info("Downloading audio for speech recognition (%s)", AUDIO_FORMAT)
    # Like yt-dlp --load-info-json: reuse the extracted formats without a second extraction.
    request = yt_dlp.YoutubeDL.sanitize_info(deepcopy(info), remove_private_keys=True)
    with yt_dlp.YoutubeDL(options) as ydl:
        result = ydl.process_ie_result(request, download=True)
    downloads = (result or {}).get("requested_downloads") or []
    filepath = downloads[0].get("filepath") if downloads else None
    if not filepath or not Path(filepath).is_file():
        raise TranscriptionError("yt-dlp did not save the audio stream")
    path = Path(filepath)
    audio = AudioDownload(
        format_id=str(result.get("format_id")) if result.get("format_id") else None,
        ext=path.suffix.removeprefix(".") or str(result.get("ext") or ""),
        sha256=sha256_file(path),
        bytes=path.stat().st_size,
        language=str(result["language"]) if result.get("language") else None,
    )
    (directory / _AUDIO_RECORD).write_text(
        json.dumps({"filename": path.name, "audio": audio.model_dump()}, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path, audio


def _verbosity() -> list[str]:
    level = logging.getLogger().getEffectiveLevel()
    if level >= logging.ERROR:
        return ["--quiet"]
    if level <= logging.DEBUG:
        return ["--verbose"]
    return []


def _invoke(arguments: list[str], cwd: Path) -> dict[str, Any]:
    """Run the transcriber; its progress goes to stderr, its JSON result to stdout."""
    environment = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    try:
        # cwd is the work folder, so a working-folder configuration of the transcriber
        # (./.tkn/audio_transcriber/config.yaml) where this command runs is not read.
        completed = subprocess.run(
            arguments, cwd=cwd, stdout=subprocess.PIPE, env=environment, check=False,
        )
    except OSError as exc:
        raise TranscriptionError(f"cannot start {arguments[0]}: {exc}") from exc
    if completed.returncode == 130:
        raise KeyboardInterrupt
    try:
        payload = json.loads(completed.stdout.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        payload = None
    if completed.returncode != 0:
        message = None
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            message = payload["error"].get("message")
        raise TranscriptionError(
            f"tkn-audio-transcriber exited with {completed.returncode}"
            + (f": {message}" if message else "")
        )
    if not isinstance(payload, dict):
        raise TranscriptionError("tkn-audio-transcriber did not print a JSON result")
    return payload


def jsonl_to_json3(data: bytes) -> bytes:
    """Convert tkn-audio-transcriber JSONL segments (seconds) to captions JSON3."""
    events: list[dict[str, Any]] = []
    try:
        for row in _segment_rows(data):
            text = " ".join(str(row.get("text") or "").split())
            if not text:
                continue
            if row.get("speaker") is not None:
                # Same label as the transcriber's text output; speakers are content.
                text = f"Speaker {row['speaker']}: {text}"
            start = float(row["start"])
            end = float(row["end"])
            events.append({
                "tStartMs": round(start * 1000),
                "dDurationMs": max(0, round((end - start) * 1000)),
                "segs": [{"utf8": text}],
            })
    except (UnicodeError, ValueError, KeyError, TypeError, OverflowError) as exc:
        raise TranscriptionError(f"cannot read the transcriber segments: {exc}") from exc
    if not events:
        raise TranscriptionError("speech recognition returned no text")
    return (json.dumps({"events": events}, ensure_ascii=False) + "\n").encode("utf-8")


def _read_output(outputs: dict[str, Any], name: str) -> bytes:
    value = outputs.get(name)
    if not isinstance(value, str) or not value:
        raise TranscriptionError(f"tkn-audio-transcriber did not report outputs.{name}")
    try:
        return Path(value).read_bytes()
    except OSError as exc:
        raise TranscriptionError(f"cannot read the transcriber output {name}: {exc}") from exc


@dataclass(frozen=True)
class _Correction:
    """The corrections log of a transcript and its run that is in effect."""

    log: bytes
    run: dict[str, Any]


@dataclass(frozen=True)
class _Recognized:
    """A saved tkn-audio-transcriber transcript and how to run its transcribe again."""

    segments: bytes
    manifest: bytes
    arguments: list[str]
    outputs: dict[str, Any]


def run_transcriber(
    executable: str,
    audio_path: Path,
    directory: Path,
    options: AudioTranscription,
    language: str | None,
    allow_cloud_upload: bool,
    correction: dict[str, Any] | None = None,
    context: Path | None = None,
) -> _Recognized:
    """Recognize the audio (or reuse the transcriber's completed result).

    With ``correction``, the dry run also checks the connection and ``context`` before any
    recognition; the correction itself comes later (correct_transcript), after the audio
    length is checked.
    """
    arguments = [
        executable, "--json", *_verbosity(), "transcribe", str(audio_path),
        "--output-dir", str(directory / "transcripts"), "--profile", options.profile,
        # Its working WAV/FLAC copies live in its own state folder; never keep them.
        "--no-keep-working-files",
    ]
    if language:
        arguments += ["--language", language]
    if options.config:
        arguments += ["--config", options.config]
    planned_correction = (
        _correction_options(correction, context) if correction is not None else []
    )
    result = _invoke([*arguments, *planned_correction, "--dry-run"], directory)
    unchanged = result.get("status") == "unchanged"
    if unchanged:
        # Its valid outputs of an earlier run (before the capture was saved) are reused;
        # the manifest check below still confirms the profile.
        logger.info("Reusing the completed tkn-audio-transcriber result")
    else:
        plan = result.get("plan") or {}
        if plan.get("mode") != options.mode or plan.get("profile") != options.profile:
            raise TranscriptionError(
                f"tkn-audio-transcriber planned {plan.get('profile')!r} instead of "
                f"audio_transcription.profile {options.profile!r}"
            )
        if plan.get("cloud_upload_approval_required") and not allow_cloud_upload:
            raise TranscriptionError(
                f"{options.profile} uploads audio to a cloud service; approve this run with "
                "--allow-cloud-upload"
            )
    if correction is not None:
        plan_correction = result.get("correction")
        planned_name = (
            plan_correction.get("genai_profile") if isinstance(plan_correction, dict) else None
        )
        if planned_name != correction["genai_profile"]:
            raise TranscriptionError(
                f"tkn-audio-transcriber planned to correct with {planned_name!r} instead of "
                f"genai_profiles.{correction['genai_profile']}"
            )
    if options.mode == "cloud":
        arguments.append("--allow-cloud-upload")
    if not unchanged:
        logger.info("Transcribing audio with %s (%s)", TRANSCRIBER_TOOL, options.profile)
        result = _invoke(arguments, directory)
    outputs = dict(result.get("outputs") or {})
    segments = _read_output(outputs, "jsonl")
    manifest_bytes, manifest = _read_manifest(outputs, options)
    if correction is None and isinstance(manifest.get("correction"), dict):
        # An earlier attempt corrected this transcript; this run keeps the recognized
        # text, so the saved transcriber manifest must not claim a correction.
        logger.info("Restoring the uncorrected transcript of an earlier attempt")
        _invoke([
            executable, "--json", *_verbosity(), "correct", str(outputs["jsonl"]), "--revert",
            "--profile", options.profile, *(["--config", options.config] if options.config else []),
        ], directory)
        manifest_bytes, manifest = _read_manifest(outputs, options)
        if isinstance(manifest.get("correction"), dict):
            raise TranscriptionError("tkn-audio-transcriber did not restore the transcript")
    return _Recognized(segments, manifest_bytes, arguments, outputs)


def _correction_options(correction: dict[str, Any], context: Path | None) -> list[str]:
    if context is None:
        raise ValueError("a correction needs its context file")
    # The resolved name, so a later change of generation.genai_profile is not used.
    return [
        "--correct", "--genai-profile", str(correction["genai_profile"]),
        "--context-file", str(context),
    ]


def _read_manifest(
    outputs: dict[str, Any], options: AudioTranscription,
) -> tuple[bytes, dict[str, Any]]:
    manifest_bytes = _read_output(outputs, "manifest")
    try:
        manifest = json.loads(manifest_bytes)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise TranscriptionError(f"cannot read the transcriber manifest: {exc}") from exc
    provenance = manifest.get("provenance") if isinstance(manifest, dict) else None
    if not isinstance(provenance, dict) or (
        provenance.get("mode") != options.mode or provenance.get("profile") != options.profile
    ):
        raise TranscriptionError(
            "the transcriber manifest does not record audio_transcription.profile "
            f"{options.profile}"
        )
    return manifest_bytes, manifest


def correct_transcript(
    executable: str,
    recognized: _Recognized,
    directory: Path,
    options: AudioTranscription,
    correction: dict[str, Any],
    context: Path,
) -> tuple[_Correction, bytes]:
    """Correct the saved, length-checked JSONL; return the corrections and the manifest.

    The JSONL goes to correct directly, so nothing is recognized again. A correction left
    by an earlier attempt is used only when this application recorded it with the same
    settings and reference text (correction.json); otherwise it is corrected again
    (--redo), always from the recognized segments.
    """
    name = str(correction["genai_profile"])
    # tkn-audio-transcriber reads its config again; the text is sent only while the
    # connection is still the one read before the recognition.
    _require_same_correction(executable, options, directory, correction, "before")
    manifest = json.loads(recognized.manifest)
    corrected = None
    earlier = manifest.get("correction") if isinstance(manifest, dict) else None
    if isinstance(earlier, dict):
        corrected = _earlier_correction(recognized, manifest, correction, context)
    if corrected is None:
        logger.info("Correcting proper nouns and terms with genai_profiles.%s", name)
        arguments = [
            executable, "--json", *_verbosity(), "correct", str(recognized.outputs["jsonl"]),
            "--profile", options.profile, "--genai-profile", name, "--context-file", str(context),
        ]
        if isinstance(earlier, dict):
            # Corrected by an earlier attempt with settings that cannot be confirmed.
            arguments.append("--redo")
        if options.config:
            arguments += ["--config", options.config]
        payload = _invoke(arguments, directory)
        if payload.get("status") != "corrected":
            raise TranscriptionError("tkn-audio-transcriber did not correct the transcript")
        log = _read_output(payload.get("outputs") or {}, "corrections")
        corrected = _read_correction(log, payload.get("run_id"), recognized.segments, name, context)
        if corrected is None:
            raise TranscriptionError("tkn-audio-transcriber corrected with other settings")
    _require_same_correction(executable, options, directory, correction, "during")
    # Read after the correction, which records its log in the transcriber manifest.
    manifest_bytes, manifest = _read_manifest(recognized.outputs, options)
    recorded = manifest.get("correction")
    if not isinstance(recorded, dict) or recorded.get("run_id") != corrected.run.get("run_id"):
        raise TranscriptionError("the transcriber manifest does not record the correction run")
    (directory / _CORRECTION_RECORD).write_text(
        json.dumps(_correction_record(corrected.run, correction, context), indent=2) + "\n",
        encoding="utf-8", newline="\n",
    )
    return corrected, manifest_bytes


def _require_same_correction(
    executable: str, options: AudioTranscription, directory: Path,
    correction: dict[str, Any], when: str,
) -> None:
    if transcriber_settings(executable, options, directory).correction != correction:
        raise TranscriptionError(
            f"genai_profiles.{correction['genai_profile']} in tkn-audio-transcriber's config "
            f"changed {when} the correction; run again"
        )


def _correction_record(
    run: dict[str, Any], correction: dict[str, Any], context: Path,
) -> dict[str, Any]:
    return {
        "run_id": run.get("run_id"), "settings": correction,
        "context_sha256": sha256_file(context),
    }


def _earlier_correction(
    recognized: _Recognized, manifest: dict[str, Any], correction: dict[str, Any],
    context: Path,
) -> _Correction | None:
    """The correction an earlier attempt made, when it was made with these settings."""
    record = (manifest.get("outputs") or {}).get("corrections")
    if not isinstance(record, dict):
        return None
    filename = record.get("path")
    if not isinstance(filename, str) or Path(filename).name != filename:
        return None
    jsonl = Path(str(recognized.outputs["jsonl"]))
    try:
        log = (jsonl.parent / filename).read_bytes()
        earlier = json.loads((context.parent / _CORRECTION_RECORD).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    if hashlib.sha256(log).hexdigest() != record.get("sha256"):
        return None
    run_id = manifest["correction"].get("run_id")
    try:
        corrected = _read_correction(
            log, run_id, recognized.segments, str(correction["genai_profile"]), context,
        )
    except TranscriptionError:
        return None
    if corrected is None or earlier != _correction_record(corrected.run, correction, context):
        return None
    logger.info("Reusing the correction of an earlier attempt (%s)", run_id)
    return corrected


def _read_correction(
    log: bytes, run_id: Any, segments: bytes, genai_profile: str, context: Path,
) -> _Correction | None:
    """The applied run of the log, or None when it was not made from these inputs."""
    try:
        run = applied_run(json.loads(log))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise TranscriptionError(f"cannot read the corrections log: {exc}") from exc
    if run_id is not None and run.get("run_id") != run_id:
        raise TranscriptionError("the corrections log does not have the reported run applied")
    context_hashes = [
        item.get("sha256") for item in run.get("context_files") or [] if isinstance(item, dict)
    ]
    if not (
        run.get("genai_profile") == genai_profile
        and context_hashes == [sha256_file(context)]
        and run.get("base_jsonl_sha256") == hashlib.sha256(segments).hexdigest()
    ):
        return None
    return _Correction(log, run)


def transcribe(
    info: dict[str, Any],
    options: AudioTranscription,
    allow_cloud_upload: bool,
    directory: Path,
    executable: str,
    settings: TranscriberSettings,
) -> TranscriptionResult:
    """Download the audio, recognize it and correct it; the work folder is kept for a retry."""
    check_before_download(options, info, allow_cloud_upload)
    audio_path, audio = download_audio(info, directory)
    language = resolved_language(options, info, audio.language)
    context: Path | None = None
    if settings.correction is not None:
        context = directory / _CORRECTION_CONTEXT
        context.write_bytes(correction_context(info))
    recognized = run_transcriber(
        executable, audio_path, directory, options, language, allow_cloud_upload,
        settings.correction, context,
    )
    segments, manifest_bytes = recognized.segments, recognized.manifest
    manifest = json.loads(manifest_bytes)
    sections = {
        name: manifest.get(name) or {}
        for name in ("settings", "model", "provenance", "decoded_audio")
    }
    if any(not isinstance(value, dict) for value in sections.values()):
        raise TranscriptionError("the transcriber manifest has invalid sections")
    recorded_settings, model, recorded, decoded = sections.values()
    effective = language or recorded_settings.get("language") or recorded.get("locale")
    duration = decoded.get("duration_seconds")
    audio_seconds = float(duration) if isinstance(duration, int | float) else None
    video_duration = info.get("duration")
    error = coverage_error(
        float(video_duration) if video_duration is not None else None, audio_seconds,
    )
    if error:
        # A truncated download would be reused by the next run; discard the work files.
        # Checked before the correction, so a short transcript is never sent to the AI.
        shutil.rmtree(directory, ignore_errors=True)
        raise TranscriptionError(error)
    correction_record = None
    captions_segments = segments
    corrected = None
    if settings.correction is not None and context is not None:
        corrected, manifest_bytes = correct_transcript(
            executable, recognized, directory, options, settings.correction, context,
        )
        run = corrected.run
        try:
            correction_record = CorrectionProvenance(
                genai_profile=str(run["genai_profile"]),
                provider=run.get("provider"),
                model=run.get("model"),
                reasoning_effort=run.get("reasoning_effort"),
                run_id=str(run["run_id"]),
                change_count=len(run.get("changes") or []),
                rejected_count=len(run.get("rejected") or []),
                context_sha256=sha256_file(context),
                connection=settings.correction["connection"] if settings.correction else {},
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise TranscriptionError(f"cannot read the corrections run: {exc}") from exc
        captions_segments = apply_corrections(segments, run)
    provenance = TranscriptionProvenance(
        tool=str(manifest.get("tool") or TRANSCRIBER_TOOL),
        tool_version=str(manifest["tool_version"]) if manifest.get("tool_version") else None,
        profile=options.profile,
        mode=options.mode,  # type: ignore[arg-type]
        provider=str(manifest["provider"]) if manifest.get("provider") else None,
        model=str(model["requested"]) if model.get("requested") else None,
        requested_language=language,
        language=str(effective) if effective else None,
        audio_duration_seconds=audio_seconds,
        recognition_settings=settings.recognition,
        audio=audio,
        correction=correction_record,
    )
    return TranscriptionResult(
        captions=jsonl_to_json3(captions_segments),
        segments=segments,
        manifest=manifest_bytes,
        provenance=provenance,
        corrections=corrected.log if corrected is not None else None,
    )


def planned(options: AudioTranscription, allow_cloud_upload: bool) -> dict[str, Any]:
    """Side-effect-free description for --dry-run; captions are not known yet."""
    executable = find_executable(options.executable)
    condition = (
        "always, even when the video has captions" if options.when == "always"
        else "only when the video has no allowed caption track"
    )
    return {
        "enabled": options.enabled,
        "when": options.when,
        "condition": condition,
        "profile": options.profile,
        "mode": options.mode,
        "language": options.language,
        "max_duration_seconds": options.max_duration_seconds,
        "cloud_upload_approval_required": options.mode == "cloud",
        "cloud_upload_approved": allow_cloud_upload,
        "executable": executable,
        "executable_found": executable is not None,
        "correction": {
            "enabled": options.correction.enabled,
            # null: tkn-audio-transcriber's generation.genai_profile.
            "genai_profile": options.correction.genai_profile,
            "reference": "the video's title, channel and description",
        },
    }
