"""Immutable raw capture acquisition and import."""

from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from youtube_note_pipeline import __version__
from youtube_note_pipeline.captions import parse_json3, select_caption
from youtube_note_pipeline.config import AudioTranscription, user_cache_root
from youtube_note_pipeline.inventory import capture_order
from youtube_note_pipeline.io import sha256_bytes
from youtube_note_pipeline.models import (
    ArtifactDigest,
    CaptionSelection,
    RawCaptureManifest,
    TranscriptionProvenance,
    VideoSource,
)
from youtube_note_pipeline.thumbnails import resolve_thumbnail_url, standard_thumbnail_url

if TYPE_CHECKING:
    from youtube_note_pipeline.audio_transcription import TranscriberSettings

logger = logging.getLogger(__name__)

VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
NO_CAPTION_ERROR = "No allowed complete caption track was available"
TRANSCRIPTION_SEGMENTS = "transcription.jsonl"
TRANSCRIPTION_MANIFEST = "transcription.manifest.json"
TRANSCRIPTION_CORRECTIONS = "transcription.corrections.json"
# YouTube reports whole seconds; a larger change means the video was edited.
VIDEO_LENGTH_TOLERANCE_SECONDS = 1
# Top-level yt-dlp fields that differ between two extractions of an unchanged video.
# Reusing a capture ignores them; metadata.info.json still keeps them as extracted.
VOLATILE_METADATA_KEYS = frozenset({
    # When and with which yt-dlp the video was extracted.
    "epoch", "_version",
    # The stream formats offered to the yt-dlp client of the day (signed, expiring URLs
    # and a random User-Agent) and the one it would download, merged into the top level.
    # These follow yt-dlp's YoutubeDL._format_fields, except "language": video_source
    # and the caption choice read it, so a change there makes a new capture.
    "formats", "requested_formats", "requested_downloads", "requested_subtitles",
    "_format_sort_fields", "_has_drm", "format_index", "audio_ext", "video_ext",
    "__working", "__needs_testing",
    "url", "manifest_url", "manifest_stream_number", "ext", "format", "format_id",
    "format_note", "available_at", "width", "height", "aspect_ratio", "resolution",
    "dynamic_range", "tbr", "abr", "acodec", "asr", "audio_channels", "vbr", "fps", "vcodec",
    "container", "filesize", "filesize_approx", "rows", "columns", "hls_media_playlist_data",
    "player_url", "protocol", "fragment_base_url", "fragments", "is_from_start",
    "is_dash_periods", "request_data", "preference", "language_preference", "quality",
    "source_preference", "cookies", "http_headers", "stretched_ratio", "no_resume", "has_drm",
    "extra_param_to_segment_url", "extra_param_to_key_url", "hls_aes", "downloader_options",
    "impersonate", "page_url", "app", "play_path", "tc_url", "flash_version", "rtmp_live",
    "rtmp_conn", "rtmp_protocol", "rtmp_real_time",
    # Signed caption track and thumbnail URLs. The selected caption is compared as its
    # own file and selection, and the thumbnail as the resolved standard JPEG.
    "subtitles", "automatic_captions", "thumbnail", "thumbnails",
    # Counters that move while the video stays the same.
    "view_count", "concurrent_view_count", "like_count", "dislike_count", "repost_count",
    "comment_count", "channel_follower_count", "average_rating", "heatmap",
})


def _youtube_dl_options() -> dict[str, Any]:
    return {
        "cachedir": str(user_cache_root() / "yt-dlp"),
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "noprogress": True,
        "socket_timeout": 60,
    }


def canonical_video_url(url: str) -> tuple[str, str]:
    from urllib.parse import parse_qs, urlparse

    parsed = urlparse(url)
    host = parsed.netloc.lower().removeprefix("www.")
    video_id = ""
    if host == "youtu.be":
        video_id = parsed.path.strip("/").split("/")[0]
    elif host in {"youtube.com", "m.youtube.com"} and parsed.path == "/watch":
        video_id = parse_qs(parsed.query).get("v", [""])[0]
    else:
        raise ValueError("v1 accepts a single YouTube watch or youtu.be URL")
    if not VIDEO_ID.fullmatch(video_id):
        raise ValueError("URL does not contain one valid YouTube video ID")
    return video_id, f"https://www.youtube.com/watch?v={video_id}"


def _published(info: dict[str, Any]) -> str:
    upload_date = str(info.get("upload_date") or "")
    if len(upload_date) == 8 and upload_date.isdigit():
        return f"{upload_date[:4]}-{upload_date[4:6]}-{upload_date[6:]}"
    timestamp = info.get("release_timestamp")
    if timestamp:
        return datetime.fromtimestamp(float(timestamp), tz=UTC).isoformat()
    raise ValueError("YouTube metadata does not contain a publication date")


def video_source(
    info: dict[str, Any], canonical_url: str, thumbnail_url: str | None = None,
) -> VideoSource:
    author = info.get("uploader") or info.get("channel")
    video_id = str(info.get("id") or canonical_video_url(canonical_url)[0])
    return VideoSource(
        video_id=video_id,
        canonical_url=canonical_url,
        title=str(info.get("title") or "").strip(),
        description=str(info.get("description") or ""),
        author=str(author) if author else None,
        author_url=info.get("uploader_url") or info.get("channel_url"),
        published=_published(info),
        duration_seconds=float(info["duration"]) if info.get("duration") is not None else None,
        thumbnail=standard_thumbnail_url(video_id, thumbnail_url),
        original_language=info.get("language") or info.get("original_language"),
    )


def _capture_name(captured_at: datetime) -> str:
    return captured_at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _artifact(filename: str, data: bytes) -> ArtifactDigest:
    return ArtifactDigest(filename=filename, sha256=sha256_bytes(data), bytes=len(data))


def _metadata_key(data: bytes, exact: bool) -> str:
    """What two metadata files must share: all of it, or all but the volatile fields."""
    if exact:
        return sha256_bytes(data)
    try:
        info = json.loads(data)
        if isinstance(info, dict):
            info = {
                key: value for key, value in info.items() if key not in VOLATILE_METADATA_KEYS
            }
        return json.dumps(info, ensure_ascii=False, sort_keys=True)
    except RecursionError as exc:
        # Decoding or encoding JSON nested too deeply.
        raise ValueError(f"metadata JSON is nested too deeply: {exc}") from exc


def _content_hashes(manifest: RawCaptureManifest) -> dict[str, str]:
    return {key: value.sha256 for key, value in manifest.artifacts.items() if key != "metadata"}


def _successful_captures(video_root: Path) -> list[tuple[RawCaptureManifest, Path]]:
    """A video's successful captures, newest first, in the order that ``list`` uses."""
    found: list[tuple[RawCaptureManifest, Path]] = []
    for path in video_root.glob("*/manifest.json"):
        try:
            manifest = RawCaptureManifest.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if manifest.status == "success" and "captions" in manifest.artifacts:
            found.append((manifest, path))
    return sorted(found, key=lambda capture: capture_order(*capture), reverse=True)


def _reusable_capture(
    video_root: Path, manifest: RawCaptureManifest, metadata_data: bytes, exact_metadata: bool,
) -> Path | None:
    """The newest successful capture, if it has the same content as ``manifest``.

    Only the newest is compared, so that a video changed back to an earlier state gets a
    capture of its own. Captions, speech recognition files, the caption selection, the
    recorded video and the transcription must match exactly; the metadata either exactly
    or without its volatile fields. The files must still match their recorded hashes.
    """
    captures = _successful_captures(video_root)
    if not captures:
        return None
    previous, path = captures[0]
    record = previous.artifacts.get("metadata")
    if not (
        record is not None
        and _content_hashes(previous) == _content_hashes(manifest)
        and previous.video == manifest.video
        and previous.caption == manifest.caption
        and previous.transcription == manifest.transcription
    ):
        return None
    try:
        same_metadata = _metadata_key(
            (path.parent / record.filename).read_bytes(), exact_metadata,
        ) == _metadata_key(metadata_data, exact_metadata)
    except (OSError, ValueError):
        return None
    return path if same_metadata and _intact(path) else None


def _intact(path: Path) -> bool:
    """Whether a capture's files are readable and still match their recorded hashes."""
    from youtube_note_pipeline.validation import validate_manifest

    try:
        return not validate_manifest(path)
    except (OSError, ValueError):
        # An unreadable capture is not reused; a new one is written instead.
        return False


def _write_capture(
    raw_root: Path,
    info: dict[str, Any],
    canonical_url: str,
    caption_data: bytes | None,
    selection: CaptionSelection | None,
    error: str | None,
    captured_at: datetime,
    refresh: bool,
    dry_run: bool = False,
    thumbnail_url: str | None = None,
    transcription: tuple[TranscriptionProvenance, bytes, bytes, bytes | None] | None = None,
    exact_metadata: bool = False,
) -> Path:
    source = video_source(info, canonical_url, thumbnail_url)
    metadata_data = json.dumps(info, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
    artifacts = {"metadata": _artifact("metadata.info.json", metadata_data)}
    files = {"metadata.info.json": metadata_data}
    if caption_data is not None and selection is not None:
        parse_json3(caption_data)
        caption_name = f"captions.{selection.language}.json3"
        artifacts["captions"] = _artifact(caption_name, caption_data)
        files[caption_name] = caption_data
    provenance = None
    if transcription is not None:
        provenance, segments, transcriber_manifest, corrections = transcription
        for name, filename, data in (
            ("transcription_segments", TRANSCRIPTION_SEGMENTS, segments),
            ("transcription_manifest", TRANSCRIPTION_MANIFEST, transcriber_manifest),
            ("transcription_corrections", TRANSCRIPTION_CORRECTIONS, corrections),
        ):
            if data is not None:
                artifacts[name] = _artifact(filename, data)
                files[filename] = data
    manifest = RawCaptureManifest(
        # 1.1 adds the speech recognition provenance and 1.2 its correction; caption
        # captures keep 1.0 and uncorrected speech recognition captures 1.1 unchanged.
        schema_version=(
            "1.2" if provenance and provenance.correction
            else "1.1" if provenance else "1.0"
        ),
        status="failure" if error else "success",
        captured_at=captured_at,
        tool_version=__version__,
        video=source,
        caption=selection,
        artifacts=artifacts,
        acquisition_result="failed" if error else "captured",
        error=error,
        transcription=provenance,
    )
    video_root = raw_root / source.video_id
    if not refresh and not error and video_root.exists():
        existing = _reusable_capture(video_root, manifest, metadata_data, exact_metadata)
        if existing is not None:
            return existing
    target = video_root / _capture_name(captured_at)
    suffix = 1
    while target.exists():
        target = video_root / f"{_capture_name(captured_at)}-{suffix}"
        suffix += 1
    if dry_run:
        return target / "manifest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".capture-", dir=target.parent))
    try:
        for filename, data in files.items():
            (temporary / filename).write_bytes(data)
        (temporary / "manifest.json").write_text(
            manifest.model_dump_json(
                indent=2,
                exclude=(
                    {"transcription"} if provenance is None
                    else {"transcription": {"correction"}} if provenance.correction is None
                    else None
                ),
            ),
            encoding="utf-8",
            newline="\n",
        )
        temporary.replace(target)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return target / "manifest.json"


def _download_caption(ydl: Any, info: dict[str, Any], track: dict[str, Any]) -> bytes:
    # Follow yt-dlp's subtitle path so cookies, headers and per-track browser
    # impersonation stay attached to the same extraction session.
    subtitle = dict(track)
    subtitle.setdefault("http_headers", info.get("http_headers"))
    with tempfile.TemporaryDirectory(prefix="youtube-note-caption-") as temporary:
        target = Path(temporary) / "captions.json3"
        success, _ = ydl.dl(str(target), subtitle, subtitle=True)
        if not success:
            raise RuntimeError("yt-dlp could not download the selected caption track")
        return target.read_bytes()


def _previous_transcription(
    video_root: Path,
    options: AudioTranscription,
    info: dict[str, Any],
    settings: TranscriberSettings,
) -> tuple[RawCaptureManifest, Path] | None:
    """The newest valid speech recognition capture made with the same settings.

    The correction counts too: a capture corrected with another connection, or not
    corrected, is not reused while correction is enabled, and the other way round.
    A changed description alone does not make a new correction.
    """
    from youtube_note_pipeline.audio_transcription import coverage_error, resolved_language

    if not video_root.is_dir():
        return None
    duration = float(info["duration"]) if info.get("duration") is not None else None
    # The same order as the reuse of a whole capture, so both pick the same newest one.
    for manifest, path in _successful_captures(video_root):
        record = manifest.transcription
        if not (manifest.is_transcribed and record):
            continue
        previous_duration = manifest.video.duration_seconds
        if (
            record.profile == options.profile
            # The same audio track would be downloaded again, so its language decides.
            and record.requested_language == resolved_language(
                options, info, record.audio.language,
            )
            and record.recognition_settings == settings.recognition
            and (record.correction.settings() if record.correction else None) == (
                settings.correction
            )
            # A video edited to another length (same ID) needs a new transcription.
            and not (
                duration is not None and previous_duration is not None
                and abs(duration - previous_duration) > VIDEO_LENGTH_TOLERANCE_SECONDS
            )
            and coverage_error(duration, record.audio_duration_seconds) is None
            and _intact(path)
        ):
            return manifest, path
    return None


def _acquire_transcription(
    info: dict[str, Any],
    canonical_url: str,
    raw_root: Path,
    options: AudioTranscription,
    allow_cloud_upload: bool,
    captured_at: datetime,
    refresh: bool,
) -> Path:
    from youtube_note_pipeline import audio_transcription

    video_id = str(info["id"])
    directory = audio_transcription.work_directory(video_id)
    executable = audio_transcription.require_executable(options)
    settings = audio_transcription.transcriber_settings(executable, options, directory)
    previous = None if refresh else _previous_transcription(
        raw_root / video_id, options, info, settings,
    )
    if previous is not None:
        manifest, path = previous
        assert manifest.caption is not None and manifest.transcription is not None
        logger.info("Reusing the earlier speech recognition result: %s", path)
        selection = manifest.caption
        caption_data = (path.parent / manifest.artifacts["captions"].filename).read_bytes()
        corrections = manifest.artifacts.get("transcription_corrections")
        record = (
            manifest.transcription,
            (path.parent / TRANSCRIPTION_SEGMENTS).read_bytes(),
            (path.parent / TRANSCRIPTION_MANIFEST).read_bytes(),
            (path.parent / corrections.filename).read_bytes() if corrections else None,
        )
    else:
        # Every refusal comes before a failed run's audio is discarded or replaced.
        audio_transcription.check_before_download(options, info, allow_cloud_upload)
        if refresh:
            # --refresh downloads the audio again instead of reusing a failed run's files.
            _remove_work_directory(directory, required=True)
        result = audio_transcription.transcribe(
            info, options, allow_cloud_upload, directory, executable, settings,
        )
        parse_json3(result.captions)
        selection = CaptionSelection(
            language=result.provenance.language or "und",
            kind="transcribed",
            source_kind="audio_transcription",
        )
        caption_data = result.captions
        record = (result.provenance, result.segments, result.manifest, result.corrections)
    thumbnail_url = resolve_thumbnail_url(video_id)
    manifest_path = _write_capture(
        raw_root, info, canonical_url, caption_data, selection, None, captured_at, refresh,
        thumbnail_url=thumbnail_url, transcription=record,
    )
    # The capture keeps the segments and the transcriber manifest; the audio is not kept.
    _remove_work_directory(directory)
    return manifest_path


def _remove_work_directory(directory: Path, required: bool = False) -> None:
    try:
        shutil.rmtree(directory)
    except FileNotFoundError:
        pass
    except OSError as exc:
        if required:
            raise RuntimeError(
                f"cannot remove the audio work folder {directory} for --refresh: {exc}"
            ) from exc
        logger.warning("Could not remove the audio work folder %s: %s", directory, exc)


def acquire(
    url: str,
    raw_root: Path,
    fallback_languages: list[str],
    refresh: bool = False,
    transcription: AudioTranscription | None = None,
    allow_cloud_upload: bool = False,
) -> Path:
    video_id, canonical_url = canonical_video_url(url)
    captured_at = datetime.now().astimezone()
    info: dict[str, Any] = {
        "id": video_id,
        "title": video_id,
        "description": "",
        "upload_date": captured_at.strftime("%Y%m%d"),
    }
    selection: CaptionSelection | None = None
    stage = "metadata"
    try:
        import yt_dlp  # type: ignore[import-untyped]

        with yt_dlp.YoutubeDL(_youtube_dl_options()) as ydl:
            extracted = ydl.extract_info(canonical_url, download=False)
            candidate = ydl.sanitize_info(extracted)
            if str(candidate.get("id")) != video_id:
                raise ValueError("yt-dlp returned a different video")
            video_source(candidate, canonical_url)
            info = candidate
            stage = "captions"
            transcribe_always = (
                transcription is not None and transcription.enabled
                and transcription.when == "always"
            )
            # With when: always, YouTube's captions are neither selected nor downloaded.
            selected = None if transcribe_always else select_caption(info, fallback_languages)
            if transcribe_always:
                logger.info(
                    "Transcribing the audio instead of YouTube captions "
                    "(audio_transcription.when: always)"
                )
            if selected is not None:
                selection, track = selected
                caption_data = _download_caption(ydl, info, track)
        if selected is None:
            if transcription is None or not transcription.enabled:
                hint = (
                    "; rerun with --transcribe-audio to transcribe the audio with "
                    "tkn-audio-transcriber"
                )
                return _write_capture(
                    raw_root, info, canonical_url, None, None, NO_CAPTION_ERROR + hint,
                    captured_at, refresh,
                )
            stage = "speech recognition"
            return _acquire_transcription(
                info, canonical_url, raw_root, transcription, allow_cloud_upload,
                captured_at, refresh,
            )
        stage = "caption validation"
        parse_json3(caption_data)
        thumbnail_url = resolve_thumbnail_url(video_id)
        stage = "raw storage"
        return _write_capture(
            raw_root, info, canonical_url, caption_data, selection, None, captured_at, refresh,
            thumbnail_url=thumbnail_url,
        )
    except Exception as exc:
        error = f"{stage} failed: {exc}" if stage == "speech recognition" else (
            f"{stage} acquisition failed: {exc}"
        )
        if re.search(r"HTTP (?:Error )?429\b", str(exc), re.IGNORECASE):
            error += (
                "; YouTube rate-limited this request. Wait before retrying; "
                "browser playback can still work. --force does not remove this limit."
            )
        return _write_capture(
            raw_root, info, canonical_url, None, selection, error, captured_at, refresh
        )


def import_raw(
    metadata_path: Path,
    captions_path: Path,
    raw_root: Path,
    language: str | None = None,
    refresh: bool = False,
    dry_run: bool = False,
) -> Path:
    try:
        info = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read metadata JSON: {exc}") from exc
    if not isinstance(info, dict):
        raise ValueError("metadata JSON must be an object")
    caption_data = captions_path.read_bytes()
    parse_json3(caption_data)
    video_id = str(info.get("id") or "")
    if not VIDEO_ID.fullmatch(video_id):
        raise ValueError("metadata JSON must contain a valid id")
    canonical_url = f"https://www.youtube.com/watch?v={video_id}"
    selected_language = language or captions_path.name.removeprefix("captions.").removesuffix(
        ".json3"
    )
    if not selected_language or selected_language == captions_path.name:
        selected_language = str(info.get("language") or "und")
    selection = CaptionSelection(
        language=selected_language,
        kind="manual",
        source_kind="import",
    )
    return _write_capture(
        raw_root,
        info,
        canonical_url,
        caption_data,
        selection,
        None,
        datetime.now().astimezone(),
        refresh,
        dry_run=dry_run,
        # The imported file is the user's own record, not a fresh yt-dlp extraction.
        exact_metadata=True,
    )
