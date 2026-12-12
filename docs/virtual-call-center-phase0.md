# Virtual Call Center — Phase 0 discovery (Payments first)

Status: discovery, 2026-12-11. Nothing here is approved or built by this document.
Input: an external architecture proposal ("GMO Préstamos Virtual Call Center", 8
departments, 4 payment agents, 15 new tables). This file checks that proposal against
the code that exists today and corrects it where it conflicts with the house rules.

## 1. Verdict

The proposal treats the Payments department as greenfield. It isn't: the hard part
(a live Twilio ↔ Gemini voice agent that verifies identity and talks about an overdue
loan without writing anything) is already built and tested in this repo. What is
missing is the plumbing **around** it: nobody dials it, and its results go nowhere.

So the first deliverable is not "an agent platform" or "four payment agents": it is
connecting the existing collections agent to the backend, through the payments RFC
process.

## 2. What already exists (verified in code)

| Proposal item | What exists | Where |
|---|---|---|
| Voice gateway (Twilio Media Streams ↔ Gemini Live) | 4 bridges: secretary, collections, aval, reference. Barge-in, silence watchdog, call caps, metering | `voice/*_bridge.py`, `voice/audio.py` |
| Call authorization | Twilio signature + HMAC call token signed by the backend (`purpose`, companyId, clientId, loanId); unset secret = every call refused | `voice/call_token.py`, `collections_bridge.twilio_stream` |
| "Payment Reminder" agent (overdue) | `collections_voice_agent`, prompt `collections_voice_v1.3` | `agents/collections_voice/` |
| Identity before disclosure | Caller must say first name **and** a surname the model was never told; the loan figures are only returned after that match | `confirm_customer_identity` |
| Backend-authoritative figures | Situation computed in code from schedule + payments; any doubt → `hold` with no amount (payment under review, rejected, partial, unknown status, data unavailable) | `loan_collections/situation.py` |
| "I already paid" handling | Regex in code → `REQUEST_HUMAN`, never a promise, no amount said | `loan_collections/handoff.py` |
| Contact policy | Opt-out, no Sundays, 08–20 Hermosillo, 1 contact/day; unknown history = refuse | `loan_collections/reminders.may_contact` |
| Upcoming-payment reminders (T-3/T-1/DUE/OVERDUE) | Fixed templates, WhatsApp + SMS text. **Preview only, no sender** | `loan_collections/reminders.py`, `POST /collections/reminder-preview` |
| WhatsApp collections conversation | `collections_whatsapp` agent | `POST /collections/whatsapp` |
| Call outcome | `CallResult` (duration, endedBy, proposals, toolTrace, promptVersion, tokens) + `ensure_outcome` (every call ends with a proposal or a human) | `collections_bridge.py` |
| Payment state machine | `PENDING_CONFIRMATION → CONFIRMED / REJECTED / ESCALATED → DISPUTED → CANCELLED`, payee confirms, support validates CEP | POSVending `docs/p2p-direct-payments-architecture.md` §8 (frozen, RFC-governed) |
| Call placement | `POST /voiceCalls/place` — **secretary only** | backend `modules/voiceCalls.py` |
| Agent-call logging | `integrationLogs` (service `loanagents_smartloans`) | backend |

## 3. Real gaps

1. **No dialer for collections.** The backend only places secretary calls
   (`VOICE_STREAM_URL` → `/voice/twilio-stream`). Nothing mints a `purpose: collections`
   token or targets `/voice/collections-stream`, so the agent can't be reached in production.
2. **No result sink.** `RESULT_HOOKS` is empty outside the dev simulator. A
   `PROMISE_TO_PAY` or `REQUEST_HUMAN` from a real call is logged (safe summary) and lost.
3. **No sender for reminders.** WhatsApp/SMS reminder texts are preview-only.
4. **No scheduler/campaign.** Nothing decides who gets contacted when.
5. **No inbound payments line.** All four bridges answer outbound calls placed by the backend.
6. **No call history screen** in the POS.

## 4. Corrections to the proposal

| Proposal says | Problem | Use instead |
|---|---|---|
| Tools `register_payment_report`, `submit_payment_evidence`, `create_payment_dispute`, `create_callback_request`, `create_call_outcome` | Agents never write (repo rule §1) | `propose_action` capabilities, validated in `tools/pending_actions.py`, stored and executed by the backend after a human/deterministic confirmation |
| States `EXPECTED / REPORTED / PENDING_VERIFICATION / VERIFIED …` | Second state machine competing with the frozen one | The existing `loanPayments` states; the call adds proposals, never a payment state |
| "Payment Verification agent" checks CEP | Confirmation belongs to the payee and support (§8). An agent touching it is a money-domain change | No verification agent. A call that hears "ya pagué" → `REQUEST_HUMAN` (already done) |
| Admin dashboard edits prompts, model, tools at runtime | Prompts are versioned code (`PROMPT_VERSION`), tool lists are code, and prompt changes need a 3× live run. Runtime-editable prompts skip all of that | v1 registry is **read-only**: list agents + prompt versions from code; enable/disable via env (secrets already gate each bridge) |
| 15 new `call*` / `virtualAgent*` tables | Schema invented before need; most rows would duplicate `integrationLogs` | One table for call results/outcomes, designed by the factory from `structure_database.csv` |
| Voice "Payment Reminder" for upcoming installments | Voice refuses unless the loan is overdue (`refusal()`), by design | Upcoming = WhatsApp/SMS templates (exist); voice = overdue only. Change only by decision |
| Caller ID + "basic/strong verification levels" | Already stricter: surname-not-told match | Keep current check; inbound will need its own (no token there) |
| "Collections" and "Payments" as separate departments | In code they are the same flow | One payments/collections area |

## 5. PRD / RFC structure (fitted to the real process)

Money-domain changes go through an RFC against the P2P architecture; new backend
modules go through the posgmo-factory PRD pipeline. So:

1. **RFC-006 Collections Engine (scope: contact only)** — POSVending `docs/rfcs/`.
   Already in the §16 backlog, unwritten. Scope it down to: who may be contacted,
   by which channel, when; what a call/WhatsApp contact may record
   (`PROMISE_TO_PAY`, `REQUEST_HUMAN`); who reviews it; that no contact ever changes
   a payment state. Plans, settlements (D20) stay out.
2. **PRD collectionContacts** (factory → backend): result table + SP,
   `POST` to receive a `CallResult` from LoanAgents (worker-key auth, idempotent on
   `callSid`), a placement endpoint for `purpose: collections` (copy of `voiceCalls.place`),
   list endpoint for the POS.
3. **LoanAgents change** (this repo, no new agent): a `RESULT_HOOKS` entry that posts
   the `CallResult` (without transcript unless the RFC allows it) to that endpoint.
4. **POS screen**: contact history + pending human reviews.
5. Later, each its own PRD: reminder sender (uses existing templates), scheduler,
   inbound payments line, read-only agent registry.

## 6. Agent specifications

Use the existing contract rather than a new 15-field one: `agents/<name>/agent.py` +
`prompt.py` with `PROMPT_VERSION`, `MeteredRunner`, shared `_session_service`, trusted
values from the signed token / session state, writes only via `propose_action`.

| Agent | Status | Channel | May propose |
|---|---|---|---|
| `collections_voice_agent` (v1.3) | Built, not wired | Outbound voice, overdue only | `PROMISE_TO_PAY`, `REQUEST_HUMAN` |
| `collections_whatsapp` | Built | WhatsApp | same |
| Reminder sender | Not an agent: fixed templates | WhatsApp/SMS | — |
| Inbound payments support | Not built | Inbound voice | `REQUEST_HUMAN` only (v1) |

## 7. Implementation plan

| Step | Deliverable | Repo | Gate |
|---|---|---|---|
| 0 | This discovery | LoanAgents | — |
| 1 | RFC-006 (contact-only scope) | POSVending | Approved by you |
| 2 | PRD collectionContacts → factory | Agent_POSGMO → backend | Schema check vs. live DB (no prod DDL without confirming) |
| 3 | Result hook + tests | LoanAgents | pytest + simulator run |
| 4 | Placement endpoint, flag-off (`*_ENABLED=0`) | backend | Test call to own phone only |
| 5 | POS history/review screen | POSVending | Loader rules, es-MX copy |
| 6 | Pilot: manual "Llamar" button on one overdue loan, no scheduler | all | Legal review of hours/recording notice |
| 7 | Reminder sender → scheduler → inbound | per PRD | Each after the previous is live |

Open decisions for the RFC: transcript retention (today nothing is stored); whether
upcoming-payment reminders ever use voice; legal review of contact hours (code comment
says "legal review pending").
