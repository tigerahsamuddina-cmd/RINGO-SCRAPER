"use client";

import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, Braces, CheckCircle2, LoaderCircle, Play, ShieldCheck, X } from "lucide-react";
import { ringoApi } from "./ringo-auth";

/* ------------------------------------------------------------------ types */

type Field = {
  title?: string;
  description?: string;
  type?: string;
  isSecret?: boolean;
  editor?: string;
  enum?: unknown[];
  enumTitles?: string[];
  default?: unknown;
  prefill?: unknown;
  minimum?: number;
  maximum?: number;
  items?: Field;
  sectionCaption?: string;
};

type Schema = { title?: string; description?: string; required?: string[]; properties: Record<string, Field> };

export type RunnableActor = {
  actor_id: string;
  title: string;
  username?: string;
  pricing_model: string;
  input_config: Record<string, unknown>;
};

export type QueuedRun = { id: number; status: string; actor_id: string; actor_title: string; requested_cost_cap_usd: number };

type Readiness = {
  ready: boolean;
  blocker: string | null;
  campaign_budget_usd: number;
  spent_usd: number;
  reserved_usd: number;
  budget_left_usd: number;
  active_runs: number;
  max_concurrent_runs: number;
};

const PRICING_LABEL: Record<string, string> = {
  FREE: "Free Actor (Apify still bills platform usage)",
  PRICE_PER_DATASET_ITEM: "Paid per result",
  PAY_PER_EVENT: "Paid per event",
  FLAT_PRICE_PER_MONTH: "Monthly rental (rent it in Apify first)",
};

/* ----------------------------------------------------------- helpers */

const strip = (html?: string) => (html || "").replace(/<[^>]+>/g, "").replace(/\s+/g, " ").trim();

function startingValues(schema: Schema | null, saved: Record<string, unknown>): Record<string, unknown> {
  if (saved && Object.keys(saved).length) return { ...saved };
  const out: Record<string, unknown> = {};
  if (!schema) return out;
  for (const [key, field] of Object.entries(schema.properties || {})) {
    if (field.isSecret) continue;
    const seed = field.prefill !== undefined ? field.prefill : field.default;
    if (seed !== undefined) out[key] = seed;
  }
  return out;
}

/** Simple fields get a real form control; anything nested is edited in Advanced JSON. */
function isSimple(field: Field): boolean {
  if (field.isSecret) return false;
  if (field.type === "string" || field.type === "integer" || field.type === "number" || field.type === "boolean") return true;
  if (field.type === "array") {
    const it = field.items?.type;
    return !field.items || it === "string" || field.editor === "stringList" || field.editor === "requestListSources";
  }
  return false;
}

function arrayToText(value: unknown): string {
  if (!Array.isArray(value)) return "";
  return value
    .map((item) => (typeof item === "string" ? item : item && typeof item === "object" && "url" in item ? String((item as { url: unknown }).url) : JSON.stringify(item)))
    .join("\n");
}

function textToArray(text: string, field: Field): unknown[] {
  const lines = text.split("\n").map((l) => l.trim()).filter(Boolean);
  // Apify "requestListSources" editors expect [{url}] objects.
  return field.editor === "requestListSources" ? lines.map((url) => ({ url })) : lines;
}

/* ------------------------------------------------------------ component */

export function ApifyRunDialog({
  campaignId,
  campaignName,
  actor,
  onClose,
  onQueued,
}: {
  campaignId: number;
  campaignName: string;
  actor: RunnableActor;
  onClose: () => void;
  onQueued: (run: QueuedRun) => void;
}) {
  const [schema, setSchema] = useState<Schema | null>(null);
  const [schemaNote, setSchemaNote] = useState("");
  const [loading, setLoading] = useState(true);
  const [ready, setReady] = useState<Readiness | null>(null);
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [advanced, setAdvanced] = useState(false);
  const [json, setJson] = useState("{}");
  const [jsonError, setJsonError] = useState("");
  const [maxCost, setMaxCost] = useState(1);
  const [maxItems, setMaxItems] = useState(100);
  const [maxMinutes, setMaxMinutes] = useState(10);
  const [memoryMb, setMemoryMb] = useState(4096);
  const [budget, setBudget] = useState(10);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [showAll, setShowAll] = useState(false);

  useEffect(() => {
    let alive = true;
    (async () => {
      setLoading(true);
      const [s, r] = await Promise.allSettled([
        ringoApi<{ input_schema: Schema | null; message: string }>(
          `/campaigns/${campaignId}/apify-actors/${encodeURIComponent(actor.actor_id)}/input-schema`,
        ),
        ringoApi<Readiness>(`/campaigns/${campaignId}/apify-ready`),
      ]);
      if (!alive) return;
      const sch = s.status === "fulfilled" ? s.value.input_schema : null;
      setSchema(sch);
      setSchemaNote(s.status === "fulfilled" ? (sch ? "" : s.value.message) : "Could not read this Actor's input form. You can still enter raw JSON.");
      if (!sch) setAdvanced(true);
      const start = startingValues(sch, actor.input_config);
      setValues(start);
      setJson(JSON.stringify(start, null, 2));
      if (r.status === "fulfilled") {
        setReady(r.value);
        if (r.value.campaign_budget_usd > 0) setBudget(r.value.campaign_budget_usd);
      } else {
        setReady({ ready: false, blocker: r.reason instanceof Error ? r.reason.message : "Could not check Apify status.", campaign_budget_usd: 0, spent_usd: 0, reserved_usd: 0, budget_left_usd: 0, active_runs: 0, max_concurrent_runs: 1 });
      }
      setLoading(false);
    })();
    return () => {
      alive = false;
    };
  }, [campaignId, actor.actor_id, actor.input_config]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && !busy && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, onClose]);

  const required = useMemo(() => new Set(schema?.required || []), [schema]);
  const fields = useMemo(() => {
    const all = Object.entries(schema?.properties || {}).filter(([, f]) => !f.isSecret);
    const simple = all.filter(([, f]) => isSimple(f));
    // Required fields first, then those that already have a value.
    simple.sort(([a], [b]) => Number(required.has(b)) - Number(required.has(a)));
    return { simple, complex: all.filter(([, f]) => !isSimple(f)).length };
  }, [schema, required]);
  const visible = showAll ? fields.simple : fields.simple.slice(0, 8);

  const setField = (key: string, v: unknown) =>
    setValues((cur) => {
      const next = { ...cur };
      if (v === undefined || v === "" || (Array.isArray(v) && !v.length)) delete next[key];
      else next[key] = v;
      setJson(JSON.stringify(next, null, 2));
      return next;
    });

  const budgetNeeded = ready ? ready.spent_usd + ready.reserved_usd + maxCost : maxCost;
  const showBudget = !!ready && (ready.campaign_budget_usd <= 0 || ready.budget_left_usd < maxCost);
  const busyRun = !!ready && ready.active_runs >= ready.max_concurrent_runs;
  const rental = actor.pricing_model === "FLAT_PRICE_PER_MONTH";

  async function run() {
    let input = values;
    if (advanced) {
      try {
        const parsed = JSON.parse(json || "{}");
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("Input must be a JSON object { … }.");
        input = parsed;
      } catch (e) {
        setJsonError(e instanceof Error ? e.message : "Invalid JSON.");
        return;
      }
    }
    const missing = [...required].filter((k) => !(k in input) && !schema?.properties?.[k]?.isSecret);
    if (missing.length) {
      setError(`Fill in the required field${missing.length > 1 ? "s" : ""}: ${missing.map((k) => schema?.properties?.[k]?.title || k).join(", ")}.`);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const queued = await ringoApi<QueuedRun>(`/campaigns/${campaignId}/apify-actors/${encodeURIComponent(actor.actor_id)}/run`, {
        method: "POST",
        body: JSON.stringify({
          input_config: input,
          max_cost_usd: Number(maxCost),
          max_result_items: Number(maxItems),
          max_runtime_seconds: Math.round(Number(maxMinutes) * 60),
          memory_mb: memoryMb,
          campaign_budget_usd: showBudget ? Number(budget) : null,
          idempotency_key: crypto.randomUUID().replaceAll("-", ""),
        }),
      });
      onQueued(queued);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not start this Actor.");
      setBusy(false);
    }
  }

  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && !busy && onClose()}>
      <div className="modal-card modal-card-wide apify-run" role="dialog" aria-modal="true" aria-labelledby="apify-run-title">
        <div className="modal-heading">
          <div>
            <div className="section-kicker">RUN APIFY ACTOR · {campaignName.toUpperCase()}</div>
            <h2 id="apify-run-title">{actor.title}</h2>
            <p>
              {actor.username || "Apify"} · {PRICING_LABEL[actor.pricing_model] || actor.pricing_model}
            </p>
          </div>
          <button type="button" className="modal-close" onClick={onClose} aria-label="Close" disabled={busy}>
            <X size={19} />
          </button>
        </div>

        {loading ? (
          <div className="apify-run-loading">
            <LoaderCircle size={18} className="spin" /> Reading this Actor&apos;s input form…
          </div>
        ) : (
          <>
            {ready && !ready.ready && (
              <div className="apify-run-alert">
                <AlertTriangle size={16} />
                <span>{ready.blocker}</span>
              </div>
            )}
            {rental && (
              <div className="apify-run-alert">
                <AlertTriangle size={16} />
                <span>This Actor is a monthly rental. Rent it in your Apify console first; RINGO only runs free, per-result and per-event Actors.</span>
              </div>
            )}

            <section className="apify-run-sec">
              <div className="apify-run-sec-h">
                <strong>1 · What should it search?</strong>
                {schema && (
                  <button type="button" className="apify-run-link" onClick={() => {
                    if (!advanced) setJson(JSON.stringify(values, null, 2));
                    else {
                      try {
                        setValues(JSON.parse(json || "{}"));
                        setJsonError("");
                      } catch {
                        setJsonError("Fix the JSON before switching back to the form.");
                        return;
                      }
                    }
                    setAdvanced(!advanced);
                  }}>
                    <Braces size={13} /> {advanced ? "Back to form" : "Advanced JSON"}
                  </button>
                )}
              </div>
              {schemaNote && <p className="apify-run-hint">{schemaNote}</p>}
              {advanced ? (
                <>
                  <textarea
                    className="apify-run-json"
                    value={json}
                    onChange={(e) => {
                      setJson(e.target.value);
                      setJsonError("");
                    }}
                    spellCheck={false}
                    rows={12}
                    aria-label="Actor input JSON"
                  />
                  {jsonError && <p className="apify-run-err">{jsonError}</p>}
                </>
              ) : (
                <div className="apify-run-fields">
                  {visible.map(([key, f]) => {
                    const label = f.title || key;
                    const help = strip(f.description);
                    const v = values[key];
                    const id = `af-${key}`;
                    let control: React.ReactNode;
                    if (f.type === "boolean") {
                      control = (
                        <label className="apify-run-check">
                          <input id={id} type="checkbox" checked={v === true} onChange={(e) => setField(key, e.target.checked)} />
                          <span>{label}</span>
                        </label>
                      );
                    } else if (f.enum && f.enum.length) {
                      control = (
                        <select id={id} value={v === undefined ? "" : String(v)} onChange={(e) => {
                          const raw = e.target.value;
                          const match = f.enum!.find((x) => String(x) === raw);
                          setField(key, raw === "" ? undefined : match);
                        }}>
                          <option value="">Default</option>
                          {f.enum.map((opt, i) => (
                            <option key={String(opt)} value={String(opt)}>{f.enumTitles?.[i] || String(opt)}</option>
                          ))}
                        </select>
                      );
                    } else if (f.type === "array") {
                      control = (
                        <textarea id={id} rows={3} value={arrayToText(v)} placeholder="One per line" onChange={(e) => setField(key, textToArray(e.target.value, f))} />
                      );
                    } else if (f.type === "integer" || f.type === "number") {
                      control = (
                        <input id={id} type="number" value={v === undefined ? "" : String(v)} min={f.minimum} max={f.maximum}
                          onChange={(e) => setField(key, e.target.value === "" ? undefined : f.type === "integer" ? parseInt(e.target.value, 10) : Number(e.target.value))} />
                      );
                    } else {
                      control = f.editor === "textarea" ? (
                        <textarea id={id} rows={3} value={typeof v === "string" ? v : ""} onChange={(e) => setField(key, e.target.value)} />
                      ) : (
                        <input id={id} type="text" value={typeof v === "string" ? v : ""} onChange={(e) => setField(key, e.target.value)} />
                      );
                    }
                    return (
                      <div className="apify-run-field" key={key}>
                        {f.type !== "boolean" && (
                          <label htmlFor={id}>
                            {label} {required.has(key) && <em>required</em>}
                          </label>
                        )}
                        {control}
                        {help && <small title={help}>{help.length > 140 ? help.slice(0, 140) + "…" : help}</small>}
                      </div>
                    );
                  })}
                  {fields.simple.length > 8 && (
                    <button type="button" className="apify-run-link" onClick={() => setShowAll(!showAll)}>
                      {showAll ? "Show fewer fields" : `Show all ${fields.simple.length} fields`}
                    </button>
                  )}
                  {fields.complex > 0 && <p className="apify-run-hint">{fields.complex} advanced setting{fields.complex > 1 ? "s" : ""} use the Actor default. Open Advanced JSON to change them.</p>}
                </div>
              )}
            </section>

            <section className="apify-run-sec">
              <div className="apify-run-sec-h">
                <strong>2 · Limits for this run</strong>
              </div>
              <div className="apify-run-limits">
                <label>
                  <span>Max spend (USD)</span>
                  <input type="number" min={0.01} max={250} step={0.25} value={maxCost} onChange={(e) => setMaxCost(Number(e.target.value))} />
                </label>
                <label>
                  <span>Max results</span>
                  <input type="number" min={1} max={10000} step={10} value={maxItems} onChange={(e) => setMaxItems(Number(e.target.value))} />
                </label>
                <label>
                  <span>Max time (minutes)</span>
                  <input type="number" min={1} max={60} value={maxMinutes} onChange={(e) => setMaxMinutes(Number(e.target.value))} />
                </label>
                <label>
                  <span>Memory</span>
                  <select value={memoryMb} onChange={(e) => setMemoryMb(Number(e.target.value))}>
                    <option value={1024}>1 GB · light Actors</option>
                    <option value={2048}>2 GB</option>
                    <option value={4096}>4 GB · recommended</option>
                    <option value={8192}>8 GB · heavy crawls</option>
                  </select>
                </label>
                {showBudget && (
                  <label>
                    <span>Campaign Apify budget (USD)</span>
                    <input type="number" min={Math.ceil(budgetNeeded * 100) / 100} max={10000} step={1} value={budget} onChange={(e) => setBudget(Number(e.target.value))} />
                  </label>
                )}
              </div>
              {ready && ready.campaign_budget_usd > 0 && (
                <p className="apify-run-hint">
                  Campaign budget ${ready.campaign_budget_usd.toFixed(2)} · spent ${ready.spent_usd.toFixed(2)} · ${ready.budget_left_usd.toFixed(2)} left
                </p>
              )}
              <div className="apify-run-note">
                <ShieldCheck size={15} />
                <span>
                  Apify stops the run at your max spend, results or time. When it finishes, the results are added to <b>{campaignName}</b> as leads to review, and the real cost is recorded.
                </span>
              </div>
            </section>

            {busyRun && (
              <div className="apify-run-alert">
                <AlertTriangle size={16} />
                <span>Another Actor is still running in this campaign. Wait for it to finish, then run this one.</span>
              </div>
            )}
            {error && <p className="apify-run-err" role="alert">{error}</p>}

            <div className="modal-actions">
              <button type="button" className="button button-secondary" onClick={onClose} disabled={busy}>
                Cancel
              </button>
              <button
                type="button"
                className="button button-primary"
                onClick={() => void run()}
                disabled={busy || !ready?.ready || rental || busyRun || !(maxCost > 0)}
              >
                {busy ? <LoaderCircle size={16} className="spin" /> : <Play size={16} />}
                {busy ? "Starting…" : `Run · spend up to $${(maxCost || 0).toFixed(2)}`}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

/** Compact live strip for queued/running runs in the Actors view. */
export function ApifyRunStatusLine({ status, cost, actual, note }: { status: string; cost: number; actual: number | null; note?: string | null }) {
  const map: Record<string, string> = {
    APPROVED_STAGED: "Queued · starting in a few seconds",
    STARTING: "Starting on Apify…",
    RUNNING: "Running on Apify",
    SUCCEEDED: "Finished · results added to leads",
    FAILED: "Failed or aborted",
    START_FAILED: "Apify refused to start it",
    CANCELLED: "Cancelled",
  };
  const live = ["APPROVED_STAGED", "STARTING", "RUNNING"].includes(status);
  const failed = !!note && (status === "START_FAILED" || (status === "FAILED" && (note.startsWith("Apify says:") || note.startsWith("Stopped by RINGO"))));
  const approveUrl = failed ? note!.match(/https:\/\/console\.apify\.com\/[^\s,]+/)?.[0] : undefined;
  return (
    <>
      <span className={`apify-run-status ${live ? "is-live" : status === "SUCCEEDED" ? "is-ok" : failed ? "is-bad" : ""}`}>
        {live ? <LoaderCircle size={12} className="spin" /> : status === "SUCCEEDED" ? <CheckCircle2 size={12} /> : null}
        {map[status] || status.replaceAll("_", " ")}
        {actual !== null ? ` · cost $${actual.toFixed(2)}` : live ? ` · cap $${cost.toFixed(2)}` : ""}
      </span>
      {failed && (
        <span className="apify-run-why">
          {approveUrl ? (
            <>
              This Actor needs a one-time approval in Apify.{" "}
              <a href={approveUrl} target="_blank" rel="noreferrer">Approve it on Apify ↗</a>, then press Run now again. Nothing was charged.
            </>
          ) : status === "FAILED" && note!.startsWith("Stopped by RINGO") ? (
            <>{note} Press Run now to try again.</>
          ) : status === "FAILED" ? (
            <>{note} Check the Actor inputs and press Run now again.</>
          ) : (
            <>{note} Nothing was charged.</>
          )}
        </span>
      )}
    </>
  );
}
