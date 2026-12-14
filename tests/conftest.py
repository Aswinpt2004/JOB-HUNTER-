import pytest

from jobpilot import db


@pytest.fixture(autouse=True)
def temp_db(tmp_path):
    db.use_database(tmp_path / "test.sqlite3")
    db.init()
    yield
    db.use_database(None)
