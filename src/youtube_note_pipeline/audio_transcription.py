"""Speech recognition instead of YouTube captions.

It is used for videos that have no allowed caption track, or for every video when
audio_transcription.when is always.

The audio is downloaded with the bundled yt-dlp and recognized by the separate
tkn-audio-transcriber CLI; its segments become captions JSON3, so the rest of the
pipeline treats them like YouTube captions. Recognition itself is never reimplemented here.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from youtube_note_pipeline.config import AudioTranscription, user_cache_root
from youtube_note_pipeline.io import sha256_file
from youtube_note_pipeline.models import AudioDownload, TranscriptionProvenance

logger = logging.getLogger(__name__)

TRANSCRIBER_TOOL = "tkn-audio-transcriber"
AUDIO_FORMAT = "bestaudio[ext=m4a]/bestaudio"
_AUDIO_RECORD = "audio.json"
# Same allowance as the caption tail check: silence or music after the last speech.
MAX_AUDIO_GAP_SECONDS = 120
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


def recognition_settings(
    executable: str, options: AudioTranscription, directory: Path,
) -> dict[str, Any]:
    """The profile's settings that change the recognized text, read without any audio.

    A saved result is reused only while these match, so editing the profile (its model,
    locale or Azure resource, say) in tkn-audio-transcriber's config is not hidden by an
    old capture. The --language this CLI adds is recorded separately (requested_language).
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
    return settings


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
        # cwd is the work folder: the transcriber reads ./.tkn/config.yaml as its own
        # configuration, which is this application's file name too.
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
        lines = data.decode("utf-8").splitlines()
        for line in lines:
            if not line.strip():
                continue
            row = json.loads(line)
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
    except (UnicodeError, ValueError, KeyError, TypeError) as exc:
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


def run_transcriber(
    executable: str,
    audio_path: Path,
    directory: Path,
    options: AudioTranscription,
    language: str | None,
    allow_cloud_upload: bool,
) -> tuple[bytes, bytes, dict[str, Any]]:
    """Return the JSONL segments, the transcriber manifest bytes and that manifest."""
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
    result = _invoke([*arguments, "--dry-run"], directory)
    if result.get("status") == "unchanged":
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
        if options.mode == "cloud":
            arguments.append("--allow-cloud-upload")
        logger.info("Transcribing audio with %s (%s)", TRANSCRIBER_TOOL, options.profile)
        result = _invoke(arguments, directory)
    outputs = result.get("outputs") or {}
    segments = _read_output(outputs, "jsonl")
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
    return segments, manifest_bytes, manifest


def transcribe(
    info: dict[str, Any],
    options: AudioTranscription,
    allow_cloud_upload: bool,
    directory: Path,
    executable: str,
    settings_snapshot: dict[str, Any],
) -> TranscriptionResult:
    """Download the audio and recognize it; the work folder is kept for a retry."""
    check_before_download(options, info, allow_cloud_upload)
    audio_path, audio = download_audio(info, directory)
    language = resolved_language(options, info, audio.language)
    segments, manifest_bytes, manifest = run_transcriber(
        executable, audio_path, directory, options, language, allow_cloud_upload,
    )
    sections = {
        name: manifest.get(name) or {}
        for name in ("settings", "model", "provenance", "decoded_audio")
    }
    if any(not isinstance(value, dict) for value in sections.values()):
        raise TranscriptionError("the transcriber manifest has invalid sections")
    settings, model, recorded, decoded = sections.values()
    effective = language or settings.get("language") or recorded.get("locale")
    duration = decoded.get("duration_seconds")
    provenance = TranscriptionProvenance(
        tool=str(manifest.get("tool") or TRANSCRIBER_TOOL),
        tool_version=str(manifest["tool_version"]) if manifest.get("tool_version") else None,
        profile=options.profile,
        mode=options.mode,  # type: ignore[arg-type]
        provider=str(manifest["provider"]) if manifest.get("provider") else None,
        model=str(model["requested"]) if model.get("requested") else None,
        requested_language=language,
        language=str(effective) if effective else None,
        audio_duration_seconds=float(duration) if isinstance(duration, int | float) else None,
        recognition_settings=settings_snapshot,
        audio=audio,
    )
    video_duration = info.get("duration")
    error = coverage_error(
        float(video_duration) if video_duration is not None else None,
        provenance.audio_duration_seconds,
    )
    if error:
        # A truncated download would be reused by the next run; discard the work files.
        shutil.rmtree(directory, ignore_errors=True)
        raise TranscriptionError(error)
    return TranscriptionResult(
        captions=jsonl_to_json3(segments),
        segments=segments,
        manifest=manifest_bytes,
        provenance=provenance,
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
    }
