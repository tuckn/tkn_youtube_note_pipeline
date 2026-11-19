"""Write application config.yaml files for tests (JSON is valid YAML)."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from youtube_note_pipeline.config import PipelineConfig


def _merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(base)
    for key, value in patch.items():
        result[key] = (
            _merge(result[key], value)
            if isinstance(value, dict) and isinstance(result.get(key), dict)
            else deepcopy(value)
        )
    return result


def app_config(
    config: PipelineConfig | None = None, *, source: str = "test", **extra: Any,
) -> dict[str, Any]:
    """Config data whose only source uses the folders of ``config``."""
    data: dict[str, Any] = {"schema_version": "2.0.0"}
    if config is not None:
        assert config.reports_root.name == "reports", "reports live in <state_dir>/reports"
        data["state_dir"] = str(config.reports_root.parent)
        data["sources"] = {source: {
            "raw": {"dir": str(config.raw_root)},
            "source_notes": {"dir": str(config.source_root)},
            "summary_notes": {"dir": str(config.summary_root)},
        }}
    return _merge(data, extra)


def write_app_config(
    path: Path, config: PipelineConfig | None = None, **extra: Any,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(app_config(config, **extra)), encoding="utf-8")
    return path
