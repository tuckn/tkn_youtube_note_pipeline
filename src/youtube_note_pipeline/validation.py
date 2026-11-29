"""Manifest and Markdown artifact validation."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

from youtube_note_pipeline.audio_transcription import (
    TranscriptionError,
    apply_corrections,
    coverage_error,
    jsonl_to_json3,
)
from youtube_note_pipeline.captions import parse_json3, validate_transcript
from youtube_note_pipeline.contracts import NOTE_VERSIONS, summary_contract
from youtube_note_pipeline.io import sha256_file
from youtube_note_pipeline.models import RawCaptureManifest, TranscriptSegment
from youtube_note_pipeline.naming import file_uri_to_path
from youtube_note_pipeline.notes import (
    CORRECTION_FIELD,
    SOURCE_NOTE_SCHEMA_VERSION,
    SPEECH_RECOGNITION,
    TRANSCRIPTION_FIELDS,
    compact_description,
    split_note,
    summary_section,
    transcript_from_source,
    transcription_notice,
)
from youtube_note_pipeline.raw import canonical_video_url
from youtube_note_pipeline.sections import section_headings

SOURCE_FRONTMATTER_ORDER = [
    "type",
    "schemaVersion",
    "title",
    "description",
    "cover",
    "url",
    "linkStatus",
    "domain",
    "favicon",
    "author",
    "published",
    "generator",
    "created",
    "updated",
    "noteId",
]

SUMMARY_FRONTMATTER_ORDER_V1 = [
    "type",
    "schemaVersion",
    "title",
    "description",
    "cover",
    "nouns",
    "url",
    "cliptool",
    "source",
    "generator",
    "reviewStatus",
    "created",
    "updated",
    "noteId",
]

SUMMARY_FRONTMATTER_ORDER_V2 = [
    "type",
    "schemaVersion",
    "title",
    "description",
    "cover",
    "nouns",
    "url",
    "cliptool",
    "source",
    "generator",
    "promptId",
    "promptVersion",
    "reviewStatus",
    "created",
    "updated",
    "noteId",
]

SUMMARY_FRONTMATTER_ORDER_V3_V4 = [
    "type",
    "schemaVersion",
    "title",
    "description",
    "cover",
    "url",
    "cliptool",
    "source",
    "generator",
    "promptId",
    "promptVersion",
    "reviewStatus",
    "created",
    "updated",
    "noteId",
]

SUMMARY_FRONTMATTER_ORDER_CURRENT = [
    "type",
    "schemaVersion",
    "title",
    "description",
    "cover",
    "url",
    "cliptool",
    "source",
    "generator",
    "promptId",
    "promptVersion",
    "promptSha256",
    "outputSchemaId",
    "outputSchemaVersion",
    "outputSchemaSha256",
    "templateId",
    "templateVersion",
    "templateSha256",
    "reviewStatus",
    "created",
    "updated",
    "noteId",
]

SUMMARY_REVIEW_STATUSES = (
    "unreviewed",
    "pending",
    "reviewing",
    "accepted",
    "needs-revision",
    "rejected",
)


def _frontmatter_keys(text: str) -> list[str]:
    normalized = text.replace("\r\n", "\n")
    end = normalized.find("\n---\n", 4)
    if not normalized.startswith("---\n") or end < 0:
        return []
    keys: list[str] = []
    for line in normalized[4:end].splitlines():
        match = re.match(r"^([A-Za-z][A-Za-z0-9]*):", line)
        if match:
            keys.append("created" if match.group(1) == "date" else match.group(1))
    return keys


def _validate_frontmatter_order(text: str, expected: list[str], kind: str) -> list[str]:
    keys = _frontmatter_keys(text)
    canonical = [key for key in keys if key in expected]
    errors = []
    if canonical != expected:
        errors.append(f"{kind} frontmatter fields are out of order")
    if keys[-3:] != ["created", "updated", "noteId"]:
        errors.append(f"{kind} created, updated, and noteId must be the final fields")
    return errors



def caption_tail_reference(manifest: RawCaptureManifest) -> float | None:
    """The video length that the last caption is checked against.

    Speech recognition can end long before the video ends (silence, music) although the
    whole audio was recognized; its coverage is checked on the audio length instead.
    """
    return None if manifest.is_transcribed else manifest.video.duration_seconds


def validate_manifest(path: Path) -> list[str]:
    errors: list[str] = []
    try:
        manifest = RawCaptureManifest.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        return [f"invalid manifest: {exc}"]
    for name, artifact in manifest.artifacts.items():
        artifact_path = path.parent / artifact.filename
        if not artifact_path.exists():
            errors.append(f"missing {name} artifact: {artifact.filename}")
            continue
        if artifact_path.stat().st_size != artifact.bytes:
            errors.append(f"size mismatch: {artifact.filename}")
        if sha256_file(artifact_path) != artifact.sha256:
            errors.append(f"SHA-256 mismatch: {artifact.filename}")
    transcribed = manifest.caption is not None and (
        manifest.caption.source_kind == "audio_transcription"
    )
    corrected = (
        manifest.transcription is not None and manifest.transcription.correction is not None
    )
    if transcribed or manifest.transcription is not None:
        if not transcribed or manifest.transcription is None:
            errors.append("speech recognition captions and transcription provenance must agree")
        if corrected and manifest.schema_version != "1.2":
            errors.append(
                "corrected speech recognition captures must use manifest schema_version 1.2"
            )
        if not corrected and manifest.schema_version != "1.1":
            errors.append("speech recognition captures must use manifest schema_version 1.1")
        required = ["transcription_segments", "transcription_manifest"]
        for name in [*required, "transcription_corrections"] if corrected else required:
            if manifest.status == "success" and name not in manifest.artifacts:
                errors.append(f"speech recognition capture is missing the {name} artifact")
        if manifest.transcription is not None:
            coverage = coverage_error(
                manifest.video.duration_seconds, manifest.transcription.audio_duration_seconds,
            )
            if coverage:
                errors.append(coverage)
    if not corrected and "transcription_corrections" in manifest.artifacts:
        errors.append("a transcription_corrections artifact needs the correction provenance")
    if not corrected and not errors and "transcription_manifest" in manifest.artifacts:
        try:
            inner = json.loads(
                (path.parent / manifest.artifacts["transcription_manifest"].filename).read_bytes()
            )
        except (OSError, UnicodeError, ValueError) as exc:
            errors.append(f"cannot read the transcriber manifest: {exc}")
        else:
            if isinstance(inner, dict) and isinstance(inner.get("correction"), dict):
                errors.append("the transcriber manifest records a correction the captions lack")
    if manifest.status == "success":
        if not manifest.caption or "captions" not in manifest.artifacts:
            errors.append("successful manifest must contain a caption artifact")
        else:
            caption_path = path.parent / manifest.artifacts["captions"].filename
            try:
                captions = parse_json3(caption_path.read_bytes())
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
            else:
                if corrected and not errors:
                    errors.extend(_correction_errors(path.parent, manifest, captions))
    return errors


def _correction_errors(
    folder: Path, manifest: RawCaptureManifest, captions: list[TranscriptSegment],
) -> list[str]:
    """The captions must be the segments with the log's applied run, the recorded one."""
    record = manifest.transcription.correction if manifest.transcription else None
    if record is None:
        return []
    try:
        segments = (folder / manifest.artifacts["transcription_segments"].filename).read_bytes()
        log = json.loads(
            (folder / manifest.artifacts["transcription_corrections"].filename).read_bytes()
        )
        runs = log.get("runs") if isinstance(log, dict) else None
        if not isinstance(runs, list):
            return ["the corrections log has no runs"]
        applied = [run for run in runs if isinstance(run, dict) and run.get("status") == "applied"]
        # A superseded or reverted run is history, not the correction in effect.
        if len(applied) != 1 or applied[0].get("run_id") != record.run_id:
            return ["the recorded correction run is not the one applied in the corrections log"]
        run = applied[0]
        changes, rejected = run.get("changes"), run.get("rejected")
        contexts = run.get("context_files")
        if not (
            isinstance(changes, list) and isinstance(rejected, list)
            and isinstance(contexts, list) and all(isinstance(item, dict) for item in contexts)
        ):
            return ["the corrections run has invalid changes, rejected or context_files"]
        errors = []
        recorded = (record.genai_profile, record.provider, record.model, record.reasoning_effort)
        if recorded != tuple(
            run.get(key) for key in ("genai_profile", "provider", "model", "reasoning_effort")
        ):
            errors.append("the correction provenance does not match its corrections run")
        if (len(changes), len(rejected)) != (record.change_count, record.rejected_count):
            errors.append("the correction counts do not match its corrections run")
        if [item.get("sha256") for item in contexts] != [record.context_sha256]:
            errors.append("the correction context_sha256 does not match its corrections run")
        inner = json.loads(
            (folder / manifest.artifacts["transcription_manifest"].filename).read_bytes()
        )
        inner_correction = inner.get("correction") if isinstance(inner, dict) else None
        inner_outputs = inner.get("outputs") if isinstance(inner, dict) else None
        inner_log = inner_outputs.get("corrections") if isinstance(inner_outputs, dict) else None
        if not (
            isinstance(inner_correction, dict) and inner_correction.get("run_id") == record.run_id
            and isinstance(inner_log, dict)
            and inner_log.get("sha256") == manifest.artifacts["transcription_corrections"].sha256
        ):
            errors.append("the transcriber manifest does not record this corrections log")
        if parse_json3(jsonl_to_json3(apply_corrections(segments, run))) != captions:
            errors.append("the captions are not the segments with the recorded corrections")
        return errors
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, TranscriptionError) as exc:
        return [f"cannot check the corrections: {exc}"]


def validate_source(path: Path, require_transcript: bool = True) -> list[str]:
    errors: list[str] = []
    try:
        text = path.read_text(encoding="utf-8")
        metadata, body = split_note(text)
    except (OSError, UnicodeError, ValueError) as exc:
        return [str(exc)]
    if metadata.get("type") != "transcript":
        errors.append("type must be 'transcript'")
    if str(metadata.get("schemaVersion")) != SOURCE_NOTE_SCHEMA_VERSION:
        errors.append(f"schemaVersion must be {SOURCE_NOTE_SCHEMA_VERSION}")
    if "description" not in metadata:
        errors.append("description must be present")
    for key in (
        "title",
        "cover",
        "url",
        "linkStatus",
        "domain",
        "published",
        "generator",
        "created",
        "updated",
        "noteId",
    ):
        if not metadata.get(key):
            errors.append(f"{key} must be non-empty")
    for key in ("summary", "medium", "site", "reviewStatus"):
        if key in metadata:
            errors.append(f"{key} must not be stored on the source note")
    expected_order = SOURCE_FRONTMATTER_ORDER
    if any(key in metadata for key in (*TRANSCRIPTION_FIELDS, CORRECTION_FIELD)):
        if metadata.get("transcriptSource") != SPEECH_RECOGNITION:
            errors.append(f"transcriptSource must be '{SPEECH_RECOGNITION}' when present")
        transcriber = metadata.get("transcriber")
        if not isinstance(transcriber, str) or not transcriber.strip():
            errors.append("transcriber must be a non-empty string with transcriptSource")
        fields = list(TRANSCRIPTION_FIELDS)
        if CORRECTION_FIELD in metadata:
            corrector = metadata.get(CORRECTION_FIELD)
            if not isinstance(corrector, str) or not corrector.strip():
                errors.append(f"{CORRECTION_FIELD} must be a non-empty string when present")
            fields.append(CORRECTION_FIELD)
        position = SOURCE_FRONTMATTER_ORDER.index("generator")
        expected_order = [
            *SOURCE_FRONTMATTER_ORDER[:position],
            *fields,
            *SOURCE_FRONTMATTER_ORDER[position:],
        ]
    errors.extend(_validate_frontmatter_order(text, expected_order, "source"))
    url = str(metadata.get("url") or "")
    title = str(metadata.get("title") or "")
    if f"# {title}" not in body:
        errors.append("source body must contain the title heading")
    if f"![]({url})" not in body:
        errors.append("source body must contain the YouTube embed")
    try:
        transcript_from_source(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        if require_transcript:
            errors.append(str(exc))
    return errors


def validate_source_against_manifest(source: Path, manifest_path: Path) -> list[str]:
    errors = validate_source(source)
    try:
        manifest = RawCaptureManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
        metadata, body = split_note(source.read_text(encoding="utf-8"))
        source_video_id, _ = canonical_video_url(str(metadata.get("url") or ""))
        if source_video_id != manifest.video.video_id:
            errors.append("source URL does not match manifest video ID")
        if (metadata.get("transcriptSource") == SPEECH_RECOGNITION) != manifest.is_transcribed:
            errors.append("source transcriptSource does not match the manifest captions")
        caption = manifest.artifacts["captions"]
        expected = parse_json3((manifest_path.parent / caption.filename).read_bytes())
        transcript = transcript_from_source(source.read_text(encoding="utf-8"))
        if manifest.transcription is not None and (
            metadata.get("transcriber") != manifest.transcription.description()
        ):
            errors.append("source transcriber does not match the manifest transcription")
        correction = manifest.transcription.correction if manifest.transcription else None
        if metadata.get(CORRECTION_FIELD) != (correction.description() if correction else None):
            errors.append(f"source {CORRECTION_FIELD} does not match the manifest correction")
        if manifest.transcription is not None and (
            transcription_notice(manifest.transcription) not in body
        ):
            # Whether and with which AI the text was corrected can change the notice alone.
            errors.append("source notice does not match the manifest transcription")
        errors.extend(
            validate_transcript(transcript, expected, caption_tail_reference(manifest))
        )
    except (OSError, UnicodeError, KeyError, ValueError) as exc:
        errors.append(str(exc))
    return errors


def validate_summary(
    path: Path,
    source_root: Path | None = None,
    *,
    text: str | None = None,
) -> list[str]:
    errors: list[str] = []
    try:
        text = path.read_text(encoding="utf-8") if text is None else text
        metadata, body = split_note(text)
    except (OSError, UnicodeError, ValueError) as exc:
        return [str(exc)]
    headings, summary_heading, conclusion_heading, contract_errors = summary_contract(
        metadata, body
    )
    errors.extend(contract_errors)
    current_schema_version = "5.0"
    schema_version = str(metadata.get("schemaVersion"))
    supported_schema_versions = NOTE_VERSIONS
    if schema_version not in supported_schema_versions:
        allowed = ", ".join(supported_schema_versions)
        errors.append(f"schemaVersion must be one of: {allowed}")
    is_v1 = schema_version == "1.0"
    is_prior_schema = schema_version in ("1.0", "2.0")
    expected_type = "webClip" if is_prior_schema else "summary"
    if metadata.get("type") != expected_type:
        errors.append(f"type must be '{expected_type}' for schemaVersion {schema_version}")
    if metadata.get("reviewStatus") not in SUMMARY_REVIEW_STATUSES:
        allowed = ", ".join(SUMMARY_REVIEW_STATUSES)
        errors.append(f"reviewStatus must be one of: {allowed}")
    if metadata.get("cliptool") != "Codex":
        errors.append("cliptool must be 'Codex'")
    for key in (
        "title",
        "description",
        "cover",
        "url",
        "source",
        "generator",
        "created",
        "updated",
        "noteId",
    ):
        if not metadata.get(key):
            errors.append(f"{key} must be non-empty")
    if schema_version in ("1.0", "1.1"):
        if "promptId" in metadata or "promptVersion" in metadata:
            errors.append(f"schemaVersion {schema_version} must not contain prompt provenance")
    else:
        try:
            normalized_prompt_id = str(uuid.UUID(str(metadata.get("promptId"))))
            if str(metadata.get("promptId")) != normalized_prompt_id:
                errors.append("promptId must use canonical lowercase UUID form")
        except (ValueError, AttributeError):
            errors.append("promptId must be a UUID")
        if (
            not isinstance(metadata.get("promptVersion"), str)
            or not str(metadata.get("promptVersion")).strip()
        ):
            errors.append("promptVersion must be a non-empty string")
    if schema_version == current_schema_version:
        for key in ("outputSchemaId", "templateId"):
            try:
                normalized = str(uuid.UUID(str(metadata.get(key))))
                if str(metadata.get(key)) != normalized:
                    errors.append(f"{key} must use canonical lowercase UUID form")
            except (ValueError, AttributeError):
                errors.append(f"{key} must be a UUID")
        for key in ("outputSchemaVersion", "templateVersion"):
            value = metadata.get(key)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{key} must be a non-empty string")
        for key in ("promptSha256", "outputSchemaSha256", "templateSha256"):
            value = str(metadata.get(key) or "")
            if not re.fullmatch(r"[0-9a-f]{64}", value):
                errors.append(f"{key} must be a lowercase SHA-256")
    for key in (
        "linkStatus",
        "medium",
        "site",
        "domain",
        "favicon",
        "published",
        "transcript",
    ):
        if key in metadata:
            errors.append(f"{key} belongs on the source note, not the summary")
    author = metadata.get("author")
    if author is not None and not (
        isinstance(author, str)
        or (isinstance(author, list) and all(isinstance(value, str) for value in author))
    ):
        errors.append("author must be a string, a list of strings, or null")
    if is_prior_schema:
        if metadata.get("nouns") != []:
            errors.append("nouns must default to [] for schemaVersion 1.0 or 2.0")
    if is_v1:
        expected_order = SUMMARY_FRONTMATTER_ORDER_V1
    elif schema_version == "1.1":
        expected_order = [key for key in SUMMARY_FRONTMATTER_ORDER_V1 if key != "nouns"]
    elif schema_version == "2.0":
        expected_order = SUMMARY_FRONTMATTER_ORDER_V2
    elif schema_version == current_schema_version:
        expected_order = SUMMARY_FRONTMATTER_ORDER_CURRENT
    else:
        expected_order = SUMMARY_FRONTMATTER_ORDER_V3_V4
    errors.extend(_validate_frontmatter_order(text, expected_order, "summary"))
    if re.search(r"(?m)^## Transcript\s*$", body):
        errors.append("summary must not contain a Transcript section")
    if schema_version in ("4.0", current_schema_version):
        title_heading = f"# {metadata.get('title')}"
        video_embed = f"![]({metadata.get('url')})"
        title_position = body.find(title_heading)
        embed_position = body.find(video_embed)
        summary_position = body.find(summary_heading)
        if embed_position < 0:
            errors.append("summary body must contain the video embed")
        elif not (title_position < embed_position < summary_position):
            errors.append("summary video embed must appear after the title and before Summary")
    actual_headings = [heading for _, _, heading in section_headings(body)]
    if any(heading not in actual_headings for heading in headings):
        errors.append("summary headings are incomplete")
    elif any(actual_headings.count(heading) != 1 for heading in headings):
        errors.append("summary headings are duplicated")
    elif [actual_headings.index(heading) for heading in headings] != sorted(
        actual_headings.index(heading) for heading in headings
    ):
        errors.append("summary headings are out of order")
    summary_value = ""
    summary_index = headings.index(summary_heading)
    next_summary_heading = (
        headings[summary_index + 1] if summary_index + 1 < len(headings) else None
    )
    try:
        summary_value = summary_section(
            body,
            summary_heading,
            next_summary_heading,
        )
        conclusion_value = summary_section(body, conclusion_heading)
        if metadata.get("description") != compact_description(conclusion_value):
            errors.append("summary description must match the compacted Conclusion")
    except ValueError as exc:
        errors.append(str(exc))
    try:
        source_path = file_uri_to_path(str(metadata.get("source") or ""))
        if source_root:
            source_path.resolve(strict=True).relative_to(source_root.resolve(strict=True))
        if schema_version in ("1.0", "2.0") and source_path.parent.name != path.parent.name:
            errors.append("source and summary must use the same year folder")
        if is_v1:
            if source_path.name != path.name:
                errors.append("legacy source and summary must use the same filename")
        source_metadata, _ = split_note(source_path.read_text(encoding="utf-8"))
        if (
            canonical_video_url(str(source_metadata.get("url") or ""))[0]
            != (canonical_video_url(str(metadata.get("url") or ""))[0])
        ):
            errors.append("source and summary video IDs must match")
        if metadata.get("sourceNoteId") is not None and (
            str(metadata["sourceNoteId"]) != str(source_metadata.get("noteId"))
        ):
            errors.append("sourceNoteId does not match the source note")
        if source_metadata.get("summary") is not None:
            errors.append("source note must not contain reverse summary provenance")
        if is_v1 and source_metadata.get("description") != compact_description(summary_value):
            errors.append("source description must match the compacted Summary")
        if source_metadata.get("cover") != metadata.get("cover"):
            errors.append("source and summary cover must match")
    except (OSError, UnicodeError, ValueError) as exc:
        errors.append(f"cannot validate source reference: {exc}")
    return errors


def validate_path(path: Path, source_root: Path | None = None) -> tuple[str, list[str]]:
    if path.name == "manifest.json" or path.suffix.lower() == ".json":
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return "manifest", validate_manifest(path)
        if isinstance(payload, dict) and "schema_version" in payload:
            return "manifest", validate_manifest(path)
    if path.suffix.lower() == ".md":
        try:
            metadata, _ = split_note(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            return "note", [str(exc)]
        if metadata.get("type") == "transcript":
            return "source", validate_source(path)
        if metadata.get("type") in ("webClip", "summary"):
            return "summary", validate_summary(path, source_root)
    return "unknown", ["cannot determine artifact type"]
