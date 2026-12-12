"""Public configuration listing, provenance and read-only contract."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from youtube_note_pipeline.cli import build_parser, main
from youtube_note_pipeline.config import resolve_config
from youtube_note_pipeline.config_display import config_lines


def test_config_lines_keep_paths_copyable_and_escape_line_breaks() -> None:
    assert config_lines({
        "path": r"C:\Users\ExampleUser\profiles",
        "items": [{"active": True, "disabled": False, "unset": None}],
        "empty_list": [], "empty_mapping": {},
        "text": "日本語=message\r\n\t\x00\x0b\x85\u2028\u2029",
        "timeout": 60.5,
        "key\nwith\ttabs": [],
    }) == [
        r"path=C:\Users\ExampleUser\profiles",
        "items[0].active=true", "items[0].disabled=false", "items[0].unset=null",
        "empty_list=[]", "empty_mapping={}",
        r"text=日本語=message\r\n\t\u0000\u000b\u0085\u2028\u2029",
        "timeout=60.5",
        r"key\nwith\ttabs=[]",
    ]


def test_config_list_help_and_removed_show(capsys) -> None:
    parser = build_parser()
    with pytest.raises(SystemExit) as help_exit:
        parser.parse_args(["config", "list", "--help"])
    assert help_exit.value.code == 0
    help_text = capsys.readouterr().out
    assert "--json" in help_text and "key=value" in help_text
    assert "without writing files or invoking AI" in help_text
    with pytest.raises(SystemExit) as old_exit:
        parser.parse_args(["config", "show"])
    assert old_exit.value.code == 2


@pytest.mark.parametrize("options", [[], ["--json"]])
def test_config_list_output_and_read_only_defaults(tmp_path, monkeypatch, capsys, options):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "absent-user" / "config.yaml"
    monkeypatch.setattr("youtube_note_pipeline.config.global_config_path", lambda: target)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "absent-home")
    monkeypatch.setattr("subprocess.run", Mock(side_effect=AssertionError("external process")))
    monkeypatch.setattr(
        "tkn_genai_bridge.Runtime.generate", Mock(side_effect=AssertionError("AI generation")),
    )
    before = set(tmp_path.rglob("*"))
    assert main(["config", "list", *options]) == 0
    captured = capsys.readouterr()
    assert captured.err == "[INFO] Showing resolved configuration\n"
    if options:
        payload = json.loads(captured.out)
        assert payload["sources"] == ["built-in defaults"]
        assert payload["effective_schema_version"] == "2.3.0"
        assert payload["source_schema_versions"] == []
        assert payload["winning_sources"]["sources"] == "built-in defaults"
        assert payload["selected"]["source"] == "default"
        assert payload["selected_from"]["source"] == "built-in defaults (no sources defined)"
    else:
        lines = captured.out.splitlines()
        raw_root = tmp_path / "absent-home/.tkn/youtube_note_pipeline/data/raw"
        assert f"selected.raw_dir={raw_root}" in lines
        assert "values.sources={}" in lines
        assert "values.fallback_languages=[]" in lines
        assert "values.generation.profiles.default.genai_profile=codex-gpt62sol" in lines
        assert "values.genai_profiles.codex-gpt62sol.model=gpt-6.2-sol" in lines
        assert "selected.connection.model=gpt-6.2-sol" in lines
        assert "sources[0]=built-in defaults" in lines
        assert "effective_schema_version=2.3.0" in lines
    assert set(tmp_path.rglob("*")) == before


def write_config(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema_version": "2.0.0", **data}), encoding="utf-8")


def test_winning_sources_follow_nested_merge_and_selected_cli_profile(tmp_path, monkeypatch):
    user = tmp_path / "user.yaml"
    monkeypatch.setattr("youtube_note_pipeline.config.global_config_path", lambda: user)
    cwd_config = tmp_path / ".tkn/youtube_note_pipeline/config.yaml"
    explicit = tmp_path / "explicit.yaml"
    write_config(user, {
        "sources": {"youtube": {
            "raw": {"dir": "user-raw"}, "summary_notes": {"dir": "user-summary"},
        }},
        "fallback_languages": ["ja", "en", "de"],
        "genai_profiles": {
            "codex-gpt62sol": {"reasoning_effort": "high"},
            "local-notes": {"provider": "ollama", "model": "original"},
        },
        "generation": {"profiles": {"local": {"genai_profile": "local-notes"}}},
    })
    write_config(cwd_config, {
        "sources": {"youtube": {"raw": {"dir": "cwd-raw"}}},
        "generation": {"profiles": {"default": {"prompt_profile": "default-en"}}},
    })
    write_config(explicit, {
        "sources": {"youtube": {"source_notes": {"dir": "explicit-source"}}},
        "fallback_languages": ["fr"],
        "genai_profiles": {"local-notes": {"timeout_seconds": 42}},
    })
    resolved = resolve_config(cwd=tmp_path, explicit_config=explicit, overrides={
        "profile": "local", "model": "cli-model", "genai_profile": "local-notes",
        "provider_timeout_seconds": 60, "prompt_profile": "default-ja",
    })
    origins = resolved.winning_sources
    assert origins["schema_version"] == "built-in defaults"
    assert origins["sources.youtube.raw.dir"] == str(cwd_config)
    assert origins["sources.youtube.source_notes.dir"] == str(explicit)
    assert origins["sources.youtube.summary_notes.dir"] == str(user)
    assert origins["state_dir"] == "built-in defaults"
    assert origins["generation.default_profile"] == "built-in defaults"
    assert origins["generation.profiles.default.prompt_profile"] == str(cwd_config)
    assert origins["generation.profiles.default.genai_profile"] == "built-in defaults"
    assert origins["generation.profiles.local.genai_profile"] == str(user)
    assert origins["genai_profiles.codex-gpt62sol.model"] == "built-in defaults"
    assert origins["genai_profiles.codex-gpt62sol.reasoning_effort"] == str(user)
    assert origins["genai_profiles.local-notes.model"] == str(user)
    assert origins["genai_profiles.local-notes.timeout_seconds"] == str(explicit)
    assert origins["fallback_languages[0]"] == str(explicit)
    assert "fallback_languages[1]" not in origins
    assert resolved.config.fallback_languages == ["fr"]
    assert resolved.selection_sources == {
        "source": "the only source in sources",
        "generation_profile": "CLI options",
        "genai_profile": "CLI options",
        "connection.model": "CLI options",
        "connection.timeout_seconds": "CLI options",
        "prompt_profile": "CLI options",
        "audio_transcription.enabled": "built-in defaults",
        "audio_transcription.when": "built-in defaults",
        "audio_transcription.profile": "built-in defaults",
        "audio_transcription.correction.enabled": "built-in defaults",
        "audio_transcription.correction.genai_profile": "built-in defaults",
    }
    assert resolved.config.connection.model == "cli-model"
    assert resolved.config.connection.timeout_seconds == 60
    assert resolved.source_schema_versions == [
        {"path": str(path), "schema_version": "2.0.0", "migrated": False}
        for path in (user, cwd_config, explicit)
    ]


@pytest.mark.parametrize("options", [[], ["--json"]])
def test_config_list_never_shows_credential_values(tmp_path, monkeypatch, capsys, options):
    monkeypatch.chdir(tmp_path)
    user = tmp_path / "user.yaml"
    monkeypatch.setattr("youtube_note_pipeline.config.global_config_path", lambda: user)
    write_config(user, {"genai_profiles": {"inactive": {
        "provider": "azure-openai", "model": "safe-model",
        "azure": {"endpoint": "https://example.openai.azure.com/openai/v1",
                  "api_key_env": "AZURE_OPENAI_API_KEY"},
    }}})
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "PRIVATE_ENV")
    assert main(["config", "list", "--quiet", *options]) == 0
    captured = capsys.readouterr()
    assert "PRIVATE_" not in captured.out + captured.err
    assert "safe-model" in captured.out
    # Credentials have no place in genai_profiles; the rejection does not echo them.
    write_config(user, {"genai_profiles": {"inactive": {
        "provider": "codex", "api_key": "PRIVATE_KEY", "cli": {"token": "PRIVATE_TOKEN"},
    }}})
    assert main(["config", "list", "--quiet", *options]) == 1
    captured = capsys.readouterr()
    assert "PRIVATE_" not in captured.out + captured.err
    assert "api_key" in captured.err


def test_each_source_schema_version_is_reported(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    user = tmp_path / "user.yaml"
    monkeypatch.setattr("youtube_note_pipeline.config.global_config_path", lambda: user)
    user.write_text('schema_version: "2.0.3"\nfallback_languages: []\n', encoding="utf-8")
    assert main(["config", "list", "--quiet"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "source_schema_versions[0].schema_version=2.0.3" in lines
    assert "source_schema_versions[0].migrated=false" in lines
    assert "effective_schema_version=2.3.0" in lines


@pytest.mark.parametrize("version", [None, "99.0.0", "1.0.0"])
def test_invalid_source_schema_cannot_be_hidden_by_later_layer(tmp_path, monkeypatch, version):
    user = tmp_path / "user.yaml"
    monkeypatch.setattr("youtube_note_pipeline.config.global_config_path", lambda: user)
    user.write_text(json.dumps({"schema_version": version}), encoding="utf-8")
    write_config(tmp_path / ".tkn/youtube_note_pipeline/config.yaml", {})
    with pytest.raises(ValueError, match="schema_version"):
        resolve_config(cwd=tmp_path)
