import pytest


@pytest.fixture(autouse=True)
def _isolated_blondie_cache(tmp_path_factory, monkeypatch):
    """Keep the on-disk index cache out of the real user profile during tests."""
    monkeypatch.setenv("BLONDIE_CACHE_DIR", str(tmp_path_factory.mktemp("blondie-cache")))
