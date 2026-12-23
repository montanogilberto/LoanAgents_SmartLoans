# B1: action gate in `smartloans_backend` (P0)

Input for the factory's PRD. Written on 2026-12-23 from the backend's code on `development`; no backend
file and no database was changed. Context: [whatsapp-agents-structure.md](whatsapp-agents-structure.md), Part 5.

## What the code does today

| Point | Today | Problem |
|---|---|---|
| Pending proposal | In the database: `whatsappConversations.pendingJson` + `pendingExpiresAt` (10 min, database clock) | `get_state` and `clear_pending` are two calls. Two "sí" at once both read it, and both book |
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

## Change 2. Take the proposal in one step

New action 6 in `sp_whatsappConversations`: a single `UPDATE` clears the proposal and returns the previous one.

```sql
UPDATE dbo.whatsappConversations
SET pendingJson = NULL, pendingExpiresAt = NULL, pendingTakenAt = @now, updatedAt = @now
OUTPUT deleted.pendingJson, deleted.pendingExpiresAt INTO @taken
WHERE channelId = @channelId AND customerPhone = @phone AND pendingJson IS NOT NULL;
```

- `reply_to` calls it **instead of** `get_state` + `clear_pending`. Any reply already ends the proposal
  today, so taking it at the start changes nothing for the customer.
- An expired proposal comes back as `null`, as today.
- **The second "sí" needs its own rule.** If it only finds nothing, it goes to the agent, whose prompt says to
  propose again: the customer would be asked "¿Confirmas?" after having booked. Hence the new column
  `pendingTakenAt DATETIME2 NULL`: a plain "sí"/"no" within 60 s of a taken proposal gets no reply.
- If the process dies between taking and booking, the reservation is **not** retried. Losing one
  confirmation is better than booking twice; the customer can ask again.

## Change 3. Receive each message once

Table `whatsappInboundMessages` (`messageId NVARCHAR(128)` primary key, `channelId`, `receivedAt`) and its SP:

- insert if absent, under `UPDLOCK, HOLDLOCK`; return `{"first": true|false}`;
- call it **before** the inbound log, so retries stop duplicating it. `_record_ad_referral` stays first;
- if the database fails, fall back to today's dictionary: a possible duplicate is better than silence;
- keep 7 days and delete older rows in the same SP, in small batches.

No phone and no text in this table.

## Order and rollback

1. Change 1: code only. Rollback: previous version.
2. Scripts for changes 2 and 3: they only add a column, a table and SP actions, so the current code keeps
   working with them. Run by hand, safe to re-run. **DEV and QA use the production database**, so this step
   needs its own approval.
3. Code for changes 2 and 3. Rollback: previous version; the scripts can stay.

## Done when

- Two simultaneous "sí" (two real connections, in a local SQL Server in Docker) create one reservation and
  send one reply.
- The same webhook, sent again after a restart, sends no second reply and logs no second row.
- `CREATE_EXPENSE` from the agent is logged as rejected, changes nothing and its text is not sent.
- "sí, pero a las 5", "no", an expired proposal and registering as a client behave as today.

## Not included

Several actions per turn and `actionId` (B2), sessions shared between workers (B3), campaign data out of the
code (B4). Their full text is in Part 5 of the structure document.
