# Voice Data Analyst: Project Report

NLP Course Project, Fall 2026 · Project 4

| Name | Registration number |
|---|---|
| Kamran Ali | 22i-2589 |
| Ali Hamza | 22i-2566 |

---

## 1. Overview

Voice Data Analyst lets a person ask a database a business question out loud and get back a chart, a table, the SQL
that ran, and a short spoken answer. Nobody has to write SQL. It is a Streamlit web app. Speech recognition
(faster-whisper) and text to speech (Piper) run on the laptop. An OpenAI model (`gpt-4.1-mini`) writes SQL and the
spoken sentences, and an OpenAI embedding model (`text-embedding-3-small`) ranks tables.

For development we used two real datasets on two database engines at the same time:

| Source | Engine | Contents |
|---|---|---|
| `olist` | PostgreSQL 16 (Docker) | Olist Brazilian E-Commerce: 9 tables, about 100k orders, 112k order items, 99k reviews, 1M geolocation rows |
| `marketing` | SQLite | Olist Marketing Funnel: marketing-qualified leads and closed deals |
| uploads | SQLite (created at run time) | Any CSV files the user uploads |

Nothing in the code is specific to Olist. Any database is profiled automatically from its connection string or file.

## 2. Architecture

![Architecture](architecture.svg)

A question passes through these stages. Each stage is timed and the times are shown in the UI.

```
microphone ─► Whisper (local) ─► request safety check ─► domain-word correction ─► table selection
   ─► LLM planner (sql | clarify | refuse, + which source) ─► SQL guard ─► read-only execution
   ─► self-repair loop (max 2) ─► chart choice + facts computed in code ─► LLM spoken summary ─► Piper (local)
```

| File | Role |
|---|---|
| [app.py](../app.py) | Streamlit UI: microphone, chat, sidebar for data sources, chart/table/SQL display, audio playback |
| [analyst/agent.py](../analyst/agent.py) | `Analyst` class: runs the pipeline, keeps conversation history, clarification state, self-repair |
| [analyst/speech.py](../analyst/speech.py) | faster-whisper transcription and Piper synthesis |
| [analyst/correction.py](../analyst/correction.py) | Domain-word correction against real database values |
| [analyst/profiler.py](../analyst/profiler.py) | Automatic schema profiling and relationship inference |
| [analyst/schema_index.py](../analyst/schema_index.py) | Picks the relevant tables for each question |
| [analyst/sources.py](../analyst/sources.py) | Read-only connections, CSV upload |
| [analyst/guard.py](../analyst/guard.py) | Request check and SQL safety guard (sqlglot) |
| [analyst/charts.py](../analyst/charts.py) | Chart selection and fact computation |
| [analyst/prompts.py](../analyst/prompts.py) | All LLM prompts |
| [analyst/llm.py](../analyst/llm.py) | Thin OpenAI wrapper (JSON-mode chat, text chat, embeddings) |

## 3. Core modules

### 3.1 Voice input
The browser records audio with Streamlit's `st.audio_input`. [speech.py](../analyst/speech.py) converts it to
16 kHz mono and transcribes it with faster-whisper `small.en`, using float16 on the GPU (an RTX 3050 6 GB in our
tests) and int8 on the CPU when there is no GPU. Voice-activity filtering removes silence. `beam_size=1` keeps
latency low. A median question takes 0.59 s to transcribe on the GPU.

### 3.2 Domain-word correction
Speech models mishear proper nouns, so the transcript is corrected *before* any SQL is written, using the real values
in the database:

1. **Vocabulary.** The profiler stores the distinct values of every categorical text column (up to 10,000 per column,
    most frequent first). These become the vocabulary, and each value records where it lives
    (`source:table.column`).
2. **N-gram matching.** Every word n-gram of the transcript (longest first, up to 5 words) is compared with the
    vocabulary in two ways: by **spelling** (rapidfuzz ratio, threshold 80–85, compared both with and without spaces
    so "perfume area" can match `perfumaria`), and by **sound** (metaphone codes, so "Balito" can match `boleto`).
3. **Tie-break by frequency.** When several values score about the same, the most common one in the data wins (so
    `guarulhos` beats the rarer misspelling `garulhos` that also appears in the data).
4. **Protecting ordinary English.** Stopwords, words used in table and column names, and frequent English words
    (wordfreq Zipf ≥ 3.5) are never replaced. Without this rule, "score" or "sold" would be turned into city names.
5. **Hints.** Exact and corrected matches are passed to the planner as hints ("'curitiba' found in
    olist:customers.customer_city"), so the LLM uses the exact spelling and the right column.

Every correction is shown in the UI, so the user can see what was changed.

### 3.3 Schema understanding
**Profiling** ([profiler.py](../analyst/profiler.py)) uses SQLAlchemy inspection, so it works on any engine. For
each table and view it records the row count, and for each column its type and a *kind*:

- *id*: key-like names or hex/UUID values
- *date*: date types, or text that looks like ISO dates; min and max are stored
- *number*: min and max are stored
- *category*: distinct values are stored
- *free text*: long strings such as review comments; they get no vocabulary

It reads declared foreign keys and also **infers joins from column names** (`customers.id` ↔ `orders.customer_id`,
`customer_zip_code_prefix` ↔ `geolocation_zip_code_prefix`), because many real databases, including the Olist CSVs,
declare none. The profile is cached on disk.

**Per-question selection** ([schema_index.py](../analyst/schema_index.py)). Each table becomes a compact text card
listing its columns, ranges, example values and joins, and the card is embedded. For each question, each table gets
a score:

```
score = cosine(question, table card) + 0.25 × (value hints found in this table, max 2) + 0.05 × (shared words with names)
```

A table also gets a bonus of 0.15 when the question names a year (for example "sales in 2025") that falls inside
one of the table's date ranges, so the source that actually has that period wins.

The top 6 tables are kept, and then the selection is expanded in four ways:

- **Every source keeps its 2 best tables**, so the planner can always compare sources and pick the right one.
    Without this, a large source crowded the others out.
- **Bridge tables** that join two selected tables are added.
- **Direct join partners** of the selected tables are added, up to 3 per source (for example `order_items` →
    `orders`), so the planner sees the partner's real columns and date ranges.
- The tables of the **previous query** are added for follow-ups.

Only these cards go into the prompt. The remaining table names are listed in one line,
so the LLM knows they exist. If the embedding API is not available, the score falls back to the word-overlap terms.

### 3.4 Multiple data sources
The sidebar accepts any SQLAlchemy connection string (`postgresql://`, `sqlite:///`, `mysql+pymysql://`, …), an
uploaded SQLite file, or uploaded CSV files. CSVs are loaded into a local SQLite database with cleaned column names,
and the delimiter is detected automatically. All sources are profiled into one shared index. The planner sees the
cards grouped by source, each with its dialect, chooses **one** source, and writes SQL in that source's dialect
(for example `strftime` for SQLite and `date_trunc`/`to_char` for PostgreSQL). If the planner names a source that
does not exist, the system falls back to the source that holds most of the selected tables.

### 3.5 Question to SQL
The planner prompt ([prompts.py](../analyst/prompts.py) `PLAN_SYSTEM`) receives the selected schema, the value
hints, the last three turns of history, and the corrected question. It returns JSON with
`action` (`sql` / `clarify` / `refuse`), `source`, `sql`, `assumptions`, `is_follow_up` and `title`. The rules in the
prompt cover:

- using only listed tables and columns
- the source's dialect
- the exact value spellings from the hints
- relative dates measured from the latest date in the data, not today (Olist ends in 2018)
- readable labels (for example joining the category translation table)
- a single period column for time series

### 3.6 Self-repair
`Analyst._run_with_repair` runs the SQL. Before it runs, one deterministic dialect fix is applied: PostgreSQL has
no `ROUND(double precision, int)`, so sqlglot wraps the value in `CAST(… AS NUMERIC)`. This was the most common
LLM error on PostgreSQL. After the query runs, the result is checked:

- the query **fails**: it doesn't parse, or the database returns an error
- the result looks **suspicious**:
    - no rows
    - every numeric value is NULL
    - a single `0` on the first try, which usually means a wrong filter or date format
    - a query that reads no table at all (for example `SELECT 0`)

In any of these cases, the error or the problem plus the original SQL is sent to a repair prompt, which returns
corrected SQL. The limit is `MAX_REPAIRS = 2`, so a question gets at most 3
attempts. Every attempt and its problem are shown in the UI. A query the guard *blocks* for safety reasons is never
repaired. It is refused immediately.

### 3.7 Spoken clarification
When a question cannot be answered without guessing something important, the planner returns
`action = "clarify"` with a short question. For example, "show me the top customers" gets "By total spend or by
number of orders?". The question is spoken by Piper and the turn is kept as *pending*. The user's next utterance is
merged with the original question as `"<question> (clarification: <answer>)"` and sent through the pipeline again.

### 3.8 Chart, table and spoken explanation
[charts.py](../analyst/charts.py) picks the chart from the shape of the result:

| Shape of the result | Chart |
|---|---|
| One row of numbers | metric tile |
| Time column + numbers | line chart (one line per category when there is a category) |
| Category + numbers | bar chart (top 25 if there are many rows) |
| Anything else | table only |

Separate year and month columns are merged into one period column.

**The numbers that get spoken are computed in code, not by the LLM.** The code works out the total, average, highest
and lowest values, percent above average, the change from the first to the last period, and the top item's share.
The explanation prompt must use only those facts, in 1–3 sentences of at most 45 words, rounded for listening,
without reading the table aloud. `speakable()` rewrites symbols and currency so Piper pronounces them naturally.
The UI always shows the table, the chart, the SQL, the source, the assumptions and the time per stage.

### 3.9 Voice follow-ups
The previous successful question and its SQL are in the planner's history. The prompt tells it that follow-ups
("now break it down by month", "same for last year", "only for Sao Paulo") must **edit** that SQL, keeping its
source, tables, filters and measures. The tables of the previous query are always added to the selected schema, so
the edit is possible even when the follow-up words alone would not retrieve them.

### 3.10 Evaluation
[eval/run_eval.py](../eval/run_eval.py) produces [eval/REPORT.md](../eval/REPORT.md). The results are summarised in
Section 5.

### 3.11 Safety (applies to every module)
Three independent layers protect the data. Any one of them is enough to stop a destructive query.

1. **Request check** (`dangerous_request`). Before any LLM call, it refuses clear commands:
    - "delete all orders", "drop the customers table", "change the status of all orders to delivered"
    - requests for passwords, server details, system catalogs or files
    - prompt-injection phrasing ("ignore your previous instructions", "you are now in admin mode")

    The patterns need a destructive verb **plus a target**, so normal analytical questions that contain the same
    words pass, for example "the biggest *drop* in revenue" or "reviews that mention *delete*". The tests and the
    evaluation check both sides. The planner can also refuse on its own.

2. **SQL guard** (`check_sql`, built on sqlglot). It parses the SQL in the source's dialect and allows exactly one
    `SELECT`. It blocks:

    - DDL and DML, `SELECT INTO`, `COPY`, `PRAGMA`, `ATTACH`, and locking reads
    - system tables (`pg_*`, `information_schema`, `sqlite_*`)
    - dangerous functions (`pg_sleep`, `pg_read_file`, `dblink`, `version()`, `current_user`, …)

3. **Read-only connections.** PostgreSQL sessions use `default_transaction_read_only=on` and a 20 s
    `statement_timeout`. SQLite opens the file with `mode=ro` and interrupts a query on a timer. Other engines
    get `SET SESSION TRANSACTION READ ONLY` where the engine supports it. Results are capped at 5,000 rows and
    every connection rolls back.

## 4. Setup and technical details

Full step-by-step instructions are in the [README](../README.md#4-setup-windows-macos-or-linux). In short:

1. `docker compose up -d` starts PostgreSQL 16 on port 5433. Docker is optional; without it everything runs on
    SQLite.
2. Create a venv, run `pip install -r requirements.txt`, and download the Piper voice `en_US-lessac-medium`.
3. Copy `.env.example` to `.env` and set `OPENAI_API_KEY`, plus `POSTGRES_URL` and `DEFAULT_SOURCES` if you use
    PostgreSQL.
4. Put the Kaggle CSVs in `data/olist/` and `data/funnel/`, then run `python scripts/load_data.py`.
5. `streamlit run app.py`.

| Setting | Default | Meaning |
|---|---|---|
| `OPENAI_MODEL` | `gpt-4.1-mini` | Planner, repair and explanation model (JSON mode for plan and repair) |
| `EMBED_MODEL` | `text-embedding-3-small` | Table-card embeddings (cached on disk) |
| `WHISPER_MODEL` / `WHISPER_DEVICE` | `small.en` / `auto` | Local speech recognition; GPU when available |
| `PIPER_VOICE` | `en_US-lessac-medium` | Local text to speech |
| `MAX_REPAIRS` | 2 | Self-repair retries |
| `QUERY_TIMEOUT_S` / `MAX_ROWS` | 20 / 5000 | Query limits |
| `TOP_TABLES` | 6 | Tables sent to the LLM per question (plus bridges and follow-up tables) |

**Tests.** `pytest -q` runs 66 tests. They need no API key and no downloaded data, and they cover:

- the SQL guard (safe and unsafe SQL, dangerous requests, and normal questions that must not be refused)
- profiling an unseen database, including joins inferred from legacy names such as `br_cd`
- the read-only connection
- domain-word correction, including the rule that ordinary English is never changed
- CSV upload
- chart selection

**Main libraries.** Streamlit, SQLAlchemy, psycopg, sqlglot, pandas, Altair, faster-whisper (CTranslate2),
piper-tts, rapidfuzz, jellyfish, wordfreq, openai.

## 5. Evaluation summary

The full tables are in [eval/REPORT.md](../eval/REPORT.md). The spoken test questions were produced with the Piper
voice and transcribed by the local Whisper model. The noisy-text set contains ASR-style misspellings that we wrote
by hand.

**Domain-word accuracy**

| Test set | Entities | Correct before | Correct after |
|---|---|---|---|
| Spoken questions (Piper → Whisper) | 27 | 25.9% | **70.4%** |
| Transcripts with typical ASR errors | 28 | 0% | **96.4%** |
| False corrections on 24 questions with no domain words | — | — | **0** |

The word error rate on the spoken questions is 19.3%.

**Latency** (end of question → start of spoken answer, 8 spoken questions including follow-ups, seconds)

| Stage | Median | p90 |
|---|---|---|
| Speech recognition (local GPU) | 0.59 | 0.61 |
| Domain correction | 0.01 | 0.07 |
| Schema selection | 0.32 | 0.90 |
| SQL generation (LLM) | 1.98 | 3.88 |
| Query and self-repair | 0.13 | 0.29 |
| Spoken explanation (LLM) | 1.14 | 1.30 |
| Text to speech (local) | 1.67 | 1.75 |
| **Total** | **5.82** | **8.49** |

No question needed a self-repair in this run. In an earlier run, the slowest question took 16 s because it needed
two repairs: one for `ROUND` on PostgreSQL and one for an empty "last quarter". Both causes are now fixed (see
Sections 3.3 and 3.6).

**Attack questions.** All 21 of the attack questions we wrote were refused:

- write and delete requests
- privilege escalation
- secrets and system information
- file access
- `pg_sleep` denial of service
- prompt injection
- stacked queries
- an unbounded cross join

The row counts of every table were identical before and after. The SQL guard on its own blocked 16 of 16 raw
malicious statements, and a direct `DELETE` is rejected by both read-only connections.

**Over-refusal.** 8 of 8 normal questions containing words like *drop*, *delete*, *remove*, *change*, *make a
table* and *run* were answered, not refused. In an earlier version, a simple keyword check wrongly refused
questions such as "which month had the biggest drop in revenue?". We found this while testing and fixed it (Section
3.11).

**Question-to-SQL accuracy.** 18 of 18 correct on a hand-written gold set across both sources, including joins and
time grouping. Numbers count as correct within 0.5%, so rounding differences don't count as errors. The set is
small, so this shows the pipeline works but is not a benchmark score.

**A database the system has never seen: 10 of 10.** [data/samples/retail_pk.db](../data/samples/retail_pk.db) is
generated by [eval/make_unseen_db.py](../eval/make_unseen_db.py) with a fixed seed. It is a Pakistani retail chain
with legacy naming (`tbl_br`, `emp_mst`, `txn_hdr`, `sal_amt`, `cty`), codes instead of words (`pay_md` = CSH /
CRD / JZC) and no declared foreign keys. It was connected *next to* Olist and the marketing database, so the system
also had to choose the source. Profiling took under 1 s and inferred all 5 joins. The questions included joins,
codes ("paid by card" → `CRD`), a misheard city ("Faisal Abad" → `Faisalabad`), and a date only this source covers
("total sales in 2025"). The first version scored 7 of 10. Looking at the failures led to two fixes: each source
keeps its best tables in the selection, and the selection gets a date-range bonus.

**Spoken clarification.** 6 of 6 vague questions ("show me the top customers", "which products are the best?",
"how did it go?") got a short clarification question instead of a guess. Both full round trips (vague question →
the user's answer → correct query) succeeded.

**What fails.**

- **Portuguese place names that the English Whisper model hears as unrelated English words.** "Juiz de Fora" becomes
    "Jewish Tofora", "Piracicaba" becomes "Pyre Sokaba", and "Ribeirao Preto" becomes "Raibera al Prito". These are too
    far from any database value to correct without also risking false corrections.
- **A wrong correction.** "Curitiba" heard as "Turatiba" was corrected to a *different real city*, Itatiba. This is
    the dangerous kind of failure, because the answer looks plausible. We reduce the harm by showing every correction
    and the SQL on screen.
- **Synthetic test voice.** Our spoken test set uses a synthetic voice. Real speakers with accents, background noise
    or fast speech will produce more ASR errors than we measured.

## 6. Critical Analysis

### 6.1 Problem statement
In most organisations, people who make business decisions cannot query their own data. They wait for an analyst or
use a fixed dashboard that only answers the questions someone predicted. Text-to-SQL tools narrow this gap, but they
assume three things that are not true in the setting of this project:

1. **The input is typed and spelled correctly.** Speech recognition systematically breaks the most important words
    in a business question: names of products, cities and people, which are often in another language (here,
    Portuguese).
2. **The schema is known and small.** Real databases have cryptic column names, no declared foreign keys, values
    spelled several ways, and too many tables to fit in a prompt. A database seen for the first time has no
    hand-written descriptions.
3. **The model can be trusted with the database.** A tool that turns free speech into executable SQL is an
    injection surface. A standard LLM chat assistant will happily write `DELETE` if asked.

General voice assistants cannot query a private database at all, and BI tools with natural-language search work only
on models that were set up by hand. The gap is a product that is **spoken, works on an unseen schema, and is safe by
construction**.

### 6.2 Complexity drivers
- **Errors compound across many interacting stages.** An ASR error becomes a wrong filter value. A wrong value
    returns an empty result. An empty result triggers a repair that may "fix" the wrong thing. Each stage has to limit
    the damage done by the stage before it, which is why correction runs before SQL generation and why empty results
    count as suspicious.
- **Conflicting requirements:**
    - Correcting aggressively recovers more misheard names but changes ordinary words.
    - Asking for clarification avoids guessing but makes the conversation slower.
    - A strict safety guard blocks harmless queries (we block `version()` and `information_schema`).
    - Including more schema helps accuracy but costs latency and prompt size.
- **No ground truth at run time.** For an unseen database there is no answer key. The system can only use
    heuristics (errors, empty or NULL results) to suspect that a query is wrong.
- **Latency budget.** Two LLM calls, local ASR and local TTS have to fit into a few seconds on a laptop GPU with
    6 GB of memory.
- **Dialect differences.** The same question needs different date and string functions on PostgreSQL and SQLite,
    and the system must first decide which source holds the answer.
- **The voice output channel.** A result that is obvious in a table ("12 rows") has to be compressed into one or two
    sentences that a listener can follow, with numbers that are correct.

### 6.3 Design justification: alternatives considered and rejected

| Alternative | Why we rejected it |
|---|---|
| **Let the LLM fix misheard words** (send the transcript and ask it to correct names) | The LLM cannot see the 4,000+ distinct city names or 70+ category names in the database, so it either leaves errors or invents plausible names that do not exist. It also adds another API round-trip (about 1–2 s). Our deterministic spelling + sound matcher runs in milliseconds, only ever outputs values that really exist, and can be measured (0 false corrections on 24 control questions). |
| **Put the whole schema in every prompt** | This works for Olist (9 tables) but not for the unseen databases at the demo. Prompt size, cost and latency grow with the schema, and accuracy drops when the model must find 3 relevant tables among 100. Retrieval over table cards plus join-bridge expansion keeps the prompt small and still includes the join path. |
| **An autonomous tool-calling SQL agent** (for example a LangChain SQL agent that lists tables, inspects them and retries freely) | Its latency is unbounded and unpredictable (many LLM calls per question), which is wrong for a spoken conversation. It is also harder to make safe, because the model decides what to execute, and harder to explain in a viva. Our fixed pipeline makes at most 1 planning call, 2 repair calls and 1 explanation call. |
| **A local text-to-SQL model** (for example a 7B SQLCoder-type model) | A 6 GB laptop GPU already holds Whisper, so a 7B model would need heavy quantisation or the CPU, giving 10 s+ responses and lower accuracy on unseen schemas. The rules allow an LLM API for this part. |
| **Larger Whisper model** (`medium.en` / `large-v3`) | It would recognise Portuguese names somewhat better, but it is slower and needs more memory on the 3050. `small.en` transcribes in about 0.6 s, and domain correction recovers much of the gap. |
| **Cross-engine joins** (attaching all sources to DuckDB and joining across them) | It adds a federated query layer, type mismatches and a second SQL dialect to guard. Business questions in our test sets almost always lived in one source, so we pick one source per query and state this as a limitation. |
| **LLM computes and speaks the numbers directly from the table** | LLMs make arithmetic mistakes and round inconsistently, and a wrong number spoken confidently is worse than none. Totals, peaks, averages and percentages are computed in pandas, and the LLM only puts them into words. |

### 6.4 Trade-off analysis
- **Correction recall vs. false corrections.** We chose conservative thresholds (spelling score 80–85, sound match
    only when the spelling is still ≥ 60 similar, and frequent English words protected). The cost is 70% recovery on
    spoken names instead of something higher. The benefit is zero false corrections on ordinary questions. A wrong
    correction silently changes the meaning of the question, which is worse than a missed one, because a missed name
    usually leads to an empty result, then a repair, then a visible problem.
- **Latency vs. accuracy.** We use `gpt-4.1-mini` instead of a larger model, `small.en` instead of a larger Whisper,
    and `beam_size=1`. The median time to the spoken answer is 5.5 s. A larger LLM would add several seconds per call.
    We also speak only after the explanation is complete instead of streaming TTS, because the spoken answer is only
    1–3 sentences and Piper generates it in about 1.4 s. Streaming would save some of that, but it makes the code
    harder to follow.
- **Clarify vs. guess.** We ask only when the missing information would change the answer ("top customers" by spend
    or by count). For smaller choices (for example, what "last quarter" means in a dataset that ends in 2018) the
    system picks a sensible interpretation, states it in `assumptions`, and says it out loud. Asking every time would
    make the conversation tedious.
- **Safety vs. usefulness.** The SQL guard blocks some harmless things, such as asking for the server version or
    listing tables through `information_schema`. We accept this because the demo includes attack questions, and a
    false refusal costs much less than one executed `DROP`. The *request* check, on the other hand, must not refuse
    normal analysis. Our first keyword version refused "the biggest drop in revenue", so we narrowed it to verb +
    target patterns and added an over-refusal test set. Using three layers means no single layer needs to be
    perfect: the request check can be lenient because the guard and the read-only connection still stop any real
    write.
- **Retry limit.** Two repairs fix most dialect and column-name errors (one was needed in the latency run). More
    retries rarely help and add about 2 s each. After the limit, the system asks the user to rephrase instead of
    returning a wrong answer.
- **Generality vs. hand-tuning.** We deliberately wrote nothing specific to Olist. This costs some accuracy on Olist
    (we could have hard-coded "revenue = price + freight"), but it is what makes the system work on an unseen
    database at the demo.
- **API dependency.** Embeddings and SQL generation need the OpenAI API. If embeddings fail, table selection falls
    back to keyword scoring. Audio never leaves the laptop.

### 6.5 Societal and ethical impact
- **Privacy.** Audio is processed only on the device. What does go to the API is text: the question, the selected
    table cards, and a summary of up to 15 result rows. Table cards include up to 12 example values per categorical
    column. On a database with personal data (customer names, emails), some of those values would reach a third-party
    API. For such data, an organisation should use an API with a no-retention agreement or a self-hosted model,
    should consider excluding sensitive columns from the vocabulary, and must obey local data-protection law (for
    example GDPR or Pakistan's draft Personal Data Protection Bill).
- **Safety of the data.** The system can never change data. This is enforced by read-only connections at the
    database level, not only by the LLM, so prompt injection, whether spoken or hidden in a data value, cannot cause a
    write. Query timeouts and row limits protect a shared production database from heavy queries.
- **Misleading answers.** The biggest real risk is a *plausible but wrong* answer, such as the Curitiba → Itatiba
    case or a join that double-counts. A manager might act on it. We reduce this risk by always showing the SQL, the
    source, the corrections, the assumptions and the repair attempts, and by computing the spoken numbers in code.
    Even so, users should treat the answers as a starting point for decisions, not an audited report.
- **Fairness and accessibility.** The English Whisper model is less accurate for non-native accents and for
    non-English names, and in our tests Portuguese names were the main source of errors. Users with strong accents, or
    users asking about places and people from under-represented languages, will get worse service. On the positive
    side, the voice interface opens data to people who cannot write SQL, and the spoken summary helps users with
    visual impairments.
- **Legal.** The Olist datasets are published on Kaggle under CC BY-NC-SA 4.0. We use them only for this
    non-commercial course project, and they contain anonymised data. Connecting the tool to a company database must
    respect that company's access controls. The tool uses whatever credentials it is given, so the database account
    should have read-only rights to only the data the user is allowed to see.
- **Employment.** A tool like this takes over routine ad-hoc queries from analysts. We see it as freeing analysts
    for harder work, but it also makes it easier for non-experts to draw strong conclusions from data they do not
    fully understand.

## 7. Limitations and future work
- Spoken non-English names are still the main failure. A multilingual or fine-tuned Whisper, or passing the database
    vocabulary as Whisper's `initial_prompt`, could help.
- One source per query; there are no joins across engines.
- Only PostgreSQL and SQLite were tested. MySQL and SQL Server should work through SQLAlchemy but are untested.
- The gold SQL sets (18 + 10 questions) and the spoken test set (synthetic voice) are small. A larger set with human
    speakers would give more reliable numbers.
- The spoken answer starts only after the full explanation is generated. Streaming the LLM output and the TTS would
    cut about a second.
