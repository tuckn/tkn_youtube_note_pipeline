import json
import os
from importlib.resources import files
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml

from youtube_note_pipeline.cli import main
from youtube_note_pipeline.config import Settings, public_settings, resolve_config


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    user = tmp_path / "user.yaml"
    monkeypatch.setattr("youtube_note_pipeline.config.global_config_path", lambda: user)
    return tmp_path, user


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, dict) and "schema_version" not in value:
        value = {"schema_version": "2.0.0", **value}
    path.write_text(json.dumps(value), encoding="utf-8")


def test_nested_layers_and_cli_overrides_preserve_other_profiles(isolated):
    root, user = isolated
    write(user, {
        "genai_profiles": {
            "codex-high": {"provider": "codex", "model": "gpt-6.2-sol",
                           "reasoning_effort": "high", "timeout_seconds": 900},
            "local-notes": {"provider": "ollama", "model": "original", "local_only": True},
        },
        "generation": {"profiles": {
            "high": {"genai_profile": "codex-high"},
            "local": {"genai_profile": "local-notes"},
        }},
    })
    write(root / ".tkn/youtube_note_pipeline/config.yaml", {
        "generation": {"profiles": {"local": {"prompt_profile": "default-en"}}},
    })
    explicit = root / "explicit.yaml"
    write(explicit, {"genai_profiles": {
        "codex-high": {"timeout_seconds": 1200},
        "local-notes": {"timeout_seconds": 42},
    }})
    resolved = resolve_config(explicit_config=explicit, overrides={
        "profile": "local", "model": "cli-model", "provider_timeout_seconds": 60,
    })
    config = resolved.config
    assert config.generation_profile == "local"
    assert config.genai_profile == "local-notes"
    assert config.prompt_profile == config.summary_profile == "default-en"
    assert config.connection.provider == "ollama"
    assert config.connection.model == "cli-model"
    assert config.connection.timeout_seconds == 60
    # The CLI changes only this run's connection, not the stored profiles.
    settings = resolved.settings
    assert settings.genai_profiles["local-notes"].model == "original"
    assert settings.genai_profiles["local-notes"].timeout_seconds == 42
    assert settings.genai_profiles["codex-high"].reasoning_effort == "high"
    assert settings.genai_profiles["codex-high"].timeout_seconds == 1200
    assert settings.generation.profiles["high"].prompt_profile == "default-ja"
    assert resolved.selection_sources["generation_profile"] == "CLI options"
    assert resolved.selection_sources["prompt_profile"] == str(
        root / ".tkn/youtube_note_pipeline/config.yaml"
    )
    assert resolved.selection_sources["connection.model"] == "CLI options"


def test_default_generation_uses_gpt_6_2_sol(isolated):
    config = resolve_config().config
    assert config.generation_profile == "default"
    assert config.genai_profile == "codex-gpt62sol"
    assert config.connection.provider == "codex"
    assert config.connection.model == "gpt-6.2-sol"
    assert config.prompt_profile == "default-ja"


@pytest.mark.parametrize("output_options", [[], ["--json"]])
def test_config_list_resolves_selected_genai_profile_and_never_runs_ai(
    isolated, monkeypatch, capsys, output_options,
):
    root, user = isolated
    write(user, {
        "genai_profiles": {
            "local-notes": {"provider": "ollama", "model": "fixture", "local_only": True},
        },
        "generation": {"profiles": {"local": {"genai_profile": "local-notes"}}},
    })
    monkeypatch.setattr("subprocess.run", Mock(side_effect=AssertionError("external process")))
    monkeypatch.setattr(
        "tkn_genai_bridge.Runtime.generate", Mock(side_effect=AssertionError("AI generation")),
    )
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert main(["config", "list", "--profile", "local", "--quiet", *output_options]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    if not output_options:
        lines = captured.out.splitlines()
        assert "generationResolved.provider=ollama" in lines
        assert "generationResolved.model=fixture" in lines
        assert "generationResolved.local_only=true" in lines
        assert "generationResolved.will_call_provider=false" in lines
        assert "selected.genai_profile=local-notes" in lines
        assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
        return
    payload = json.loads(captured.out)
    assert payload["values"]["generation"]["default_profile"] == "default"
    resolved = payload["generationResolved"]
    assert resolved["generation_profile"] == "local"
    assert resolved["genai_profile"] == "local-notes"
    assert resolved["profile_name"] == "local-notes"
    assert resolved["provider"] == "ollama"
    assert resolved["model"] == "fixture"
    assert resolved["local_only"] is True
    assert resolved["will_call_provider"] is False
    assert payload["selected_from"]["generation_profile"] == "CLI options"
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("settings", [
    {"generation": {"default_profile": "missing"}},
    {"generation": {"profiles": {"default": {"genai_profile": "missing"}}}},
    {"generation": {"profiles": {"default": {"overrides": {"model": "x"}}}}},
    {"generation": {"profiles": {"default": {"prompt_profile": "custom"}}}},
    {"generation": {"profiles": None}},
    {"generation": {"profiles": {"default": None}}},
    {"generation": None},
    {"genai_profiles": {"codex-gpt62sol": {"timeout_seconds": -1}}},
    {"genai_profiles": {"codex-gpt62sol": {"unknown_setting": True}}},
    {"sources": {"Upper": {}}},
    {"sources": {"youtube": {"notes": {"dir": "x"}}}},
    {"sources": {"youtube": {"generation": {"profile": "missing"}}}},
    {"default_source": "missing"},
])
@pytest.mark.parametrize("output_options", [[], ["--json"]])
def test_invalid_configuration_list_fails_without_writes(
    isolated, capsys, settings, output_options,
):
    root, user = isolated
    state = root / "state"
    write(user, {"state_dir": str(state), **settings})
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    assert main(["config", "list", "--quiet", *output_options]) == 1
    captured = capsys.readouterr()
    assert captured.err
    if output_options:
        assert json.loads(captured.out)["status"] == "failed"
    else:
        assert "status=failed" in captured.out.splitlines()
    assert not state.exists()
    assert before == {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("data", [
    {"raw_root": "raw"}, {"source_root": "source"}, {"summary_root": "summary"},
    {"reports_root": "reports"}, {"summary_profile": "default-ja"},
    {"bridge_profile": "codex-default"}, {"model": "x"}, {"provider_timeout_seconds": 60},
    {"provider": "codex"}, {"codex_executable": "codex"}, {"summary_prompt": "custom.md"},
    {"generation": {"active_profile": "codex"}},
    {"generation": {"summary_profile": "default-en"}},
    {"generation": {"profiles": {"codex": {"bridge_profile": "codex-default"}}}},
    {"generation": {"profiles": {"codex": {"legacy_provider": "codex"}}}},
])
def test_removed_settings_are_rejected(isolated, data):
    _, user = isolated
    write(user, data)
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        resolve_config()


def test_configuration_1_0_0_names_the_new_keys(isolated):
    _, user = isolated
    write(user, {"schema_version": "1.0.0", "raw_root": "raw"})
    with pytest.raises(ValueError, match="2.3.0") as raised:
        resolve_config()
    message = str(raised.value)
    assert str(user) in message
    for key in ("sources.<name>.raw.dir", "state_dir", "genai_profiles", "prompt_profile"):
        assert key in message


@pytest.mark.parametrize("version", [None, "99.0.0", 2, "2.4.0", "3.0.0", "2.0"])
def test_unsupported_schema_version_is_rejected(isolated, version):
    _, user = isolated
    user.write_text(json.dumps({"schema_version": version}), encoding="utf-8")
    with pytest.raises(ValueError, match="schema_version"):
        resolve_config()


def test_later_patch_version_is_accepted(isolated):
    _, user = isolated
    write(user, {"schema_version": "2.0.7"})
    assert resolve_config().source_schema_versions[0]["schema_version"] == "2.0.7"


def test_duplicate_yaml_keys_are_rejected(isolated):
    _, user = isolated
    user.write_text(
        'schema_version: "2.0.0"\nstate_dir: a\nstate_dir: b\n', encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unique"):
        resolve_config()


def test_explicit_config_must_exist(isolated):
    root, _ = isolated
    with pytest.raises(ValueError, match="does not exist"):
        resolve_config(explicit_config=root / "missing.yaml")


def test_packaged_example_and_public_settings_roundtrip(isolated, monkeypatch):
    root, user = isolated
    # The example's folders start with ~, which expanduser reads from the environment.
    monkeypatch.setenv("USERPROFILE", str(root / "home"))
    monkeypatch.setenv("HOME", str(root / "home"))
    template = files("youtube_note_pipeline").joinpath("resources/config.example.yaml")
    text = template.read_text(encoding="utf-8")
    parsed = yaml.safe_load(text)
    assert next(iter(parsed)) == "schema_version"
    assert parsed["schema_version"] == "2.3.0"
    assert parsed["audio_transcription"]["enabled"] is False
    user.write_text(text, encoding="utf-8")
    resolved = resolve_config()
    config = resolved.config
    assert config.source == "youtube"
    assert config.raw_root == root / "home/.tkn/youtube_note_pipeline/data/raw"
    assert config.reports_root == root / "home/.tkn/youtube_note_pipeline/state/reports"
    assert config.genai_profile == "codex-gpt62sol"
    assert config.connection.model == "gpt-6.2-sol"
    assert config.prompt_profile == "default-ja"
    settings = resolved.settings
    assert Settings.model_validate(public_settings(settings)) == settings
    assert resolved.winning_sources["generation.profiles.default.genai_profile"] == str(user)


def test_a_later_file_can_change_part_of_a_provider_specific_profile(isolated):
    root, user = isolated
    write(user, {"genai_profiles": {"local-notes": {
        "provider": "ollama", "model": "fixture", "local_only": True,
        "ollama": {"base_url": "http://127.0.0.1:11434"},
    }}})
    write(root / ".tkn/youtube_note_pipeline/config.yaml", {
        "genai_profiles": {"local-notes": {"ollama": {"context_tokens": 16384}}},
    })
    profile = resolve_config().settings.genai_profiles["local-notes"]
    assert profile.provider == "ollama"
    assert profile.ollama.context_tokens == 16384
    assert profile.ollama.base_url == "http://127.0.0.1:11434"


def test_genai_profile_fragments_reject_unknown_keys_per_file(isolated):
    root, user = isolated
    write(root / ".tkn/youtube_note_pipeline/config.yaml", {
        "genai_profiles": {"local-notes": {"ollama": {"unknown_setting": 1}}},
    })
    with pytest.raises(ValueError) as raised:
        resolve_config()
    message = str(raised.value)
    assert str(root / ".tkn/youtube_note_pipeline/config.yaml") in message
    assert "genai_profiles.local-notes.ollama.unknown_setting" in message


def test_an_invalid_merged_profile_names_the_files(isolated):
    root, user = isolated
    write(user, {"genai_profiles": {"local-notes": {"provider": "codex"}}})
    write(root / ".tkn/youtube_note_pipeline/config.yaml", {
        "genai_profiles": {"local-notes": {"ollama": {"context_tokens": 16384}}},
    })
    with pytest.raises(ValueError, match="ollama settings require the ollama provider") as raised:
        resolve_config()
    assert str(user) in str(raised.value)
    assert str(root / ".tkn/youtube_note_pipeline/config.yaml") in str(raised.value)


@pytest.mark.parametrize("options", [
    ["--profile", "missing"], ["--genai-profile", "missing"], ["--source", "missing"],
    ["--provider-timeout-seconds", "0"],
])
def test_config_list_fails_for_an_invalid_explicit_choice(isolated, capsys, options):
    assert main(["config", "list", "--json", "--quiet", *options]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "failed"
    assert captured.err


def test_unversioned_legacy_config_gets_the_migration_hint(isolated):
    _, user = isolated
    user.write_text(json.dumps({"source_root": "notes"}), encoding="utf-8")
    with pytest.raises(ValueError, match="configuration 1.0.0 is no longer read") as raised:
        resolve_config()
    assert "source_notes.dir" in str(raised.value)
    assert "absolute paths" in str(raised.value)


def test_config_list_keeps_profile_names_that_look_like_credentials(isolated, capsys):
    _, user = isolated
    write(user, {"genai_profiles": {"azure-api-key": {
        "provider": "azure-openai", "model": "deployment",
        "azure": {"endpoint": "https://example.openai.azure.com/openai/v1"},
    }}})
    assert main(["config", "list", "--json", "--quiet", "--genai-profile", "azure-api-key"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["values"]["genai_profiles"]["azure-api-key"]["model"] == "deployment"
    assert payload["selected"]["connection"]["azure"]["api_key_env"] == "AZURE_OPENAI_API_KEY"


def test_yaml_merge_keys_are_kept_while_duplicates_are_rejected(isolated):
    _, user = isolated
    user.write_text(
        'schema_version: "2.0.0"\n'
        "genai_profiles:\n"
        "  codex-high: &high {provider: codex, model: gpt-6.2-sol, reasoning_effort: high}\n"
        "  codex-high-long:\n"
        "    <<: *high\n"
        "    timeout_seconds: 3600\n",
        encoding="utf-8",
    )
    profile = resolve_config().settings.genai_profiles["codex-high-long"]
    assert profile.reasoning_effort == "high"
    assert profile.timeout_seconds == 3600
    user.write_text(
        'schema_version: "2.0.0"\ngenai_profiles:\n  a: {provider: codex, provider: codex}\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unique"):
        resolve_config()


@pytest.mark.parametrize("options", [
    ["--profile", "missing"], ["--genai-profile", "missing"],
    ["--provider-timeout-seconds", "0"],
])
def test_invalid_explicit_options_fail_even_when_no_source_is_selected(
    isolated, capsys, options,
):
    _, user = isolated
    write(user, {"sources": {"a": {}, "b": {}}})
    assert main(["config", "list", "--json", "--quiet"]) == 0
    assert "selection_error" in json.loads(capsys.readouterr().out)
    assert main(["config", "list", "--json", "--quiet", *options]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "failed"


def test_a_later_file_can_replace_an_invalid_cli_value(isolated):
    root, user = isolated
    write(user, {"genai_profiles": {"codex-default": {"cli": "codex"}}})
    with pytest.raises(ValueError, match="genai_profiles.codex-default.cli"):
        resolve_config()
    write(root / ".tkn/youtube_note_pipeline/config.yaml", {
        "genai_profiles": {"codex-default": {"cli": {"executable": "tools/codex.exe"}}},
    })
    profile = resolve_config().settings.genai_profiles["codex-default"]
    assert profile.cli.executable == str(
        root / ".tkn" / "youtube_note_pipeline" / "tools" / "codex.exe"
    )


def test_yaml_merge_overrides_survive_reuse_and_merge_sources_are_checked(isolated):
    _, user = isolated
    user.write_text(
        'schema_version: "2.0.0"\n'
        "genai_profiles:\n"
        "  base: &base {provider: codex, model: gpt-6.2-sol}\n"
        "  high: &high\n"
        "    <<: *base\n"
        "    model: gpt-6.2-sol-high\n"
        "  high-long:\n"
        "    <<: *high\n"
        "    timeout_seconds: 3600\n",
        encoding="utf-8",
    )
    profiles = resolve_config().settings.genai_profiles
    assert profiles["high"].model == "gpt-6.2-sol-high"
    assert profiles["high-long"].model == "gpt-6.2-sol-high"
    assert profiles["high-long"].timeout_seconds == 3600
    user.write_text(
        'schema_version: "2.0.0"\n'
        "genai_profiles:\n"
        "  a:\n"
        "    <<: {timeout_seconds: 100, timeout_seconds: 200}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unique"):
        resolve_config()


@pytest.mark.parametrize("profile", [
    {"bridge_profile": "codex-default"}, {"overrides": {"timeout_seconds": 60}},
])
def test_unversioned_profile_only_legacy_config_gets_the_hint(isolated, profile):
    _, user = isolated
    user.write_text(
        json.dumps({"generation": {"profiles": {"codex": profile}}}), encoding="utf-8",
    )
    with pytest.raises(ValueError, match="configuration 1.0.0 is no longer read"):
        resolve_config()


def test_origins_of_dotted_names_are_kept_apart(isolated):
    root, user = isolated
    write(user, {"sources": {"news.en": {"raw": {"dir": "en-raw"}}}})
    cwd_config = root / ".tkn/youtube_note_pipeline/config.yaml"
    write(cwd_config, {"sources": {"news": {"raw": {"dir": "raw"}}}})
    origins = resolve_config(overrides={"source": "news"}).winning_sources
    assert origins["sources.news.en.raw.dir"] == str(user)
    assert origins["sources.news.raw.dir"] == str(cwd_config)


def test_explicit_options_are_checked_against_every_source(isolated, monkeypatch, capsys):
    from youtube_note_pipeline import config as configuration

    _, user = isolated
    write(user, {"sources": {"a": {}, "b": {}}})
    real_select = configuration._select

    def select(settings, winning_sources, overrides):
        if overrides.get("source") == "b":
            raise ValueError("rejected only for b")
        return real_select(settings, winning_sources, overrides)

    monkeypatch.setattr(configuration, "_select", select)
    assert main(["config", "list", "--json", "--quiet", "--model", "x"]) == 1
    assert "rejected only for b" in json.loads(capsys.readouterr().out)["error"]


def test_a_second_yaml_merge_key_in_one_mapping_is_rejected(isolated):
    _, user = isolated
    user.write_text(
        'schema_version: "2.0.0"\n'
        "genai_profiles:\n"
        "  a: &a {provider: codex}\n"
        "  b: &b {provider: claude-code}\n"
        "  c:\n"
        "    <<: *a\n"
        "    <<: *b\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unique"):
        resolve_config()
    user.write_text(
        'schema_version: "2.0.0"\n'
        "genai_profiles:\n"
        "  a: &a {provider: codex, model: from-a}\n"
        "  b: &b {timeout_seconds: 60}\n"
        "  c:\n"
        "    <<: [*a, *b]\n",
        encoding="utf-8",
    )
    profile = resolve_config().settings.genai_profiles["c"]
    assert (profile.model, profile.timeout_seconds) == ("from-a", 60)


@pytest.mark.skipif(os.name != "nt", reason="drive-relative paths exist only on Windows")
def test_drive_relative_executable_follows_the_config_file(isolated):
    root, user = isolated
    drive = Path(root).drive
    write(user, {"genai_profiles": {"codex-default": {"cli": {"executable": f"{drive}codex.exe"}}}})
    profile = resolve_config().settings.genai_profiles["codex-default"]
    assert profile.cli.executable == str(root / "codex.exe")


def test_previous_working_folder_location_is_not_read(isolated):
    root, _ = isolated
    write(root / ".tkn/config.yaml", {"another_application": True})
    assert resolve_config().sources == ["built-in defaults"]


def test_home_folder_reads_the_user_config_once(isolated, monkeypatch):
    root, _ = isolated
    user = root / ".tkn/youtube_note_pipeline/config.yaml"
    write(user, {"sources": {"youtube": {}}})
    monkeypatch.setattr("youtube_note_pipeline.config.global_config_path", lambda: user)
    assert resolve_config().sources == ["built-in defaults", str(user)]
