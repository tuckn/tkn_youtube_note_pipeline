import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yt_dlp
from yt_dlp.utils import DownloadError

from youtube_note_pipeline.config import PipelineConfig
from youtube_note_pipeline.inventory import build_inventory
from youtube_note_pipeline.pipeline import run_acquire
from youtube_note_pipeline.raw import acquire, import_raw

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://www.youtube.com/watch?v=TESTVID0001"


@pytest.fixture
def downloader(monkeypatch):
    info = json.loads((FIXTURES / "metadata.info.json").read_text(encoding="utf-8"))
    info["http_headers"] = {"User-Agent": "extractor-agent", "Referer": URL}
    info["subtitles"] = {}
    info["automatic_captions"] = {
        "ja": [{"ext": "json3", "url": "https://example.com/captions", "impersonate": True}]
    }
    info["language"] = "ja"

    class Downloader:
        active = False
        metadata_error = None
        download_error = None
        success = True
        body = (FIXTURES / "captions.ja.json3").read_bytes()

        def __init__(self):
            self.info = info
            self.calls = []

        def __enter__(self):
            self.active = True
            return self

        def __exit__(self, *args):
            self.active = False

        def extract_info(self, url, download):
            assert url == URL
            assert download is False
            if self.metadata_error:
                raise self.metadata_error
            return deepcopy(self.info)

        def sanitize_info(self, extracted):
            return extracted

        def dl(self, filename, info, subtitle):
            assert self.active, "caption download must use the open extraction session"
            assert subtitle is True
            self.calls.append((Path(filename), deepcopy(info)))
            if self.download_error:
                raise self.download_error
            Path(filename).write_bytes(self.body)
            return self.success, True

    monkeypatch.setattr(
        "youtube_note_pipeline.raw.resolve_thumbnail_url",
        lambda video_id: f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg",
    )
    instance = Downloader()
    monkeypatch.setattr(yt_dlp, "YoutubeDL", lambda options: instance)
    return instance


@pytest.mark.parametrize("track_headers", [None, {"User-Agent": "track-agent"}])
def test_acquire_keeps_session_and_caption_download_options(tmp_path, downloader, track_headers):
    track = downloader.info["automatic_captions"]["ja"][0]
    if track_headers is not None:
        track["http_headers"] = track_headers
    original = deepcopy(downloader.info)

    manifest_path = acquire(URL, tmp_path, [])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "success"
    assert manifest["caption"]["language"] == "ja"
    assert (manifest_path.parent / "captions.ja.json3").read_bytes() == downloader.body
    assert downloader.info == original
    assert len(downloader.calls) == 1
    temporary, requested = downloader.calls[0]
    assert requested["impersonate"] is True
    assert requested["http_headers"] == (track_headers or original["http_headers"])
    assert not temporary.parent.exists()
    assert not downloader.active


def test_acquire_downloads_original_instead_of_translated_caption(tmp_path, downloader):
    original = downloader.info["automatic_captions"]["ja"][0]
    original["url"] = "https://example.com/captions?lang=ja"
    translated = {**original, "url": "https://example.com/captions?lang=en-US&tlang=ja"}
    downloader.info["automatic_captions"]["ja"].insert(0, translated)
    manifest_path = acquire(URL, tmp_path, [])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "success"
    assert len(downloader.calls) == 1
    assert downloader.calls[0][1]["url"] == original["url"]


def test_acquire_uses_original_marker_when_metadata_language_differs(tmp_path, downloader):
    original = downloader.info["automatic_captions"]["ja"][0]
    original["url"] = "https://example.com/captions?lang=ja"
    translated = {**original, "url": "https://example.com/captions?lang=ja&tlang=en"}
    downloader.info["language"] = "en-US"
    downloader.info["automatic_captions"] = {"en": [translated], "ja-orig": [original]}
    manifest_path = acquire(URL, tmp_path, [])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "success"
    assert manifest["caption"]["language"] == "ja-orig"
    assert manifest["video"]["original_language"] == "en-US"
    assert len(downloader.calls) == 1
    assert downloader.calls[0][1]["url"] == original["url"]


def test_caption_429_preserves_metadata_without_retries(tmp_path, downloader):
    downloader.download_error = DownloadError("HTTP Error 429: Too Many Requests")
    manifest_path = acquire(URL, tmp_path, [])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "failure"
    assert manifest["video"]["title"] == downloader.info["title"]
    assert manifest["caption"]["language"] == "ja"
    assert set(manifest["artifacts"]) == {"metadata"}
    metadata = json.loads((manifest_path.parent / "metadata.info.json").read_text(encoding="utf-8"))
    assert metadata == downloader.info
    assert "captions acquisition failed" in manifest["error"]
    assert "429" in manifest["error"]
    assert "Wait before retrying" in manifest["error"]
    assert "--force does not remove this limit" in manifest["error"]
    assert len(downloader.calls) == 1
    assert not downloader.calls[0][0].parent.exists()
    assert not downloader.active


@pytest.mark.parametrize("failure", ["metadata", "wrong_video", "missing_date"])
def test_metadata_failure_does_not_download_captions(tmp_path, downloader, failure):
    if failure == "metadata":
        downloader.metadata_error = DownloadError("HTTP Error 429: Too Many Requests")
    elif failure == "wrong_video":
        downloader.info["id"] = "OTHERID0001"
    else:
        downloader.info.pop("upload_date", None)
        downloader.info.pop("release_timestamp", None)
    manifest_path = acquire(URL, tmp_path, [])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "failure"
    assert manifest["video"]["video_id"] == "TESTVID0001"
    assert manifest["caption"] is None
    assert "metadata acquisition failed" in manifest["error"]
    assert not downloader.calls


@pytest.mark.parametrize("failure", ["invalid_json", "empty_segments", "download_failed"])
def test_bad_caption_is_not_saved_as_success(tmp_path, downloader, failure):
    if failure == "download_failed":
        downloader.success = False
    else:
        downloader.body = (
            b"<html>blocked</html>" if failure == "invalid_json" else b'{"events": []}'
        )
    manifest_path = acquire(URL, tmp_path, [])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "failure"
    assert set(manifest["artifacts"]) == {"metadata"}
    assert not (manifest_path.parent / "captions.ja.json3").exists()
    assert not downloader.calls[0][0].parent.exists()


def test_no_allowed_caption_does_not_download(tmp_path, downloader):
    downloader.info["automatic_captions"] = {}
    manifest_path = acquire(URL, tmp_path, [])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["status"] == "failure"
    assert manifest["error"].startswith("No allowed complete caption track was available")
    assert "--transcribe-audio" in manifest["error"]
    assert manifest["video"]["title"] == downloader.info["title"]
    assert not downloader.calls



def test_thumbnail_fallback_creates_new_capture_without_changing_raw(
    tmp_path, downloader, monkeypatch,
):
    first = acquire(URL, tmp_path, [])
    before = {path.name: path.read_bytes() for path in first.parent.iterdir()}
    monkeypatch.setattr(
        "youtube_note_pipeline.raw.resolve_thumbnail_url",
        lambda video_id: f"https://i.ytimg.com/vi/{video_id}/sddefault.jpg",
    )
    second = acquire(URL, tmp_path, [])
    assert first != second
    manifest = json.loads(second.read_text(encoding="utf-8"))
    assert manifest["video"]["thumbnail"].endswith("/sddefault.jpg")
    assert before == {path.name: path.read_bytes() for path in first.parent.iterdir()}
    assert (first.parent / "metadata.info.json").read_bytes() == (
        second.parent / "metadata.info.json"
    ).read_bytes()
    assert (first.parent / "captions.ja.json3").read_bytes() == (
        second.parent / "captions.ja.json3"
    ).read_bytes()
    assert acquire(URL, tmp_path, []) == second


def extract_again(info, run):
    """Change what yt-dlp reports differently each time for the same unchanged video."""
    info.update(
        epoch=1_780_000_000 + run,
        _version={"version": f"2026.0{run}.01", "release_git_head": f"{run:040x}"},
        view_count=1000 + run, like_count=10 + run, comment_count=run,
        channel_follower_count=100 + run,
        formats=[{
            "format_id": f"{run}40", "url": f"https://rr{run}.example.com/videoplayback?expire={run}",
            "available_at": 1_780_000_000 + run, "http_headers": {"User-Agent": f"agent-{run}"},
        }],
        format_id=f"{run}40", format_note=f"client {run}", vbr=100.5 + run,
        # A single DASH format chosen as the best one is merged into the top level.
        fragment_base_url=f"https://rr{run}.example.com/videoplayback/expire/{run}/",
        fragments=[{"url": f"https://rr{run}.example.com/sq/0", "duration": 5.0}],
        thumbnail=f"https://i.ytimg.com/vi_webp/{info['id']}/maxresdefault.webp?run={run}",
        thumbnails=[{"id": "0", "url": f"https://i.ytimg.com/vi/{info['id']}/hq.jpg?sqp={run}"}],
    )
    # yt-dlp adds some format flags only when the chosen format has them.
    info["__working"] = bool(run % 2)
    info.pop("is_dash_periods", None)
    if run % 2:
        info["is_dash_periods"] = True
    for tracks in (*info["subtitles"].values(), *info["automatic_captions"].values()):
        for track in tracks:
            base, _, query = track["url"].partition("?")
            kept = [part for part in query.split("&") if part and not part.startswith("ei=")]
            track["url"] = base + "?" + "&".join([*kept, f"ei=run{run}"])
            track["__yt_dlp_client"] = f"client-{run}"


def captures(raw_root):
    return sorted(path.parent.name for path in raw_root.glob("*/*/manifest.json"))


def test_reacquiring_an_unchanged_video_reuses_the_capture(tmp_path, downloader):
    config = PipelineConfig(**{name: tmp_path / name for name in (
        "raw_root", "source_root", "summary_root", "reports_root",
    )})
    extract_again(downloader.info, 1)
    first = run_acquire(URL, config)
    assert first.status == "created"
    saved = (first.path.parent / "metadata.info.json").read_bytes()

    extract_again(downloader.info, 2)
    second = run_acquire(URL, config)
    assert second.status == "unchanged"
    assert second.path == first.path
    assert len(captures(config.raw_root)) == 1
    # The kept metadata stays as first extracted, volatile fields included.
    assert (first.path.parent / "metadata.info.json").read_bytes() == saved
    assert json.loads(saved)["epoch"] == 1_780_000_001
    assert run_acquire(URL, config, refresh=True).status == "created"


@pytest.mark.parametrize("change", ["description", "chapters", "caption_track", "caption_text"])
def test_changed_video_or_caption_makes_a_new_capture(tmp_path, downloader, change):
    first = acquire(URL, tmp_path, [])
    extract_again(downloader.info, 2)
    if change == "description":
        downloader.info["description"] += " Corrected."
    elif change == "chapters":
        downloader.info["chapters"] = [{"start_time": 0.0, "end_time": 12.0, "title": "Intro"}]
    elif change == "caption_track":
        # The same caption text, selected from another track.
        downloader.info["automatic_captions"] = {
            "ja-orig": downloader.info["automatic_captions"].pop("ja"),
        }
    else:
        events = json.loads(downloader.body)
        events["events"][0]["segs"][0]["utf8"] += "!"
        downloader.body = json.dumps(events).encode("utf-8")
    second = acquire(URL, tmp_path, [])
    assert second != first
    assert len(captures(tmp_path)) == 2
    assert acquire(URL, tmp_path, []) == second
    if change == "caption_track":
        before, after = (json.loads(path.read_text(encoding="utf-8")) for path in (first, second))
        assert before["artifacts"]["captions"]["sha256"] == after["artifacts"]["captions"]["sha256"]
        assert (before["caption"]["language"], after["caption"]["language"]) == ("ja", "ja-orig")


def test_video_changed_back_is_compared_with_the_newest_capture(tmp_path, downloader):
    original = downloader.info["title"]
    first = acquire(URL, tmp_path, [])
    downloader.info["title"] = "Renamed"
    renamed = acquire(URL, tmp_path, [])
    downloader.info["title"] = original
    extract_again(downloader.info, 3)
    restored = acquire(URL, tmp_path, [])
    # An older capture with the same content would hide the change from list.
    assert restored not in (first, renamed)
    assert len(captures(tmp_path)) == 3


@pytest.mark.parametrize(
    "damage", ["changed", "not_json3", "unreadable", "metadata_nested_too_deeply"],
)
def test_damaged_capture_is_not_reused(tmp_path, downloader, damage):
    first = acquire(URL, tmp_path, [])
    captions = first.parent / "captions.ja.json3"
    if damage == "changed":
        captions.write_bytes(b'{"events": []}')
    elif damage == "not_json3":
        captions.write_bytes(b"[]")
    elif damage == "metadata_nested_too_deeply":
        (first.parent / "metadata.info.json").write_text("[" * 100_000 + "]" * 100_000)
    else:
        captions.unlink()
        captions.mkdir()
    extract_again(downloader.info, 2)
    second = acquire(URL, tmp_path, [])
    assert second != first
    assert json.loads(second.read_text(encoding="utf-8"))["status"] == "success"
    assert (second.parent / "captions.ja.json3").read_bytes() == downloader.body


def test_captures_written_in_one_clock_tick_keep_their_order(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 23, 12, 0, tzinfo=UTC)

    monkeypatch.setattr("youtube_note_pipeline.raw.datetime", Clock)
    metadata = tmp_path / "input" / "metadata.info.json"
    metadata.parent.mkdir()
    info = json.loads((FIXTURES / "metadata.info.json").read_text(encoding="utf-8"))
    raw = tmp_path / "raw"
    metadata.write_text(json.dumps(info), encoding="utf-8")
    first = import_raw(metadata, FIXTURES / "captions.ja.json3", raw)
    metadata.write_text(json.dumps({**info, "title": "Renamed"}), encoding="utf-8")
    second = import_raw(metadata, FIXTURES / "captions.ja.json3", raw)
    assert (first.parent.name, second.parent.name) == ("20261123T120000Z", "20261123T120000Z-1")
    assert import_raw(metadata, FIXTURES / "captions.ja.json3", raw) == second
    inventory = build_inventory(raw, tmp_path / "source", tmp_path / "summary")
    assert inventory["items"][0]["capture"]["manifest_path"] == str(second)


def test_import_compares_the_whole_metadata_file(tmp_path):
    metadata = tmp_path / "input" / "metadata.info.json"
    metadata.parent.mkdir()
    info = json.loads((FIXTURES / "metadata.info.json").read_text(encoding="utf-8"))
    metadata.write_text(json.dumps(info), encoding="utf-8")
    raw = tmp_path / "raw"
    first = import_raw(metadata, FIXTURES / "captions.ja.json3", raw)
    assert import_raw(metadata, FIXTURES / "captions.ja.json3", raw) == first
    # An imported file is the user's own record: a field yt-dlp changes on every
    # extraction still makes a new capture here.
    metadata.write_text(json.dumps({**info, "view_count": 5}), encoding="utf-8")
    assert import_raw(metadata, FIXTURES / "captions.ja.json3", raw) != first
