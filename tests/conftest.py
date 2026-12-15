import uuid

import pytest

from convertanything import db
from convertanything.config import Settings
from convertanything.converters.base import Options
from convertanything.processes import Context
from convertanything.worker import workspace


@pytest.fixture
def settings(tmp_path):
    settings = Settings(data_dir=tmp_path)
    db.initialize(settings)
    return settings


def new_job(settings, converter="jpeg-png", content=b"", options=None):
    job_id, batch_id = str(uuid.uuid4()), str(uuid.uuid4())
    root = workspace(settings, job_id)
    root.mkdir()
    (root / "source").write_bytes(content)
    db.enqueue(
        settings,
        batch_id,
        [(job_id, converter, "fixture", (options or Options()).model_dump_json())],
    )
    job = db.claim(settings)
    assert job is not None
    return job, Context(settings, job_id, root)
