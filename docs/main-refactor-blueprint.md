# main.py refactor — dependency map and migration blueprint

Status: all phases done (2026-11-30). main.py went from 2,694 lines to 127 and now only assembles the
app. Line numbers below are `main.py` at `d4c1ab1`, before Phase 1 — use them with `git show d4c1ab1:main.py`.

End check against that original: all 200 top-level names exist exactly once (plus one `logger =
logging.getLogger("main")` per module that logs), 197 moved definitions are source-identical, every
comment survived except the two `# ── Product …` section dividers (now the `pos_catalog` module docstrings),
same route set, same middleware, 26 runners on one session service, OpenAPI snapshot unchanged, and
no test or tool reaches into `main` for anything but `main.app`.

Goal: a modular monolith. Same `uvicorn main:app`, same paths, contracts, runners,
`app_name`s, session keys and in-process state. Moving code and changing code are
separate commits.

---

## 0. Before anything moves

1. **Commit the work in progress** (`_traffic_light`, `get_available_credit`, risk
   prompt, `tests/test_new_borrower_rate.py`). Refactoring on top of an uncommitted
   logic change mixes the two in one diff.
2. **Baseline:** `python3 -m pytest -q tests/` → 699 passed, **1 failed**
   (`test_negotiation_agent.py::test_root_agent_is_negotiation_agent` expects
   `negotiation_agent`, root is now `orchestrator_agent` — stale test, pre-existing).
   Fix or mark it first so "green" means something during the moves.
3. Snapshot the contract: dump `app.openapi()` to a file now; after every phase the
   dump must be byte-identical (paths, methods, schemas, defaults). This is the cheapest
   complete check that no endpoint changed.

---

## 1. Endpoints (24 in main.py + 8 mounted routers)

Session column: **fresh** = new session per call, never deleted · **persistent** = keyed
by a business id, carries history · **one-shot** = created and deleted in `finally`.
Read column: where the answer comes from.

| Lines | Endpoint | Runner → app_name | Session | Read | Helpers / deps |
|---|---|---|---|---|---|
| 233 | POST /negotiate | `_support_runner` → loan_agents_support **or** `_negotiate_runner` → loan_agents | fresh | state `support_reply` / `negotiation_reply` | — |
| 375 | POST /analyze-proposal | `_analysis_runner` → loan_agents_analysis | fresh | state `risk_assessment`, `recommendation` | `_traffic_light`, `NEAR_LIMIT_SHARE`, `_strip_json_fences`; backend `get_credit_score`, `get_available_credit`, `get_client_loans` (sync, on the event loop) |
| 456 | POST /contract | `_contract_runner` → loan_agents_contract | fresh | state `contract_result` | `_strip_json_fences` |
| 545 | POST /extract-id-fields | `_id_extraction_runner` → loan_agents_id | fresh | state `id_extraction_result` | `_resolve_image`; `clean_ine_ids`, `clean_vigencia`, `clean_curp`, `clean_clave_elector` |
| 669 | POST /validate-face | `_face_validation_runner` → loan_agents_face | fresh | state `face_validation_result` | `_resolve_asset` → `_resolve_image`; fail-closed; `print()` audit log |
| 842 | POST /validate-transfer-evidence | `_evidence_runner` → loan_agents_evidence | fresh | state `transfer_evidence_result` | `_resolve_image`; fail-closed |
| 931 | POST /transfers/extract-evidence | `_transfer_extraction_runner` → loan_agents_transfer | fresh (no session_id passed) | state `transfer_extraction_result` | `_resolve_image`, `review_extraction`, Hermosillo date |
| 972 | POST /cash-register/review-closeout | `_cash_register_runner` → loan_agents_cash_register | fresh | state `cash_register_review` | — |
| 1020 | POST /expenses/categorize | `_expense_runner` → loan_agents_expense | fresh | state `expense_categorization` | — |
| 1278 | POST /expenses/extract-ticket | `_ticket_extraction_runner` → loan_agents_ticket | fresh | state `ticket_extraction_result` | `_extract_ticket_raw`, `_build_ticket_response`, `_sniff_image_mime`, `RecordMatch`; `list_suppliers`, `list_products`; matching/reconcile/proposal modules |
| 1408 | POST /products/extract-label | `_product_extraction_runner` → loan_agents_product | fresh | state `product_extraction_result` | `_extract_product_label_raw`, `_find_existing_product`, `RecordMatch`, `reconcile_product_label`, `list_products`, `match_product` |
| 1514 | POST /products/web-lookup | `_product_web_lookup_runner` → loan_agents_product_web | fresh | **this turn's events** + grounding | `_web_lookup_raw`, `reconcile_web_lookup`, `parse_pack`, `match_product`, `MATCHED`, `RecordMatch`, `list_products` |
| 1554 | POST /clients/follow-up-suggestion | `_client_followup_runner` → loan_agents_client_followup | fresh | state `client_followup_suggestion` | — |
| 1605 | POST /support/pos-clients | `_pos_clients_support_runner` → …_pos_clients_support | persistent `pos-clients-support-{conversationId}` | state reply + state `pending_action` | `_get_or_create_pos_session`, `PendingAction` |
| 1658 | POST /support/pos-income | `_pos_income_support_runner` | persistent | state reply + `pending_action` | same |
| 1697 | POST /support/pos-expenses | `_pos_expenses_support_runner` | persistent | state reply + `pending_action` | same |
| 1735 | POST /support/pos-accounting | `_pos_accounting_support_runner` | persistent | state reply | `_get_or_create_pos_session` |
| 1770 | POST /support/pos-rewards | `_pos_rewards_support_runner` | persistent | state reply | `_get_or_create_pos_session` |
| 2162 | POST /support/whatsapp-reservations | `_whatsapp_reservations_runner` **or** `_whatsapp_campaign_runner`, both → loan_agents_whatsapp_reservations | persistent `wa-reservations-{company}-{branch or 0}-{phone}`, idle-expired after 6 h | **this turn's events**, 1 retry | all WhatsApp helpers (§3), `_classify_whatsapp_message`, `fetch_active_notices`, `context_notices`, `_CLOSED/_HANDOFF_WHATSAPP_CHATS`, `PendingAction` |
| 2380 | POST /support/whatsapp-insights | `_whatsapp_insights_runner` → …_whatsapp_insights | one-shot | events | `_run_one_shot_json` |
| 2470 | POST /signup/service-finder | `_service_finder_runner` → …_service_finder | one-shot, 20 s timeout | events | `_run_one_shot_json`, `_signup_rate_limit`, `_finder_calls`, `_finder_response`, `FINDER_*` |
| 2590 | POST /signup/business-menu | `_business_menu_runner` → …_business_menu | one-shot, 60 s timeout | events | `_run_one_shot_parts`, `_signup_rate_limit`, `_menu_calls`, `_business_menu_response`, `menu_file_to_parts`, `fetch_website`, `MENU_*` |
| 2654 | POST /orders/triage-summary | `_order_triage_runner` → …_order_triage | fresh | state `order_triage_result` | — |
| 2686 | GET /health | — | — | — | — |

Mounted routers (lines 141–153, order matters only for overlapping paths — there are
none): `intake_router`, `site_router`, `voice_router`, `collections_voice_router`,
`collections_router`, `aval_voice_router`, `proof_documents_router`, `smart_score_router`.

**26 runners, 25 distinct app_names** — the campaign runner deliberately shares
`loan_agents_whatsapp_reservations` with the company runner (same chat history).

---

## 2. Shared pieces (what crosses domain lines)

These decide where files go. Anything used by 2+ domains goes to `modules/agent_runtime.py`, `modules/media.py` or
`schemas/common.py`; everything else stays in its domain.

| Symbol | Line | Used by | Goes to |
|---|---|---|---|
| `_session_service` | 166 | every endpoint, 26 runners, tests (`.sessions`) | `modules/agent_runtime.py` — **one instance** |
| 26 `MeteredRunner`s | 187–214 | one endpoint each (WA has 2) | `modules/agent_runtime.py` |
| `_get_or_create_pos_session` | 169 | 5 POS support + WhatsApp | `modules/agent_runtime.py` |
| `_run_one_shot_json` | 2089 | WA classifier, WA insights, service finder | `modules/agent_runtime.py` |
| `_run_one_shot_parts` | 2535 | business menu | `modules/agent_runtime.py` |
| `_strip_json_fences` | 156 | 15 call sites | `modules/agent_runtime.py` |
| `_decode_image`, `_fetch_image_bytes`, `_resolve_image` | 525–542 | identity, transfers, tickets, product label | `modules/media.py` |
| `_sniff_image_mime` | 1177 | ticket, product label | `modules/media.py` |
| `PendingAction` | 1594 | POS support (3) + WhatsApp | `schemas/common.py` |
| `RecordMatch`, `MatchCandidate` | 1067–1082 | ticket, product label, web lookup | `schemas/common.py` (or `schemas/pos_catalog.py` — all three are catalog) |
| `_signup_rate_limit` | 2440 | service finder + business menu | `routes_/signup.py` |
| `logger`, `logging.basicConfig` | 74–80 | everything; `test_aval_voice` imports `main` **just to configure logging** | `main.py`, must still run on `import main` |
| `Runner` import | 31 | nothing (`noqa: F401`) | drop |
| `_classify_whatsapp_topic` | 2131 | tests only | keep beside `_classify_whatsapp_message` |

### Process-local state — move, don't re-create

| Global | Line | Lifecycle | Rule |
|---|---|---|---|
| `_session_service` | 166 | process | single module-level instance in `modules/agent_runtime.py`; every other module imports it |
| `_CLOSED_WHATSAPP_CHATS` | 2026 | process; discarded on idle expiry (2180) | lives in the WhatsApp conversation module, next to the code that mutates it |
| `_HANDOFF_WHATSAPP_CHATS` | 2030 | same | same |
| `_finder_calls` | 2420 | process, per-IP deques | in `routes_/signup.py` |
| `_menu_calls` | 2504 | same | same |

All are module-level objects; importing them from their new home keeps one instance.
The danger is only re-declaring one (e.g. a second `InMemorySessionService()`).

---

## 3. WhatsApp block (1795–2344) — internal dependency graph

~550 lines: 250 of pure text rules, 30 of classifier, 180 of orchestration.

```
support_whatsapp_reservations (2162)          ← orchestration, owns the 2 state sets
 ├─ _get_or_create_pos_session, _session_service, 2 runners
 ├─ _classify_whatsapp_message ─ _run_one_shot_json ─ _whatsapp_topic_runner
 ├─ fetch_active_notices / context_notices      (tools/operational_notices)
 ├─ _clean_customer_name ─ _NAME_PART
 ├─ _whatsapp_route ─ runs_campaign, _CAMPAIGN_WORDS, _DEFAULT_GREETING, _COMPANY_WORDS
 ├─ _promises_a_person ─ _PROMISES_A_PERSON
 ├─ _without_promotions / _without_new_customer_promo / _goodbye_only
 │     ─ _PROMO_SENTENCE, _NEW_CUSTOMER_PROMO, _GOODBYE_FALLBACK, _drop_dangling
 ├─ _fix_closing_options ─ _OPTIONS_RE, _CLOSING_RE, _CLOSING_EXACT, _drop_dangling
 ├─ _conversation_stage ─ _answer_kind, _closes_chat
 ├─ _message_outcome ─ _answer_kind
 └─ _is_reaction, _is_ack, _is_closing_thanks, _has_thanks, _closes_chat
       ─ _courtesy_words ─ _THANKS, _ACK_WORDS, _FAREWELL_WORDS, _CLOSING_ONLY_WORDS
```

Everything except the endpoint body is pure (no I/O, no state) — that's what makes
the split safe. Suggested files (3, not 6 — `routing` alone would be 25 lines):

- `modules/whatsapp_rules.py` — every pure function and regex above (stage, outcome,
  route, courtesy words, reply cleanup, name cleanup).
- `modules/whatsapp_classifier.py` — `_classify_whatsapp_message`, `_classify_whatsapp_topic`,
  `_WHATSAPP_TOPIC_TIMEOUT_SECONDS`.
- `modules/whatsapp_conversation.py` — the turn (today's endpoint body), the two state
  sets, `_WHATSAPP_SESSION_IDLE_SECONDS`, `_WEEKDAYS_ES`, `_CLIENT_STATUSES`.
- `routes_/whatsapp.py` — both routes (reservations + insights), calling the above.
  As built: the reservations turn stays one function in `modules/whatsapp_conversation.py`
  (its docstring is the OpenAPI description) and `routes_/whatsapp.py` registers it with
  `router.post(...)(support_whatsapp_reservations)`, so handler, name and docs are unchanged.
  Live run 2026-11-29, 3 runs: answer 3/3, goodbye closes 3/3, "ok" after close silent 3/3,
  booking request handled 3/3; slowest turn 4.6 s.

---

## 4. Tests and tools that reach into `main` — the real constraint

~200 references in 14 test files + `ticket_eval/run_eval.py`. Three kinds, three risks:

1. **`from main import X` / `main.X` reads** (pure helpers, request models, `main.app`) —
   break loudly with `ImportError`/`AttributeError`. Safe: fix as you go.
2. **`monkeypatch.setattr(main._some_runner, "run_async", …)`, `main._session_service`,
   `main._CLOSED_WHATSAPP_CHATS.clear()`** — patch the *object*, so they keep working
   from any module as long as there's one instance.
3. **`monkeypatch.setattr(main, "name", …)` — rebinds a module global. 11 of these:**
   - `_classify_whatsapp_message` × 8 (test_whatsapp_reservations_agent ×7, test_whatsapp_topic_insights ×1)
   - `list_products` × 2 (test_ticket_matching, test_product_web_lookup)
   - `list_suppliers` × 1 (test_ticket_matching)

   **This is the trap.** If `main.py` re-exports the moved names, these patches still
   "succeed" but patch the wrong module: the endpoint keeps calling the real classifier
   (a live Gemini call) or the real backend. Each must be retargeted to the module that
   *calls* the function, in the same commit as the move — e.g.
   `monkeypatch.setattr(whatsapp_conversation, "_classify_whatsapp_message", …)`.

**Decision: no compatibility re-exports in `main.py`.** Tests and `ticket_eval` move to
the new import paths in the same commit as the code they cover. A shim would hide
category 3 and turn `main.py` back into a junk drawer.

---

## 5. Target layout — POS GMO conventions

Follows the ecosystem layout (`Agent_POSGMO/CLAUDE.md` → "Backend Folder Structure",
`Conventions/repo_conventions.json`; same shape as `smartloans_backend`). The
`api/ services/ core/` layout of the first draft is the one the factory records as
"never adopted", so it isn't used.

```
main.py                       app, logging, CORS, metering middleware, every include_router, /health
routes_/<name>.py             thin APIRouter (`router = APIRouter()`), no business logic
schemas/<name>.py             Pydantic request/response models for routes_/<name>.py
modules/<name>.py             logic: agent runs, reconciliation, rules decided in code
agents/<name>/                agent.py + prompt.py (unchanged, repo CLAUDE.md §2)
tools/                        backend REST client, propose_action (unchanged)
```

| File | Holds |
|---|---|
| `modules/agent_runtime.py` | the one session service, 26 runners, session + one-shot helpers, `_strip_json_fences` |
| `modules/media.py` | image decode/fetch/resolve, mime sniff |
| `schemas/common.py` | `PendingAction`, `RecordMatch`, `MatchCandidate` |
| `routes_/loans.py` + `modules/loans.py` | /negotiate, /analyze-proposal, /contract; `_traffic_light`, `NEAR_LIMIT_SHARE` |
| `routes_/identity.py` | /extract-id-fields, /validate-face |
| `routes_/transfers.py` | /validate-transfer-evidence, /transfers/extract-evidence |
| `routes_/pos_operations.py` | cash-register, expenses/categorize, clients/follow-up, orders/triage |
| `routes_/pos_catalog.py` + `modules/pos_catalog.py` | expenses/extract-ticket, products/extract-label, products/web-lookup; ticket/label/web-lookup runs and matching |
| `routes_/pos_support.py` | 5 × /support/pos-* |
| `routes_/whatsapp.py` + `modules/whatsapp_rules.py`, `modules/whatsapp_classifier.py`, `modules/whatsapp_conversation.py` | whatsapp-reservations, whatsapp-insights (§3) |
| `routes_/signup.py` + `modules/signup.py` | service-finder, business-menu, rate limit; response sanitizers |

Each `schemas/<name>.py` goes with the `routes_/<name>.py` of the same name.

Conventions applied:

- **`main.py` registers every router**, like the backend's `main.py`, in the original
  endpoint order. No app factory.
- **Folders have no `__init__.py`**, like `routes_/`, `modules/` and `schemas/` in the
  backend.
- **File names are snake_case**, which differs from the backend's camelCase
  (`customerProofDocuments.py`). This repo's own files are snake_case (`tools/backend_api.py`,
  `agents/whatsapp_reservations/`, `smart_score_api.py`), and the repo's rules win on
  conflict. Decided 2026-11-29: snake_case stays.
- **Flat `modules/`**, no subfolders (WhatsApp is three `whatsapp_*.py` files).
- **A `modules/` file only where there's logic.** 12 endpoints are "build context → run
  agent → map JSON"; those stay whole in their `routes_/` file. Logic modules exist for
  tickets/products, WhatsApp, the traffic light and the signup sanitizers.
- **No per-topic support modules.** The 5 POS support endpoints are the same 30 lines
  with a different runner and key: one file, and later (§7) one helper.
- **Ticket extraction is catalog, not POS operations.** It shares `RecordMatch`,
  `match_product` and `list_products` with label reading and web lookup.
- **Keep `agents/*/reconcile.py, proposal.py, matching.py` and `agents/id_document/`
  where they are.** They're already the domain logic; `modules/` imports them.
- **Adding an agent** = agent package + one runner line in `modules/agent_runtime.py` + an
  endpoint in the domain's `routes_/` file (+ `include_router` in `main.py` only for a new
  domain). No auto-discovery registry: it would hide which runner/app_name an endpoint uses.
- ✅ 2026-11-30, finishing the layout: every `routes_/` endpoint is now a thin wrapper
  (decorator, docstring = OpenAPI description, `return await <module>.<fn>(req)`) over `modules/`;
  the older routers moved too — `intake_api.py`, `collections_api.py`, `proof_documents_api.py`,
  `smart_score_api.py` and `site_commercial/routes.py` → `routes_/` + `modules/` + `schemas/`
  (`intake`, `loan_collections`, `proof_documents`, `smart_score`, `site`), and the three voice
  websockets → `routes_/voice.py` with the call logic still in `voice/`. Loggers keep their old
  names. Still separate on purpose: loan_collections, proof_documents and smart_score keep their
  own InMemorySessionService and runners (unifying them is its own change).
- Azure's startup command is set in the portal (the workflow just zips `./*`, so the new
  folders ship). Confirm it is `uvicorn main:app` / gunicorn `main:app`.

---

## 6. Phases — one domain per commit, moves only

Each phase: move code verbatim (renames only to drop the module-private `_` where a
name is now imported across modules — optional, and if done, done in its own commit),
update test imports/patch targets, then `pytest` green + OpenAPI dump identical.

| # | Phase | Moves | Tests to retarget |
|---|---|---|---|
| 0 | Prep | commit WIP; fix the stale negotiation test; OpenAPI snapshot | — |
| 1 | Infrastructure ✅ | `modules/agent_runtime.py`, `modules/media.py`, `schemas/common.py`. App setup and router registration stay in main.py. Endpoints stay in main.py and import these | none yet: main still imports the runners, `_session_service` and `RecordMatch` because its endpoints use them, so `main.X` keeps resolving to the same objects. Retarget each when its endpoint moves |
| 2 | Loans + identity + transfers ✅ | `routes_/{loans,identity,transfers}.py`, `schemas/` of the same names, `modules/loans.py` | test_new_borrower_rate (`_traffic_light`) |
| 3 | POS operations ✅ | 4 one-shot endpoints | none |
| 4 | POS catalog ✅ | ticket/label/web-lookup + service | test_ticket_matching (incl. `list_products`/`list_suppliers` patches), test_ticket_proposal, test_ticket_eval_scoring, test_product_extraction_agent, test_product_web_lookup (`list_products` patch), `ticket_eval/run_eval.py` |
| 5 | POS support ✅ | 5 endpoints | none |
| 6 | WhatsApp ✅ | §3 | test_whatsapp_reservations_agent, test_whatsapp_topic_insights (all 8 `_classify_whatsapp_message` patches → `conversation`) |
| 7 | Signup ✅ | 2 endpoints + rate limit | test_service_finder_agent, test_business_menu_agent (`_finder_calls`, `_menu_calls`) |

**Route order.** From Phase 3 on, a domain whose endpoints weren't next to each other in
main.py is registered as one router, so those endpoints move earlier in `app.routes`.
Matching can't change: every moved path is static, the only parameterized path is
`/site/admin/leads/{lead_id}` (a different prefix), and there are no duplicate paths. The per-phase check is
therefore same route set + no duplicates + OpenAPI snapshot, not same order.

**Logger names.** Endpoints log through `logging.getLogger(__name__)`, so today every line is
`main: …`. A module that takes over an endpoint should use `logging.getLogger("main")` so
Azure log searches keep working; renaming loggers is a separate, deliberate change.

Phase 6 also needs the CLAUDE.md live run: drive `/support/whatsapp-reservations` with
`TestClient` against Gemini through a few real conversations, ≥3 runs, same hit rate
and latency as before the move. A pure move shouldn't change it — the run proves that.

---

## 7. After the moves — real improvements, each its own change

Found while mapping. None belong in the move commits.

1. ✅ **Done 2026-11-30**: `_run_agent_once` + `_json_output` in `modules/agent_runtime.py` replace the
   14 run-and-parse copies (net −161 lines, not the ~250 estimated). Per-endpoint post-processing
   (ticket/label type check and enum round-trip, face audit log) stays at the call site. Was: **One runner helper.** 12 endpoints repeat create session → run → get session →
   `state[key]` → strip fences → `json.loads`. A `run_agent_json(runner, app_name,
   output_key, message, user_prefix)` deletes ~250 lines and is what makes a new agent
   cheap. Not a pure move: the copies differ slightly (`/transfers/extract-evidence`
   passes no session_id; ticket keeps `raw`; label/ticket do an enum JSON round-trip), so
   it's a behavior change to review on its own.
2. ✅ **Fixed 2026-11-30** (`_one_turn_session` in `modules/agent_runtime.py`, `tests/test_session_cleanup.py`;
   live: before, 6 image calls left 6 sessions; after, none). Was: **Fresh sessions are never deleted (likely memory leak).** Those 12 endpoints create
   a session per call and never delete it; `InMemorySessionService` keeps its events,
   which include the user message — for `/extract-id-fields` and `/validate-face` that's
   the INE photos, five face photos and the presence video, per call, until the process
   restarts. `_run_one_shot_json` already deletes for exactly this reason. Verify by
   counting `_session_service.sessions["loan_agents_face"]` after a few calls.
3. ✅ **Fixed 2026-11-30** (`modules/pos_support.py`, `tests/test_pos_support_turns.py`; live: the
   old code re-sent a CREATE_CLIENT proposal on an unrelated next turn 3/3, the fix 0/3). Was: **POS support reads stale state.** The 5 `/support/pos-*` sessions persist per
   conversation, but the reply comes from `state[output_key]` and `pending_action` from
   state — the exact bug WhatsApp fixed (CLAUDE.md §2): an empty model turn returns the
   previous reply, and a proposal from turn N is returned again on turn N+1 (nothing
   clears `pending_action`; see `tools/pending_actions.py:71`). The POS could then show
   the same confirmation twice.
4. **Blocking backend calls in `/analyze-proposal`.** `get_credit_score`,
   `get_available_credit`, `get_client_loans` run synchronously on the event loop;
   other endpoints use `asyncio.to_thread`.
5. **Face validation logs with `print()`**, not `logger` — fine in Azure today, but it
   bypasses the logging config in `main.py`.
