"""Small wall-clock projection for internal jobs; never used for authorization or replay."""
from datetime import datetime

PHASES = ("source", "visual", "plan", "writing", "review", "figures", "save")


def _delta(start, end):
    return max(0, (end - datetime.fromisoformat(start)).total_seconds())


def change_clock(old, *, new_stage, state, previous_update, at):
    # No synthesized timings for legacy jobs or hosted jobs that never used this clock.
    if not old and new_stage not in PHASES:
        return None
    clock = dict(old or {})
    if new_stage == clock.get("active") and state is None:
        return None
    if new_stage is None and state not in {"COMPLETED", "FAILED", "QUEUED"}:
        return None
    elapsed = dict(clock.get("seconds", {}))
    active = clock.get("active")
    if active in PHASES:
        # Worker replacement: do not count offline wall time as execution.
        end = previous_update if state == "RUNNING" else at
        elapsed[active] = elapsed.get(active, 0) + _delta(clock["since"], end)
    clock.update(active=new_stage, since=at.isoformat() if new_stage else None, seconds=elapsed)
    return clock


def public_elapsed_seconds(job, at):
    """Elapsed wall time since durable submission, including pauses and retries."""
    start = job.get("created_at")
    end = job.get("updated_at") if job["state"] in {"COMPLETED", "FAILED", "CANCELLED"} else at
    if start is None or end is None:
        return None
    if isinstance(start, str):
        start = datetime.fromisoformat(start)
    if isinstance(end, str):
        end = datetime.fromisoformat(end)
    return round(max(0, (end - start).total_seconds()), 1)


def public_timing(job, at):
    clock = job["progress"].get("workbench_clock")
    if not clock:
        return None
    elapsed = dict(clock["seconds"])
    active = clock["active"] if job["state"] == "RUNNING" else None
    if active in PHASES:
        elapsed[active] = elapsed.get(active, 0) + _delta(clock["since"], at)
    return {"active":active, "stages":[{"key":stage, "seconds":round(elapsed[stage],1)}
                                      for stage in PHASES if stage in elapsed]}
