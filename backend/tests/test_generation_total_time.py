from datetime import datetime, timedelta, timezone

import pytest

from noodlekb.generation_timing import public_elapsed_seconds


@pytest.mark.parametrize("state", ["QUEUED", "RUNNING"])
def test_elapsed_includes_queue_and_recovery_wait(state):
    created = datetime(2026, 12, 8, tzinfo=timezone.utc)
    job = {"state": state, "created_at": created, "updated_at": created + timedelta(seconds=20)}
    assert public_elapsed_seconds(job, created + timedelta(seconds=53.1)) == 53.1


@pytest.mark.parametrize("state", ["COMPLETED", "FAILED", "CANCELLED"])
def test_elapsed_stops_at_terminal_update(state):
    created = datetime(2026, 12, 8, tzinfo=timezone.utc)
    job = {"state": state, "created_at": created.isoformat(),
           "updated_at": (created + timedelta(seconds=61.2)).isoformat()}
    assert public_elapsed_seconds(job, created + timedelta(days=1)) == 61.2


def test_elapsed_without_created_time_is_unknown():
    assert public_elapsed_seconds({"state": "QUEUED"}, datetime.now(timezone.utc)) is None
