"""Canonical pipeline data models."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VideoSource(StrictModel):
    video_id: str
    canonical_url: str
    title: str
    description: str = ""
    author: str | list[str] | None = None
    author_url: str | None = None
    published: str
    duration_seconds: float | None = None
    thumbnail: str | None = None
    original_language: str | None = None


class CaptionSelection(StrictModel):
    language: str
    kind: Literal["manual", "automatic", "fallback", "transcribed"]
    source_kind: Literal["subtitles", "automatic_captions", "import", "audio_transcription"]
    ext: str = "json3"


class AudioDownload(StrictModel):
    """The YouTube audio stream that was transcribed; the file itself is not kept."""

    format_id: str | None = None
    ext: str
    sha256: str
    bytes: int
    # The audio track's language as yt-dlp reports it; it can differ from the metadata.
    language: str | None = None


class CorrectionProvenance(StrictModel):
    """The generative AI run that corrected proper nouns and terms (schema 1.2).

    The captions are the recognized segments with this run's replacements applied; the
    segments themselves keep the recognized text.
    """

    genai_profile: str
    provider: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    # run_id in the transcriber's corrections log, whose changes made the captions.
    run_id: str
    change_count: int = Field(ge=0)
    rejected_count: int = Field(ge=0)
    # The reference text (title, channel and description) given to the AI.
    context_sha256: str
    # The genai_profiles entry as tkn-audio-transcriber's config list showed it, without
    # timeout_seconds and pricing; a capture is reused only while it is the same.
    connection: dict[str, Any] = Field(default_factory=dict)

    def settings(self) -> dict[str, Any]:
        """The correction settings that decide whether a capture is reused."""
        return {"genai_profile": self.genai_profile, "connection": self.connection}

    def description(self) -> str:
        parts = [self.genai_profile, self.provider, self.model]
        return " ".join(part for part in parts if part)


class TranscriptionProvenance(StrictModel):
    """Which speech recognition produced captions that YouTube did not provide."""

    tool: str
    tool_version: str | None = None
    profile: str
    mode: Literal["local", "cloud"]
    provider: str | None = None
    model: str | None = None
    # The --language passed to the transcriber (None: the profile's own); captures
    # are reused only when it matches. language is what the transcriber used.
    requested_language: str | None = None
    language: str | None = None
    # The length of the recognized audio, to check that it covers the whole video.
    audio_duration_seconds: float | None = None
    # The profile settings that change the recognized text (tkn-audio-transcriber
    # config list values); a capture is reused only while they are the same.
    recognition_settings: dict[str, Any] = Field(default_factory=dict)
    audio: AudioDownload
    # Present only when generative AI corrected the recognized text (schema 1.2).
    correction: CorrectionProvenance | None = None

    def description(self) -> str:
        parts = [self.tool, self.tool_version, self.profile, self.provider, self.model]
        return " ".join(part for part in parts if part)


class ArtifactDigest(StrictModel):
    filename: str
    sha256: str
    bytes: int


class RawCaptureManifest(StrictModel):
    schema_version: str = "1.0"
    status: Literal["success", "failure"]
    captured_at: datetime
    tool_version: str
    video: VideoSource
    caption: CaptionSelection | None = None
    artifacts: dict[str, ArtifactDigest] = Field(default_factory=dict)
    acquisition_result: str
    error: str | None = None
    # Present only for captures whose captions came from speech recognition (schema 1.1).
    transcription: TranscriptionProvenance | None = None

    @property
    def is_transcribed(self) -> bool:
        return self.caption is not None and self.caption.source_kind == "audio_transcription"


class TranscriptSegment(StrictModel):
    start_ms: int
    end_ms: int
    text: str


class TranscriptDocument(StrictModel):
    video: VideoSource
    captured_at: datetime
    segments: list[TranscriptSegment]
    normalized_text_hash: str


class SummaryRequest(StrictModel):
    video: VideoSource
    transcript: str
    prompt_version: str
    input_hash: str
    transcript_source: Literal["captions", "speech_recognition"] = "captions"
