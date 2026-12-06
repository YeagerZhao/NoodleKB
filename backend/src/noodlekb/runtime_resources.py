"""Local startup work and ownership-based provider cleanup; no cloud warmup."""
from time import perf_counter


def warm_local_runtime(service):
    from .lexical import lexical_tokens
    from .context_service import context_counter
    sample = "本地知识检索 SVM 公式与条件"
    started = perf_counter()
    lexical_tokens(sample)
    split_done = perf_counter()
    context_counter(service)(sample)
    finished = perf_counter()
    return {"lexical_seconds": split_done-started, "counter_seconds": finished-split_done,
            "total_seconds": finished-started, "cloud_requests": 0}


def close_provider_clients(*clients):
    seen, first_error = set(), None
    for client in clients:
        if client is None or id(client) in seen:
            continue
        seen.add(id(client))
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception as error:
                first_error = first_error or error
    if first_error is not None:
        raise first_error
