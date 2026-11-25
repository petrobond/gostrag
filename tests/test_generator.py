import asyncio
import json
from types import SimpleNamespace

import pytest

from app.rag.generator import (
    AnswerFormatError,
    Generator,
    _parse_json,
    _resolve_chunk,
    looks_like_raw_json,
)

CHUNKS = [
    {
        "gost_number": "ГОСТ Р 72663—2026",
        "clause": "8.2",
        "clause_title": "Показатели качества прецизионности",
        "page": 17,
        "text": "Показатели Acc-I-1 и Acc-I-2",
    },
    {
        "gost_number": "ГОСТ Р 59926—2021",
        "clause": "Приложение A",
        "clause_title": "",
        "page": 50,
        "text": "Текст приложения",
    },
    {
        "gost_number": "ГОСТ Р 59926—2021",
        "clause": "A.1",
        "clause_title": "Структура комплекса",
        "page": 50,
        "text": "Текст подпункта A.1",
    },
]


def test_parse_plain_json():
    assert _parse_json('{"answer": "ok"}')["answer"] == "ok"


def test_parse_markdown_json():
    assert _parse_json('```json\n{"refused": true}\n```')["refused"] is True


def test_parse_json_with_prefix():
    assert _parse_json('Ответ: {"confidence": 0.5} конец')["confidence"] == 0.5


def test_parse_double_encoded_json():
    payload = json.dumps(json.dumps({"answer": "ok", "refused": False}, ensure_ascii=False))
    assert _parse_json(payload)["answer"] == "ok"


def test_parse_json_with_literal_newlines():
    payload = '{"answer": "line1\nline2", "refused": false}'
    assert _parse_json(payload)["answer"] == "line1\nline2"


def test_parse_invalid_returns_empty():
    assert _parse_json("не json") == {}


def test_resolve_clause_with_page_suffix():
    chunk = _resolve_chunk(CHUNKS, "ГОСТ Р 59926—2021", "Приложение A, страница 50", "")
    assert chunk is not None
    assert chunk["clause"] == "Приложение A"


def test_resolve_clause_number_with_prefix():
    chunk = _resolve_chunk(CHUNKS, "ГОСТ Р 72663-2026", "пункт 8.2, страница 17", "")
    assert chunk is not None
    assert chunk["clause"] == "8.2"


def test_resolve_appendix_subclause():
    chunk = _resolve_chunk(CHUNKS, "ГОСТ Р 59926—2021", "A.1", "")
    assert chunk is not None
    assert chunk["clause"] == "A.1"


def test_resolve_by_quote():
    chunk = _resolve_chunk(CHUNKS, "ГОСТ Р 72663—2026", "таблица прецизионности", "Показатели Acc-I-1")
    assert chunk is not None
    assert chunk["clause"] == "8.2"


def test_resolve_unknown_returns_none():
    assert _resolve_chunk(CHUNKS, "ГОСТ Р 1—2000", "1.1", "") is None


class FakeChain:
    def __init__(self, outputs: list[str]) -> None:
        self._outputs = iter(outputs)
        self.calls: list[dict] = []
        self.settings = SimpleNamespace(
            answer_max_tokens=3200,
            answer_repair_max_tokens=2000,
        )

    async def chat(self, messages: list[dict], **kwargs):
        self.calls.append({"messages": messages, "kwargs": kwargs})
        content = next(self._outputs)
        return SimpleNamespace(
            content=content,
            model="fake-model",
            provider="fake",
            tokens_in=1,
            tokens_out=2,
        )


def test_looks_like_raw_json_detects_service_payload():
    assert looks_like_raw_json('{"answer": "text"}')
    assert looks_like_raw_json('  {"refused": true}')
    assert not looks_like_raw_json("В стандарте указано: {пример}.")


def test_generator_accepts_valid_json():
    chain = FakeChain(['{"answer": "Ответ", "citations": []}'])
    answer = asyncio.run(Generator(chain).generate("Что такое ИИ?", []))
    assert answer.answer == "Ответ"
    assert len(chain.calls) == 1
    assert chain.calls[0]["kwargs"]["max_tokens"] > 1200


def test_generator_repairs_truncated_json_once():
    chain = FakeChain(
        [
            '{"answer": "обрезанный ответ"',
            '{"answer": "исправленный ответ", "citations": []}',
        ]
    )
    answer = asyncio.run(Generator(chain).generate("Что такое ИИ?", []))
    assert answer.answer == "исправленный ответ"
    assert len(chain.calls) == 2
    assert chain.calls[0]["kwargs"]["max_tokens"] > 1200
    assert chain.calls[1]["kwargs"]["max_tokens"] == 2000
    assert chain.calls[1]["kwargs"]["temperature"] == 0.0
    assert any(
        message["role"] == "user"
        and "валидный JSON" in message["content"]
        for message in chain.calls[1]["messages"]
    )


def test_generator_rejects_truncated_json_after_repair():
    chain = FakeChain(
        [
            '{"answer": "обрезанный ответ"',
            '{"answer": "всё ещё обрезанный"',
        ]
    )
    with pytest.raises(AnswerFormatError) as error:
        asyncio.run(Generator(chain).generate("Что такое ИИ?", []))
    assert error.value.reason == "truncated_or_invalid_json"
    assert len(chain.calls) == 2


def test_generator_rejects_invalid_citation_page():
    chain = FakeChain(
        [
            '{"answer": "Ответ", "citations": [{"gost": "ГОСТ", "page": "стр. 5"}]}',
            '{"answer": "Ответ", "citations": []}',
        ]
    )
    answer = asyncio.run(Generator(chain).generate("Что такое ИИ?", []))
    assert answer.answer == "Ответ"
    assert len(chain.calls) == 2


def test_generator_rejects_embedded_answer_json():
    chain = FakeChain(
        [
            '{"answer": "{\\"answer\\": \\"вложенный\\"}", "citations": []}',
            '{"answer": "{\\"answer\\": \\"вложенный\\"}", "citations": []}',
        ]
    )
    with pytest.raises(AnswerFormatError) as error:
        asyncio.run(Generator(chain).generate("Что такое ИИ?", []))
    assert error.value.reason == "embedded_json"
