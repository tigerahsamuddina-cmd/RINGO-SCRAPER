# RINGO Apify worker

The Apify worker starts and monitors Actor runs, records their real cost and imports
their results as campaign leads.

**Since the Run now release the worker runs inside the API service** (a background
thread started by the FastAPI lifespan, controlled by `APIFY_WORKER_IN_API`, default
`true`). No second Railway service is needed. The standalone CLI worker described
below still works if you prefer a dedicated service: set `APIFY_WORKER_IN_API=false`
on the API service when you do, so only one worker polls.

## Turn it on (Railway)

1. Railway → your RINGO **API** service → **Variables**.
2. Make sure `APIFY_API_TOKEN` is set (Apify Console → Settings → API & Integrations →
   copy the Personal API token).
3. Add `APIFY_EXECUTION_MASTER_SWITCH` = `true`.
4. **Deploy** the API service. After ~15 seconds the worker heartbeat is online.

## Run an Actor (in the app)

1. Open **Actor marketplace**, choose the campaign in **Campaign shortlist**.
2. Search the Apify Store and **Save to campaign** the Actor you want.
3. Press **Run now** on the saved Actor, fill the inputs, set max spend / max results /
   max minutes (and a campaign Apify budget the first time), then press **Run**.
4. The row shows Queued → Starting → Running → Finished. Results are added to the
   campaign as leads to review, and the real cost appears in the spend ledger.

`POST /api/campaigns/{id}/apify-actors/{actor_id}/run` performs the allowlist, policy,
campaign enable, approval and spend reservation in one owner-only, idempotent call.
`GET /api/campaigns/{id}/apify-ready` reports blockers and remaining budget.
Rental Actors are refused; Apify always stops the run at `maxTotalChargeUsd`.

## Safe defaults

- `APIFY_EXECUTION_MASTER_SWITCH=false` by default.
- A campaign must be explicitly enabled by the RINGO owner.
- Each individual Actor run still requires a separate owner approval.
- Every approval reserves a positive USD ceiling and one campaign concurrency slot.
- The worker starts only allowlisted Actors and sends Apify the runtime, memory,
  maxItems and maxTotalChargeUsd limits.
- A request moves to `STARTING` and is committed before the external start call.
  An ambiguous timeout/crash is not automatically retried, because Apify may have
  accepted the request. It requires operator reconciliation.
- The worker monitors tracked runs, requests an abort when the campaign/global
  execution switch is off or the runtime ceiling is exceeded, and reconciles actual
  cost only after Apify reports a terminal status and the cost-stabilization delay.
- Successful default-dataset rows are stored in an audit table and merged into
  campaign leads only when a company name plus a public website/domain or business
  phone is present. Imported leads remain unqualified and receive Apify source
  attribution. Re-importing a row is idempotent.

## Run locally

From `apps/api`:

```powershell
python -m app.worker.apify --once
python -m app.worker.apify --poll-seconds 10
```

With the default safety switch disabled, the worker will not start any new Actor. If
an Apify token is configured, it continues monitoring tracked runs and requests an
abort for any run that is still active. The deployment switch is also an emergency stop.

## Optional: dedicated worker service

Only if `APIFY_WORKER_IN_API=false`. Create a dedicated worker service from the same repository and branch, with its
root directory set to `apps/api` and start command:

```text
python -m app.worker.apify --poll-seconds 10
```

Use the same Railway Postgres `DATABASE_URL` and secure `APIFY_API_TOKEN` variable
as the API service. Keep `APIFY_EXECUTION_MASTER_SWITCH=false` on **both** the API
and worker services initially. Do not set either to true until the owner has reviewed
the preview, confirmed the live Apify account, configured campaign budgets, and
intentionally chosen to permit execution.

With a dedicated worker service, both services must
have their own master switch enabled before a campaign can be enabled and approved
requests can be dispatched. For an emergency global stop, first set the **worker
service** master switch to false: its next poll stops claiming new approvals and
requests aborts for tracked running Actors. Also set the API service switch to false
to prevent the owner UI/API from enabling any campaign again. The worker's separate
setting is authoritative for dispatch; switching off only the API variable does not
stop an already-enabled worker from dispatching already-approved staged requests.

Deploy the API service first so its startup creates the heartbeat/audit tables,
then start the worker service. The API reports the worker online only when a recent
database heartbeat (within 45 seconds) exists.

The worker writes a singleton database heartbeat on every poll. The owner-only
execution status endpoint reports the worker online only when a heartbeat was seen
within 45 seconds, and separately checks the worker process's own execution switch
and token configuration. If the worker is stopped or cannot access the database,
approved requests remain staged until a worker is running.

For an emergency stop with the embedded worker, set `APIFY_EXECUTION_MASTER_SWITCH=false`
on the API service and redeploy, or press **Disable campaign execution** in the app:
tracked running Actors are asked to abort and no new run starts.

## Recovery

A `STARTING` request is an uncertain dispatch. Never delete it or issue another
run request automatically. Check the Apify console/account run history first, then
link/reconcile the provider run through a reviewed recovery procedure. A tracked
`RUNNING` request can be aborted by the owner in RINGO; the worker confirms the
terminal status and performs cost reconciliation.
