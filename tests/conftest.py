import pytest


@pytest.fixture(autouse=True)
def refuse_genai_bridge_configuration(tmp_path, monkeypatch):
    """Connections come only from this application's config; Bridge files are never read."""

    def refuse(*args, **kwargs):
        raise AssertionError("GenAI Bridge configuration must not be loaded")

    monkeypatch.setattr("tkn_genai_bridge.config.load_config", refuse)
    monkeypatch.setattr(
        "tkn_genai_bridge.config.user_config_path", lambda: tmp_path / "bridge.yaml"
    )
