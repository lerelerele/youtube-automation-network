import contextlib
import types

import pytest

from yan import factory


def test_stop_acts_after_the_current_video_even_if_the_channel_has_more_turns(monkeypatch, tmp_path):
    monkeypatch.setattr(factory, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(factory, "load_channel", lambda s: types.SimpleNamespace(slug=s, cfg={"factory": {"weight": 3}}))
    monkeypatch.setattr(factory, "user_env_from_registry", lambda: None)
    monkeypatch.setattr(factory.export, "export_pending", lambda s: [])
    f = factory.Factory(["ciencia-es"], False, 0)
    for name in ("recover", "resume", "startup", "ensure_services"):
        if hasattr(f, name):
            monkeypatch.setattr(f, name, lambda *a, **k: None)
    made = []

    def turn(ch):
        made.append(ch.slug)
        factory.request_stop()
        return "ready"
    monkeypatch.setattr(f, "turn", turn)
    with pytest.raises(factory.Stop):
        f.run()
    assert len(made) == 1
