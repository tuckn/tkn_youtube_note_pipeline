"""Layered settings: named sources, GenAI connections and generation profiles.

Every setting, including the GenAI connection, comes from this application's config.yaml
files; the shared GenAI Bridge configuration is never read. Relative paths are resolved
against the config file that defines them.
"""

from __future__ import annotations

import os
import re
from copy import deepcopy
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal, get_args, get_origin

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from tkn_genai_bridge import Profile as GenAIProfile
from yaml.constructor import ConstructorError

from youtube_note_pipeline.summary_resources import (
    BUILT_IN_SUMMARY_PROFILES,
    DEFAULT_SUMMARY_PROFILE,
)

APP_DIRECTORY = "youtube_note_pipeline"
DEFAULT_CONFIG_RESOURCE = "resources/config.example.yaml"
CONFIG_SCHEMA_VERSION = "2.3.0"
# 2.1.0 added audio_transcription, 2.2.0 audio_transcription.when and 2.3.0
# audio_transcription.correction; earlier 2.x files remain valid as written.
_SUPPORTED_SCHEMA_VERSION = re.compile(r"2\.[0-3]\.(0|[1-9]\d*)")
_NAME = re.compile(r"[a-z0-9][a-z0-9._-]*")
BUILT_IN = "built-in defaults"
CLI = "CLI options"
# Used when no source is defined; its folders are the application data folders.
IMPLICIT_SOURCE = "default"
DEFAULT_GENERATION_PROFILE = "default"
DEFAULT_GENAI_PROFILE = "codex-gpt62sol"
DEFAULT_MODEL = "gpt-6.2-sol"
DEFAULT_TRANSCRIBER = "tkn-audio-transcriber"
DEFAULT_TRANSCRIPTION_PROFILE = "local/local-small"
_TRANSCRIPTION_PROFILE = re.compile(r"(local|cloud)/[^/\s]+")
_LEGACY_HINT = (
    "configuration 1.0.0 is no longer read: move raw_root, source_root and summary_root "
    "to sources.<name>.raw.dir, source_notes.dir and summary_notes.dir, reports_root to "
    "state_dir (reports go to <state_dir>/reports), generation.active_profile to "
    "generation.default_profile, generation.summary_profile to "
    "generation.profiles.<name>.prompt_profile, and each bridge_profile to a "
    "genai_profiles entry named by generation.profiles.<name>.genai_profile. Relative paths "
    "now follow the folder of the config file instead of the current folder; write absolute "
    "paths to keep the old locations"
)
_LEGACY_KEYS = {"raw_root", "source_root", "summary_root", "reports_root"}
_MERGE_TAG = "tag:yaml.org,2002:merge"
_STR_TAG = "tag:yaml.org,2002:str"
# A setting's place: mapping keys and list indexes. Names may contain dots.
SettingPath = tuple[str | int, ...]


class UniqueLoader(yaml.SafeLoader):
    """Reject duplicate and non-string keys instead of silently keeping the last value.

    Keys are checked as written, before merge keys (<<) are expanded, so a mapping may still
    override the keys that a merge brings in.
    """

    def construct_document(self, node: yaml.Node) -> Any:
        self._check_keys(node, set())
        return super().construct_document(node)  # type: ignore[no-untyped-call]

    def _check_keys(self, node: yaml.Node, seen: set[int]) -> None:
        if id(node) in seen:
            return
        seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            keys: list[str] = []
            merges = 0
            for key, value in node.value:
                if key.tag == _MERGE_TAG:
                    # One << per mapping; it may list several sources: <<: [*a, *b].
                    merges += 1
                    if merges > 1:
                        raise ConstructorError(
                            None, None, "YAML keys must be unique strings", key.start_mark,
                        )
                else:
                    if not isinstance(key, yaml.ScalarNode) or key.tag != _STR_TAG:
                        raise ConstructorError(
                            None, None, "YAML keys must be unique strings", key.start_mark,
                        )
                    if key.value in keys:
                        raise ConstructorError(
                            None, None, "YAML keys must be unique strings", key.start_mark,
                        )
                    keys.append(key.value)
                self._check_keys(value, seen)
        elif isinstance(node, yaml.SequenceNode):
            for item in node.value:
                self._check_keys(item, seen)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Folder(StrictModel):
    # null: the application data folder of the same kind.
    dir: str | None = Field(default=None, min_length=1)


class SourceGeneration(StrictModel):
    # null: generation.default_profile.
    profile: str | None = Field(default=None, min_length=1)


class Source(StrictModel):
    raw: Folder = Field(default_factory=Folder)
    source_notes: Folder = Field(default_factory=Folder)
    summary_notes: Folder = Field(default_factory=Folder)
    generation: SourceGeneration = Field(default_factory=SourceGeneration)


def _check_prompt_profile(value: str) -> str:
    if value not in BUILT_IN_SUMMARY_PROFILES:
        raise ValueError(f"prompt_profile must be one of: {', '.join(BUILT_IN_SUMMARY_PROFILES)}")
    return value


class GenerationProfile(StrictModel):
    genai_profile: str = Field(default=DEFAULT_GENAI_PROFILE, min_length=1)
    prompt_profile: str = DEFAULT_SUMMARY_PROFILE

    @field_validator("prompt_profile")
    @classmethod
    def validate_prompt_profile(cls, value: str) -> str:
        return _check_prompt_profile(value)


def _default_generation_profiles() -> dict[str, GenerationProfile]:
    return {DEFAULT_GENERATION_PROFILE: GenerationProfile()}


class Generation(StrictModel):
    default_profile: str = Field(default=DEFAULT_GENERATION_PROFILE, min_length=1)
    profiles: dict[str, GenerationProfile] = Field(default_factory=_default_generation_profiles)


class TranscriptCorrection(StrictModel):
    """Correct proper nouns and terms of the recognized text with generative AI.

    tkn-audio-transcriber's correct does the work, with the video's title, channel and
    description as reference text; the wording is never changed.
    """

    enabled: bool = False
    # A genai_profiles name in tkn-audio-transcriber's config; null: its
    # generation.genai_profile.
    genai_profile: str | None = Field(default=None, min_length=1)


class AudioTranscription(StrictModel):
    """Speech recognition instead of YouTube captions, when enabled."""

    enabled: bool = False
    # no_captions: only for a video without an allowed caption track. always: for every
    # video, even when YouTube has captions (they are then not downloaded).
    when: Literal["no_captions", "always"] = "no_captions"
    executable: str = Field(default=DEFAULT_TRANSCRIBER, min_length=1)
    # tkn-audio-transcriber's own config file; null: its user configuration.
    config: str | None = Field(default=None, min_length=1)
    # Always MODE/NAME, so the transcriber's own active profile (possibly cloud) is never used.
    profile: str = DEFAULT_TRANSCRIPTION_PROFILE
    # null: the language in the video metadata.
    language: str | None = Field(default=None, min_length=1)
    max_duration_seconds: int = Field(default=7200, gt=0, le=86400)
    correction: TranscriptCorrection = Field(default_factory=TranscriptCorrection)

    @field_validator("profile")
    @classmethod
    def validate_profile(cls, value: str) -> str:
        if _TRANSCRIPTION_PROFILE.fullmatch(value) is None:
            raise ValueError("profile must be local/NAME or cloud/NAME")
        return value

    @property
    def mode(self) -> str:
        return self.profile.split("/", 1)[0]


def default_genai_profiles() -> dict[str, GenAIProfile]:
    return {
        DEFAULT_GENAI_PROFILE: GenAIProfile(
            provider="codex", model=DEFAULT_MODEL, timeout_seconds=1800.0,
        ),
        "codex-default": GenAIProfile(provider="codex"),
        "claude-default": GenAIProfile(provider="claude-code"),
        "copilot-default": GenAIProfile(provider="github-copilot"),
        "antigravity-default": GenAIProfile(provider="antigravity"),
    }


class Settings(StrictModel):
    """The merged config.yaml layers, before one source and profile are selected."""

    schema_version: str = CONFIG_SCHEMA_VERSION
    default_source: str | None = Field(default=None, min_length=1)
    sources: dict[str, Source] = Field(default_factory=dict)
    fallback_languages: list[str] = Field(default_factory=list)
    state_dir: str | None = Field(default=None, min_length=1)
    genai_profiles: dict[str, GenAIProfile] = Field(default_factory=default_genai_profiles)
    generation: Generation = Field(default_factory=Generation)
    audio_transcription: AudioTranscription = Field(default_factory=AudioTranscription)


def _default_connection() -> GenAIProfile:
    return default_genai_profiles()[DEFAULT_GENAI_PROFILE]


class PipelineConfig(BaseModel):
    """Settings resolved for one command: one source and one generation profile."""

    model_config = ConfigDict(extra="forbid")

    raw_root: Path
    source_root: Path
    summary_root: Path
    reports_root: Path
    fallback_languages: list[str] = Field(default_factory=list)
    source: str = IMPLICIT_SOURCE
    generation_profile: str = DEFAULT_GENERATION_PROFILE
    genai_profile: str = DEFAULT_GENAI_PROFILE
    connection: GenAIProfile = Field(default_factory=_default_connection)
    prompt_profile: str = DEFAULT_SUMMARY_PROFILE
    audio_transcription: AudioTranscription = Field(default_factory=AudioTranscription)
    # Per-run approval to send audio to a cloud transcription profile; never stored in config.
    allow_cloud_upload: bool = False

    @field_validator("prompt_profile")
    @classmethod
    def validate_prompt_profile(cls, value: str) -> str:
        return _check_prompt_profile(value)

    @property
    def summary_profile(self) -> str:
        return self.prompt_profile


class ResolvedConfig(BaseModel):
    settings: Settings
    # None only when the caller allowed an unresolved selection (config list).
    config: PipelineConfig | None
    selection_error: str | None = None
    selection_sources: dict[str, str] = Field(default_factory=dict)
    sources: list[str]
    winning_sources: dict[str, str] = Field(default_factory=dict)
    source_schema_versions: list[dict[str, Any]] = Field(default_factory=list)


def user_root() -> Path:
    return Path.home() / ".tkn" / APP_DIRECTORY


def user_data_root() -> Path:
    return user_root() / "data"


def user_state_root() -> Path:
    return user_root() / "state"


def user_cache_root() -> Path:
    return Path.home() / ".cache" / APP_DIRECTORY


def global_config_path() -> Path:
    return user_root() / "config.yaml"


def project_config_path(cwd: Path) -> Path:
    return cwd / ".tkn" / APP_DIRECTORY / "config.yaml"


def initialize_user_config(dry_run: bool = False) -> tuple[Path, str]:
    resource = files("youtube_note_pipeline").joinpath(DEFAULT_CONFIG_RESOURCE)
    try:
        payload = resource.read_bytes()
    except (OSError, FileNotFoundError) as exc:
        raise RuntimeError(
            f"built-in configuration template is unavailable: {DEFAULT_CONFIG_RESOURCE}: {exc}"
        ) from exc
    target = global_config_path()
    if dry_run:
        if target.exists():
            if target.read_bytes() == payload:
                return target, "unchanged"
            raise FileExistsError(f"refusing to overwrite existing configuration: {target}")
        return target, "planned"
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    except FileExistsError as exc:
        try:
            existing = target.read_bytes()
        except OSError as read_exc:
            raise OSError(f"cannot read existing configuration {target}: {read_exc}") from read_exc
        if existing == payload:
            return target, "unchanged"
        raise FileExistsError(f"refusing to overwrite existing configuration: {target}") from exc
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return target, "created"


def _setting_paths(value: Any, prefix: SettingPath = ()) -> list[SettingPath]:
    if isinstance(value, dict) and value:
        return [
            path for key, item in value.items()
            for path in _setting_paths(item, (*prefix, str(key)))
        ]
    if isinstance(value, list) and value:
        return [
            path for index, item in enumerate(value)
            for path in _setting_paths(item, (*prefix, index))
        ]
    return [prefix]


def _display(path: SettingPath) -> str:
    text = ""
    for part in path:
        text += f"[{part}]" if isinstance(part, int) else f".{part}" if text else part
    return text


def _merge(
    base: dict[str, Any], layer: dict[str, Any],
    winning_sources: dict[SettingPath, str], source: str, prefix: SettingPath = (),
) -> dict[str, Any]:
    """Merge mappings by key; lists and scalars replace the lower layer's value."""
    result = deepcopy(base)
    for key, value in layer.items():
        name = (*prefix, key)
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value, winning_sources, source, name)
            if value:
                winning_sources.pop(name, None)
        else:
            result[key] = deepcopy(value)
            for path in list(winning_sources):
                if path[:len(name)] == name:
                    del winning_sources[path]
            winning_sources.update(dict.fromkeys(_setting_paths(value, name), source))
    return result


def _validation_message(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(part) for part in row['loc'])}: {row['msg']}"
        for row in exc.errors(include_input=False, include_context=False, include_url=False)
    )


def _validate(values: dict[str, Any]) -> Settings:
    try:
        settings = Settings.model_validate(values)
    except ValidationError as exc:
        # The message names each field without its input; it is the whole diagnostic.
        raise ValueError(_validation_message(exc)) from None
    for kind, names in (
        ("source", settings.sources), ("generation profile", settings.generation.profiles),
    ):
        for name in names:
            if _NAME.fullmatch(name) is None:
                raise ValueError(
                    f"{kind} name {name!r} must use lowercase letters, digits, dots, "
                    "underscores or hyphens"
                )
    if any(not name.strip() for name in settings.genai_profiles):
        raise ValueError("genai_profiles names must not be blank")
    return settings


class SelectionRequired(ValueError):
    """Several sources are defined and none was chosen."""


def _model_in(annotation: Any) -> type[BaseModel] | None:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for argument in get_args(annotation):
        if isinstance(argument, type) and issubclass(argument, BaseModel):
            return argument
    return None


def _check_fragment(value: dict[str, Any], model: type[BaseModel], path: str) -> None:
    """Reject unknown keys of a partial model; values are validated after merging."""
    for key, item in value.items():
        name = f"{path}.{key}"
        field = model.model_fields.get(key)
        if field is None:
            raise ValueError(f"{name}: Extra inputs are not permitted")
        nested = _model_in(field.annotation)
        if nested is None or not isinstance(item, dict):
            continue
        if get_origin(field.annotation) is dict:
            for child, entry in item.items():
                if isinstance(entry, dict):
                    _check_fragment(entry, nested, f"{name}.{child}")
        else:
            _check_fragment(item, nested, name)


def _validate_layer(layer: dict[str, Any]) -> None:
    """Validate one file before merging.

    A file may change only some settings of a GenAI profile defined in another file, such as
    ollama.context_tokens, so provider-specific rules are checked on the merged profile.
    """
    profiles = layer.get("genai_profiles")
    if profiles is not None:
        if not isinstance(profiles, dict):
            raise ValueError("genai_profiles: Input should be a valid dictionary")
        for name, fragment in profiles.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("genai_profiles names must not be blank")
            if not isinstance(fragment, dict):
                raise ValueError(f"genai_profiles.{name}: Input should be a valid dictionary")
            _check_fragment(fragment, GenAIProfile, f"genai_profiles.{name}")
    _validate({key: value for key, value in layer.items() if key != "genai_profiles"})


def _has_legacy_keys(layer: dict[str, Any]) -> bool:
    if _LEGACY_KEYS & set(layer):
        return True
    generation = layer.get("generation")
    if not isinstance(generation, dict):
        return False
    if {"active_profile", "summary_profile"} & set(generation):
        return True
    profiles = generation.get("profiles")
    return isinstance(profiles, dict) and any(
        isinstance(profile, dict) and bool({"bridge_profile", "overrides"} & set(profile))
        for profile in profiles.values()
    )


def _load_layer(path: Path) -> tuple[dict[str, Any], str]:
    try:
        value = yaml.load(path.read_text(encoding="utf-8-sig"), Loader=UniqueLoader)
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"cannot read config {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        location = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(exc, "problem", None) or "invalid YAML"
        raise ValueError(f"invalid configuration {path}{location}: {problem}") from None
    if not isinstance(value, dict):
        raise ValueError(f"invalid configuration {path}: config must be a YAML mapping")
    layer = dict(value)
    version = layer.pop("schema_version", None)
    if not isinstance(version, str) or _SUPPORTED_SCHEMA_VERSION.fullmatch(version) is None:
        legacy = (isinstance(version, str) and version.startswith("1.")) or (
            version is None and _has_legacy_keys(layer)
        )
        hint = f"; {_LEGACY_HINT}" if legacy else ""
        raise ValueError(
            f"invalid configuration {path}: schema_version must be "
            f'"{CONFIG_SCHEMA_VERSION}" (2.0.x to 2.3.x accepted); got {version!r}{hint}'
        )
    try:
        _validate_layer(layer)
    except ValueError as exc:
        raise ValueError(f"invalid configuration {path}: {exc}") from exc
    _resolve_paths(layer, path.parent)
    return layer, version


def _absolute(value: str, base: Path) -> str:
    path = Path(value).expanduser()
    # Keep absolute paths as written, so linked folders keep their configured spelling.
    return str(path if path.is_absolute() else Path(os.path.abspath(base / path)))


def _resolve_paths(layer: dict[str, Any], base: Path) -> None:
    if isinstance(layer.get("state_dir"), str):
        layer["state_dir"] = _absolute(layer["state_dir"], base)
    for source in (layer.get("sources") or {}).values():
        for kind in ("raw", "source_notes", "summary_notes"):
            folder = source.get(kind) if isinstance(source, dict) else None
            if isinstance(folder, dict) and isinstance(folder.get("dir"), str):
                folder["dir"] = _absolute(folder["dir"], base)
    for profile in (layer.get("genai_profiles") or {}).values():
        cli = profile.get("cli") if isinstance(profile, dict) else None
        if not isinstance(cli, dict):
            continue
        executable = cli.get("executable")
        if isinstance(executable, str) and _path_like(executable):
            cli["executable"] = _absolute(executable, base)
    audio = layer.get("audio_transcription")
    if isinstance(audio, dict):
        if isinstance(audio.get("config"), str):
            audio["config"] = _absolute(audio["config"], base)
        executable = audio.get("executable")
        if isinstance(executable, str) and _path_like(executable):
            audio["executable"] = _absolute(executable, base)


def _path_like(executable: str) -> bool:
    """A bare command name is searched on PATH; only path-like values are resolved."""
    return bool(
        Path(executable).is_absolute() or executable.startswith("~")
        or "/" in executable or "\\" in executable
        or Path(executable).drive  # Windows drive-relative, such as D:codex.exe.
    )


def _check_references(settings: Settings) -> None:
    generation = settings.generation
    profiles = generation.profiles
    available = ", ".join(profiles) or "(none)"
    if generation.default_profile not in profiles:
        raise ValueError(
            f"generation.default_profile {generation.default_profile!r} is not defined in "
            f"generation.profiles (available: {available})"
        )
    if settings.default_source is not None and settings.default_source not in settings.sources:
        raise ValueError(
            f"default_source {settings.default_source!r} is not defined in sources "
            f"(available: {', '.join(settings.sources) or '(none)'})"
        )
    for name, source in settings.sources.items():
        if source.generation.profile is not None and source.generation.profile not in profiles:
            raise ValueError(
                f"sources.{name}.generation.profile {source.generation.profile!r} is not "
                f"defined in generation.profiles (available: {available})"
            )
    for name, profile in profiles.items():
        if profile.genai_profile not in settings.genai_profiles:
            raise ValueError(
                f"generation.profiles.{name}.genai_profile {profile.genai_profile!r} is not "
                f"defined in genai_profiles (available: {', '.join(settings.genai_profiles)})"
            )


def _select(
    settings: Settings, winning_sources: dict[SettingPath, str], overrides: dict[str, Any],
) -> tuple[PipelineConfig, dict[str, str]]:
    origins: dict[str, str] = {}
    source_name = overrides.get("source")
    if source_name is not None:
        origins["source"] = CLI
    elif settings.default_source is not None:
        source_name = settings.default_source
        origins["source"] = winning_sources.get(("default_source",), BUILT_IN)
    elif len(settings.sources) == 1:
        source_name = next(iter(settings.sources))
        origins["source"] = "the only source in sources"
    elif not settings.sources:
        source_name = IMPLICIT_SOURCE
        origins["source"] = f"{BUILT_IN} (no sources defined)"
    else:
        raise SelectionRequired(
            "several sources are defined; choose one with --source or set default_source "
            f"(available: {', '.join(settings.sources)})"
        )
    if settings.sources or source_name != IMPLICIT_SOURCE:
        if source_name not in settings.sources:
            raise ValueError(
                f"source {source_name!r} is not defined in sources "
                f"(available: {', '.join(settings.sources) or '(none)'})"
            )
        source = settings.sources[source_name]
    else:
        source = Source()

    generation = settings.generation
    profile_name = overrides.get("profile")
    if profile_name is not None:
        origins["generation_profile"] = CLI
    elif source.generation.profile is not None:
        profile_name = source.generation.profile
        origins["generation_profile"] = winning_sources.get(
            ("sources", source_name, "generation", "profile"), BUILT_IN,
        )
    else:
        profile_name = generation.default_profile
        origins["generation_profile"] = winning_sources.get(
            ("generation", "default_profile"), BUILT_IN,
        )
    if profile_name not in generation.profiles:
        raise ValueError(
            f"generation profile {profile_name!r} is not defined in generation.profiles "
            f"(available: {', '.join(generation.profiles)})"
        )
    profile = generation.profiles[profile_name]

    genai_name = overrides.get("genai_profile")
    if genai_name is not None:
        origins["genai_profile"] = CLI
    else:
        genai_name = profile.genai_profile
        origins["genai_profile"] = winning_sources.get(
            ("generation", "profiles", profile_name, "genai_profile"), BUILT_IN,
        )
    if genai_name not in settings.genai_profiles:
        raise ValueError(
            f"GenAI profile {genai_name!r} is not defined in genai_profiles "
            f"(available: {', '.join(settings.genai_profiles)})"
        )
    connection = settings.genai_profiles[genai_name]
    updates = {
        key: overrides[option]
        for option, key in (("model", "model"), ("provider_timeout_seconds", "timeout_seconds"))
        if overrides.get(option) is not None
    }
    if updates:
        try:
            connection = GenAIProfile.model_validate(connection.model_dump() | updates)
        except ValidationError as exc:
            raise ValueError(
                f"invalid GenAI profile override: {_validation_message(exc)}"
            ) from None
        origins.update(dict.fromkeys((f"connection.{key}" for key in updates), CLI))

    audio_transcription = settings.audio_transcription
    audio_updates: dict[str, Any] = {}
    if overrides.get("transcribe_audio_always"):
        audio_updates.update(enabled=True, when="always")
    elif overrides.get("transcribe_audio") is not None:
        audio_updates["enabled"] = bool(overrides["transcribe_audio"])
    if overrides.get("transcription_profile") is not None:
        audio_updates["profile"] = overrides["transcription_profile"]
    if overrides.get("correct_transcript") is not None:
        audio_updates["correction"] = audio_transcription.correction.model_dump() | {
            "enabled": bool(overrides["correct_transcript"]),
        }
    if audio_updates:
        try:
            # Validated like a config file, so a CLI profile must be MODE/NAME too.
            audio_transcription = AudioTranscription.model_validate(
                audio_transcription.model_dump() | audio_updates
            )
        except ValidationError as exc:
            raise ValueError(
                f"invalid audio transcription override: {_validation_message(exc)}"
            ) from None
    if "profile" in audio_updates and not audio_transcription.enabled:
        # Otherwise the profile would be ignored and YouTube's captions used without a word.
        raise ValueError(
            "--transcription-profile needs speech recognition: add --transcribe-audio or "
            "--transcribe-audio-always, or set audio_transcription.enabled to true"
        )
    if overrides.get("correct_transcript") and not audio_transcription.enabled:
        raise ValueError(
            "--correct-transcript needs speech recognition: add --transcribe-audio or "
            "--transcribe-audio-always, or set audio_transcription.enabled to true"
        )
    for key in ("enabled", "when", "profile"):
        origins[f"audio_transcription.{key}"] = (
            CLI if key in audio_updates
            else winning_sources.get(("audio_transcription", key), BUILT_IN)
        )
    for key in ("enabled", "genai_profile"):
        origins[f"audio_transcription.correction.{key}"] = (
            CLI if key == "enabled" and "correction" in audio_updates
            else winning_sources.get(("audio_transcription", "correction", key), BUILT_IN)
        )
    if overrides.get("allow_cloud_upload"):
        origins["allow_cloud_upload"] = CLI

    prompt_profile = overrides.get("prompt_profile")
    if prompt_profile is not None:
        origins["prompt_profile"] = CLI
    else:
        prompt_profile = profile.prompt_profile
        origins["prompt_profile"] = winning_sources.get(
            ("generation", "profiles", profile_name, "prompt_profile"), BUILT_IN,
        )

    data = user_data_root()
    state_dir: Path | None = None
    if overrides.get("state_dir") is not None:
        # CLI paths follow the current folder, like any other command-line path.
        state_dir = Path(overrides["state_dir"]).expanduser().absolute()
        origins["state_dir"] = CLI
    elif settings.state_dir:
        state_dir = Path(settings.state_dir)
    try:
        config = PipelineConfig(
            raw_root=Path(source.raw.dir) if source.raw.dir else data / "raw",
            source_root=(
                Path(source.source_notes.dir) if source.source_notes.dir else data / "source"
            ),
            summary_root=(
                Path(source.summary_notes.dir) if source.summary_notes.dir else data / "summary"
            ),
            reports_root=(state_dir or user_state_root()) / "reports",
            fallback_languages=list(settings.fallback_languages),
            source=source_name,
            generation_profile=profile_name,
            genai_profile=genai_name,
            connection=connection,
            prompt_profile=prompt_profile,
            audio_transcription=audio_transcription,
            allow_cloud_upload=bool(overrides.get("allow_cloud_upload")),
        )
    except ValidationError as exc:
        # The message names each field without its input; it is the whole diagnostic.
        raise ValueError(_validation_message(exc)) from None
    return config, origins


def resolve_config(
    cwd: Path | None = None,
    explicit_config: Path | None = None,
    overrides: dict[str, Any] | None = None,
    *,
    require_selection: bool = True,
) -> ResolvedConfig:
    """Merge built-in defaults, user, CWD and --config files, then apply CLI selections."""
    current = (cwd or Path.cwd()).absolute()
    values = Settings().model_dump(mode="json")
    sources = [BUILT_IN]
    winning_sources = dict.fromkeys(_setting_paths(values), BUILT_IN)
    source_schema_versions: list[dict[str, Any]] = []
    candidates = [global_config_path()]
    project = project_config_path(current)
    # In the home folder both paths name the same file: read it once, as the user config.
    if project.resolve() != global_config_path().resolve():
        candidates.append(project)
    if explicit_config is not None:
        explicit = explicit_config.expanduser().absolute()
        if not explicit.is_file():
            raise ValueError(f"config file does not exist: {explicit}")
        candidates.append(explicit)
    for path in candidates:
        if not path.exists():
            continue
        layer, version = _load_layer(path)
        values = _merge(values, layer, winning_sources, str(path))
        sources.append(str(path))
        source_schema_versions.append({
            "path": str(path), "schema_version": version, "migrated": False,
        })
    try:
        settings = _validate(values)
        _check_references(settings)
    except ValueError as exc:
        merged = f" (merged from {', '.join(sources[1:])})" if len(sources) > 1 else ""
        raise ValueError(f"invalid configuration{merged}: {exc}") from exc
    effective = {k: v for k, v in (overrides or {}).items() if v is not None}
    if effective:
        sources.append(CLI)
    config: PipelineConfig | None = None
    selection_error = None
    origins: dict[str, str] = {}
    try:
        config, origins = _select(settings, winning_sources, effective)
    except SelectionRequired as exc:
        # Only an omitted choice is tolerated; an invalid explicit choice is always an error.
        if require_selection:
            raise ValueError(f"invalid configuration: {exc}") from exc
        for name in settings.sources:
            try:
                _select(settings, winning_sources, effective | {"source": name})
            except ValueError as invalid:
                raise ValueError(
                    f"invalid configuration for source {name!r}: {invalid}"
                ) from invalid
        selection_error = str(exc)
    except ValueError as exc:
        raise ValueError(f"invalid configuration: {exc}") from exc
    public = public_settings(settings)
    return ResolvedConfig(
        settings=settings,
        config=config,
        selection_error=selection_error,
        selection_sources=origins,
        sources=sources,
        winning_sources={
            _display(path): winning_sources.get(path, BUILT_IN)
            for path in _setting_paths(public)
        },
        source_schema_versions=source_schema_versions,
    )


def public_settings(settings: Settings) -> dict[str, Any]:
    values = settings.model_dump(mode="json")
    values["genai_profiles"] = {
        name: _public_profile(profile) for name, profile in values["genai_profiles"].items()
    }
    return values


def public_selection(config: PipelineConfig) -> dict[str, Any]:
    return {
        "source": config.source,
        "raw_dir": str(config.raw_root),
        "source_notes_dir": str(config.source_root),
        "summary_notes_dir": str(config.summary_root),
        "reports_dir": str(config.reports_root),
        "fallback_languages": list(config.fallback_languages),
        "generation_profile": config.generation_profile,
        "genai_profile": config.genai_profile,
        "prompt_profile": config.prompt_profile,
        "connection": _public_profile(config.connection.model_dump(mode="json")),
        "audio_transcription": config.audio_transcription.model_dump(mode="json"),
        "allow_cloud_upload": config.allow_cloud_upload,
    }


def _public_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Hide credential-like settings; profile and pricing model names are names, not fields."""
    public = _without_secrets({key: item for key, item in profile.items() if key != "pricing"})
    if "pricing" in profile:
        public["pricing"] = {
            model: _without_secrets(prices) for model, prices in profile["pricing"].items()
        }
    return dict(public)


def _without_secrets(value: Any) -> Any:
    """Omit credential-like fields from displayed connection settings."""
    if isinstance(value, dict):
        secret_names = {
            "api_key", "password", "secret", "token", "authorization", "credentials",
        }
        return {
            key: _without_secrets(item)
            for key, item in value.items()
            if str(key).lower().replace("-", "_") not in secret_names
            and not str(key).lower().replace("-", "_").endswith(
                ("_api_key", "_password", "_secret", "_token")
            )
        }
    if isinstance(value, list):
        return [_without_secrets(item) for item in value]
    return value
