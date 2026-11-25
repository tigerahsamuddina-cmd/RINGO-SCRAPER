# RINGO SCRAPER ↔ RINGO CRM sync

Manual only. Nothing syncs until someone presses a button.

| Button | Where | What happens |
|---|---|---|
| **Send to CRM** | Prospects toolbar (whole campaign), selection bar (selected companies), lead drawer (one company) | You pick a CRM client (required) and an SDR (optional). Each decision-maker becomes one CRM lead; a company with no person becomes a **“Main line”** lead (office phone + generic email). An import batch “RINGO Scraper: <campaign>” is recorded. Source `ringo_scraper`, tag `ringo-scraper` + campaign name, time zone from the US state. Score, AI summary, website check, signals and emails sent go into flat `ringo_*` text fields, which the CRM's lead panel already lists under “Custom Fields” (e.g. *Ringo score: 82/100*). |
| **Send reply to CRM** | Outreach → Replied card | Adds the person if needed, then logs the reply as a `email_reply` activity, sets temperature cold → **warm**, and creates a **“Reply to email”** task due now for the assigned SDR. Status is left to your team. Each reply is logged once. It shows on the CRM dashboard's Recent Activity, in the task, and as *Ringo last reply* on the lead's Custom Fields. |
| **Sync from CRM** | Prospects toolbar, Outreach header | Reads the status of every lead the scraper sent. `not_interested`, `do_not_call`, `disqualified` or the do-not-call flag → email goes on the do-not-contact list and queued emails stop (the company becomes **Lost** once all its contacts are). `meeting_booked` → stage **Meeting**. `interested`, `callback`, `qualified`, `connected` → queued emails stop and no new drafts. Won/Lost set by hand are never moved back. |

## Safety rules
* The CRM side is **add-only**: schema `ringo_private` (secret hash + call log, invisible to the REST API) and four functions `public.ringo_crm_options`, `ringo_receive_leads`, `ringo_lead_updates`, `ringo_log_reply`. No existing table, policy, trigger or function is changed.
* Every function checks a long shared secret (only its SHA-256 hash is stored in the CRM).
* Existing CRM leads are matched by email, or by phone when the name matches; then **only blank fields are filled**. Status, notes and assignment of existing leads are never overwritten. Leads in the CRM trash are skipped.
* The scraper can only read back leads it sent itself.
* Uninstall: see the comment at the top of `apps/api/crm/supabase_ringo_sync.sql`.

## Setup
1. Run `apps/api/crm/supabase_ringo_sync.sql` once in the CRM's Supabase project, then set the secret:
   `select ringo_private.set_secret('<long random string>');`
2. In Railway → ringo-api → Variables add `CRM_SUPABASE_URL` (`https://<ref>.supabase.co`), `CRM_SUPABASE_ANON_KEY` (Settings → API Keys → **Publishable key** `sb_publishable_...`; the legacy anon key also works until Supabase retires it) and `CRM_SYNC_SECRET` (the same long string).

## CRM screens
No CRM code change is needed: the lead panel's Custom Fields list, the dashboard's Recent Activity (`details.note`) and the Tasks page already display everything the sync writes. The scraper can only write `ringo_*` custom-field keys.
