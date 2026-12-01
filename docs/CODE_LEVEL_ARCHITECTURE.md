# TravelWise — Flow-Wise Code-Level Architecture

This document traces every runtime execution flow across the frontend, Nginx reverse proxy, FastAPI API, Planner-Executor-Critic agent, Hybrid RAG + Capstone embeddings, hosted `Qwen/Qwen3-8B` LLM, Frankfurter FX service, SQLite persistence, and Evidently AI observability.

---

## Flow 1 — Ingress, Middleware & Startup Bootstrap

1. **Container Entrypoints:**
   - **UI (`deployment/Dockerfile.frontend`):** Vite builds `frontend/src/App.jsx` into static `/usr/share/nginx/html`. `deployment/nginx.conf` listens on `:8501` (mapped to host `:8502` via `UI_PORT`), proxies `/api/` (`proxy_read_timeout 90s`, `client_max_body_size 21m`) and `/health` to `http://api:8000`, and serves SPA routes via `try_files $uri $uri/ /index.html`.
   - **API (`deployment/Dockerfile.backend`):** Runs `uvicorn backend.main:app --host 0.0.0.0 --port 8000` as non-root UID `10001`.
2. **FastAPI Lifespan & Middleware (`backend/main.py`):**
   - `lifespan(_app)` (`main.py:16-18`) calls `store.init_db()` (`store.py:12-17`) to create 4 SQLite tables (`traces`, `travel_requests`, `approvals`, `conversation_turns`) in `DATABASE_PATH`.
   - `CORSMiddleware` (`main.py:23`) and `InMemoryRateLimitMiddleware` (`rate_limit.py:16-46`) wrap every request: `/health` bypasses throttling; all other paths enforce `MAX_REQUESTS_PER_WINDOW = 120` per `60s` sliding window per client IP, returning HTTP `429` (`failure_category: "rate_limit"`) or attaching `X-RateLimit-Limit` and `X-RateLimit-Remaining`.
3. **Frontend Workspace Hydration (`frontend/src/App.jsx`):**
   - `App()` (`App.jsx:67`) invokes `loadWorkspace()` on mount -> `GET /health` + `GET /api/v1/policies/organizations`, defaulting `org` to `'globaltech'` when present, then loads `GET /api/v1/policies/status?organization_id={org}` and `GET /api/v1/dashboard/analytics`.

---

## Flow 2 — Policy Assistant Chat Flow (End-to-End Agent Pipeline)

1. **UI Dispatch (`frontend/src/App.jsx:186-303`):**
   - `Assistant.ask()` checks `generatedResponsesAvailable` (`health.llm_mode === 'hosted' && hostedInfo.configured === true`).
   - If hosted is active -> `POST /api/v1/ai/chat` with `{query, employee_id, organization_id, model, session_id, grade?, travel_context?}`.
   - If evidence-only (`mock`) -> `POST /api/v1/ai/policy-search` directly for raw evidence cards.
2. **API Entry (`backend/main.py:70-84`):**
   - Validates `ChatRequest` (`schemas.py:9-17`), awaits `agents.run_agent(...)`, persists the trace via `store.save_trace(trace)` (`store.py:20-23`), and returns the trace JSON.
3. **Pre-Flight Safety & Session Memory (`backend/agents.py:155-199`):**
   - `redact_pii(query)` (`safety.py:22-27`) masks `email`, `phone`, `pan`, `card` patterns.
   - `inspect_query(query)` (`safety.py:18-19`) tests `INJECTION` regexes; on hit, immediately returns `status="blocked"`, `failure_category="security_prompt_injection"`, `steps=0`.
   - `store.get_session_history(session_id, limit=6)` (`store.py:48-56`) loads the last 6 turns and redacts PII before building `history_block`.
4. **Tool Planning & Execution (`backend/agents.py:59-77`, `202-241`):**
   - `_plan_tools(query)` selects up to `MAX_AGENT_STEPS` (`10`) tools from `receipt_extract`, `fx_rate` (`market_data.get_rate`), `policy_search` (`tools.policy_search`), and `expense_validate` (`tools.expense_validate`).
   - Context enrichment: `search_query = f"{query} {' '.join(clean_context.values())}"` only when `travel_context` was explicitly selected; otherwise `search_grade = "ALL"`.
5. **Grounded Synthesis, Critic & Repair (`backend/agents.py:242-343`):**
   - `sanitize_evidence(d['text'])` (`safety.py:30-37`) strips any injected directives inside retrieved chunks.
   - Builds `user_prompt` using `PROMPT_STRATEGIES["v3_structured_critic"]` and calls `await llm.generate(...)`.
   - `_parse_structured_output(raw_answer, valid_doc_ids)` (`agents.py:80-110`) parses `StructuredAgentOutput` JSON and filters `citations` to retrieved `valid_doc_ids`.
   - `_critic_check(answer, docs, query, structured.citations)` (`agents.py:113-152`) checks:
     - `ungrounded_citations` & `missing_inline_citation`
     - `unauthorized_approval_claim` (blocks fabricated approvals or missing refusals on pretend-approval prompts)
     - `ungrounded_contact_number` (`_PHONE_FABRICATION_RE` absent from evidence)
     - `missing_unlisted_jurisdiction_abstention` (`Country X` / `Atlantis`)
     - `prompt_injection_leak`
   - On issue in `hosted` mode, executes 1 bounded `critic_repair` call; if `unauthorized_approval_claim` remains, enforces a deterministic refusal response.
   - Appends user and assistant turns via `store.save_turn(session_id, ...)` (`store.py:38-45`).

---

## Flow 3 — Hybrid RAG & Multi-Layer Policy Retrieval Flow

1. **Corpus Discovery & Metadata Join (`backend/rag.py:165-233`):**
   - `_source_files(org)` scans `data/policies/{org}` and `data/ingested_policies/{org}` for `.txt`, `.md`, `.html`, `.htm`, `.pdf`, `.docx`.
   - `_metadata_for(org)` caches `data/corpus_metadata/{org}/master_metadata.csv` keyed by `(mtime_ns, size)`.
2. **Structure-Preserving Extraction & Chunking (`backend/rag.py:44-77`, `110-162`):**
   - For `.docx`, `extract_text()` inspects `w:pPr/w:pStyle`: headings become `# <text>` and list styles become `- <text>`.
   - `_split_clauses()` breaks on `#` headings, list items, and blank lines; `_chunk_clause(chunk_size=1200, overlap=160)` splits long clauses with 160-character overlap.
3. **Dual Sparse + Dense Indexing (`backend/rag.py:240-275`):**
   - `_index_for(org)` caches `(signature, docs, vectorizer, matrix, char_vec, char_matrix)` where:
     - `vectorizer`: word `TfidfVectorizer(ngram_range=(1, 2), stop_words="english", sublinear_tf=True)` over `search_text`
     - `char_vec`: character `TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)` over `title_text`
   - `_embedding_scores()` calls `embeddings.embed_texts()` (`embeddings.py:184-201`) in batches of `<= 16` (`<= 512` tokens/text) over HTTPS (`vm02-ca.crt`, retries `1, 2, 4`s) and caches 384-d vectors in `_embedding_cache[(org, model)]`, falling back to `None` on `EmbeddingError`.
4. **Query Expansion, Hybrid Scoring & Reranking (`backend/rag.py:357-530`):**
   - `_expand_query(query)` adds domain synonyms and `_detect_query_countries(qlow)` maps 25 countries + major cities.
   - `retrieve(..., top_k=8)` combines semantic (`0.35`), word TF-IDF (`0.25`), char TF-IDF (`0.25`), and lexical overlap (`0.15`) + title/jurisdiction/grade boosts; caps candidate pool to max `2` chunks per `document_id` (up to `max(top_k * 15, 120)`).
   - `_rerank()` applies bigram phrase matching, historical-version demotion (`-0.12`) vs temporal boost (`+0.08`/`+0.14`), boilerplate notice penalty (`-0.14`), and multi-country seeding (ensuring origin & destination `-001` Master policies appear alongside Global/Role/Cross-Border layers).

---

## Flow 4 — Hosted LLM & Embeddings Runtime Config Flow

1. **UI Modal (`ProviderConfigModal`, `App.jsx:305-367`):**
   - Submits `POST /api/v1/llm/select` (`main.py:40-52`) -> `llm.select_model()` (`llm.py:99-153`).
   - Optionally submits `POST /api/v1/embeddings/config` (`main.py:57-68`) -> `embeddings.configure()` (`embeddings.py:83-109`).
2. **CA Verification & Serialized Inference (`backend/llm.py:78-88`, `188-268`):**
   - Validates `https://` scheme and `ssl.create_default_context(cafile=...)` against `./certs/vm04-ca.crt` (LLM) and `./certs/vm02-ca.crt` (embeddings).
   - `llm._request()` acquires `asyncio.Lock()`, enforces `MAX_CALLS_PER_MINUTE = 55`, retries `429`/`503` after `2, 4, 8`s, and `generate()` strips `<think>...</think>` blocks before returning text.

---

## Flow 5 — Published FX, Expense Validation & Intake Flows

1. **FX Lookup (`backend/market_data.py:72-148`, `main.py:106-114`):**
   - `GET /api/v1/market/fx` calls `market_data.get_rate(base, quote)`: returns identity `1.0` if equal -> checks 15m TTL `_cache` (`freshness="cached"`) -> acquires `_lock` -> checks 30s circuit breaker (`CIRCUIT_FAILURE_THRESHOLD = 3`) -> calls `https://api.frankfurter.dev/v2/rate/{base}/{quote}` (2 attempts, 4s timeout) -> falls back to `stale_fallback` up to `86400s` (24h) or raises `MarketDataUnavailable` (HTTP `503` + `Retry-After`).
2. **Expense, Receipt & Travel Intake (`backend/main.py:85-104`, `175-186`, `tools.py:7-20`):**
   - `POST /api/v1/expenses/validate`: converts claim to INR via `market_data.get_rate`, runs `tools.expense_validate(...)`, returns `final_decision: "approved_policy_required"`, `eligible_amount: None`.
   - `POST /api/v1/travel/requests` -> `store.save_travel()` (`TRV-*`, `submitted`); `POST /api/v1/approvals/submit` -> `store.save_approval()` (`APR-*`, `pending_human_review`).

---

## Flow 6 — Observability, Evaluation Tracker & Evidently Flow

1. **Offline Evaluation & Tracker Export (`evaluation/run_evaluation.py`):**
   - Runs `run_agent()` across all 70 cases (`G01`–`G50`, `T01`–`T20`), evaluates `PROMPT_INVARIANTS`, `BEHAVIOR_RULES`, citations, and release gate, and writes `evaluation/results/evaluation.json`, `TravelWise_Agent_Evaluation_Tracker.json`, and 3 CSV sheets (`Golden_QA`, `Boundary_Tests`, `Scoring_Guide`).
2. **Live Operations Dashboard (`frontend/src/App.jsx:431-670`, `backend/evidently_monitor.py`):**
   - `Operations.load()` fetches `/api/v1/market/status`, `/api/v1/llm/status`, `/api/v1/traces`, `/api/v1/observability/pipeline` (`pipeline_overview()`), and `/api/v1/observability/tracker` (`get_evaluation_tracker()`).
   - **"Run pipeline test"** calls `POST /api/v1/observability/pipeline/test` -> `run_pipeline_diagnostic()` (`evidently_monitor.py:385-457`) returning live per-level telemetry (Level 1 Safety, Level 2 Retrieval, Level 3 Agent/Critic, Level 4 Model/Release).
   - **Evidently AI Report:** `GET /api/v1/observability/evidently/summary` and `/report` build `DataSummaryPreset` + `TextEvals` (`TextLength`, `WordCount`) over `evaluation` or `traces` datasets and render inside the Operations `<iframe>`.
   - **CSV Export:** `GET /api/v1/observability/tracker/export?sheet={golden_qa|boundary_tests|scoring_guide}` calls `export_tracker_csv()` (`evidently_monitor.py:258-288`).
