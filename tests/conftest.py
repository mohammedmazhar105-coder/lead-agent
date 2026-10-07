from __future__ import annotations

from pathlib import Path

import pytest

from app.database.db import Database


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test.db")
    database.initialize()
    yield database
    database.close()
