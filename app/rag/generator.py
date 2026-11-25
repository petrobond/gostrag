from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from app.llm.chain import LLMChain, classify
from app.rag.prompts import REPAIR_INSTRUCTION, SYSTEM_PROMPT, USER_TEMPLATE, format_documents

log = logging.getLogger(__name__)

JSON_RE = re.compile(r"\{.*\}", re.DOTALL)
RAW_JSON_ANSWER_RE = re.compile(
    r'^\s*\{\s*["\']?(?:answer|refused|confidence|general_knowledge)["\']?\s*:',
    re.IGNORECASE,
)
WS_RE = re.compile(r"\s+")
CLAUSE_IN_TEXT_RE = re.compile(r"(\d+(?:\.\d+){1,4})")
APPENDIX_CLAUSE_IN_TEXT_RE = re.compile(r"\b([A-ZА-ЯЁ]\.\d+(?:\.\d+)*)\b")
APPENDIX_IN_TEXT_RE = re.compile(r"приложение\s+([А-ЯA-ZЁ]{1,2})", re.IGNORECASE)
GOST_SEP_RE = re.compile(r"[\s—–-]+")


def _norm(text: str) -> str:
    return WS_RE.sub(" ", text.lower()).strip()


def _norm_gost(value: str) -> str:
    return GOST_SEP_RE.sub("", value or "").lower()


def _clause_key(value: str) -> str:
    """Extract a clause number or appendix letter from free-form model output."""
    appendix_clause = APPENDIX_CLAUSE_IN_TEXT_RE.search(value or "")
    if appendix_clause:
        return appendix_clause.group(1)
    appendix = APPENDIX_IN_TEXT_RE.search(value or "")
    if appendix:
        return f"Приложение {appendix.group(1).upper()}"
    match = CLAUSE_IN_TEXT_RE.search(value or "")
    return match.group(1) if match else (value or "").strip()


def _resolve_chunk(chunks: list[dict], gost: str, clause: str, quote: str) -> dict | None:
    """Map a model citation onto the chunk it actually refers to."""
    norm = _norm_gost(gost)
    same_doc = [chunk for chunk in chunks if _norm_gost(chunk["gost_number"]) == norm]
    if not same_doc and len(chunks) == 1:
        same_doc = chunks
    key = _clause_key(clause)
    for chunk in same_doc:
        if chunk["clause"] == key:
            return chunk
    for chunk in same_doc:
        if chunk["clause"].startswith(key + ".") or key.startswith(chunk["clause"] + "."):
            return chunk
    title_key = _norm(clause)
    if title_key:
        for chunk in same_doc:
            if title_key and title_key in _norm(chunk.get("clause_title", "")):
                return chunk
    if quote:
        norm_quote = _norm(quote)
        for chunk in same_doc:
            if norm_quote and norm_quote in _norm(chunk["text"]):
                return chunk
    return None


@dataclass(slots=True)
class Citation:
    gost: str
    clause: str
    page: int
    quote: str = ""
    file: str = ""
    valid: bool = False
    page_valid: bool = False
    quote_valid: bool = False


@dataclass(slots=True)
class Answer:
    answer: str
    citations: list[Citation] = field(default_factory=list)
    confidence: float = 0.0
    refused: bool = False
    general_knowledge: bool = False
    missing: list[str] = field(default_factory=list)
    model: str = ""
    provider: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    raw: str = ""


class AnswerFormatError(RuntimeError):
    """The model returned a payload that must not be shown to a user."""

    def __init__(
        self,
        reason: str,
        *,
        model: str = "",
        provider: str = "",
        raw_length: int = 0,
    ) -> None:
        super().__init__(f"invalid answer payload: {reason}")
        self.reason = reason
        self.model = model
        self.provider = provider
        self.raw_length = raw_length


def looks_like_raw_json(text: str) -> bool:
    """Detect service JSON accidentally placed in the user-visible answer."""
    return bool(RAW_JSON_ANSWER_RE.match((text or "").strip()))


def _parse_json(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    candidates = [cleaned]
    match = JSON_RE.search(cleaned)
    if match:
        candidates.append(match.group(0))
    for candidate in candidates:
        try:
            data = json.loads(candidate, strict=False)
        except json.JSONDecodeError:
            continue
        if isinstance(data, str):
            try:
                data = json.loads(data, strict=False)
            except json.JSONDecodeError:
                continue
        if isinstance(data, dict):
            return data
    return {}


def _as_bool(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "да"}:
            return True
        if normalized in {"false", "0", "no", "нет"}:
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _as_float(value: object, default: float = 0.0) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _validated_payload(text: str) -> dict | None:
    data = _parse_json(text)
    if not isinstance(data, dict) or not data:
        return None
    answer = data.get("answer")
    if not isinstance(answer, str) or not answer.strip() or looks_like_raw_json(answer):
        return None
    citations = data.get("citations", [])
    if citations is None:
        citations = []
    if not isinstance(citations, list) or any(
        not isinstance(item, dict) for item in citations
    ):
        return None
    for item in citations:
        try:
            item["page"] = int(item.get("page", 0) or 0)
        except (TypeError, ValueError):
            return None
    missing = data.get("missing", [])
    if missing is None:
        missing = []
    if isinstance(missing, str):
        missing = [missing]
    if not isinstance(missing, list):
        return None
    data["answer"] = answer
    data["citations"] = citations
    data["confidence"] = _as_float(data.get("confidence"), 0.0)
    data["refused"] = _as_bool(data.get("refused"), False)
    data["general_knowledge"] = _as_bool(data.get("general_knowledge"), False)
    data["missing"] = [str(item) for item in missing]
    return data


def _invalid_reason(text: str) -> str:
    if not (text or "").strip():
        return "empty_response"
    data = _parse_json(text)
    if not data:
        return "truncated_or_invalid_json"
    answer = data.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return "empty_answer"
    if looks_like_raw_json(answer):
        return "embedded_json"
    return "schema"


class Generator:
    def __init__(self, chain: LLMChain) -> None:
        self.chain = chain

    def _max_tokens(self, complexity: str) -> int:
        settings = getattr(self.chain, "settings", None)
        configured = int(getattr(settings, "answer_max_tokens", 3200) or 3200)
        if complexity == "simple":
            return min(configured, 2600)
        if complexity == "medium":
            return min(configured, 3000)
        return configured

    def _repair_max_tokens(self) -> int:
        settings = getattr(self.chain, "settings", None)
        return int(getattr(settings, "answer_repair_max_tokens", 2000) or 2000)

    @staticmethod
    def _repair_messages(
        messages: list[dict],
        invalid_text: str,
    ) -> list[dict]:
        return [
            *messages,
            {"role": "assistant", "content": (invalid_text or "")[:8000]},
            {"role": "user", "content": REPAIR_INSTRUCTION},
        ]

    async def generate(self, question: str, chunks: list[dict]) -> Answer:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": USER_TEMPLATE.format(
                    documents=format_documents(chunks), question=question
                ),
            },
        ]
        complexity = classify(question)
        result = await self.chain.chat(
            messages,
            complexity=complexity,
            max_tokens=self._max_tokens(complexity),
        )
        data = _validated_payload(result.content)
        if data is None:
            log.warning(
                "answer_format_invalid reason=%s model=%s provider=%s raw_length=%s attempt=1",
                _invalid_reason(result.content),
                result.model,
                result.provider,
                len(result.content),
            )
            result = await self.chain.chat(
                self._repair_messages(messages, result.content),
                complexity=complexity,
                max_tokens=self._repair_max_tokens(),
                temperature=0.0,
            )
            data = _validated_payload(result.content)
        if data is None:
            reason = _invalid_reason(result.content)
            log.warning(
                "answer_format_invalid reason=%s model=%s provider=%s raw_length=%s attempt=2",
                reason,
                result.model,
                result.provider,
                len(result.content),
            )
            raise AnswerFormatError(
                reason,
                model=result.model,
                provider=result.provider,
                raw_length=len(result.content),
            )

        allowed: list[dict] = chunks
        citations: list[Citation] = []
        seen_keys: set[tuple[str, str]] = set()
        for item in data.get("citations", []) or []:
            gost = str(item.get("gost", ""))
            clause = str(item.get("clause", ""))
            quote = str(item.get("quote", ""))
            chunk = _resolve_chunk(allowed, gost, clause, quote)
            if chunk is None:
                citations.append(
                    Citation(
                        gost=gost,
                        clause=clause,
                        page=int(item.get("page", 0) or 0),
                        quote=quote,
                    )
                )
                continue
            key = (_norm_gost(chunk["gost_number"]), chunk["clause"])
            if key in seen_keys:
                continue
            seen_keys.add(key)
            citation = Citation(
                gost=chunk["gost_number"],
                clause=chunk["clause"],
                page=int(chunk.get("page", 0) or 0),
                quote=quote,
            )
            citation.file = str(chunk.get("file") or chunk.get("provenance", {}).get("file", ""))
            citation.page_valid = True
            citation.quote_valid = bool(quote) and _norm(quote) in _norm(chunk["text"])
            citation.valid = True
            citations.append(citation)

        return Answer(
            answer=str(data["answer"]),
            citations=citations,
            confidence=_as_float(data.get("confidence"), 0.0),
            refused=_as_bool(data.get("refused"), False),
            general_knowledge=_as_bool(data.get("general_knowledge"), False),
            missing=[str(x) for x in (data.get("missing", []) or [])],
            model=result.model,
            provider=result.provider,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            raw=result.content,
        )
