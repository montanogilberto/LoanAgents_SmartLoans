# PRD: handoff record (WhatsApp)

**Status**: decisions approved on 2026-12-23. Backend built and tested locally, in branch `feat/whatsapp-handoffs` of
`smartloans_backend` and POS in the branch of the same name of POSVending (neither pushed, no script run on the shared database). It covers the part of B2 that can ship first:
[whatsapp-agents-structure.md](whatsapp-agents-structure.md), "Handoff: how we know someone received it".

The input for the factory is three JSON files, one per table, in `Agent_POSGMO/posgmo-factory/tests/`. Fields, constraints
and each action's rules are **there**; this document explains the whole and doesn't repeat them.

| File | Table | Generate |
|---|---|---|
| `prd_whatsappHandoff.json` | `whatsappHandoffs`: the case and who took it | 1st |
| `prd_whatsappHandoffNotice.json` | `whatsappHandoffNotices`: each SMS or message sent because nobody took it | 2nd |
| `prd_jobHeartbeat.json` | `jobHeartbeats`: last time the job worked | 3rd |

## Problem

When a customer asks for a person, the staff only get a push. If it doesn't arrive, nobody finds out. The POS shows "Sin
responder", but it takes it from a log that can drop rows, it only works with the POS open, and it doesn't say who took the
case.

## Flow

1. The agent proposes `REQUEST_HUMAN`. The backend **saves the case** and only then sends the push and the agent's reply. If it
   can't save it, the customer gets a fixed text with the business's phone, not "ya le avisé al equipo".
2. The case appears in the POS within 20 s.
3. Someone takes it: button "Yo lo atiendo", a reply from the POS, or a reply from the WhatsApp Business app (without a name,
   because Meta doesn't say who wrote).
4. If nobody takes it, a job that runs every minute escalates it:

| Open minutes | Who | How |
|---|---|---|
| 5 | Managers of the branch | SMS |
| 15 | Admins of the company | SMS |
| 15 | Customer | WhatsApp: nobody is available yet |

5. The employee presses "Terminado". The agent keeps answering all the time, as today.

The SMS never includes the customer's name, phone or message.

## What was checked in the backend

| Question | Answer |
|---|---|
| Where does the manager's phone come from? | `userCompanies` (role and branch) + `users.cellphone`. **The phone is optional**: how many managers have one isn't known |
| And without a manager or phone? | The 5-minute SMS goes to the admins. If they have none either, the external monitor alerts |
| Are there opening hours per branch? | **No, only per company** (`reservationHours`, `reservationHolidays`). A closure notice can be per branch, and it is respected |
| Company with no hours | Clock minutes are counted: a case is never left without a due time |
| Does saving before replying need a big change? | No. `reply_to` already runs the handoff before returning the reply |
| Can an SMS be proven delivered? | Yes, with Twilio's callback. Each SMS carries its own address, so no Azure variable is needed |
| Is that callback safe? | **Only partly**: it checks Twilio's signature before updating a send, but it saves the message, and logged the full phone, before checking. These SMS use their own route, which checks first. The old route no longer logs the phone; it still saves before checking |
| Agent failures | Out of scope: if the model goes down, there would be one SMS per chat. They keep today's push |

## Decisions

Approved by the owner on 2026-12-23, except the last two, which follow from the opening hours and from Meta's rules.

- Asking again within 30 minutes of someone taking the case doesn't open another one.
- At most 3 people per level receive the SMS.
- A taken case with no activity closes by itself after 24 h.
- After 180 days, the phone, name and reason are deleted; times and results are kept.
- Agent failures don't open cases: if the model goes down, there would be one SMS per chat.
- Outside opening hours the case is saved and shown, and the minutes start at the next opening.
- After 24 h without a message from the customer, WhatsApp doesn't allow free text: the 15-minute message isn't sent.

## Release

1. **Local**: scripts and tests in SQL Server with Docker. **Never run the factory against the shared database, not even in
   `validate` mode**: it runs the SQL inside a transaction, and DEV and QA use the production database.
2. **Database**: run the approved scripts by hand. New tables only; they change nothing in use.
3. **Backend**: save and take the case, with the escalation **off** (`whatsapp_handoff_escalation` in `companyFeatures`).
4. **POS**: badge, banner and buttons.
5. **Before turning it on**: valid phones for managers and admins, `HANDOFF_MONITOR_KEY` in Azure, and the external monitor on
   `/health/handoffs`.
6. **Turn it on** in one company, with a test handoff that ends with the SMS on a real phone. Then the rest.

Rollback: turn off the switch (no SMS) or go back to the previous version. The tables can stay.

## Done when

- [ ] With the push turned off, the case appears in the POS within 20 s and the SMS goes out between minutes 5 and 6.
- [ ] If the case can't be saved, the customer isn't told that the team was notified.
- [ ] Two employees take it at once: one gets it and the other sees who.
- [ ] A reply from the POS or from the WhatsApp Business app takes it; the automatic 15-minute message doesn't.
- [ ] A handoff 3 minutes before closing time escalates 2 minutes after the next opening.
- [ ] Break, holiday, closure notice and company with no hours: each has its test.
- [ ] Two processes run the job at once: one SMS per person and level.
- [ ] Twilio doesn't answer: the notice stays `unknown`, isn't resent, and level 2 still goes out.
- [ ] Manager without a phone: the SMS reaches the admin. Nobody with a phone: the monitor alerts.
- [ ] Job stopped: the external monitor alerts within 10 minutes.
- [ ] No log, URL, push or SMS contains the customer's phone, name or message.
- [ ] An employee of another company can't see, take or close the case.

It is measured per company: % taken before 5 minutes, median time until taken, and how many reached each level.

## Needed from the owner

| What | For |
|---|---|
| Cellphone of each manager and admin in their POS user | Turning on the SMS |
| Who receives the external monitor's alert, and by what channel | Turning on the SMS |
| Approval of the production scripts, once they pass locally | Step 2 |
