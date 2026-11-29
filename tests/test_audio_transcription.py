"""Speech recognition fallback, without YouTube or real speech recognition."""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
import yt_dlp
from test_acquire import extract_again
from test_pipeline import FakeProvider
from yt_dlp.utils import DownloadError

from youtube_note_pipeline import audio_transcription
from youtube_note_pipeline.audio_transcription import (
    TranscriptionError,
    download_audio,
    jsonl_to_json3,
)
from youtube_note_pipeline.captions import group_segments, parse_json3
from youtube_note_pipeline.config import AudioTranscription
from youtube_note_pipeline.inventory import build_inventory
from youtube_note_pipeline.models import AudioDownload, SummaryRequest, TranscriptSegment
from youtube_note_pipeline.notes import split_note
from youtube_note_pipeline.pipeline import build_source, build_summary
from youtube_note_pipeline.prompting import render_summary_prompt
from youtube_note_pipeline.raw import acquire, import_raw
from youtube_note_pipeline.validation import (
    validate_manifest,
    validate_source,
    validate_source_against_manifest,
)

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://www.youtube.com/watch?v=TESTVID0001"
SEGMENTS = [
    {"index": 1, "start": 0.0, "end": 3.5, "text": "最初の論点を説明します 今日は"},
    {"index": 2, "start": 3.5, "end": 6.0, "text": "金利が4."},
    {"index": 3, "start": 6.0, "end": 9.0, "text": "91%まで下がりました"},
    {"index": 4, "start": 9.0, "end": 11.5, "text": "次に具体例です"},
]


@pytest.fixture
def youtube(monkeypatch, tmp_path):
    """Metadata of a video without captions; downloads are counted, not performed."""
    info = json.loads((FIXTURES / "metadata.info.json").read_text(encoding="utf-8"))
    info.update(subtitles={}, automatic_captions={}, language="ja", duration=12.0)

    class Extractor:
        def __init__(self):
            self.info = info
            self.caption_downloads = 0
            self.download_error = None
            self.audio_language = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def extract_info(self, url, download):
            assert download is False
            return deepcopy(self.info)

        def sanitize_info(self, extracted):
            return extracted

        def dl(self, filename, info, subtitle):
            self.caption_downloads += 1
            if self.download_error:
                raise self.download_error
            Path(filename).write_bytes((FIXTURES / "captions.ja.json3").read_bytes())
            return True, True

    extractor = Extractor()
    monkeypatch.setattr(yt_dlp, "YoutubeDL", lambda options: extractor)
    monkeypatch.setattr(
        "youtube_note_pipeline.raw.resolve_thumbnail_url",
        lambda video_id: f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg",
    )
    monkeypatch.setattr(audio_transcription, "user_cache_root", lambda: tmp_path / "cache")
    audio_calls = []

    def fake_download(video_info, directory):
        audio_calls.append(directory)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "audio.m4a"
        path.write_bytes(b"audio")
        return path, AudioDownload(
            format_id="140", ext="m4a", sha256="a" * 64, bytes=5,
            language=extractor.audio_language,
        )

    monkeypatch.setattr(audio_transcription, "download_audio", fake_download)
    extractor.audio_calls = audio_calls
    return extractor


@pytest.fixture
def transcriber(monkeypatch, tmp_path):
    """A stand-in for the tkn-audio-transcriber CLI and its JSON result."""
    executable = tmp_path / "bin" / "tkn-audio-transcriber.exe"
    executable.parent.mkdir()
    executable.write_bytes(b"")
    state = SimpleNamespace(
        calls=[], executable=executable, returncode=0, error=None, segments=SEGMENTS,
        planned_profile=None, recorded_profile=None, unchanged=False, audio_duration=12.0,
        config_calls=[], locale="ja-JP", config_error=None,
        endpoint="https://example.cognitiveservices.azure.com/",
    )

    def config_list(arguments, cwd):
        state.config_calls.append(SimpleNamespace(arguments=list(arguments), cwd=Path(cwd)))
        profile = arguments[arguments.index("--profile") + 1]
        mode, name = profile.split("/")
        if state.config_error:
            payload = {"status": "failed", "error": {"message": state.config_error}}
            return SimpleNamespace(returncode=2, stdout=json.dumps(payload).encode())
        values = {"provider": "faster-whisper", "model": "large-v3", "language": "ja",
                  "device": "cuda", "output_dir": str(cwd)}
        if mode == "cloud":
            values = {"provider": "azure-speech-fast", "azure_speech_locale": state.locale,
                      "azure_speech_endpoint": state.endpoint}
        payload = {"active_mode": mode, "active_profile": name,
                   "values": {key: {"value": value, "source": "test"}
                              for key, value in values.items()}}
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode())

    def run(arguments, cwd, stdout, env, check):
        if "transcribe" not in arguments:
            assert arguments[1:5] == ["--json", "--quiet", "config", "list"]
            return config_list(arguments, cwd)
        assert "--no-keep-working-files" in arguments
        state.calls.append(SimpleNamespace(arguments=list(arguments), cwd=Path(cwd), env=env))
        profile = arguments[arguments.index("--profile") + 1]
        mode = profile.split("/")[0]
        output = Path(arguments[arguments.index("--output-dir") + 1]) / "audio_0123456789ab"
        outputs = {
            "jsonl": str(output / "transcript.jsonl"),
            "manifest": str(output / "transcript.manifest.json"),
        }
        if state.returncode:
            payload = {"status": "failed", "error": {"type": "X", "message": state.error}}
            return SimpleNamespace(returncode=state.returncode, stdout=json.dumps(payload).encode())
        if mode == "cloud" and "--language" in arguments:
            # tkn-audio-transcriber 0.18.0: --language is a local-only option.
            payload = {"status": "failed", "error": {"message": "language is a local-only option"}}
            return SimpleNamespace(returncode=2, stdout=json.dumps(payload).encode())
        if "--dry-run" in arguments and not state.unchanged:
            payload = {"status": "planned", "outputs": outputs, "plan": {
                "mode": mode, "profile": state.planned_profile or profile,
                "cloud_upload_approval_required": mode == "cloud",
                "cloud_upload_approved": False,
            }}
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode())
        output.mkdir(parents=True, exist_ok=True)
        Path(outputs["jsonl"]).write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in state.segments),
            encoding="utf-8",
        )
        recorded = {"mode": mode, "profile": state.recorded_profile or profile}
        settings = {}
        if mode == "cloud":
            recorded["locale"] = state.locale
        else:
            language = arguments.index("--language") + 1 if "--language" in arguments else None
            settings["language"] = arguments[language] if language else "ja"
        Path(outputs["manifest"]).write_text(json.dumps({
            "schema_version": 4, "tool": "tkn-audio-transcriber", "tool_version": "0.18.0",
            "provider": "faster-whisper", "provenance": recorded,
            "model": {"requested": "large-v3"}, "settings": settings,
            "decoded_audio": {"duration_seconds": state.audio_duration},
        }), encoding="utf-8")
        status = "unchanged" if state.unchanged else "created"
        payload = {"status": status, "segment_count": len(state.segments), "outputs": outputs}
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode("utf-8"))

    monkeypatch.setattr(audio_transcription.subprocess, "run", run)
    return state


def options(transcriber, **values):
    return AudioTranscription(**{
        "enabled": True, "executable": str(transcriber.executable),
        "profile": "local/gpu-quality", **values,
    })


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_video_without_captions_is_transcribed_into_a_valid_capture(
    tmp_path, youtube, transcriber,
):
    manifest_path = acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))

    manifest = read(manifest_path)
    assert manifest["status"] == "success"
    assert manifest["schema_version"] == "1.1"
    assert manifest["caption"] == {
        "language": "ja", "kind": "transcribed", "source_kind": "audio_transcription",
        "ext": "json3",
    }
    assert set(manifest["artifacts"]) == {
        "metadata", "captions", "transcription_segments", "transcription_manifest",
    }
    assert manifest["transcription"] == {
        "tool": "tkn-audio-transcriber", "tool_version": "0.18.0", "profile": "local/gpu-quality",
        "mode": "local", "provider": "faster-whisper", "model": "large-v3",
        "requested_language": "ja", "language": "ja", "audio_duration_seconds": 12.0,
        # Only settings that change the text; device and folders are left out.
        "recognition_settings": {"provider": "faster-whisper", "model": "large-v3",
                                 "language": "ja"},
        "audio": {"format_id": "140", "ext": "m4a", "sha256": "a" * 64, "bytes": 5,
                  "language": None},
    }
    assert validate_manifest(manifest_path) == []
    captions = parse_json3((manifest_path.parent / "captions.ja.json3").read_bytes())
    assert [segment.start_ms for segment in captions] == [0, 3500, 6000, 9000]
    assert youtube.caption_downloads == 0
    assert len(youtube.audio_calls) == 1
    # The audio and the transcriber outputs are work files; the capture keeps the rest.
    assert not (tmp_path / "cache" / "audio" / "TESTVID0001").exists()

    dry_run, real = transcriber.calls
    assert "--dry-run" in dry_run.arguments and "--dry-run" not in real.arguments
    for call in transcriber.calls:
        assert call.arguments[:3] == [str(transcriber.executable), "--json", "transcribe"]
        assert call.arguments[call.arguments.index("--profile") + 1] == "local/gpu-quality"
        assert call.arguments[call.arguments.index("--language") + 1] == "ja"
        assert "--allow-cloud-upload" not in call.arguments
        # Never the caller's folder: the transcriber reads ./.tkn/config.yaml.
        assert call.cwd == tmp_path / "cache" / "audio" / "TESTVID0001"
        assert call.env["PYTHONIOENCODING"] == "utf-8"


def test_transcribed_source_and_summary_record_speech_recognition(
    tmp_path, youtube, transcriber,
):
    manifest_path = acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    source = build_source(manifest_path, tmp_path / "source")
    assert source.details["transcript_source"] == "speech_recognition"
    text = source.path.read_text(encoding="utf-8")
    metadata, body = split_note(text)
    assert metadata["transcriptSource"] == "speech-recognition"
    assert metadata["transcriber"] == (
        "tkn-audio-transcriber 0.18.0 local/gpu-quality faster-whisper large-v3"
    )
    assert "> [!NOTE]" in body.split("## Transcript")[0]
    assert "4.91%" in body
    assert validate_source(source.path) == []
    assert validate_source_against_manifest(source.path, manifest_path) == []
    again = build_source(manifest_path, tmp_path / "source")
    assert again.status == "unchanged"
    assert again.details["transcript_source"] == "speech_recognition"

    requests = []

    class RecordingProvider(FakeProvider):
        def generate(self, request):
            requests.append(request)
            return super().generate(request)

    summary = build_summary(source.path, tmp_path / "summary", RecordingProvider())
    assert summary.details["transcript_source"] == "speech_recognition"
    reused = build_summary(source.path, tmp_path / "summary", RecordingProvider())
    assert reused.status == "unchanged"
    assert reused.details["transcript_source"] == "speech_recognition"
    assert requests[0].transcript_source == "speech_recognition"
    prompt = render_summary_prompt(RecordingProvider().profile.prompt, requests[0])
    assert "TRANSCRIPT_SOURCE: speech recognition" in prompt

    item = build_inventory(tmp_path / "raw", tmp_path / "source", tmp_path / "summary")["items"][0]
    assert item["capture"]["transcript_source"] == "speech_recognition"


def test_caption_sources_and_prompts_stay_unchanged(tmp_path):
    manifest_path = import_raw(
        FIXTURES / "metadata.info.json", FIXTURES / "captions.ja.json3", tmp_path / "raw",
    )
    manifest = read(manifest_path)
    assert manifest["schema_version"] == "1.0"
    assert "transcription" not in manifest
    source = build_source(manifest_path, tmp_path / "source")
    metadata, body = split_note(source.path.read_text(encoding="utf-8"))
    assert "transcriptSource" not in metadata and "transcriber" not in metadata
    assert "[!NOTE]" not in body
    request = SummaryRequest.model_validate({
        "video": {"video_id": "TESTVID0001", "canonical_url": URL, "title": "t",
                  "published": "2026-05-23"},
        "transcript": "x", "prompt_version": "v1", "input_hash": "0",
    })
    prompt = render_summary_prompt(FakeProvider().profile.prompt, request)
    assert "TRANSCRIPT_SOURCE" not in prompt
    assert f"URL: {URL}\n\nBEGIN_TRANSCRIPT\n" in prompt
    item = build_inventory(tmp_path / "raw", tmp_path / "source", tmp_path / "none")["items"][0]
    assert item["capture"]["transcript_source"] == "captions"


def test_disabled_transcription_keeps_the_no_caption_failure(tmp_path, youtube, transcriber):
    manifest = read(acquire(
        URL, tmp_path / "raw", [], transcription=options(transcriber, enabled=False),
    ))
    assert manifest["status"] == "failure"
    assert "--transcribe-audio" in manifest["error"]
    assert youtube.audio_calls == [] and transcriber.calls == []


@pytest.mark.parametrize(("duration", "message"), [
    (7201.0, "longer than audio_transcription.max_duration_seconds (7200)"),
    (None, "duration is unknown"),
])
def test_duration_limit_is_checked_before_download(
    tmp_path, youtube, transcriber, duration, message,
):
    youtube.info["duration"] = duration
    manifest = read(acquire(URL, tmp_path / "raw", [], transcription=options(transcriber)))
    assert manifest["status"] == "failure"
    assert manifest["error"].startswith("speech recognition failed: ")
    assert message in manifest["error"]
    assert youtube.audio_calls == [] and transcriber.calls == []


def test_missing_transcriber_is_reported_before_download(tmp_path, youtube, transcriber):
    missing = AudioTranscription(enabled=True, executable=str(tmp_path / "missing.exe"))
    manifest = read(acquire(URL, tmp_path / "raw", [], transcription=missing))
    assert "was not found; install tkn-audio-transcriber" in manifest["error"]
    assert youtube.audio_calls == []


def test_cloud_profile_needs_approval_for_each_run(tmp_path, youtube, transcriber):
    cloud = options(transcriber, profile="cloud/azure-ja")
    manifest = read(acquire(URL, tmp_path / "raw", [], transcription=cloud))
    assert "--allow-cloud-upload" in manifest["error"]
    assert youtube.audio_calls == [] and transcriber.calls == []

    manifest = read(acquire(
        URL, tmp_path / "raw", [], transcription=cloud, allow_cloud_upload=True,
    ))
    assert manifest["status"] == "success"
    assert manifest["transcription"]["mode"] == "cloud"
    assert manifest["transcription"]["language"] == "ja-JP"
    assert manifest["transcription"]["requested_language"] is None
    assert manifest["caption"]["language"] == "ja-JP"
    dry_run, real = transcriber.calls
    assert "--allow-cloud-upload" not in dry_run.arguments
    assert "--allow-cloud-upload" in real.arguments
    # The cloud profile's locale decides the language; --language would be rejected.
    assert "--language" not in real.arguments


@pytest.mark.parametrize("field", ["planned_profile", "recorded_profile"])
def test_transcriber_must_use_the_configured_profile(tmp_path, youtube, transcriber, field):
    setattr(transcriber, field, "cloud/japanese-meeting")
    manifest = read(acquire(URL, tmp_path / "raw", [], transcription=options(transcriber)))
    assert manifest["status"] == "failure"
    assert "audio_transcription.profile" in manifest["error"]


def test_transcriber_failure_keeps_work_files_for_a_retry(tmp_path, youtube, transcriber):
    transcriber.returncode, transcriber.error = 2, "ffmpeg was not found"
    manifest = read(acquire(URL, tmp_path / "raw", [], transcription=options(transcriber)))
    assert manifest["status"] == "failure"
    assert manifest["error"] == (
        "speech recognition failed: tkn-audio-transcriber exited with 2: ffmpeg was not found"
    )
    assert (tmp_path / "cache" / "audio" / "TESTVID0001" / "audio.m4a").is_file()


def test_interrupted_transcriber_stops_without_a_capture(tmp_path, youtube, transcriber):
    transcriber.returncode = 130
    with pytest.raises(KeyboardInterrupt):
        acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    assert not (tmp_path / "raw").exists()


def test_earlier_transcription_is_reused_unless_refreshed(tmp_path, youtube, transcriber):
    raw = tmp_path / "raw"
    first = acquire(URL, raw, [], transcription=options(transcriber))
    assert acquire(URL, raw, [], transcription=options(transcriber)) == first
    assert len(youtube.audio_calls) == 1 and len(transcriber.calls) == 2

    # New metadata makes a new capture, still without downloading the audio again.
    youtube.info["title"] = "Updated title"
    updated = acquire(URL, raw, [], transcription=options(transcriber))
    assert updated != first
    assert read(updated)["artifacts"]["captions"] == read(first)["artifacts"]["captions"]
    assert len(youtube.audio_calls) == 1

    # Another profile or --refresh recognizes the audio again.
    other = acquire(URL, raw, [], transcription=options(transcriber, profile="local/cpu-fast"))
    assert read(other)["transcription"]["profile"] == "local/cpu-fast"
    refreshed = acquire(URL, raw, [], refresh=True, transcription=options(transcriber))
    assert refreshed not in (first, updated, other)
    assert len(youtube.audio_calls) == 3


def test_transcribed_capture_is_reused_when_only_volatile_metadata_changed(
    tmp_path, youtube, transcriber,
):
    raw = tmp_path / "raw"
    extract_again(youtube.info, 1)
    first = acquire(URL, raw, [], transcription=options(transcriber))
    extract_again(youtube.info, 2)
    assert acquire(URL, raw, [], transcription=options(transcriber)) == first
    assert len(list(raw.glob("*/*/manifest.json"))) == 1
    assert len(youtube.audio_calls) == 1
    assert read(first.parent / "metadata.info.json")["epoch"] == 1_780_000_001


def test_transcription_reuse_follows_capture_time_not_folder_names(
    tmp_path, youtube, transcriber,
):
    raw = tmp_path / "raw"
    older = acquire(URL, raw, [], transcription=options(transcriber))
    transcriber.segments = [*SEGMENTS[:-1], {**SEGMENTS[-1], "text": "最後に結論です"}]
    newer = acquire(URL, raw, [], refresh=True, transcription=options(transcriber))
    # A folder name that sorts after the newer capture, as "-10" sorts before "-9".
    older.parent.rename(older.parent.with_name("99991231T235959Z"))
    assert acquire(URL, raw, [], transcription=options(transcriber)) == newer
    assert len(list(raw.glob("*/*/manifest.json"))) == 2
    assert len(youtube.audio_calls) == 2


def test_caption_download_failure_does_not_fall_back_to_audio(tmp_path, youtube, transcriber):
    youtube.info["automatic_captions"] = {
        "ja": [{"ext": "json3", "url": "https://example.com/captions"}],
    }
    youtube.download_error = DownloadError("HTTP Error 429: Too Many Requests")
    manifest = read(acquire(URL, tmp_path / "raw", [], transcription=options(transcriber)))
    assert manifest["status"] == "failure"
    assert "rate-limited" in manifest["error"]
    assert youtube.audio_calls == [] and transcriber.calls == []


def test_captions_still_win_when_transcription_is_enabled(tmp_path, youtube, transcriber):
    youtube.info["automatic_captions"] = {
        "ja": [{"ext": "json3", "url": "https://example.com/captions"}],
    }
    manifest_path = acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    manifest = read(manifest_path)
    assert manifest["status"] == "success"
    assert manifest["schema_version"] == "1.0" and "transcription" not in manifest
    assert youtube.audio_calls == [] and transcriber.calls == []


CAPTION_TRACKS = {"ja": [{"ext": "json3", "url": "https://example.com/captions"}]}


def test_always_transcribes_a_video_that_has_captions(
    tmp_path, monkeypatch, youtube, transcriber,
):
    from unittest.mock import Mock

    youtube.info["automatic_captions"] = deepcopy(CAPTION_TRACKS)
    monkeypatch.setattr(
        "youtube_note_pipeline.raw.select_caption", Mock(side_effect=AssertionError),
    )
    manifest_path = acquire(
        URL, tmp_path / "raw", [], transcription=options(transcriber, when="always"),
    )
    manifest = read(manifest_path)
    assert manifest["status"] == "success"
    assert manifest["schema_version"] == "1.1"
    assert manifest["caption"]["kind"] == "transcribed"
    assert manifest["transcription"]["profile"] == "local/gpu-quality"
    assert validate_manifest(manifest_path) == []
    # YouTube's captions are neither selected nor downloaded.
    assert youtube.caption_downloads == 0
    assert len(youtube.audio_calls) == 1
    # The saved metadata still lists the caption tracks YouTube offered.
    metadata = read(manifest_path.parent / "metadata.info.json")
    assert metadata["automatic_captions"] == CAPTION_TRACKS


def test_always_does_not_fall_back_to_captions(tmp_path, youtube, transcriber):
    youtube.info["automatic_captions"] = deepcopy(CAPTION_TRACKS)
    transcriber.returncode, transcriber.error = 2, "ffmpeg was not found"
    manifest = read(acquire(
        URL, tmp_path / "raw", [], transcription=options(transcriber, when="always"),
    ))
    assert manifest["status"] == "failure"
    assert manifest["error"].startswith("speech recognition failed: ")
    assert youtube.caption_downloads == 0


def test_disabled_transcription_uses_captions_whatever_when_says(
    tmp_path, youtube, transcriber,
):
    youtube.info["automatic_captions"] = deepcopy(CAPTION_TRACKS)
    manifest = read(acquire(URL, tmp_path / "raw", [], transcription=options(
        transcriber, enabled=False, when="always",
    )))
    assert manifest["status"] == "success" and manifest["schema_version"] == "1.0"
    assert youtube.caption_downloads == 1
    assert youtube.audio_calls == [] and transcriber.calls == []


def test_caption_and_speech_recognition_captures_alternate(tmp_path, youtube, transcriber):
    youtube.info["automatic_captions"] = deepcopy(CAPTION_TRACKS)
    raw = tmp_path / "raw"
    captions = acquire(URL, raw, [], transcription=options(transcriber))
    always = options(transcriber, when="always")
    transcribed = acquire(URL, raw, [], transcription=always)
    assert transcribed != captions
    assert read(transcribed)["caption"]["kind"] == "transcribed"
    # The same request again reuses the newest capture without new audio.
    assert acquire(URL, raw, [], transcription=always) == transcribed
    # Captions again make a new capture; speech recognition after that reuses the
    # earlier recognized text instead of downloading the audio again.
    again = acquire(URL, raw, [], transcription=options(transcriber))
    assert again not in (captions, transcribed)
    assert read(again)["caption"]["kind"] == "automatic"
    back = acquire(URL, raw, [], transcription=always)
    assert back not in (captions, transcribed, again)
    assert read(back)["artifacts"]["captions"] == read(transcribed)["artifacts"]["captions"]
    assert len(youtube.audio_calls) == 1 and youtube.caption_downloads == 2


def test_jsonl_is_converted_to_json3_with_speaker_labels():
    data = "\n".join([
        json.dumps({"start": 1.25, "end": 2.0, "text": "  おはよう  ございます "}),
        json.dumps({"start": 2.0, "end": 2.5, "text": " "}),
        json.dumps({"start": 2.5, "end": 4.0, "text": "はい", "speaker": "2"}),
        "",
    ]).encode("utf-8")
    assert json.loads(jsonl_to_json3(data)) == {"events": [
        {"tStartMs": 1250, "dDurationMs": 750, "segs": [{"utf8": "おはよう ございます"}]},
        {"tStartMs": 2500, "dDurationMs": 1500, "segs": [{"utf8": "Speaker 2: はい"}]},
    ]}
    with pytest.raises(TranscriptionError, match="no text"):
        jsonl_to_json3(b'{"start": 0, "end": 1, "text": ""}\n')
    with pytest.raises(TranscriptionError, match="cannot read"):
        jsonl_to_json3(b'{"start": "x", "end": 1, "text": "a"}\n')


def test_download_audio_reuses_a_verified_earlier_download(tmp_path, monkeypatch):
    directory = tmp_path / "work"
    downloads = []

    class Downloader:
        @staticmethod
        def sanitize_info(info, remove_private_keys=False):
            assert remove_private_keys is True
            return {key: value for key, value in info.items() if key != "requested_formats"}

        def __init__(self, options):
            assert options["format"] == "bestaudio[ext=m4a]/bestaudio"
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def process_ie_result(self, info, download):
            assert download is True and "requested_formats" not in info
            downloads.append(info["id"])
            path = Path(self.options["outtmpl"]["default"].replace("%(ext)s", "m4a"))
            path.write_bytes(b"audio bytes")
            return {"format_id": "140", "requested_downloads": [{"filepath": str(path)}]}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Downloader)
    info = {"id": "TESTVID0001", "requested_formats": [{}]}
    path, audio = download_audio(info, directory)
    assert path == directory / "audio.m4a"
    assert (audio.format_id, audio.ext, audio.bytes) == ("140", "m4a", 11)
    assert download_audio(info, directory) == (path, audio)
    assert downloads == ["TESTVID0001"]
    path.write_bytes(b"truncated")
    download_audio(info, directory)
    assert downloads == ["TESTVID0001", "TESTVID0001"]


def test_segment_breaks_keep_measured_timestamps_and_decimals():
    long_text = "あ" * 60
    segments = [
        TranscriptSegment(start_ms=index * 5000, end_ms=index * 5000 + 5000, text=long_text)
        for index in range(4)
    ] + [
        TranscriptSegment(start_ms=20000, end_ms=21000, text="金利は4."),
        TranscriptSegment(start_ms=21000, end_ms=22000, text="91%です"),
    ]
    starts = {segment.start_ms for segment in segments}
    grouped = group_segments(segments, segment_breaks=True)
    assert all(paragraph.start_ms in starts for paragraph in grouped)
    assert "金利は4.91%です" in "".join(paragraph.text for paragraph in grouped)
    # Without segment breaks, unpunctuated text is split at estimated times.
    assert any(paragraph.start_ms not in starts for paragraph in group_segments(segments))


def test_decimal_point_is_not_a_sentence_end_in_captions():
    segments = [
        TranscriptSegment(start_ms=0, end_ms=1000, text="下落は22."),
        TranscriptSegment(start_ms=1000, end_ms=2000, text="9%でした。次です。"),
    ]
    assert [item.text for item in group_segments(segments)] == ["下落は22.9%でした。次です。"]
    from youtube_note_pipeline.captions import _sentences

    assert [item.text for item in _sentences(segments)] == ["下落は22.9%でした。", "次です。"]


def test_source_transcript_source_must_match_the_manifest(tmp_path, youtube, transcriber):
    manifest_path = acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    source = build_source(manifest_path, tmp_path / "source").path
    text = source.read_text(encoding="utf-8")
    stripped = "".join(
        line for line in text.splitlines(keepends=True)
        if not line.startswith(("transcriptSource:", "transcriber:"))
    )
    source.write_text(stripped, encoding="utf-8")
    assert validate_source(source) == []
    assert "source transcriptSource does not match the manifest captions" in (
        validate_source_against_manifest(source, manifest_path)
    )
    reordered = text.replace(
        "transcriptSource: speech-recognition\n", "",
    ).replace("generator: youtube-note-pipeline\n",
              "generator: youtube-note-pipeline\ntranscriptSource: speech-recognition\n")
    source.write_text(reordered, encoding="utf-8")
    assert "source frontmatter fields are out of order" in validate_source(source)


def test_transcribed_manifest_needs_its_provenance(tmp_path, youtube, transcriber):
    manifest_path = acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    manifest = read(manifest_path)
    del manifest["transcription"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert "speech recognition captions and transcription provenance must agree" in (
        validate_manifest(manifest_path)
    )


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    user = tmp_path / "user.yaml"
    monkeypatch.setattr("youtube_note_pipeline.config.global_config_path", lambda: user)
    return tmp_path, user


def write_config(path, audio, version="2.2.0"):
    path.write_text(json.dumps({"schema_version": version, "audio_transcription": audio}),
                    encoding="utf-8")


def test_audio_transcription_settings_and_cli_overrides(isolated_config):
    from youtube_note_pipeline.config import resolve_config

    root, user = isolated_config
    config_dir = root / "conf"
    config_dir.mkdir()
    write_config(user, {
        "profile": "cloud/azure-ja", "executable": "bin/transcriber.exe",
        "config": "transcriber.yaml", "max_duration_seconds": 600,
    })
    resolved = resolve_config()
    audio = resolved.config.audio_transcription
    assert audio.enabled is False and audio.mode == "cloud"
    assert audio.executable == str(root / "bin" / "transcriber.exe")
    assert audio.config == str(root / "transcriber.yaml")
    assert resolved.config.allow_cloud_upload is False
    assert resolved.selection_sources["audio_transcription.enabled"] == "built-in defaults"

    enabled = resolve_config(overrides={"transcribe_audio": True, "allow_cloud_upload": True})
    assert enabled.config.audio_transcription.enabled is True
    assert enabled.config.allow_cloud_upload is True
    assert enabled.selection_sources["audio_transcription.enabled"] == "CLI options"
    assert enabled.selection_sources["allow_cloud_upload"] == "CLI options"
    write_config(user, {"enabled": True, "executable": "tkn-audio-transcriber"}, version="2.0.0")
    assert resolve_config().config.audio_transcription.executable == "tkn-audio-transcriber"
    disabled = resolve_config(overrides={"transcribe_audio": False})
    assert disabled.config.audio_transcription.enabled is False


def test_transcribe_always_and_profile_overrides(isolated_config):
    from youtube_note_pipeline.config import resolve_config

    _, user = isolated_config
    write_config(user, {"profile": "local/gpu-quality"})
    resolved = resolve_config()
    assert resolved.config.audio_transcription.when == "no_captions"
    resolved = resolve_config(overrides={
        "transcribe_audio_always": True, "transcription_profile": "cloud/japanese-meeting",
    })
    audio = resolved.config.audio_transcription
    assert (audio.enabled, audio.when, audio.profile, audio.mode) == (
        True, "always", "cloud/japanese-meeting", "cloud",
    )
    for key in ("enabled", "when", "profile"):
        assert resolved.selection_sources[f"audio_transcription.{key}"] == "CLI options"
    # A 2.1.x file may set when too, like audio_transcription in 2.0.x files.
    write_config(user, {"enabled": True, "when": "always"}, version="2.1.0")
    resolved = resolve_config(overrides={"transcription_profile": "local/cpu-fast"})
    audio = resolved.config.audio_transcription
    assert (audio.enabled, audio.when, audio.profile) == (True, "always", "local/cpu-fast")
    assert resolved.selection_sources["audio_transcription.when"] == str(user)
    assert resolved.selection_sources["audio_transcription.profile"] == "CLI options"
    # --no-transcribe-audio still turns speech recognition off for one run.
    disabled = resolve_config(overrides={"transcribe_audio": False})
    assert disabled.config.audio_transcription.enabled is False
    with pytest.raises(ValueError, match="invalid audio transcription override"):
        resolve_config(overrides={"transcription_profile": "gpu-quality"})
    # A profile for disabled speech recognition would be ignored without a word.
    with pytest.raises(ValueError, match="--transcription-profile needs speech recognition"):
        resolve_config(overrides={
            "transcribe_audio": False, "transcription_profile": "local/cpu-fast",
        })


def test_cli_profile_override_reaches_the_transcriber_after_approval(
    isolated_config, youtube, transcriber, capsys,
):
    from youtube_note_pipeline import cli

    _, user = isolated_config
    write_config(user, {
        "profile": "local/gpu-quality", "executable": str(transcriber.executable),
    })
    youtube.info["automatic_captions"] = deepcopy(CAPTION_TRACKS)
    command = [
        "acquire", URL, "--transcribe-audio-always",
        "--transcription-profile", "cloud/azure-ja", "--json", "--quiet",
    ]
    assert cli.main(command) == 1
    (stage,) = json.loads(capsys.readouterr().out)["stages"]
    assert "--allow-cloud-upload" in stage["details"]["error"]
    # Neither the audio nor, as a fallback, the captions were downloaded.
    assert youtube.caption_downloads == 0
    assert youtube.audio_calls == [] and transcriber.calls == []

    assert cli.main([*command, "--allow-cloud-upload"]) == 0
    (stage,) = json.loads(capsys.readouterr().out)["stages"]
    assert stage["details"]["transcription"]["profile"] == "cloud/azure-ja"
    assert youtube.caption_downloads == 0 and len(youtube.audio_calls) == 1
    assert transcriber.calls
    for call in transcriber.calls:
        assert call.arguments[call.arguments.index("--profile") + 1] == "cloud/azure-ja"
    assert "--allow-cloud-upload" in transcriber.calls[-1].arguments

    # Without speech recognition the profile would be ignored, so the run stops.
    assert cli.main([
        "acquire", URL, "--transcription-profile", "cloud/azure-ja", "--json", "--quiet",
    ]) != 0
    captured = capsys.readouterr()
    assert "--transcription-profile needs speech recognition" in captured.out + captured.err
    assert youtube.caption_downloads == 0


@pytest.mark.parametrize("audio", [
    {"profile": "gpu-quality"},
    {"profile": "remote/x"},
    {"max_duration_seconds": 0},
    {"allow_cloud_upload": True},
    {"when": "sometimes"},
])
def test_invalid_audio_transcription_settings_are_rejected(isolated_config, audio):
    from youtube_note_pipeline.config import resolve_config

    _, user = isolated_config
    write_config(user, audio)
    with pytest.raises(ValueError, match="audio_transcription"):
        resolve_config()


def test_dry_run_plans_speech_recognition_without_side_effects(
    isolated_config, monkeypatch, capsys,
):
    from unittest.mock import Mock

    from youtube_note_pipeline import cli

    root, user = isolated_config
    write_config(user, {"profile": "cloud/azure-ja", "executable": str(root / "missing.exe")})
    monkeypatch.setattr(audio_transcription.subprocess, "run", Mock(side_effect=AssertionError))
    monkeypatch.setattr(yt_dlp, "YoutubeDL", Mock(side_effect=AssertionError))
    assert cli.main([
        "ingest", URL, "--dry-run", "--transcribe-audio", "--allow-cloud-upload",
        "--json", "--quiet",
    ]) == 0
    plan = json.loads(capsys.readouterr().out)["details"]["audio_transcription"]
    assert plan == {
        "enabled": True, "when": "no_captions",
        "condition": "only when the video has no allowed caption track",
        "profile": "cloud/azure-ja", "mode": "cloud", "language": None,
        "max_duration_seconds": 7200, "cloud_upload_approval_required": True,
        "cloud_upload_approved": True, "executable": None, "executable_found": False,
    }
    assert cli.main([
        "ingest", URL, "--dry-run", "--transcribe-audio-always",
        "--transcription-profile", "local/gpu-quality", "--json", "--quiet",
    ]) == 0
    plan = json.loads(capsys.readouterr().out)["details"]["audio_transcription"]
    assert (plan["enabled"], plan["when"], plan["profile"], plan["mode"]) == (
        True, "always", "local/gpu-quality", "local",
    )
    assert plan["condition"] == "always, even when the video has captions"
    assert plan["cloud_upload_approval_required"] is False
    assert not (root / "home").exists()
    assert cli.main(["acquire", URL, "--dry-run", "--json", "--quiet"]) == 0
    assert json.loads(capsys.readouterr().out)["details"]["audio_transcription"]["enabled"] is False


def test_transcription_switches_are_exclusive_and_only_on_acquiring_commands():
    from youtube_note_pipeline.cli import build_parser

    parser = build_parser()
    assert parser.parse_args(["ingest", URL]).transcribe_audio is None
    assert parser.parse_args(["acquire", URL, "--no-transcribe-audio"]).transcribe_audio is False
    with pytest.raises(SystemExit):
        parser.parse_args(["ingest", URL, "--transcribe-audio", "--no-transcribe-audio"])
    with pytest.raises(SystemExit):
        parser.parse_args(["build-source", "manifest.json", "--transcribe-audio"])
    args = parser.parse_args([
        "acquire", URL, "--transcribe-audio-always", "--transcription-profile", "cloud/azure-ja",
    ])
    assert args.transcribe_audio_always is True and args.transcribe_audio is None
    assert args.transcription_profile == "cloud/azure-ja"
    for other in ("--transcribe-audio", "--no-transcribe-audio"):
        with pytest.raises(SystemExit):
            parser.parse_args(["ingest", URL, "--transcribe-audio-always", other])
    for option in (["--transcribe-audio-always"], ["--transcription-profile", "local/x"]):
        with pytest.raises(SystemExit):
            parser.parse_args(["build-source", "manifest.json", *option])


def test_local_language_is_a_whisper_code_and_reuse_matches_the_request(
    tmp_path, youtube, transcriber,
):
    youtube.info["language"] = "en-US"
    manifest = read(acquire(URL, tmp_path / "raw", [], transcription=options(transcriber)))
    real = transcriber.calls[-1].arguments
    assert real[real.index("--language") + 1] == "en"
    assert manifest["transcription"]["requested_language"] == "en"

    # Without any language the profile decides; the request (None) still finds the capture.
    youtube.info["language"] = None
    first = acquire(URL, tmp_path / "other", [], transcription=options(transcriber))
    assert "--language" not in transcriber.calls[-1].arguments
    assert read(first)["transcription"]["language"] == "ja"
    calls = len(transcriber.calls)
    assert acquire(URL, tmp_path / "other", [], transcription=options(transcriber)) == first
    assert len(transcriber.calls) == calls


def test_completed_transcriber_result_is_reused_after_an_interruption(
    tmp_path, youtube, transcriber,
):
    transcriber.unchanged = True
    manifest = read(acquire(URL, tmp_path / "raw", [], transcription=options(transcriber)))
    assert manifest["status"] == "success"
    assert len(transcriber.calls) == 1
    assert "--dry-run" in transcriber.calls[0].arguments


def test_refresh_discards_audio_left_by_a_failed_run(tmp_path, youtube, transcriber):
    transcriber.returncode, transcriber.error = 2, "failed"
    acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    stale = tmp_path / "cache" / "audio" / "TESTVID0001" / "stale.part"
    stale.write_bytes(b"x")
    acquire(URL, tmp_path / "raw", [], refresh=True, transcription=options(transcriber))
    assert not stale.exists()
    assert len(youtube.audio_calls) == 2


def test_speech_recognition_is_checked_against_the_audio_length(
    tmp_path, youtube, transcriber,
):
    # Long silence or music after the last speech is not missing captions.
    youtube.info["duration"] = 400.0
    transcriber.audio_duration = 400.0
    manifest_path = acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    source = build_source(manifest_path, tmp_path / "source")
    assert validate_source_against_manifest(source.path, manifest_path) == []

    # A truncated audio download is a failure, and its files are not reused.
    transcriber.audio_duration = 100.0
    short = read(acquire(
        URL, tmp_path / "raw", [], refresh=True, transcription=options(transcriber),
    ))
    assert short["status"] == "failure"
    assert "transcribed audio ends too far before video end (gap=300.0s)" in short["error"]
    assert not (tmp_path / "cache" / "audio" / "TESTVID0001").exists()

    manifest = read(manifest_path)
    manifest["transcription"]["audio_duration_seconds"] = 100.0
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert "transcribed audio ends too far before video end (gap=300.0s)" in (
        validate_manifest(manifest_path)
    )


def test_source_transcriber_must_match_the_capture(tmp_path, youtube, transcriber):
    manifest_path = acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    source = build_source(manifest_path, tmp_path / "source").path
    text = source.read_text(encoding="utf-8").replace("local/gpu-quality", "local/cpu-fast")
    source.write_text(text, encoding="utf-8")
    assert "source transcriber does not match the manifest transcription" in (
        validate_source_against_manifest(source, manifest_path)
    )


def test_overlapping_recognized_segments_keep_timestamps_in_order():
    segments = [
        TranscriptSegment(start_ms=0, end_ms=30000, text="い" * 300),
        TranscriptSegment(start_ms=20000, end_ms=25000, text="次の発言"),
    ]
    starts = [item.start_ms for item in group_segments(segments, segment_breaks=True)]
    assert starts == sorted(starts)
    assert max(starts) == 20000


def test_changed_profile_settings_are_not_hidden_by_an_old_capture(
    tmp_path, youtube, transcriber,
):
    cloud = options(transcriber, profile="cloud/azure-ja")
    first = acquire(URL, tmp_path / "raw", [], transcription=cloud, allow_cloud_upload=True)
    assert acquire(URL, tmp_path / "raw", [], transcription=cloud) == first
    assert len(transcriber.calls) == 2  # Reused without upload approval or recognition.

    transcriber.locale = "en-US"
    changed = acquire(URL, tmp_path / "raw", [], transcription=cloud, allow_cloud_upload=True)
    assert changed != first
    assert read(changed)["transcription"]["recognition_settings"]["azure_speech_locale"] == (
        "en-US"
    )
    assert len(transcriber.calls) == 4


def test_unknown_profile_is_reported_before_download(tmp_path, youtube, transcriber):
    transcriber.config_error = "unknown profile local/gpu-quality"
    manifest = read(acquire(URL, tmp_path / "raw", [], transcription=options(transcriber)))
    assert manifest["error"] == (
        "speech recognition failed: tkn-audio-transcriber exited with 2: "
        "unknown profile local/gpu-quality"
    )
    assert youtube.audio_calls == [] and transcriber.calls == []
    assert transcriber.config_calls[0].cwd == tmp_path / "cache" / "audio" / "TESTVID0001"


def test_decimal_point_needs_segments_without_a_pause():
    segments = [
        TranscriptSegment(start_ms=0, end_ms=2000, text="Set the dial to 2."),
        TranscriptSegment(start_ms=120000, end_ms=122000, text="3 more adjustments."),
    ]
    assert [item.text for item in group_segments(segments)] == [
        "Set the dial to 2.", "3 more adjustments.",
    ]
    assert [item.start_ms for item in group_segments(segments)] == [0, 120000]


def test_downloaded_audio_track_language_wins_over_the_metadata(
    tmp_path, youtube, transcriber,
):
    # Metadata can describe a dubbed track; the downloaded original is Japanese.
    youtube.info["language"] = "en"
    youtube.audio_language = "ja"
    first = acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    real = transcriber.calls[-1].arguments
    assert real[real.index("--language") + 1] == "ja"
    assert read(first)["transcription"]["requested_language"] == "ja"
    # The same track's language finds the capture again.
    assert acquire(URL, tmp_path / "raw", [], transcription=options(transcriber)) == first
    assert len(transcriber.calls) == 2


def test_edited_video_length_is_transcribed_again(tmp_path, youtube, transcriber):
    first = acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    youtube.info["duration"] = 8.0
    transcriber.audio_duration = 8.0
    edited = acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    assert edited != first
    assert read(edited)["transcription"]["audio_duration_seconds"] == 8.0
    assert len(youtube.audio_calls) == 2


def test_another_azure_resource_is_not_hidden_by_an_old_capture(
    tmp_path, youtube, transcriber,
):
    cloud = options(transcriber, profile="cloud/azure-ja")
    acquire(URL, tmp_path / "raw", [], transcription=cloud, allow_cloud_upload=True)
    transcriber.endpoint = "https://other.cognitiveservices.azure.com/"
    acquire(URL, tmp_path / "raw", [], transcription=cloud, allow_cloud_upload=True)
    assert len(transcriber.calls) == 4


def test_refresh_keeps_resumable_audio_until_the_run_can_proceed(
    tmp_path, youtube, transcriber,
):
    cloud = options(transcriber, profile="cloud/azure-ja")
    transcriber.returncode, transcriber.error = 2, "failed"
    acquire(URL, tmp_path / "raw", [], transcription=cloud, allow_cloud_upload=True)
    audio = tmp_path / "cache" / "audio" / "TESTVID0001" / "audio.m4a"
    assert audio.is_file()
    transcriber.returncode = 0
    manifest = read(acquire(URL, tmp_path / "raw", [], refresh=True, transcription=cloud))
    assert "--allow-cloud-upload" in manifest["error"]
    assert audio.is_file()


def test_refresh_stops_when_old_audio_cannot_be_removed(
    tmp_path, youtube, transcriber, monkeypatch,
):
    transcriber.returncode, transcriber.error = 2, "failed"
    acquire(URL, tmp_path / "raw", [], transcription=options(transcriber))
    transcriber.returncode = 0

    def locked(path, *args, **kwargs):
        raise PermissionError("in use")

    monkeypatch.setattr("youtube_note_pipeline.raw.shutil.rmtree", locked)
    manifest = read(acquire(URL, tmp_path / "raw", [], refresh=True,
                            transcription=options(transcriber)))
    assert manifest["status"] == "failure"
    assert "cannot remove the audio work folder" in manifest["error"]
    assert len(youtube.audio_calls) == 1


def test_sentences_joined_into_a_paragraph_keep_a_space_after_a_period():
    segments = [
        TranscriptSegment(start_ms=0, end_ms=2000, text="Set the dial to 2."),
        TranscriptSegment(start_ms=7000, end_ms=9000, text="3 more adjustments."),
        TranscriptSegment(start_ms=9000, end_ms=10000, text="次です。"),
        TranscriptSegment(start_ms=10000, end_ms=11000, text="続きです。"),
    ]
    for breaks in (False, True):
        assert [item.text for item in group_segments(segments, segment_breaks=breaks)] == [
            "Set the dial to 2. 3 more adjustments.次です。続きです。",
        ]
