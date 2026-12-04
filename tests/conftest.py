import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    import app.http
    monkeypatch.setattr(app.http, "sleep", lambda s: None)
