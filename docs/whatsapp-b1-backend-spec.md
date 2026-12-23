# B1: action gate in `smartloans_backend` (P0)

Input for the factory's PRD. Written on 2026-12-23 from the backend's code on `development`; no backend
file and no database was changed. Context: [whatsapp-agents-structure.md](whatsapp-agents-structure.md), Part 5.

## What the code does today

| Point | Today | Problem |
|---|---|---|
| Pending proposal | In the database: `whatsappConversations.pendingJson` + `pendingExpiresAt` (10 min, database clock) | `get_state` and `clear_pending` are two calls. Two "sí" at once both read it, and both book |
| Crash after booking | `set_last_booked` and the reply run after `sp_reservations` commits | The reservation exists, but nobody knows: the customer gets no folio |
| Webhook retries | `_first_delivery` in `whatsappCloud.py`: a dictionary in memory, 1 hour | A restart or a second instance answers the retry again |
| Inbound log | Runs before `_first_delivery`. Its comment says the SP dedupes; `sp_whatsapp_messages` action 1 is a plain `INSERT` | Every retry logs the message again |
| Sending after booking | The reply to the customer and the two pushes are sent directly; if one fails, it is only logged | The customer or the POS never finds out, and nobody retries |
| Unknown action | The `if/elif` in `reply_to` has no `else` | It disappears without a log |
| Overbooking | `sp_reservations` checks the capacity under a lock | None: the capacity holds. But with free places, one customer can get **two** reservations |

Corrections to the execution plan: there is no `status` column to filter by, and the backend doesn't use
Redis, so both locks go in SQL Server.

## Change 1. Allowed actions (no database change; can ship first)

In `reply_to`, before the `if/elif`:

- allowed: `REQUEST_HUMAN`, `CREATE_RESERVATION`, `REGISTER_CLIENT`, `SEND_CLIENT_QR`; and
  `RECORD_DEMAND_SIGNAL`, `RECORD_LOCATION_HOST` only for companies running the campaign (today, 1);
- anything else: warning with company, channel and the action's name (never its fields), nothing executed,
  and the agent's reply is **not** sent, because it may announce something that didn't happen: send
  `_FALLBACK_REPLY` and alert the staff;
- add `turn_timeout` and `model_call_limit` to `_FAILURE_REASONS`, so the staff alert says why.

## Change 2. One action, one effect

A key that only protects the **record** of the action is not enough. If the reservation is committed and
the process dies before saving `executed`, the next "sí" books again. So the business change and the
action's state are saved in **the same SQL transaction**: either both exist or neither does.

**Table `whatsappActions`**, one row per action that needs a "sí". It replaces `pendingJson`, and B2 extends it.

| Column | Use |
|---|---|
| `actionId` | Unique key, created when the proposal is stored. It travels to the business procedure |
| `channelId`, `customerPhone`, `capability`, `payloadJson` | What to do and for whom. Never in logs |
| `status` | `awaiting`, `executing`, `executed`, `failed`, `cancelled`, `expired`, `superseded`. `unknown` is reserved for actions without a shared transaction (B2); the two in B1 never use it |
| `executionToken` | New value each time someone takes the action. Whoever holds an old one can't write |
| `turnId` | Joins it to the agent's trace |
| `createdAt`, `expiresAt`, `startedAt`, `finishedAt` | Always the database clock |
| `resultJson` | What was done: for example, the folio |

A filtered unique index allows only one `awaiting` or `executing` row per chat.

**Steps for a "sí"**

1. **Take**: one `UPDATE … OUTPUT` moves `awaiting` → `executing`, only if it hasn't expired, and returns a new
   `executionToken`. Of two simultaneous "sí", only one gets a row.
2. **Execute**, in one SQL transaction (below). The backend passes `actionId` and `executionToken` to
   `sp_reservations` action 1. They are optional: the kiosk doesn't send them.
3. **Send** what is in the outbox (below).

**The transaction.** The token is checked **before** the business change, and the action's row stays locked until
the end. Checking it only at the end would also undo the insert, but it would do the work first and leave the
protection depending on one final check.

```sql
SET XACT_ABORT ON;              -- any error undoes everything
BEGIN TRANSACTION;

-- 1. Is this action still mine? The lock is held until COMMIT.
SELECT @status = status, @token = executionToken, @result = resultJson
FROM dbo.whatsappActions WITH (UPDLOCK, HOLDLOCK)
WHERE actionId = @actionId;

IF @status IS NULL OR @status <> 'executing' OR @token <> @executionToken
BEGIN
    ROLLBACK TRANSACTION;       -- nothing was written
    -- return @status and @result: the caller sends the saved result or stops
    RETURN;
END

-- 2. The business change, with the same key: today's capacity check and
--    INSERT INTO dbo.reservations (..., whatsappActionId) VALUES (..., @actionId)

-- 3. The state, and what has to be sent
UPDATE dbo.whatsappActions
SET status = 'executed', resultJson = @newResult, finishedAt = SYSUTCDATETIME()
WHERE actionId = @actionId AND executionToken = @executionToken AND status = 'executing';
IF @@ROWCOUNT <> 1 BEGIN ROLLBACK TRANSACTION; RETURN; END
INSERT INTO dbo.whatsappOutbox (...) VALUES (...);

COMMIT TRANSACTION;
```

This is a sketch: it hasn't been run. A business refusal (`slot_taken`, `closed_day`) sets `failed` with its code in the
same transaction, instead of only undoing it.

| Protection | What it stops |
|---|---|
| Row lock on the action until `COMMIT` | Someone closing the action **while** it runs: they wait, and then find it `executed` |
| `status = 'executing'` and the token | An **old process** that arrives after the action was closed: it writes nothing |
| `reservations.whatsappActionId`, unique when not null | A **second reservation** for the same action, even if the code has a bug. The same column in the clients table |

- **Everyone locks in the same order**: the action first, then the business tables. This avoids deadlocks.
- **Closing a stuck action** is also `UPDATE … WHERE status = 'executing' AND executionToken = <the one it read>`, and it
  changes the token. The job skips locked rows (`READPAST`): a locked row is working, not stuck.
- **One procedure call, one transaction.** Python never opens the transaction or keeps it open while it calls Meta, the
  agent or anything else.

Registering a client works the same way in `sp_clients`. **Its script is not in the repo**: it has to be scripted
from the live database first, and its transaction checked in the PRD.

**What leaves the database: outbox**

SQL can't make a message to Meta or a push atomic: it can't undo something already sent. So the transaction only
saves **what has to be sent**, and sending is a separate step.

| Column of `whatsappOutbox` | Use |
|---|---|
| `outboxId` | Unique key of the send |
| `actionId`, `kind` | Unique together: `customer_reply`, `pos_push`, `customer_push` |
| `status` | `pending`, `sending`, `sent`, `failed`, `unknown` |
| `sendToken`, `startedAt` | Same protection as the action: one sender, and an old one can't change the state |
| `providerMessageId` | Meta's `wamid`: proof that it was accepted |

1. **Right after `COMMIT`**, the same process takes each row (`pending` → `sending`) and sends it, so the customer
   waits no longer than today.
2. With the provider's id, it becomes `sent`. "Sent" means **accepted**, not delivered: the delivery comes later in Meta's
   receipts, already stored in `whatsappMessageDeliveries`.
3. A clear rejection (4xx) is `failed`. A timeout or a crash in `sending` is **`unknown`**: it may have gone out.
4. The job takes the `pending` rows nobody sent. That is safe: they never started.

**Reconciling an `unknown` send**

- If the provider accepts our own identifier, it gets `outboxId`. To check in the PRD: whether Meta returns it in the
  receipts (`biz_opaque_callback_data`). If so, a receipt with that id turns `unknown` into `sent`. This only
  identifies the message; it doesn't stop Meta from sending it twice.
- Without that proof, it isn't sent again by itself:

| Send | If it stays `unknown` |
|---|---|
| `customer_reply` (folio) | If the customer writes again about it, they get the saved result. Otherwise, the staff see it in the alert |
| `pos_push` | Nothing: the POS already shows the reservation, because it checks every minute |
| `customer_push` | Nothing: the WhatsApp reply says the same |

**What happens if the process dies**

| Moment | State left | What to do |
|---|---|---|
| Before executing | `executing`, no reservation | After 2 min → `failed`. Nothing was done; the customer is told and can ask again |
| During the transaction | SQL Server undoes it: `executing`, no reservation | The same |
| **After the commit, before sending** | `executed` with its folio, reply `pending` | The next "sí", or the job, sends the saved folio. **The reservation doesn't run again** |
| While sending, or before saving `sent` | `executed`, reply `sending` | After 2 min → `unknown`. It isn't sent again by itself |

For these two actions, `executing` after 2 minutes with the row unlocked **proves nothing was committed**, because
the change and the state go together. An old process that wakes up later fails the first check of the
transaction and writes nothing.

**A second "sí"**

| Latest action of the chat | Reply |
|---|---|
| `executing`, under 2 min | None: the first one is about to reply |
| `executed`, reply `pending` or `unknown` | The saved result |
| `executed`, reply `sending` | None: it is about to arrive |
| `executed`, reply `sent` less than 60 s ago | None |
| Anything else | It goes to the agent, as today |

**Who closes the stuck ones.** The same procedure, called from two places: when that chat writes again, and
from a job every minute in the backend's scheduler. The job alone isn't enough: `main.py` already warns that
the scheduler can stop silently when Azure idles the process.

**Actions without a "sí"** (`REQUEST_HUMAN`, `SEND_CLIENT_QR`, `RECORD_*`) don't use this table in B1. Change 3
keeps a repeated webhook from running them twice. Their unknown results belong to B2.

**B1 creates `unknown` sends before B2 has a screen to resolve them.** Until then, the job logs them and notifies the staff
once with the chat, and nothing is sent again. The POS screen and the handoff record are specified in B2.

## Change 3. Receive each message once

Table `whatsappInboundMessages` (`messageId NVARCHAR(128)` primary key, `channelId`, `receivedAt`,
`answeredAt`) and its procedure:

- insert if absent, under `UPDLOCK, HOLDLOCK`; return `{"first": true|false}`;
- call it **before** the inbound log, so retries stop duplicating it. `_record_ad_referral` stays first;
- if the database fails, fall back to today's dictionary: a possible duplicate is better than silence;
- `answeredAt` is set when the turn ends, also when the right answer is silence. The webhook answers Meta before
  processing, so if the process dies **Meta doesn't send the message again**. The review job alerts the staff about
  messages with no `answeredAt` after 2 minutes; it doesn't answer them itself;
- keep 7 days and delete older rows in the same procedure, in small batches.

No phone and no text in this table.

## Order and rollback

1. Change 1: code only. Rollback: previous version.
2. Scripts for changes 2 and 3: three new tables, a nullable column in reservations and clients, and optional parameters in
   their procedures. The current
   code keeps working with them. Run by hand, safe to re-run. **DEV and QA use the production database**, so
   this step needs its own approval.
3. Code for change 3, then for change 2. For the first 10 minutes it also reads the old `pendingJson`, so open
   proposals aren't lost. Rollback: previous version; the scripts can stay.

## Done when

Tested with two real connections against a local SQL Server in Docker, never against the shared database:

- two simultaneous "sí" create one reservation and send one reply;
- the process is killed at **each** row of the "process dies" table: never two reservations, and the customer gets
  the folio or is told it wasn't done;
- a process paused for 3 minutes in `executing` wakes up and **can't** commit its reservation;
- an action being executed can't be closed by the job, and one being closed can't be executed;
- with the token check removed on purpose, the unique key still stops the second reservation;
- Meta answers with a timeout: the send stays `unknown`, the reservation stays `executed`, and neither is repeated;
- the same webhook, sent again after a restart, sends no second reply and logs no second row;
- `CREATE_EXPENSE` from the agent is logged as rejected, changes nothing and its text is not sent;
- the kiosk books as before, without `actionId`;
- "sí, pero a las 5", "no", an expired proposal and registering as a client behave as today.

## Not included

Several actions per turn (B2), sessions shared between workers (B3), campaign data out of the code (B4).
Their full text is in Part 5 of the structure document.
