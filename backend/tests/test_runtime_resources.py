"""Startup local work and safe ownership cleanup do not send data."""
from types import SimpleNamespace
import pytest
from noodlekb.runtime_resources import warm_local_runtime, close_provider_clients


def test_warmup_only_uses_public_local_sample(monkeypatch):
    seen = []
    monkeypatch.setattr("noodlekb.lexical.lexical_tokens", lambda text:seen.append(("lexical",text)) or ["term"])
    counter = lambda text:seen.append(("counter",text)) or len(text)
    service = SimpleNamespace(answer_token_counter=counter, index_profile=SimpleNamespace(tokenizer=None))
    timing = warm_local_runtime(service)
    assert [name for name,_ in seen] == ["lexical","counter"]
    assert seen[0][1] == seen[1][1] and seen[0][1]
    assert timing["cloud_requests"] == 0 and timing["total_seconds"] >= 0


def test_cleanup_deduplicates_clients_and_continues_after_failure():
    seen = []
    class Broken:
        def close(self):
            seen.append("broken")
            raise RuntimeError("synthetic cleanup failure")
    class Good:
        def close(self):seen.append("good")
    broken, good = Broken(), Good()
    with pytest.raises(RuntimeError, match="synthetic cleanup failure"):
        close_provider_clients(None, broken, good, good)
    assert seen == ["broken", "good"]


@pytest.mark.parametrize("stop_fails", [False, True])
def test_terminal_service_close_releases_owned_pools_even_without_live_guard(stop_fails):
    from noodlekb.service import FileService
    events = []
    class Client:
        def close(self):events.append("client")
    client = Client()
    service = FileService.__new__(FileService)
    service.embedding_client = service.answer_client = client
    service.rerank_client = service.translation_client = None
    service.planning_client = Client()
    def stop():
        events.append("stop")
        if stop_fails:raise RuntimeError("synthetic lost DB guard")
    service.stop = stop
    if stop_fails:
        with pytest.raises(RuntimeError, match="synthetic lost DB guard"):service.close()
    else:
        service.close()
    assert events == ["stop", "client", "client"]
