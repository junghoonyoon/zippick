"""Unit tests keep production shared facts separate from test fixtures."""
import os
import pytest

os.environ.setdefault("ZIPPICK_DATA_MODE", "isolated")


@pytest.fixture(autouse=True)
def isolated_jev_cache(tmp_path, monkeypatch):
    import reconstruction_ai
    monkeypatch.setattr(reconstruction_ai, 'DB_PATH', tmp_path / 'reconstruction_ai.sqlite3')
    # Unit tests never spend API credits or run jobs against fixture apartments.
    monkeypatch.setattr(reconstruction_ai, 'request', lambda *args, **kwargs: False)
    monkeypatch.setattr(reconstruction_ai, '_station', lambda *args: {})
    monkeypatch.setattr(reconstruction_ai, '_development', lambda *args: {'status':'not_found'})
