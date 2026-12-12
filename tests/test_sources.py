"""Selecting one source: its folders and generation profile for a command."""

import json
from pathlib import Path

import pytest

from youtube_note_pipeline.cli import main
from youtube_note_pipeline.config import resolve_config


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(
        "youtube_note_pipeline.config.global_config_path", lambda: tmp_path / "user.yaml",
    )
    return tmp_path / "home" / ".tkn" / "youtube_note_pipeline"


def write(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": "2.0.0", **data}), encoding="utf-8")
    return path


def folders(name: str) -> dict:
    return {
        "raw": {"dir": f"{name}-raw"},
        "source_notes": {"dir": f"{name}-source"},
        "summary_notes": {"dir": f"{name}-summary"},
    }


def test_without_sources_the_application_folders_are_used(home):
    resolved = resolve_config()
    config = resolved.config
    assert config.source == "default"
    assert config.raw_root == home / "data" / "raw"
    assert config.source_root == home / "data" / "source"
    assert config.summary_root == home / "data" / "summary"
    assert config.reports_root == home / "state" / "reports"
    assert resolved.selection_sources["source"] == "built-in defaults (no sources defined)"
    assert resolve_config(overrides={"source": "default"}).config.source == "default"
    with pytest.raises(ValueError, match="source 'other' is not defined"):
        resolve_config(overrides={"source": "other"})


def test_relative_folders_follow_the_config_file_and_absolute_ones_stay(home, tmp_path):
    absolute = tmp_path / "linked" / "notes"
    explicit = write(tmp_path / "configs" / "app.yaml", {
        "sources": {"youtube": {**folders("yt"), "summary_notes": {"dir": str(absolute)}}},
        "state_dir": "../state",
    })
    config = resolve_config(explicit_config=explicit).config
    assert config.source == "youtube"
    assert config.raw_root == tmp_path / "configs" / "yt-raw"
    assert config.source_root == tmp_path / "configs" / "yt-source"
    assert config.summary_root == absolute
    assert config.reports_root == tmp_path / "state" / "reports"


def test_state_dir_option_follows_the_current_folder(home, tmp_path):
    write(tmp_path / "user.yaml", {"state_dir": "configured-state"})
    assert resolve_config().config.reports_root == tmp_path / "configured-state" / "reports"
    resolved = resolve_config(overrides={"state_dir": Path("run-state")})
    assert resolved.config.reports_root == tmp_path / "run-state" / "reports"
    assert resolved.selection_sources["state_dir"] == "CLI options"


def test_unset_folders_of_a_source_use_the_application_folders(home, tmp_path):
    write(tmp_path / "user.yaml", {"sources": {"youtube": {"summary_notes": {"dir": "vault"}}}})
    config = resolve_config().config
    assert config.raw_root == home / "data" / "raw"
    assert config.source_root == home / "data" / "source"
    assert config.summary_root == tmp_path / "vault"


def test_cwd_config_changes_one_folder_of_a_user_source(home, tmp_path):
    write(tmp_path / "user.yaml", {"sources": {"youtube": folders("user")}})
    cwd_config = write(tmp_path / ".tkn" / "youtube_note_pipeline" / "config.yaml", {
        "sources": {"youtube": {"summary_notes": {"dir": "cwd-summary"}}},
    })
    resolved = resolve_config()
    assert resolved.config.raw_root == tmp_path / "user-raw"
    assert resolved.config.summary_root == cwd_config.parent / "cwd-summary"
    origins = resolved.winning_sources
    assert origins["sources.youtube.raw.dir"] == str(tmp_path / "user.yaml")
    assert origins["sources.youtube.summary_notes.dir"] == str(cwd_config)


def test_several_sources_need_a_choice(home, tmp_path):
    user = write(tmp_path / "user.yaml", {"sources": {"a": folders("a"), "b": folders("b")}})
    with pytest.raises(ValueError, match=r"several sources.*--source.*default_source.*a, b"):
        resolve_config()
    assert resolve_config(overrides={"source": "b"}).config.raw_root == tmp_path / "b-raw"
    write(user, {"default_source": "a", "sources": {"a": folders("a"), "b": folders("b")}})
    resolved = resolve_config()
    assert resolved.config.source == "a"
    assert resolved.selection_sources["source"] == str(user)
    assert resolve_config(overrides={"source": "b"}).config.source == "b"


def test_a_source_selects_its_generation_profile(home, tmp_path):
    write(tmp_path / "user.yaml", {
        "sources": {
            "ja": folders("ja"),
            "en": {**folders("en"), "generation": {"profile": "english"}},
        },
        "default_source": "en",
        "generation": {"profiles": {"english": {"prompt_profile": "default-en"}}},
    })
    config = resolve_config().config
    assert config.generation_profile == "english"
    assert config.prompt_profile == "default-en"
    assert config.genai_profile == "codex-gpt62sol"
    assert resolve_config(overrides={"source": "ja"}).config.prompt_profile == "default-ja"
    overridden = resolve_config(overrides={"profile": "default"}).config
    assert overridden.source == "en"
    assert overridden.prompt_profile == "default-ja"


@pytest.mark.parametrize("options", [[], ["--json"]])
def test_config_list_shows_settings_when_no_source_can_be_selected(
    home, tmp_path, capsys, options,
):
    write(tmp_path / "user.yaml", {"sources": {"a": folders("a"), "b": folders("b")}})
    assert main(["config", "list", *options]) == 0
    captured = capsys.readouterr()
    assert "[WARNING] No source is selected: several sources are defined" in captured.err
    if options:
        payload = json.loads(captured.out)
        assert set(payload["values"]["sources"]) == {"a", "b"}
        assert "selected" not in payload
        assert payload["selection_error"].startswith("several sources are defined")
    else:
        lines = captured.out.splitlines()
        assert f"values.sources.a.raw.dir={tmp_path / 'a-raw'}" in lines
    assert main(["config", "list", "--source", "b", "--json", "--quiet"]) == 0
    selected = json.loads(capsys.readouterr().out)["selected"]
    assert selected["source"] == "b"
    assert selected["raw_dir"] == str(tmp_path / "b-raw")
    assert selected["reports_dir"] == str(home / "state" / "reports")


def test_commands_other_than_config_list_need_a_source(home, tmp_path, capsys):
    write(tmp_path / "user.yaml", {"sources": {"a": folders("a"), "b": folders("b")}})
    assert main(["list", "--json", "--quiet"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert "several sources are defined" in result["error"]
    assert main(["list", "--source", "a", "--json", "--quiet"]) == 0
