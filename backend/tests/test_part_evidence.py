"""Route-local choices and code-owned question bindings, without providers or DB."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier, Event, current_thread
from types import SimpleNamespace
from uuid import UUID

import pytest
from noodlekb.answers import AnswerConfig, AnswerError, AnswerResult
from noodlekb.errors import KnowledgeError
from noodlekb.part_evidence import select_part_evidence


class Choices:
    config = AnswerConfig("synthetic", "https://synthetic.invalid/v1", model="fixture")
    _transport = object()  # Unknown injected transports retain the serial path.
    def __init__(self, payloads): self.payloads,self.calls=payloads,[]
    def generate(self,messages,*,before_send):
        if before_send() is False:raise AnswerError("answer_not_authorized")
        self.calls.append(messages)
        question=json.loads(messages[-1]["content"])["current_question"]
        payload=self.payloads[question]
        if isinstance(payload,Exception):raise payload
        return AnswerResult(payload,{"tokens":1},.01,self.config.model)


def unit(key,origins=None,line=None):
    line=line or int(key[1:])+1
    identity={k:str(UUID(int=i)) for i,k in enumerate(("file_id","revision_id","view_id"),1)}
    return {"text":"Actual saved source "+key,"origin_chunk_ids":origins or [key],
        "source_path":"source.md","section_path":[],"citation":{
        "citation_id":key,**identity,"locator":{"kind":"markdown","start_line":line,"end_line":line},
        "read_args":identity|{"line_start":line,"line_end":line}}}


def route(question,*chunks):
    return {"part":{"question":question,"zh":question,"en":question},
            "matches":[{"chunk_id":c} for c in chunks]}


def choice(ids,status="matched"):return {"status":status,"selected_ids":ids}


def test_shared_source_gets_ordinals_from_routes_and_only_own_candidates_are_sent():
    provider=Choices({"Q1":choice(["E1"]),"Q2":choice(["E1"])})
    shared=unit("E1",["a","b"])
    result,audit=select_part_evidence(provider,"Original scope; do not invent C.",
        {"units":[shared,unit("E2",["unrelated"])]},[route("Q1","a"),route("Q2","b")],counter=len)
    assert result["questions"]==["Q1","Q2"] and result["status"]=="matched"
    assert len(result["results"])==1 and result["results"][0]["supports"]==[1,2]
    assert audit["selected_ids"]==["E1"]
    for sent in provider.calls:
        data=json.loads(sent[-1]["content"])
        assert data["original_query"]=="Original scope; do not invent C."
        assert [e["id"] for e in data["evidence"]]==["E1"]
        assert "supports" not in data and "question_id" not in data


def test_a_model_cannot_select_a_real_id_from_another_route():
    provider=Choices({"Q1":choice(["E2"]),"Q2":choice(["E2"])})
    with pytest.raises(KnowledgeError,check=lambda e:e.code=="EVIDENCE_INVALID_RESPONSE"):
        select_part_evidence(provider,"Q",{"units":[unit("E1"),unit("E2")]},
            [route("Q1","E1"),route("Q2","E2")],counter=len)


@pytest.mark.parametrize("statuses,expected",[
    (("matched","matched"),"matched"),(("matched","partial"),"partial"),
    (("matched","no_match"),"partial"),(("no_match","no_match"),"no_match")])
def test_overall_status_uses_route_judgments_not_number_coverage(statuses,expected):
    provider=Choices({q:choice([] if status=="no_match" else [key],status)
        for q,key,status in zip(("Q1","Q2"),("E1","E2"),statuses)})
    result,_=select_part_evidence(provider,"Q",{"units":[unit("E1"),unit("E2")]},
        [route("Q1","E1"),route("Q2","E2")],counter=len)
    assert result["status"]==expected
    if expected=="no_match":assert result=={"status":"no_match","results":[]}


def test_budget_losing_an_entire_route_is_not_semantic_no_match():
    provider=Choices({})
    with pytest.raises(KnowledgeError,check=lambda e:e.code=="EVIDENCE_BUDGET_TOO_SMALL"):
        select_part_evidence(provider,"Q",{"units":[unit("E1")]},
            [route("Q1","E1"),route("Q2","E2")],counter=len)
    assert not provider.calls


def test_empty_route_skips_model_but_prevents_false_complete_status():
    provider=Choices({"Q1":choice(["E1"])})
    result,audit=select_part_evidence(provider,"Q",{"units":[unit("E1")]},
        [route("Q1","E1"),route("Q2")],counter=len)
    assert result["status"]=="partial" and len(provider.calls)==1
    assert audit["parts"][1]["usage"]=="not_requested"


def test_final_union_is_not_truncated_to_five_and_same_text_different_position_is_not_merged():
    units=[unit("E"+str(i)) for i in range(10)]
    for u in units:u["text"]="Identical words at different positions."
    provider=Choices({"Q1":choice([u["citation"]["citation_id"] for u in units[:5]]),
                      "Q2":choice([u["citation"]["citation_id"] for u in units[5:]])})
    result,_=select_part_evidence(provider,"Q",{"units":units},
        [route("Q1",*[u["citation"]["citation_id"] for u in units[:5]]),
         route("Q2",*[u["citation"]["citation_id"] for u in units[5:]])],counter=len)
    assert len(result["results"])==10
    assert all(r["supports"]==[1] for r in result["results"][:5])
    assert all(r["supports"]==[2] for r in result["results"][5:])


@pytest.mark.parametrize("payload",[
    {"status":"matched","selected_ids":["E1","E1"]},
    {"status":"no_match","selected_ids":["E1"]},
    {"status":"matched","selected_ids":[]},
    {"status":"matched","selected_ids":[True]},
    {"status":"matched","selected_ids":["E1"],"supports":[1]},
])
def test_invalid_choices_are_errors(payload):
    with pytest.raises(KnowledgeError,check=lambda e:e.code=="EVIDENCE_INVALID_RESPONSE"):
        select_part_evidence(Choices({"Q1":payload}),"Q",{"units":[unit("E1")]},[route("Q1","E1")],counter=len)


def test_parallel_network_calls_overlap_and_hooks_remain_serialized():
    entered=Barrier(2)
    class Parallel(Choices):
        parallel_safe=True
        def generate(self,messages,*,before_send):
            assert before_send() is not False
            entered.wait(timeout=2)
            question=json.loads(messages[-1]["content"])["current_question"]
            return AnswerResult(self.payloads[question],{},.01,self.config.model)
    provider=Parallel({"Q1":choice(["E1"]),"Q2":choice(["E2"])})
    seen=[]
    result,audit=select_part_evidence(provider,"Q",{"units":[unit("E1"),unit("E2")]},
        [route("Q1","E1"),route("Q2","E2")],counter=len,before_send=lambda messages:seen.append(messages))
    assert result["status"]=="matched" and audit["execution_mode"]=="parallel" and len(seen)==2


def test_failed_route_waits_for_already_sent_sibling_and_never_returns_subset():
    second_started,first_failed,finish_second=Event(),Event(),Event()
    class Parallel(Choices):
        parallel_safe=True
        def generate(self,messages,*,before_send):
            assert before_send() is not False
            question=json.loads(messages[-1]["content"])["current_question"]
            if question=="Q1":
                assert second_started.wait(timeout=2)
                first_failed.set()
                raise AnswerError("answer_provider_http_error")
            second_started.set()
            assert finish_second.wait(timeout=2)
            return AnswerResult(choice(["E2"]),{},.01,self.config.model)
    def run():return select_part_evidence(Parallel({}),"Q",{"units":[unit("E1"),unit("E2")]},
        [route("Q1","E1"),route("Q2","E2")],counter=len)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(run)
        assert first_failed.wait(timeout=2)
        assert not future.done()
        finish_second.set()
        with pytest.raises(KnowledgeError,check=lambda e:e.code=="EVIDENCE_ANSWER_PROVIDER_HTTP_ERROR"):
            future.result(timeout=2)


def test_fast_path_keeps_original_single_call_and_string_supports(monkeypatch):
    from noodlekb import rag_search
    source=unit("E1")
    hit={"chunk_id":"E1","section_path":[]}
    identity=tuple(source["citation"][k] for k in ("file_id","revision_id","view_id"))
    scope=SimpleNamespace(eligible_files=1,indexed_files=1,index_profile_hash="fixed",timing={},
        vector=lambda vector,limit:[hit],source_metadata={identity:{"relative_path":"source.md"}})
    class Original(Choices):
        def generate(self,messages,*,before_send):
            assert before_send() is not False;self.calls.append(messages)
            return AnswerResult({"status":"matched","selections":[{"id":"E1","supports":["the original fact"]}]},{},.01,self.config.model)
    answer=Original({});embeddings=[]
    def embed(texts,**kwargs):
        embeddings.append(texts);assert kwargs["before_send"]() is not False
        return SimpleNamespace(vectors=[[1.0]],usage={})
    service=SimpleNamespace(_require_running=lambda:None,embedding_client=SimpleNamespace(embed=embed),
        answer_client=answer,rerank_client=None,allow_query_cloud=True,allow_generation_cloud=True,
        answer_token_counter=len,index_profile=SimpleNamespace(tokenizer=None),embedding_before_send=None,answer_before_send=None)
    monkeypatch.setattr(rag_search,"build_context",lambda *a,**k:{"units":[source]})
    monkeypatch.setattr(rag_search,"select_part_evidence",lambda *a,**k:pytest.fail("fast must not select per part"))
    result,_=rag_search.search_knowledge(service,"original Q",preset="fast",scope=scope,allow_evidence_cloud=True)
    assert embeddings==[["original Q"]] and len(answer.calls)==1
    assert set(result)=={"status","results"} and result["results"][0]["supports"]==["the original fact"]



def test_unmarked_custom_selector_without_transport_runs_serially():
    class UnknownSelector:
        config = Choices.config
        def __init__(self): self.active, self.peak_active, self.threads = 0, 0, []
        def generate(self, messages, *, before_send):
            assert before_send() is not False
            self.active += 1
            self.peak_active = max(self.peak_active, self.active)
            self.threads.append(current_thread().name)
            try:
                evidence = json.loads(messages[-1]["content"])["evidence"]
                return AnswerResult(choice([evidence[0]["id"]]), {}, .01, self.config.model)
            finally:
                self.active -= 1
    provider = UnknownSelector()
    result, audit = select_part_evidence(provider, "Q", {"units": [unit("E1")]},
        [route("Q1", "E1"), route("Q2", "E1")], counter=len)
    assert audit["execution_mode"] == "serial"
    assert provider.peak_active == 1 and provider.threads == [current_thread().name] * 2
    assert result["results"][0]["supports"] == [1, 2]
