"""Private experiment state: exact fingerprints, fail-closed caches and durable budgets."""
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
from uuid import uuid4


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def text_digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def read_json(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("experiment_duplicate_json_keys")
        return result
    return json.loads(Path(path).read_bytes(), object_pairs_hook=unique)


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def exclusive(path):
    """Concurrent runners fail instead of racing or resetting a cumulative ledger."""
    path = Path(str(path) + ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise ValueError("experiment_state_locked") from None
    try:
        os.close(descriptor)
        yield
    finally:
        path.unlink(missing_ok=True)


LIMITS = {
    "embedding": {"attempts": 350, "document_inputs": 1600, "seconds": 1200.0, "estimated_yuan": 5.0},
    "rerank": {"attempts": 80, "pairs": 3200, "estimated_yuan": 5.0},
}


class Budget:
    def __init__(self, path, *, rerank_attempt_limit=80):
        if type(rerank_attempt_limit) is not int or rerank_attempt_limit < 1:
            raise ValueError("experiment_budget_invalid_limit")
        self.path = Path(path)
        self.limits = {kind: dict(values) for kind, values in LIMITS.items()}
        self.limits["rerank"]["attempts"] = rerank_attempt_limit

    def initialize(self):
        with exclusive(self.path):
            if self.path.exists():
                raise ValueError("experiment_budget_already_exists")
            atomic_json(self.path, {"version": 1, "limits": self.limits, "events": []})

    def _state(self):
        state = read_json(self.path)
        if (not isinstance(state, dict) or state.get("version") != 1 or state.get("limits") != self.limits
                or not isinstance(state.get("events"), list)):
            raise ValueError("experiment_budget_invalid")
        for event in state["events"]:
            if event.get("kind") not in LIMITS or event.get("status") not in {"pending", "ok", "failed"}:
                raise ValueError("experiment_budget_invalid")
            for key in ("document_inputs", "pairs", "estimated_yuan", "seconds"):
                value = event.get(key, 0)
                if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                    raise ValueError("experiment_budget_invalid")
        return state

    @staticmethod
    def totals(state, kind):
        events = [e for e in state["events"] if e["kind"] == kind]
        return {"attempts": len(events), **{key: sum(e.get(key, 0) for e in events)
                for key in LIMITS[kind] if key != "attempts"}}

    def preflight(self, kind, *, attempts=1, document_inputs=0, pairs=0, seconds=30.0,
                  estimated_yuan=0.0, reserve_attempts=0, reserve_pairs=0):
        state = self._state()
        totals = self.totals(state, kind)
        addition = {"attempts": attempts + reserve_attempts, "document_inputs": document_inputs,
                    "pairs": pairs + reserve_pairs, "seconds": seconds, "estimated_yuan": estimated_yuan}
        if any(type(value) not in (int, float) or not math.isfinite(value) or value < 0 for value in addition.values()):
            raise ValueError("experiment_budget_invalid_reservation")
        if any(totals[key] + addition[key] > limit for key, limit in self.limits[kind].items()):
            raise ValueError("experiment_budget_exhausted")
        return totals

    def reserve(self, kind, *, document_inputs=0, pairs=0, estimated_yuan=0.0, fingerprint,
                reserve_attempts=0, reserve_pairs=0, profile_id=None, new_profile=False):
        with exclusive(self.path):
            self.preflight(kind, document_inputs=document_inputs, pairs=pairs, estimated_yuan=estimated_yuan,
                           reserve_attempts=reserve_attempts, reserve_pairs=reserve_pairs)
            state = self._state()
            profiles = {e.get("profile_id") for e in state["events"] if e["kind"] == kind
                        and (kind == "rerank" or e.get("new_profile")) and e.get("profile_id")}
            if profile_id and (kind == "rerank" or new_profile):
                profiles.add(profile_id)
                if len(profiles) > (1 if kind == "rerank" else 2):
                    raise ValueError("experiment_profile_count_exhausted")
            identity = uuid4().hex
            state["events"].append({"id": identity, "kind": kind, "status": "pending",
                "document_inputs": document_inputs, "pairs": pairs, "estimated_yuan": estimated_yuan,
                "seconds": 30.0, "fingerprint": fingerprint, "usage": "unknown",
                "profile_id": profile_id, "new_profile": new_profile})
            atomic_json(self.path, state)
            return identity

    def finish(self, identity, *, seconds, usage="unknown", error=None):
        with exclusive(self.path):
            state = self._state()
            event = next(e for e in state["events"] if e["id"] == identity)
            if event["status"] != "pending" or not math.isfinite(seconds) or seconds < 0:
                raise ValueError("experiment_budget_invalid_completion")
            event.update(status="failed" if error else "ok", seconds=seconds, usage=usage, error=error)
            atomic_json(self.path, state)

    def summary(self):
        state = self._state()
        return {kind: self.totals(state, kind) for kind in LIMITS}


def valid_vector(vector, dimensions):
    if (not isinstance(vector, list) or len(vector) != dimensions
            or any(type(x) not in (int, float) or not math.isfinite(x) for x in vector)
            or not any(vector)):
        raise ValueError("experiment_invalid_vector")
    return [float(x) for x in vector]


class VectorCache:
    def __init__(self, path):
        self.path = Path(path)

    def _state(self):
        state = read_json(self.path) if self.path.exists() else {"version": 1, "entries": {}}
        if state.get("version") != 1 or not isinstance(state.get("entries"), dict):
            raise ValueError("experiment_cache_invalid")
        return state

    def get(self, fingerprint, *, authorize):
        authorize()  # Includes live permissions/revision/view/input, even for hits.
        entry = self._state()["entries"].get(digest(fingerprint))
        if entry is None:
            return None
        if entry.get("fingerprint") != fingerprint or digest(entry.get("vector")) != entry.get("vector_sha256"):
            raise ValueError("experiment_cache_fingerprint_changed")
        return valid_vector(entry["vector"], fingerprint["profile"]["dimensions"])

    def put(self, fingerprint, vector, *, authorize, provenance):
        authorize()
        vector = valid_vector(vector, fingerprint["profile"]["dimensions"])
        with exclusive(self.path):
            state = self._state()
            key = digest(fingerprint)
            previous = state["entries"].get(key)
            if previous is not None and (previous["fingerprint"] != fingerprint or previous["vector"] != vector):
                raise ValueError("experiment_cache_conflicting_vector")
            state["entries"][key] = {"fingerprint": fingerprint, "vector": vector,
                "vector_sha256": digest(vector), "provenance": provenance}
            atomic_json(self.path, state)
        return vector
