"""Every test gets a fresh SQLite database in a temporary folder, so tests never touch PostgreSQL."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def db(tmp_path, monkeypatch):
    from sqlalchemy.orm import sessionmaker

    from regtrace import db as dbmod
    from regtrace import models  # noqa: F401
    from regtrace import worker

    engine = dbmod.make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    dbmod.Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(dbmod, "SessionLocal", Session)
    monkeypatch.setattr(worker, "SessionLocal", Session)
    session = Session()
    yield session
    session.close()
    engine.dispose()
