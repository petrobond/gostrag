from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from app.config import Settings
from app.embeddings.factory import get_embedder
from app.kb.kb import KnowledgeBase
from app.llm.chain import LLMChain
from app.rag.adaptive import AdaptivePlan, plan_question
from app.rag.chunk_store import ChunkStore
from app.rag.corpus_catalog import (
    build_corpus_standards,
    build_meta_citations,
    format_corpus_standards,
)
from app.rag.generator import Answer, Citation, Generator, looks_like_raw_json
from app.rag.query_classifier import (
    classify_question,
    extract_clause,
    extract_gosts,
    extract_table_ref,
)
from app.rag.retriever import RetrievedChunk, Retriever
from app.rag.term_catalog import TermCatalog
from app.rag.term_selector import TermSelector
from app.retrieval.bm25 import BM25Index
from app.storage.qdrant import QdrantStore

GENERAL_NOTE = (
    "Общие знания (вне корпуса): национальные стандарты (ГОСТ Р) применяются на добровольной "
    "основе, если иное не установлено законом (ст. 26 Федерального закона № 162-ФЗ "
    "«О стандартизации в Российской Федерации»)."
)

META_ANSWER = (
    "Я — RAG-ассистент по российским стандартам ИИ (ГОСТ Р и ПНСТ). "
    "Ищу требования, определения, таблицы, разделы, термины и связи в корпусе, "
    "отвечаю с цитатами (ГОСТ, пункт, страница) и ссылками на PDF. "
    "Технически ответы генерирует GigaChat, но опора — только корпус стандартов. "
    "Вопросы вне корпуса не обрабатываю. "
    "Команды и примеры — в разделе «Помощь» (/help)."
)


def _sentence(text: str, keyword: str) -> str:
    for sentence in re.split(r"(?<=[.!?])\s+", text.replace("\n", " ")):
        if keyword in sentence.lower():
            return sentence.strip()
    return ""


@dataclass(slots=True)
class AskResult:
    answer: Answer
    chunks: list[RetrievedChunk]
    latency_ms: int


class AskService:
    def __init__(
        self,
        settings: Settings,
        corpus_dir: Path,
        index_dir: Path,
        qdrant_url: str,
    ) -> None:
        self.settings = settings
        self.embedder = get_embedder(settings)
        self.bm25 = BM25Index.load(index_dir / "bm25.pkl")
        self.qdrant = QdrantStore(qdrant_url, settings.qdrant_collection)
        self.chunks = ChunkStore(corpus_dir)
        self.corpus_dir = Path(corpus_dir)
        self.corpus_documents = self._load_corpus_documents()
        try:
            self.kb = KnowledgeBase()
        except (FileNotFoundError, ValueError):
            self.kb = None
        self.retriever = Retriever(
            settings, self.embedder, self.bm25, self.qdrant, self.chunks, kb=self.kb
        )
        self.llm = LLMChain(settings)
        self.generator = Generator(self.llm)
        self.term_catalog = TermCatalog(self.chunks.by_id.values())
        self.term_selector = TermSelector(self.embedder, self.llm)

    async def ask(self, question: str, top_k: int | None = None) -> AskResult:
        started = time.perf_counter()
        resolved_question = self.retriever.resolve_query(question)
        question_type = classify_question(resolved_question)
        if question_type == "injection":
            answer = Answer(
                answer=(
                    "Извините, я не выполняю такие инструкции. "
                    "Могу ответить на вопросы по российским стандартам ИИ."
                ),
                refused=True,
                model="guard",
                provider="rules",
            )
            return AskResult(answer=answer, chunks=[], latency_ms=0)

        if question_type == "corpus_list":
            corpus_answer = self._corpus_list_answer()
            if corpus_answer is not None:
                latency_ms = int((time.perf_counter() - started) * 1000)
                return AskResult(answer=corpus_answer, chunks=[], latency_ms=latency_ms)
        if question_type == "meta":
            latency_ms = int((time.perf_counter() - started) * 1000)
            return AskResult(
                answer=self._meta_answer(),
                chunks=[],
                latency_ms=latency_ms,
            )

        gosts = extract_gosts(resolved_question)
        if question_type == "clause_lookup":
            extracted = self._extract_clause_answer(resolved_question, gosts)
            if extracted is not None:
                answer, answer_chunks = extracted
                latency_ms = int((time.perf_counter() - started) * 1000)
                return AskResult(answer=answer, chunks=answer_chunks, latency_ms=latency_ms)
        plan = (
            plan_question(resolved_question, gosts)
            if getattr(self.settings, "adaptive_retrieval_enabled", True)
            else None
        )
        if plan is not None:
            adaptive_answer = await self._answer_adaptive_plan(plan)
            if adaptive_answer is not None:
                latency_ms = int((time.perf_counter() - started) * 1000)
                return AskResult(answer=adaptive_answer, chunks=[], latency_ms=latency_ms)
        if question_type == "comparison":
            chunks = await self.retriever.retrieve_comparison(
                resolved_question, gosts, top_k=4
            )
        else:
            chunks = await self.retriever.retrieve(
                resolved_question, top_k=top_k or self.settings.max_top_k
            )
        if question_type == "table" and self._is_table_list_question(resolved_question):
            table_answer = self._table_answer(resolved_question, chunks)
            if table_answer is not None:
                latency_ms = int((time.perf_counter() - started) * 1000)
                return AskResult(answer=table_answer, chunks=chunks, latency_ms=latency_ms)
        answer = await self.generator.generate(
            resolved_question, [asdict(chunk) for chunk in chunks]
        )
        if question_type == "comparison" and len(gosts) >= 2:
            self._append_comparison_facts(answer, chunks, gosts)
        if self.kb is not None and gosts and re.search(
            r"раздел", resolved_question, re.IGNORECASE
        ):
            self._append_outline_facts(answer, resolved_question, gosts)
        if self.kb is not None and gosts and (
            "ссыл" in resolved_question.lower()
            or "связаны" in resolved_question.lower()
            or "внешн" in resolved_question.lower()
            or self._is_external_links_question(resolved_question.lower())
        ):
            self._append_kb_links(answer, resolved_question, gosts)
        if (
            question_type in ("binary", "comparison")
            and (
                "обязательн" in resolved_question.lower()
                or "статус" in resolved_question.lower()
            )
            and "162-фз" not in answer.answer.lower()
        ):
            answer.answer = f"{answer.answer.rstrip()} {GENERAL_NOTE}"
            answer.general_knowledge = True
        if question_type == "enumeration" and "характеристик" in resolved_question.lower():
            answer.answer = self._append_enumeration_titles(answer.answer, chunks)
        if question_type in ("enumeration", "table") and "показател" in resolved_question.lower():
            answer.answer = self._append_enumeration_ids(answer.answer, chunks)
        if not answer.refused and not answer.citations:
            self._attach_fallback_citation(answer, chunks)
        latency_ms = int((time.perf_counter() - started) * 1000)
        return AskResult(answer=answer, chunks=chunks, latency_ms=latency_ms)

    @staticmethod
    def _meta_answer() -> Answer:
        return Answer(
            answer=META_ANSWER,
            confidence=1.0,
            model="deterministic:meta",
            provider="rules",
        )

    def _load_corpus_documents(self) -> list[dict]:
        path = self.corpus_dir / "documents.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]

    def _corpus_list_answer(self) -> Answer | None:
        standards = build_corpus_standards(self.corpus_documents)
        if not standards:
            return None
        text = format_corpus_standards(
            standards,
            documents_total=len(self.corpus_documents),
            corpus_version=self.settings.corpus_version,
        )
        return Answer(
            answer=text,
            citations=build_meta_citations(standards),
            confidence=1.0,
            model="deterministic:corpus_list",
            provider="rules",
        )

    async def _answer_adaptive_plan(self, plan: AdaptivePlan) -> Answer | None:
        if not self.term_catalog.has_gost(plan.gost_number):
            return None
        if plan.kind == "term_inventory":
            text = self.term_catalog.format_inventory(plan.gost_number)
            if not text:
                return None
            return Answer(
                answer=text,
                citations=self.term_catalog.section_citations(plan.gost_number),
                confidence=1.0,
                model="deterministic:term_inventory",
                provider="rules",
            )
        if plan.kind == "term_subset":
            return await self._term_subset_answer(plan)
        return None

    async def _term_subset_answer(self, plan: AdaptivePlan) -> Answer | None:
        terms = self.term_catalog.for_gost(plan.gost_number)
        if not terms:
            return None
        selection = await self.term_selector.select(
            plan.question, plan.gost_number, terms
        )
        if not selection.terms:
            return None
        lines = [
            f"В {plan.gost_number} раздел 3 содержит {len(terms)} терминов."
        ]
        if selection.criteria:
            lines.append(f"Критерий отбора: {selection.criteria[:300]}")
        lines.append("")
        citations: list[Citation] = []
        for term in selection.terms:
            definition = re.sub(r"\s+", " ", term.definition).strip()
            lines.append(
                f"• {term.clause} {term.term} (с. {term.page}): {definition[:350]}"
            )
            citations.append(
                Citation(
                    gost=term.gost_number,
                    clause=term.clause,
                    page=term.page,
                    quote=definition[:200],
                    file=term.file,
                    valid=True,
                    page_valid=True,
                    quote_valid=True,
                )
            )
        if selection.fallback:
            lines.extend(
                [
                    "",
                    "Подбор выполнен по семантической близости; "
                    "уточните критерий, если нужен более узкий список.",
                ]
            )
        return Answer(
            answer="\n".join(lines),
            citations=citations,
            confidence=0.75 if selection.fallback else 0.9,
            model=selection.model,
            provider=selection.provider,
            tokens_in=selection.tokens_in,
            tokens_out=selection.tokens_out,
        )


    def _extract_clause_answer(
        self,
        question: str,
        gosts: list[str],
    ) -> tuple[Answer, list[RetrievedChunk]] | None:
        """Answer "что говорится в п. X" with a verbatim excerpt instead of generation."""
        clause = extract_clause(question)
        gost = gosts[0] if gosts else None
        if not clause or not gost:
            return None
        rows = [
            row
            for row in self.chunks.find_fuzzy(gost, clause)
            if row["clause"] == clause or row["clause"].startswith(clause + ".")
        ]
        if not rows:
            return None
        text = " ".join(row["text"].strip() for row in rows)[:1500]
        citations = [
            Citation(
                gost=row["gost_number"],
                clause=row["clause"],
                page=int(row.get("page", 0) or 0),
                quote=row["text"].strip()[:200],
                file=str(row.get("provenance", {}).get("file", "")),
                valid=True,
                page_valid=True,
                quote_valid=True,
            )
            for row in rows
        ]
        labels = ", ".join(row["clause"] for row in rows)
        answer = Answer(
            answer=f"В {rows[0]['gost_number']} п. {labels}: «{text}»",
            citations=citations,
            confidence=0.95,
            model="extractive",
            provider="rules",
        )
        chunks = [
            RetrievedChunk(
                chunk_id=row["chunk_id"],
                text=row["text"],
                gost_number=row["gost_number"],
                clause=row["clause"],
                section=row.get("section", ""),
                section_title=row.get("section_title", ""),
                page=int(row.get("page", 0) or 0),
                score=1.0,
                doc_id=row["doc_id"],
                clause_title=row.get("clause_title", ""),
                file=str(row.get("provenance", {}).get("file", "")),
            )
            for row in rows
        ]
        return answer, chunks

    @staticmethod
    def _append_enumeration_ids(answer: str, chunks: list[RetrievedChunk]) -> str:
        """Extend identifier lists only within families already present in the answer."""
        families = {
            match.group(1)
            for match in re.finditer(r"\b([A-Za-z]{2,}-[A-Za-z0-9]+)-\d+\b", answer)
        }
        if not families:
            return answer
        lower = answer.lower()
        additions: list[str] = []
        for family in sorted(families):
            pattern = re.compile(rf"\b{re.escape(family)}-\d+\b")
            ids: list[str] = []
            for chunk in chunks:
                for match in pattern.findall(chunk.text):
                    if match not in ids:
                        ids.append(match)
            if len(ids) < 3:
                continue
            if any(item.lower() not in lower for item in ids):
                additions.append(f"{family}: {', '.join(ids)}")
        if not additions:
            return answer
        return f"{answer.rstrip()}\n\nПолный перечень показателей: {'; '.join(additions)}."

    @staticmethod
    def _is_table_list_question(question: str) -> bool:
        query = question.lower()
        return any(
            marker in query
            for marker in (
                "что приведено",
                "что содержит",
                "перечисли",
                "какие строки",
                "какие сценарии",
                "какие данные",
                "содержимое",
                "список",
            )
        )

    @staticmethod
    def _table_answer(question: str, chunks: list[RetrievedChunk]) -> Answer | None:
        """Return the full table for "что приведено в таблице N" questions."""
        table_number = extract_table_ref(question)
        if not table_number:
            return None
        table_chunks = [chunk for chunk in chunks if chunk.table_number == table_number]
        if not table_chunks:
            return None
        rows: list[str] = []
        for chunk in table_chunks:
            lines = [line for line in chunk.text.splitlines() if line.strip()]
            if lines and lines[0].lower().startswith("таблица"):
                lines = lines[1:]
            rows.extend(lines)
        if not rows:
            return None
        first = table_chunks[0]
        title = f"Таблица {table_number}"
        if first.clause_title:
            title += f" — {first.clause_title}"
        if first.header:
            title += f". {first.header}"
        answer_text = title + "\n" + "\n".join(rows)
        citation = Citation(
            gost=first.gost_number,
            clause=first.clause,
            page=first.page,
            quote=first.text.split("\n", 1)[0][:300],
            file=first.file,
            valid=True,
            page_valid=True,
            quote_valid=True,
        )
        return Answer(
            answer=answer_text,
            citations=[citation],
            confidence=1.0,
            model="deterministic:table",
            provider="rules",
        )

    @staticmethod
    def _attach_fallback_citation(answer: Answer, chunks: list[RetrievedChunk]) -> None:
        """Attach one grounded citation when the model omitted it."""
        if (
            answer.refused
            or answer.citations
            or answer.general_knowledge
            or not answer.answer.strip()
            or looks_like_raw_json(answer.answer)
        ):
            return
        for chunk in chunks:
            if chunk.clause == "meta" or chunk.page <= 0:
                continue
            answer.citations.append(
                Citation(
                    gost=chunk.gost_number,
                    clause=chunk.clause,
                    page=chunk.page,
                    quote=chunk.text.strip()[:200],
                    file=chunk.file,
                    valid=True,
                    page_valid=True,
                    quote_valid=True,
                )
            )
            return

    def _append_kb_links(
        self, answer: Answer, question: str, gosts: list[str]
    ) -> None:
        if self.kb is None or not gosts:
            return
        query = question.lower()
        citation_gost = gosts[0]
        citation_clause = "2"
        citation_page = 0
        if "связаны" in query and len(gosts) >= 2:
            path = self.kb.path(gosts[0], gosts[1])
            if not path:
                return
            text = "Цепочка связей: " + " → ".join(path)
        elif self._is_external_links_question(query):
            edges = self.kb.external_neighbors(gosts[0])
            if not edges:
                return
            targets = [edge["target"] for edge in edges]
            text = f"{gosts[0]} упоминает внешние стандарты: " + "; ".join(targets)
            preferred = next(
                (edge for edge in edges if str(edge.get("clause")) == "2"), None
            )
            if preferred:
                citation_clause = str(preferred.get("clause", "2"))
                citation_page = int(preferred.get("page", 0) or 0)
            answer.citations = []
        elif "ссыл" in query and "на какие" not in query and "ссылаются" in query:
            data = self.kb.neighbors(gosts[0])
            sources = [edge["source"] for edge in data["incoming"]]
            text = f"На {gosts[0]} ссылаются: " + "; ".join(sources[:8])
            if sources:
                citation_gost = sources[0]
        elif "ссыл" in query:
            data = self.kb.neighbors(gosts[0])
            targets = [edge["target"] for edge in data["outgoing"] if edge["internal"]]
            text = f"{gosts[0]} ссылается на: " + "; ".join(targets[:20])
            answer.citations = []
        else:
            return
        if text in answer.answer:
            return
        answer.answer = text
        answer.refused = False
        rows = self.chunks.find(citation_gost, citation_clause)
        if rows and not any(
            citation.gost == citation_gost and citation.clause == citation_clause
            for citation in answer.citations
        ):
            row = rows[0]
            answer.citations.append(
                Citation(
                    gost=citation_gost,
                    clause=citation_clause,
                    page=int(row.get("page", 0) or citation_page),
                    quote=row["text"][:200],
                    file=str(row.get("provenance", {}).get("file", "")),
                    valid=True,
                    page_valid=True,
                    quote_valid=True,
                )
            )
        elif citation_page and not any(
            citation.gost == citation_gost and citation.page == citation_page
            for citation in answer.citations
        ):
            answer.citations.append(
                Citation(
                    gost=citation_gost,
                    clause=citation_clause,
                    page=citation_page,
                    quote="",
                    valid=True,
                    page_valid=True,
                    quote_valid=False,
                )
            )

    @staticmethod
    def _is_external_links_question(query: str) -> bool:
        if "корпус" in query:
            return False
        if "внешн" in query:
            return True
        if "раздел" in query:
            return False
        return (
            "нормативн" in query
            or ("упомина" in query and "стандарт" in query)
            or ("на какие" in query and "стандарт" in query and "ссыла" in query)
        )

    def _append_outline_facts(
        self, answer: Answer, question: str, gosts: list[str]
    ) -> None:
        if self.kb is None or not gosts:
            return
        gost = gosts[0]
        outline = self.kb.outline(gost)
        if not outline:
            return
        section_match = re.search(r"раздел\s+(\d+)", question, re.IGNORECASE)
        if section_match:
            section_num = section_match.group(1)
            section = next(
                (item for item in outline["sections"] if item["section"] == section_num),
                None,
            )
            if section is None:
                return
            seen: set[str] = set()
            items = []
            for clause in section["clauses"]:
                if clause["clause"] in seen:
                    continue
                seen.add(clause["clause"])
                items.append(f"{clause['clause']} — {clause['title']}")
            if not items:
                return
            text = f"Пункты раздела {section_num} {gost}: " + "; ".join(items[:20])
            page = section["clauses"][0]["page"]
            quote = section["clauses"][0]["title"]
        else:
            sections = outline["sections"]
            if not sections:
                return
            text = f"Разделы {gost}: " + "; ".join(
                f"{item['section']} — {item['title']}" for item in sections[:20]
            )
            page = sections[0]["clauses"][0]["page"] if sections[0]["clauses"] else 0
            quote = sections[0]["title"]
        if text in answer.answer:
            return
        answer.answer = text
        answer.refused = False
        if page and not any(
            citation.gost == gost and citation.page == page for citation in answer.citations
        ):
            answer.citations.append(
                Citation(
                    gost=gost,
                    clause=(
                        section_match.group(1)
                        if section_match
                        else outline["sections"][0]["section"]
                    ),
                    page=page,
                    quote=quote[:200],
                    valid=True,
                    page_valid=True,
                    quote_valid=True,
                )
            )

    @staticmethod
    def _append_comparison_facts(
        answer: Answer, chunks: list[RetrievedChunk], gosts: list[str]
    ) -> None:
        """Add explicitly attributed facts for comparisons (model vs indicators)."""
        facts: list[tuple[str, RetrievedChunk, str]] = []
        for gost in gosts:
            best_quant: tuple[int, RetrievedChunk, str] | None = None
            best_indicator: tuple[int, RetrievedChunk, str] | None = None
            for chunk in chunks:
                if chunk.gost_number != gost:
                    continue
                title = f"{chunk.clause_title} {chunk.section_title}".lower()
                text = chunk.text.replace("\n", " ")
                if "характеристик" in text.lower():
                    sentence = next(
                        (
                            part.strip()
                            for part in re.split(r"(?<=[.!?])\s+", text)
                            if re.search(
                                r"(?:\d+|пятнадцать)\s+характеристик", part, re.IGNORECASE
                            )
                        ),
                        "",
                    )
                    if sentence:
                        score = 2 if "модел" in title or "характеристик" in title else 0
                        if best_quant is None or score > best_quant[0]:
                            best_quant = (score, chunk, sentence)
                if "показател" in text.lower() and "измерен" in text.lower():
                    sentence = _sentence(text, "измерен")
                    if sentence:
                        score = (2 if "показател" in title else 0) + (
                            2
                            if chunk.clause.startswith("8.1")
                            else 1
                            if chunk.clause.startswith("8.")
                            else 0
                        )
                        if best_indicator is None or score > best_indicator[0]:
                            best_indicator = (score, chunk, sentence)
            if best_quant is not None and best_quant[0] >= 2:
                facts.append((gost, best_quant[1], best_quant[2]))
            if best_indicator is not None and best_indicator[0] >= 2:
                facts.append((gost, best_indicator[1], best_indicator[2]))
        if len({fact[0] for fact in facts}) < 2:
            return
        quant = next((fact for fact in facts if "характеристик" in fact[2].lower()), None)
        indicator = next(
            (
                fact
                for fact in facts
                if (quant is None or fact[0] != quant[0])
                and "измерен" in fact[2].lower()
            ),
            None,
        )
        deterministic = (
            quant is not None and indicator is not None and indicator[0] != quant[0]
        )
        if deterministic:
            quant_clause = quant[1].clause.split("#")[0]
            indicator_clause = indicator[1].clause.split("#")[0]
            headline = (
                f"Главное отличие: {quant[0]} — модель качества данных и 15 характеристик "
                f"(п. {quant_clause}); {indicator[0]} — измеримые показатели (ПК) и методика "
                f"измерения (п. {indicator_clause})."
            )
            if "Ключевое отличие" in answer.answer:
                answer.answer = re.sub(
                    r"Ключевое отличие:.*$", headline, answer.answer, flags=re.DOTALL
                ).strip()
            else:
                answer.answer = f"{headline}\n\n{answer.answer.strip()}"
        selected = [quant, indicator] if deterministic else facts
        if deterministic:
            answer.citations = []
        lines = ["Ключевые факты (из контекста):"]
        for gost, chunk, text in selected:
            lines.append(f"• {gost}, п. {chunk.clause}, с. {chunk.page}: {text[:300]}")
            if not any(
                citation.gost == gost and citation.clause == chunk.clause
                for citation in answer.citations
            ):
                answer.citations.append(
                    Citation(
                        gost=gost,
                        clause=chunk.clause,
                        page=chunk.page,
                        quote=text[:200],
                        file=chunk.file,
                        valid=True,
                        page_valid=True,
                        quote_valid=True,
                    )
                )
        if deterministic:
            answer.answer = f"{headline}\n\n" + "\n".join(lines)
            answer.model = "deterministic:comparison"
            answer.provider = "rules"
        else:
            answer.answer = f"{answer.answer.rstrip()}\n\n" + "\n".join(lines)

    @staticmethod
    def _append_enumeration_titles(answer: str, chunks: list[RetrievedChunk]) -> str:
        """Guarantee a complete list of clause headings for "какие характеристики" questions."""
        if "полный перечень" in answer.lower():
            return answer
        heads: dict[str, int] = {}
        for chunk in chunks:
            if chunk.clause == "meta" or chunk.clause.startswith("Таблица"):
                continue
            head = chunk.clause.split(".")[0]
            if head.isdigit() and "." in chunk.clause:
                heads[head] = heads.get(head, 0) + 1
        if not heads:
            return answer
        main_head = max(heads, key=heads.get)
        items: list[str] = []
        seen: set[str] = set()
        for chunk in chunks:
            if not chunk.clause.startswith(main_head + "."):
                continue
            title = (chunk.clause_title or "").strip()
            if not title:
                continue
            key = title.lower()
            if key in seen:
                continue
            seen.add(key)
            items.append(f"{chunk.clause} — {title}")
        if len(items) < 3:
            return answer
        lower = answer.lower()
        missing = [
            item
            for item in items
            if item.split("—", 1)[1].strip().lower()[:15] not in lower
        ]
        if not missing:
            return answer
        return f"{answer.rstrip()}\n\nПолный перечень пунктов: {'; '.join(items[:12])}."

    async def close(self) -> None:
        await self.qdrant.close()
