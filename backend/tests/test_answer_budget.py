import importlib.util
from pathlib import Path
from dataclasses import replace
import httpx
import pytest
from noodlekb.answers import AnswerConfig, AnswerError

@pytest.fixture
def accounting(monkeypatch):
    path=Path(__file__).resolve().parents[2]/"scripts"
    monkeypatch.syspath_prepend(str(path))
    import rag_answer_budget
    return rag_answer_budget

def config():
    return AnswerConfig("synthetic-secret", "https://api.deepseek.com", provider_id="deepseek", model="deepseek-flash")

@pytest.mark.parametrize("change", [{"model":"deepseek-v4-pro"},{"base_url":"https://other.example"}])
def test_flash_price_not_used_for_other_models_or_endpoints(accounting,tmp_path,change):
    budget=accounting.AnswerBudget(tmp_path/"budget.json");budget.initialize()
    with pytest.raises(ValueError,match="official_flash"):
        accounting.BudgetedAnswerClient(replace(config(),**change),budget,phase="test")
    assert budget.summary()["attempts"]==0

def test_denial_zero_network_and_failure_keeps_attempt_and_unknown_usage(accounting,tmp_path):
    budget=accounting.AnswerBudget(tmp_path/"budget.json");budget.initialize()
    calls=[]
    def send(request):
        calls.append(request)
        return httpx.Response(500,text="synthetic-provider-detail")
    client=accounting.BudgetedAnswerClient(config(),budget,phase="test",transport=httpx.MockTransport(send))
    messages=[{"role":"user","content":"Return JSON"}]
    with pytest.raises(AnswerError):client.generate(messages,before_send=lambda:False)
    assert calls==[] and budget.summary()["attempts"]==0
    with pytest.raises(AnswerError):client.generate(messages,before_send=lambda:True)
    summary=budget.summary()
    assert len(calls)==1 and summary["attempts"]==1 and summary["failed"]==1
    assert summary["usage_complete"] is False and summary["yuan_estimate"]>0
    with pytest.raises(ValueError,match="exists"):budget.initialize()
