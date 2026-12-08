"""No paid or live API calls. Every client uses a temporary ledger and MockTransport."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
from threading import Event

import httpx
import pytest

from backend.app.llm import BudgetStop, LLMClient, LLMError, MODEL


def ok(request):
    body = json.loads(request.content)
    assert body["model"] == MODEL
    assert "provider" not in body
    assert request.url.host == "polza.ai"
    assert body["response_format"]["json_schema"]["strict"]
    return httpx.Response(200, json={"id": "gen-test", "usage": {"cost_rub": 0.0416891, "prompt_tokens": 80,
                                     "completion_tokens": 20}, "choices": [{"finish_reason": "stop",
                                     "message": {"content": '{"items":[]}'}}]})


def create(tmp_path, handler=ok, **settings):
    return LLMClient(tmp_path / "budget.sqlite", {"POLZA_API_KEY": "fake", **settings},
                     transport=httpx.MockTransport(handler))


def offline(request):
    pytest.fail("unexpected generation")


def test_cache_spend_and_versions(tmp_path):
    client = create(tmp_path)
    assert client.extract("hash1", "text") == {"items": []}
    restored = create(tmp_path, offline, POLZA_API_KEY="")
    assert restored.extract("hash1", "text") == {"items": []}
    assert restored.last_usage["prompt_tokens"] == 80
    client.extract("hash1", "text", schema_version="2")
    client.extract("hash2", "text", schema_version="2")
    assert client.status()["requests"] == 3
    assert Decimal(client.status()["spent_usd"]) == Decimal("0.0015")
    assert client.status()["reserved_usd"] == "0"


def test_retry_budget(tmp_path, monkeypatch):
    async def no_sleep(_):
        pass

    monkeypatch.setattr("backend.app.llm.asyncio.sleep", no_sleep)
    client = create(tmp_path, lambda _: httpx.Response(429), LLM_MAX_RETRIES="1000")
    with pytest.raises(LLMError, match="429"):
        client.extract("test", "text")
    with pytest.raises(LLMError, match="лимит попыток"):
        client.extract("test", "text")
    assert client.status()["requests"] == 3
    assert client.status()["spent_usd"] == client.status()["reserved_usd"] == "0"


def test_before_send_cap_and_flags(tmp_path):
    with pytest.raises(LLMError):
        create(tmp_path, offline, LLM_BUDGET_USD="2")
    for settings in ({"LLM_EXTRACTION_MODEL": "expensive"},
                     {"POLZA_API_KEY": ""}, {"POLZA_BASE_URL": "https://test.invalid"}):
        client = create(tmp_path, offline, **settings)
        with pytest.raises(LLMError):
            client.extract("doc", "text")
        assert client.status()["requests"] == 0
    client = create(tmp_path, offline, LLM_BUDGET_USD="0.05")
    with pytest.raises(BudgetStop, match="Лимит близок"):
        client.extract("doc", "text")
    assert client.status()["requests"] == 0


@pytest.mark.parametrize("handler", [lambda _: httpx.Response(200, json={"usage": {}}),
                                     lambda _: httpx.Response(503)])
def test_uncertain_failure_stays_reserved(tmp_path, handler):
    client = create(tmp_path, handler)
    with pytest.raises(BudgetStop):
        client.extract("doc", "text")
    assert Decimal(client.status()["reserved_usd"]) > 0
    restored = create(tmp_path, offline)
    with pytest.raises(BudgetStop):
        restored.extract("doc", "text")
    assert restored.status() == client.status()


def test_invalid_output_is_paid_and_not_cached(tmp_path):
    def invalid(request):
        body = ok(request).json()
        body["choices"][0]["message"]["content"] = '{"wrong": true}'
        return httpx.Response(200, json=body)
    client = create(tmp_path, invalid)
    with pytest.raises(LLMError, match="JSON Schema"):
        client.extract("doc", "text")
    assert client.status()["spent_usd"] == "0.0005"
    assert client.status()["reserved_usd"] == "0"


def test_concurrent_reservations_are_serialized(tmp_path):
    started, unblock = Event(), Event()

    def delayed(request):
        started.set()
        assert unblock.wait(4)
        return ok(request)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(create(tmp_path, delayed).extract, "doc1", "text1")
        try:
            assert started.wait(4)
            with pytest.raises(LLMError, match="другой платный"):
                create(tmp_path, offline).extract("doc2", "text2")
        finally:
            unblock.set()
        assert future.result() == {"items": []}
    assert create(tmp_path).status()["requests"] == 1


def test_remote_enrichment_is_row_bound_and_redacted(monkeypatch):
    from backend.app import paid
    from types import SimpleNamespace

    local = {"name": "Чайник Brand K1", "brand": "Brand", "model": "K1", "price": "1200.00",
             "currency": "RUB", "category": "Чайники", "attributes": {},
             "evidence": "Чайник Brand K1\nмощность 2000 Вт\nЦена: 1 200 руб.\nТелефон +7 (999) 123-45-67"}
    remote = {"name": local["name"], "brand": "Brand", "model": "K1", "price": "1200",
              "currency": "руб.", "price_evidence": "1 200 руб.",
              "attributes": [{"name": "Мощность", "value": "2000", "unit": "Вт"},
                             {"name": "Объём", "value": "99", "unit": "л"}]}
    sent = []

    def extract(h, text, ver, reg):
        sent.append(text)
        return {"items": [remote]}

    monkeypatch.setattr(paid, "LLMClient", lambda: SimpleNamespace(extract=extract))
    monkeypatch.setattr(paid, "registry", lambda s, keys: {})
    parsed = {"items": [local], "supplier": "Скрытый поставщик", "inn": "0000000000"}
    row = paid.enrich(SimpleNamespace(file_hash="x"), parsed, None)["items"][0]
    assert "Телефон" not in sent[0] and "Скрытый" not in sent[0] and "0000000000" not in sent[0]
    assert row["attributes"] == {"Мощность": "2000 вт"}
    assert row["price"] == "1200.00"
    remote["price"] = "12000"
    row = paid.enrich(SimpleNamespace(file_hash="x"), parsed, None)["items"][0]
    assert row["price"] is None and row["validation_error"]
    with pytest.raises(LLMError, match="граница"):
        paid.excerpts({"items": [{**local, "evidence": "Неопределённая строка без цены"}]})


def test_application_retries_timeout_and_keeps_reservation(tmp_path, monkeypatch):
    outcomes = [False, True]
    def handle(request):
        if not outcomes.pop(0):
            raise httpx.ReadTimeout("timeout", request=request)
        return ok(request)
    async def no_sleep(_):
        pass

    monkeypatch.setattr("backend.app.llm.asyncio.sleep", no_sleep)
    client = create(tmp_path, handle)
    from backend.app.llm import EXTRACTION
    assert client.structured("extraction","doc","text","1","full-document-v1:application-v1","extract",EXTRACTION) == {"items":[]}
    assert not outcomes
    assert Decimal(client.status()["reserved_usd"]) > 0
    assert Decimal(client.status()["spent_usd"]) == Decimal("0.0005")


def test_full_quotation_retries_truncated_json_with_larger_output(tmp_path):
    limits = []

    def respond(request):
        payload = json.loads(request.content)
        limits.append(payload['max_tokens'])
        response = ok(request).json()
        if len(limits) == 1:
            response['usage']['completion_tokens'] = 4056
            response['choices'][0]['finish_reason'] = 'length'
            response['choices'][0]['message']['content'] = '{"items":['
        return httpx.Response(200, json=response)

    from backend.app.llm import EXTRACTION
    client = create(tmp_path, respond)
    args = ('extraction', 'source', 'КП с длинным ответом', 'v1',
            'full-document-v1:application-v1', 'prompt', EXTRACTION)
    assert client.structured(*args) == {'items': []}
    assert limits == [4096, 8192]
    assert client.structured(*args) == {'items': []}
    assert limits == [4096, 8192]
    assert Decimal(client.status()['spent_usd']) == Decimal('0.001')
