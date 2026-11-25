import asyncio

from app.rag.service import AskService


class Resolver:
    def resolve_query(self, question: str) -> str:
        return question


def make_service() -> AskService:
    service = object.__new__(AskService)
    service.retriever = Resolver()
    return service


def test_meta_question_returns_deterministic_answer():
    result = asyncio.run(make_service().ask("Кто ты?"))
    answer = result.answer
    assert answer.model == "deterministic:meta"
    assert answer.provider == "rules"
    assert answer.refused is False
    assert answer.citations == []
    assert result.chunks == []
    assert "ГОСТ" in answer.answer
    assert "/help" in answer.answer


def test_meta_question_does_not_need_generator():
    service = make_service()
    service.generator = None
    result = asyncio.run(service.ask("Расскажи о своих возможностях?"))
    assert result.answer.model == "deterministic:meta"
