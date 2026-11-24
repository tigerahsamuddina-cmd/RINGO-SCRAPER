# RINGO Apify worker

The Apify executor is a separate process. It is deliberately not started by the FastAPI
application or by a user request.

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

## Railway deployment

Create a dedicated worker service from the same repository and branch, with its
root directory set to `apps/api` and start command:

```text
python -m app.worker.apify --poll-seconds 10
```

Use the same Railway Postgres `DATABASE_URL` and secure `APIFY_API_TOKEN` variable
as the API service. Keep `APIFY_EXECUTION_MASTER_SWITCH=false` on **both** the API
and worker services initially. Do not set either to true until the owner has reviewed
the preview, confirmed the live Apify account, configured campaign budgets, and
intentionally chosen to permit execution.

The worker service is not created or deployed by this change. Both services must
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
approved requests remain staged rather than being dispatched from the API process.

## Recovery

A `STARTING` request is an uncertain dispatch. Never delete it or issue another
run request automatically. Check the Apify console/account run history first, then
link/reconcile the provider run through a reviewed recovery procedure. A tracked
`RUNNING` request can be aborted by the owner in RINGO; the worker confirms the
terminal status and performs cost reconciliation.
