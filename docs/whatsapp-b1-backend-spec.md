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
| `status` | `awaiting`, `executing`, `executed`, `failed`, `cancelled`, `expired`, `superseded`, `unknown` |
| `executionToken` | New value each time someone takes the action. Whoever holds an old one can't write |
| `turnId` | Joins it to the agent's trace |
| `createdAt`, `expiresAt`, `startedAt`, `finishedAt` | Always the database clock |
| `resultJson` | What was done: for example, the folio |
| `repliedAt` | When the customer was sent the result |

A filtered unique index allows only one `awaiting` or `executing` row per chat.

**Steps for a "sí"**

1. **Take**: one `UPDATE … OUTPUT` moves `awaiting` → `executing`, only if it hasn't expired, and returns a new
   `executionToken`. Of two simultaneous "sí", only one gets a row.
2. **Execute**: `sp_reservations` action 1 receives `actionId` and `executionToken` (optional: the kiosk doesn't
   send them). Inside its current transaction, after the insert:

```sql
UPDATE dbo.whatsappActions
SET status = 'executed', resultJson = @result, finishedAt = SYSUTCDATETIME()
WHERE actionId = @actionId AND executionToken = @executionToken AND status = 'executing';
IF @@ROWCOUNT = 0
BEGIN
    ROLLBACK TRANSACTION;   -- someone else closed this action: the reservation is undone too
    -- return the action's current status and resultJson
END
```

3. **Reply** with `resultJson` and set `repliedAt`.

Registering a client works the same way in `sp_clients`. **Its script is not in the repo**: it has to be scripted
from the live database first, and its transaction checked in the PRD.

**What happens if the process dies**

| Moment | State left | What to do |
|---|---|---|
| Before executing | `executing`, no reservation | After 2 min → `failed`. Nothing was done; the customer is told and can ask again |
| During the transaction | SQL Server undoes it: `executing`, no reservation | The same |
| **After the commit, before replying** | `executed` with its folio, `repliedAt` empty | The next "sí", or the review job, sends the saved folio. **Nothing runs again** |
| After replying, before `repliedAt` | `executed`, `repliedAt` empty | The folio may be sent twice. Accepted: it is the same folio |

For these two actions, `executing` after 2 minutes **proves nothing was committed**, because the change and
the state go together. Closing it changes `status`, so an old process that wakes up later finds 0 rows and
undoes its own reservation.

**A second "sí"**

| Latest action of the chat | Reply |
|---|---|
| `executing`, under 2 min | None: the first one is about to reply |
| `executed`, `repliedAt` empty | The saved result |
| `executed`, replied less than 60 s ago | None |
| Anything else | It goes to the agent, as today |

**Who closes the stuck ones.** The same procedure, called from two places: when that chat writes again, and
from a job every minute in the backend's scheduler. The job alone isn't enough: `main.py` already warns that
the scheduler can stop silently when Azure idles the process.

**Actions without a "sí"** (`REQUEST_HUMAN`, `SEND_CLIENT_QR`, `RECORD_*`) don't use this table in B1. Change 3
keeps a repeated webhook from running them twice. Their unknown results belong to B2.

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
2. Scripts for changes 2 and 3: new tables, and optional parameters in `sp_reservations` and `sp_clients`. The current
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
- the same webhook, sent again after a restart, sends no second reply and logs no second row;
- `CREATE_EXPENSE` from the agent is logged as rejected, changes nothing and its text is not sent;
- the kiosk books as before, without `actionId`;
- "sí, pero a las 5", "no", an expired proposal and registering as a client behave as today.

## Not included

Several actions per turn (B2), sessions shared between workers (B3), campaign data out of the code (B4).
Their full text is in Part 5 of the structure document.
