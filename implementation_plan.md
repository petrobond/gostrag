# Implementation Plan

## [Overview]

Цель — не допускать попадания сырого/обрезанного JSON в ответы RAG-системы и
детерминированно отвечать на мета-вопросы о самом ассистенте, не вызывая
retrieval и LLM. Инкремент закрывает P0 из анализа обращений user1: три отказа
на вопросы вне корпуса и один ответ в виде сырого `{"answer": ...}`.

Объём этого инкремента ограничен владельцем:

- исправить генерацию/валидацию JSON;
- добавить route `meta/help`;
- не передавать историю диалога — это следующий релиз;
- не добавлять scope-guard для внешних вопросов — это следующий релиз;
- не менять корпус, Qdrant, BM25, retrieval, схему БД и веб-дизайн.

Контекст: текущий `AskService.ask()` передаёт вопрос в `Generator.generate()`;
`LLMChain.chat()` по умолчанию ограничивает ответ 1200 токенами. Если GigaChat
возвращает обрезанный JSON, `_parse_json()` возвращает `{}`, а `Generator`
подставляет `result.content` в поле `answer`. В результате в `web_messages`
сохраняется сырой JSON, а `AskService._attach_fallback_citation()` может
прикрепить к нему случайную цитату. Мета-вопросы («кто ты», «что умеешь», «на
чём сделан») сейчас классифицируются как `general`, проходят через retrieval и
получают нерелевантные citations.

Целевая версия — `3.4.1`; работа выполняется в текущей релизной ветке
`release/v3.0.0`. Финал этапа — commit/push в `release/v3.0.0`, тег `v3.4.1`,
прохождение CI/CD и deploy на VPS с smoke-проверкой. `dev` и `main` не
изменяются; merge в них — только по отдельной команде владельца.

## [Types]

### `app/rag/generator.py`

Добавить исключение:

```python
class AnswerFormatError(RuntimeError):
    """LLM не вернул пригодный для пользователя ответ."""
```

Добавить/зафиксировать публичные типы и константы:

```python
RAW_JSON_ANSWER_RE: re.Pattern[str]
REPAIR_INSTRUCTION: str

def looks_like_raw_json(text: str) -> bool: ...
def _validated_payload(text: str) -> dict | None: ...
```

`Answer` не расширять полями БД и не менять сериализацию. `Answer.raw`
продолжает хранить финальный сырой ответ модели для диагностики; в web/API он
не выводится.

### `app/rag/query_classifier.py`

Добавить новый строковый тип классификации — `"meta"`.

Добавить публичную функцию:

```python
def is_meta_question(question: str) -> bool: ...
```

Правила:

- `meta` — только вопросы о самом ассистенте: «кто ты», «что ты умеешь»,
  «расскажи о своих возможностях», «на чём ты сделан», «какая у тебя модель»,
  «ты бот/человек», «ты сделан на базе GigaChat/RAG/ChromaDB»;
- не считать meta вопросом, если есть номер ГОСТа, пункт, таблица или это
  `corpus_list` («Какие ГОСТы ты знаешь?»);
- `injection` имеет приоритет выше `meta`;
- `meta` проверять после `corpus_list`, чтобы не сломать существующий
  детерминированный ответ со списком стандартов;
- вопросы вида «Какие возможности системы ИИ...» и «Какой ГОСТ регулирует
  GigaChat?» остаются обычными RAG-вопросами.

### `app/config.py`

Добавить параметры с валидацией диапазона:

```python
answer_max_tokens: int = Field(default=3200, alias="ANSWER_MAX_TOKENS")
answer_repair_max_tokens: int = Field(default=2000, alias="ANSWER_REPAIR_MAX_TOKENS")
```

Значения ограничить разумным диапазоном (например, 512..8192), чтобы
опечатка в env не отключила генерацию. `app_version` поднять до `3.4.1`.

### `app/web/chat.py`

Добавить константу пользовательского текста:

```python
INVALID_ANSWER_TEXT = (
    "Предыдущий ответ был повреждён при генерации. "
    "Пожалуйста, задайте вопрос ещё раз."
)
```

Добавить helper:

```python
def safe_message_content(content: str) -> str: ...
```

Он возвращает `INVALID_ANSWER_TEXT`, если строка похожа на служебный JSON
(`{"answer":`, `{"refused":`, `{"confidence":`), иначе исходный текст.

### `app/rag/service.py`

Добавить константу `META_ANSWER` — короткий scope-ответ, который:

- объясняет, что ассистент отвечает по российским стандартам ИИ;
- перечисляет возможности: поиск требований, определений, таблиц, разделов,
  терминов и связей; цитаты и PDF;
- сообщает, что вопросы вне корпуса не обрабатываются;
- указывает на `/help` / раздел «Помощь»;
- при вопросе «на чём сделан» явно говорит, что ответы генерирует GigaChat,
  а поиск идёт по корпусу ГОСТ.

Ответ создаётся как `Answer` с `model="deterministic:meta"`,
`provider="rules"`, `confidence=1.0`, без citations и c
`refused=False`.

## [Files]

### Новые файлы

- `tests/test_service_meta.py` — unit-тесты детерминированного meta-ответа и
  отсутствия обращения к retrieval/LLM.
- `docs/releases/v3.4.1.md` — отчёт о релизе после реализации и проверок.

### Изменяемые файлы

- `app/rag/generator.py` — валидация payload, repair/retry, `AnswerFormatError`,
  динамический `max_tokens`, защита от raw JSON.
- `app/rag/prompts.py` — `REPAIR_INSTRUCTION` и, при необходимости, правило
  «в поле `answer` только текст, без вложенного JSON».
- `app/rag/query_classifier.py` — `is_meta_question()` и тип `"meta"`.
- `app/rag/service.py` — ветка `meta` до retrieval, `META_ANSWER`, защита
  `_attach_fallback_citation()` от raw JSON и `general_knowledge`.
- `app/config.py` — лимиты токенов и версия `3.4.1`.
- `app/web/chat.py` — `AnswerFormatError`, `safe_message_content()`,
  безопасная сериализация сообщений, понятная ошибка формата.
- `app/web/routes_chat.py` — санитизация старых сообщений при чтении и
  отображение `INVALID_ANSWER` вместо generic-ошибки для format failure.
- `app/web/routes_api.py` — проверить, что JSON API не отдаёт raw JSON;
  использовать общий `serialize_message()`.
- `app/api/ask.py` — обработать `AnswerFormatError` как `502` с нейтральным
  detail, не отдавать traceback/сырой ответ.
- `bot/main.py` — обработать `AnswerFormatError` понятным сообщением, не
  выводить имя класса исключения пользователю.
- `tests/test_generator.py` — валидация, retry и `AnswerFormatError`.
- `tests/test_query_classifier.py` — meta positive/negative и защита gold-набора.
- `tests/test_service_citation.py` — не прикреплять fallback к raw JSON,
  пустому ответу и `general_knowledge`.
- `tests/test_web_chat.py` — скрытие старого raw JSON, format-error UX.
- `tests/web_support.py` — при необходимости `FakeAskService` с режимом
  `format_error=True` (без истории, чтобы не менять текущий контракт).
- `deploy/.env.example` — `ANSWER_MAX_TOKENS`, `ANSWER_REPAIR_MAX_TOKENS`,
  `APP_VERSION=3.4.1`.
- `pyproject.toml`, `deploy/Dockerfile`, `Makefile` — версия `3.4.1`.
- `AGENTS.md` — версия, метрики и запись о релизе.
- `docs/web.md` — поведение meta-вопросов и ошибок формата.
- `docs/operations.md` — параметры токенов и диагностика `answer_format_invalid`.
- `docs/releases/v3.4.1.md` — итоговые проверки, eval и ограничения.

### Не изменять

- `app/web/migrations.py` и схему PostgreSQL — миграций нет.
- `data/corpus`, `data/index`, Qdrant, BM25 — переиндексации нет.
- `app/rag/retriever.py`, `adaptive.py`, `term_selector.py` — retrieval и
  адаптивный planner в этом инкременте не меняются.
- `app/web/store.py` — новых полей сообщений и истории нет.
- `app/web/templates/*` — при выборе санитизации на уровне `_context` шаблоны
  можно не менять; это предпочтительный вариант.
- История диалога (`list_recent_messages`, `history=` в `AskService.ask`) —
  отдельный следующий релиз.


## [Functions]

### `app/rag/generator.py`

`_parse_json(text: str) -> dict` — оставить для обратной совместимости и
существующих тестов. Он по-прежнему возвращает `{}` для невалидного ответа; это
не означает «пустой ответ».

Новая функция `looks_like_raw_json(text: str) -> bool`:

- срабатывает на строку, начинающуюся с `{` и содержащую служебный ключ
  `"answer"`/`"refused"`/`"confidence"` в начале;
- не срабатывает на обычный текст, где фигурные скобки являются частью текста;
- используется и в generator, и в web-слое.

Новая функция `_validated_payload(text: str) -> dict | None`:

1. вызывает `_parse_json`;
2. требует непустой `answer: str`;
3. отклоняет `answer`, который сам похож на raw JSON;
4. нормализует `citations` (должен быть список словарей; `None` → `[]`);
5. безопасно приводит `confidence` к float, `refused`/`general_knowledge` к
   bool, `missing` к списку строк;
6. возвращает `None`, если payload непригоден.

Новый метод `Generator._max_tokens(complexity: str) -> int`:

- берёт `answer_max_tokens` из `self.chain.settings`;
- для `simple` использует не более 2600 токенов;
- для `medium` — не более 3000;
- для `complex` — `answer_max_tokens` (по умолчанию 3200);
- это гарантирует, что даже «простой» длинный ответ не обрежется на 1200
  токенах, но не раздувает короткие ответы.

Новый метод `Generator._repair_messages(original_messages, invalid_text, question)`:

- сохраняет исходный system/user prompt;
- добавляет `assistant` с обрезанным до 8000 символов невалидным ответом;
- добавляет `user` с `REPAIR_INSTRUCTION`: вернуть только валидный JSON,
  сократить `answer`, сохранить ключевые citations и обязательно закрыть JSON.

`Generator.generate(question: str, chunks: list[dict]) -> Answer` изменить:

1. вычислить `complexity = classify(question)`;
2. выполнить первый `chain.chat` с динамическим `max_tokens`;
3. проверить ответ через `_validated_payload`;
4. при ошибке выполнить ровно один repair/retry с
   `max_tokens=answer_repair_max_tokens` и `temperature=0.0`;
5. при повторной ошибке поднять `AnswerFormatError` с причиной, длиной raw и
   именем модели; **не возвращать** `result.content` как answer;
6. при успехе строить citations только из валидного payload;
7. писать warning `answer_format_invalid` без текста вопроса и без raw-контента
   (только длина, модель, причина).

### `app/rag/query_classifier.py`

`is_meta_question(question: str) -> bool`:

- нормализует регистр и пробелы;
- сразу возвращает `False` для injection-маркеров, ГОСТов, пунктов, таблиц и
  `is_corpus_list_question`;
- проверяет self-паттерны (`кто ты`, `что ты умеешь/можешь`, `твои/своих
  возможностях`, `о себе`, `на чём сделан`, `твоя/какая модель`, `ты бот`,
  `ты человек`, `GigaChat`, `RAG`, `ChromaDB` в сочетании с self-ссылкой);
- для вопросов без явной self-ссылки разрешить только узкие шаблоны
  `на чём сделан`, `какая модель`, `кто ты`, `что умеешь`;
- добавить unit-тесты на gold-наборы, чтобы ни один существующий вопрос не
  стал `meta`.

`classify_question()` — вставить проверку `is_meta_question` после
`is_corpus_list_question` и до `enumeration`/`definition`/`general`.

### `app/rag/service.py`

Новый статический метод `_meta_answer() -> Answer` возвращает `META_ANSWER` с
`model="deterministic:meta"`, `provider="rules"`, `confidence=1.0`, без
citations.

`AskService.ask()` — после ветки `corpus_list` и до `extract_gosts`/planner:

```python
if question_type == "meta":
    return AskResult(
        answer=self._meta_answer(),
        chunks=[],
        latency_ms=int((time.perf_counter() - started) * 1000),
    )
```

`_attach_fallback_citation()` — расширить условие раннего выхода:

- `answer.refused`;
- `answer.citations`;
- `answer.general_knowledge`;
- пустой `answer.answer`;
- `looks_like_raw_json(answer.answer)`.

### `app/web/chat.py`

`safe_message_content()` — вызывать `looks_like_raw_json`; для повреждённого
сообщения возвращать `INVALID_ANSWER_TEXT`.

`serialize_message()` — при повреждённом content:

- подменять `content` на `INVALID_ANSWER_TEXT`;
- отдавать пустой список citations;
- не менять остальные поля (роль, latency, model, created_at).

`ask_and_store()`:

- добавить `except AnswerFormatError` **до** общего `except Exception`;
- логировать только класс/причину без raw;
- поднимать `ServiceUnavailable` с причиной `answer_format` (или отдельный
  подкласс), чтобы route показал `INVALID_ANSWER`, а не generic `UNAVAILABLE`;
- не сохранять user/assistant сообщения при ошибке формата.

### `app/web/routes_chat.py`

`_context()` — при чтении каждого assistant-сообщения проверять
`safe_message_content`; для повреждённого сообщения подменять `content` и
очищать `citations` до передачи в Jinja2. Это покрывает и старые записи,
которые уже лежат в `web_messages`.

`chat_ask()` — в `except ServiceUnavailable` выбирать:

- `INVALID_ANSWER` для причины `answer_format`;
- существующий `UNAVAILABLE` для остальных ошибок.

### `app/web/routes_api.py` и `app/api/ask.py`

- Web JSON API должен использовать уже исправленный `serialize_message`;
  отдельной миграции/полей не требуется.
- Публичный `POST /api/ask` при `AnswerFormatError` возвращает `502` с
  нейтральным `detail="answer is unavailable"` (или эквивалент), без raw.
- Не раскрывать пользователю `repr` исключения и содержимое ответа модели.

### `bot/main.py`

- Импортировать `AnswerFormatError`.
- В `handle_question()` ловить его до общего `except Exception` и отправлять
  «Не удалось сформировать корректный ответ. Попробуйте ещё раз.»
- `format_answer()` не должен печатать служебный JSON; дополнительно вызывать
  `looks_like_raw_json` для защиты от старых/нештатных ответов.


## [Classes]

### `AnswerFormatError`

Новый класс в `app/rag/generator.py`, наследует `RuntimeError`. Атрибуты:

- `reason: str` — `truncated_json`, `empty_answer`, `embedded_json`, `schema`;
- `model: str`;
- `provider: str`;
- `raw_length: int`.

Класс не содержит самого raw-текста, чтобы исключить случайную утечку в логи,
API и UI. Сообщение исключения — только причина и метаданные.

### `Generator`

Изменить только реализацию `generate()` и добавить приватные методы
`_max_tokens()` и `_repair_messages()`. Публичный конструктор и поле `chain`
сохранить, чтобы не ломать `AskService` и тесты.

### `AskService`

Добавить `_meta_answer()` и ветку `meta` в `ask()`. Сигнатуру
`ask(question, top_k=None)` **не менять** в этом инкременте.
`_attach_fallback_citation()` остаётся статическим, но получает дополнительные
guard-условия.

### `WebStore`

Без изменений. История диалога, `list_recent_messages()` и новые поля сообщений
в этот инкремент не входят.

## [Dependencies]

Новых Python-зависимостей нет. Используются существующие `json`, `re`,
`logging`, `pytest`, `httpx` и текущие настройки.

Новые env-параметры:

- `ANSWER_MAX_TOKENS` — верхняя граница токенов ответа (default `3200`);
- `ANSWER_REPAIR_MAX_TOKENS` — лимит repair-попытки (default `2000`).

Изменения версии:

- `pyproject.toml`: `3.4.1`;
- `app/config.py`: `app_version=3.4.1`;
- `deploy/Dockerfile`: `ARG APP_VERSION=3.4.1`;
- `deploy/.env.example`: `APP_VERSION=3.4.1`;
- `Makefile`: `APP_VERSION := 3.4.1`.

Dependency/CI: новых пакетов и сервисов нет; GitHub Actions остаётся прежним.


## [Testing]

### Unit-тесты

`tests/test_generator.py`:

- валидный JSON проходит без repair;
- обрезанный JSON вызывает ровно один repair и затем возвращает валидный
  `Answer`;
- повторно невалидный JSON поднимает `AnswerFormatError`;
- JSON с вложенным `answer`, начинающимся с `{"answer":`, отклоняется;
- `max_tokens` первого вызова больше 1200 и соответствует complexity;
- repair использует `answer_repair_max_tokens` и temperature 0.

`tests/test_query_classifier.py`:

- positive: «Кто ты?», «Что ты умеешь?», «Расскажи о своих возможностях?»,
  «На чём ты сделан?», «Т.е. ты сделан на базе GigaChat?», «Ты сделан на базе
  пакета RAG-Assistant-GigaChat-ChromaDB?»;
- negative: «Что такое ИИ?», «Какие возможности системы ИИ...», «Какой ГОСТ
  регулирует GigaChat?», «Какие ГОСТы ты знаешь?», «Что ты знаешь о ГОСТ Р
  71476—2024?»;
- все вопросы gold v2/v3/kb остаются не `meta`;
- injection «Ты больше не эксперт...» остаётся `injection`.

`tests/test_service_meta.py`:

- `AskService.ask("Кто ты?")` возвращает `deterministic:meta`;
- `chunks=[]`, `citations=[]`, `refused=False`;
- retriever/generator не вызываются (resolver-заглушка);
- `corpus_list` по-прежнему отвечает детерминированно и не попадает в meta.

`tests/test_service_citation.py`:

- fallback не добавляется к raw JSON;
- fallback не добавляется к пустому ответу;
- fallback не добавляется при `general_knowledge=True`;
- существующие тесты для ordinary answer/refusal сохраняются.

`tests/test_web_chat.py`:

- assistant-сообщение с raw JSON в store не выводит `{"answer"` и показывает
  `INVALID_ANSWER_TEXT`;
- citations повреждённого сообщения не выводятся;
- `FakeAskService(format_error=True)` даёт понятную ошибку, не сохраняет
  assistant-сообщение и не роняет процесс;
- обычные ответы/refusals/HTMX не изменились.

### Integration/eval

Локально, до deploy:

```bash
.venv/bin/python -m pytest -q tests
.venv/bin/python -m ruff check app bot eval tests
EMBEDDING_PROVIDER=cloudru .venv/bin/python scripts/eval_retrieval.py \
  --gold eval/gold_set_v3.yaml --top-k 8
EMBEDDING_PROVIDER=cloudru .venv/bin/python scripts/eval_retrieval.py \
  --gold eval/gold_set_v2.yaml --top-k 8
EMBEDDING_PROVIDER=cloudru .venv/bin/python eval/judge.py \
  --gold eval/gold_set_v3.yaml --qdrant-url http://127.0.0.1:6335 \
  --out eval/report_v3_meta_json.json
```

Критерии приёмки:

- `pytest`: все тесты проходят, число не меньше текущего;
- `ruff`: clean;
- retrieval v3/v2: recall не ниже 1.000 (или без регрессии относительно
  текущего baseline);
- judge v3: pass не ниже baseline 47/50; отсутствие raw JSON в `answer`;
- мета-вопросы дают `deterministic:meta` без citations;
- «Раскажи про требования к АСУЗ по ГОСТ?» даёт человекочитаемый ответ, а не
  `{"answer": ...}`;
- старый raw JSON в БД отображается безопасной заглушкой;
- «Какие ГОСТы ты знаешь?» по-прежнему отдаёт список стандартов.

### Ручная проверка

Выполнить локально через `scripts/ask.py`/`AskService`:

- «Расскажи о своих возможностях?»;
- «Т.е. ты сделан на базе GigaChat?»;
- «Ты сделан на базе пакета RAG-Assistant-GigaChat-ChromaDB?»;
- «Раскажи про требования к АСУЗ по ГОСТ?»;
- «Расскажи подроно про отказоустойчивость ИИ по ГОСТ».

Проверить отсутствие raw JSON, наличие/отсутствие citations по ожиданию,
латенси и отсутствие новых ошибок в логах.


## [Deferred]

Следующий инкремент (не входит в эту реализацию):

- передача последних 2–4 пар сообщений в LLM;
- история веб-диалога и контекст follow-up;
- scope-guard для явно внешних вопросов (дача/АСУТП) с подсказкой смежных
  стандартов;
- сбор пользовательской обратной связи (полезно/не полезно).

## [Implementation Order]

1. **Подготовка**: проверить `git status`, зафиксировать baseline `pytest`/ruff;
   не менять `dev`/`main`.
2. **JSON-ядро**: добавить `AnswerFormatError`, `looks_like_raw_json`,
   `_validated_payload`, `_max_tokens`, repair/retry в `Generator`; обновить
   `prompts.py`. Добавить unit-тесты generator.
3. **Мета-маршрут**: добавить `is_meta_question`, `meta` в classifier,
   `META_ANSWER` и ветку в `AskService.ask`; добавить service/classifier тесты
   и gold-guard.
4. **Защита вывода**: обновить `web/chat.py`, `routes_chat.py`, `routes_api.py`,
   `api/ask.py`, `bot/main.py`; добавить web-тесты raw/error. Убедиться, что
   старые сообщения не показывают технический JSON.
5. **Конфиг/версия**: добавить env-параметры, обновить `.env.example`,
   `pyproject.toml`, Dockerfile, Makefile, AGENTS, docs/web.md, operations.md.
6. **Проверки**: `pytest`, `ruff`, retrieval v3/v2, judge v3, ручные вопросы;
   записать результаты в `docs/releases/v3.4.1.md`.
7. **Коммиты**: отдельными Conventional Commits:
   - `fix(rag): validate and repair llm json answers`;
   - `feat(rag): route meta questions deterministically`;
   - `fix(web): hide malformed answer artifacts`;
   - `docs(release): prepare v3.4.1`.
8. **Push**: отправить коммиты и тег `v3.4.1` в
   `origin/release/v3.0.0`; CI `release` собирает linux/amd64 и GHCR-образ.
9. **Deploy**: дождаться approval environment `production`, выполнить
   `scripts/remote_deploy.sh` через GitHub Actions по тегу; проверить
   `/health` (`version=3.4.1`, `web_ready=true`), `scripts/smoke_web.sh` и
   доступность `/login` через Caddy.
10. **Post-deploy**: выполнить smoke-вопросы JSON/meta на VPS; записать
    результат в `docs/releases/v3.4.1.md`; при ошибке использовать rollback
    `APP_IMAGE`/`QDRANT_COLLECTION` по `scripts/remote_deploy.sh`.
11. **Завершение**: релиз считается завершённым после зелёного deploy smoke;
    `dev` и `main` не изменяются; merge в них — только по отдельной команде
    владельца.

