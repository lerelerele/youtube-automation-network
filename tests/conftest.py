import pytest


@pytest.fixture(autouse=True)
def _no_more_sources(monkeypatch):
    """Tests never go out to look for the story in other sites (test_moresources passes its own pool)."""
    from yan.research import moresources
    monkeypatch.setattr(moresources, "cfg", lambda: {**moresources.DEFAULTS, "enabled": False})
