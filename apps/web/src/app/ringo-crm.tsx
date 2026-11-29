"use client";

import { useEffect, useState } from "react";
import { ArrowLeftRight, Check, CircleAlert, ExternalLink, Loader2, RefreshCw, Send, UserRound, X } from "lucide-react";
import { ringoApi } from "./ringo-auth";

/* RINGO CRM sync — manual buttons only. Nothing here runs on its own. */

export type CrmLink = {
  lead_id: number; contact: string; email: string | null; crm_lead_id: string; client: string | null;
  status: string | null; temperature: string | null; do_not_call: boolean; deleted: boolean;
  assigned_to: string | null; replies_logged: number[]; sent_at: string | null; synced_at: string | null;
};
export type CrmStatus = {
  configured: boolean; missing: string[]; contacts_sent: number; companies_sent: number;
  last_sent: string | null; last_sync: string | null;
};
type Option = { id: string; name: string; role?: string; status?: string };
type PushResult = {
  created: number; updated: number; skipped: number; contacts: number; companies: number;
  skipped_details: { company: string; contact: string; reason: string }[];
  already_sent?: number; remaining?: number | null;
};
type ReplyResult = { already_logged: boolean; temperature?: string; task_created?: boolean; pushed?: PushResult | null };
type PullResult = { checked: number; changed: number; stopped_emails: number; blocked: number; stage_changes: number; missing?: number };

export type CrmTarget =
  | { kind: "leads"; leadIds: number[]; label: string }
  | { kind: "campaign"; campaignId: number; label: string }
  | { kind: "reply"; messageId: number; label: string };

const LAST_CHOICE = "ringo.crm.lastChoice";

export const CRM_STATUS_LABEL: Record<string, string> = {
  new: "New", contacted: "Contacted", connected: "Connected", interested: "Interested", callback: "Callback",
  meeting_booked: "Meeting booked", not_interested: "Not interested", wrong_number: "Wrong number",
  do_not_call: "Do not call", disqualified: "Disqualified", no_answer: "No answer", voicemail: "Voicemail",
  gatekeeper: "Gatekeeper", qualified: "Qualified",
};

export function crmTone(status: string | null): "good" | "bad" | "warm" | "plain" {
  if (!status) return "plain";
  if (["meeting_booked", "interested", "qualified", "callback"].includes(status)) return "good";
  if (["not_interested", "do_not_call", "disqualified", "wrong_number"].includes(status)) return "bad";
  if (["connected", "contacted"].includes(status)) return "warm";
  return "plain";
}

function readLastChoice(): { client: string; rep: string } {
  if (typeof window === "undefined") return { client: "", rep: "" };
  try {
    const value = JSON.parse(window.localStorage.getItem(LAST_CHOICE) || "{}");
    return { client: String(value.client || ""), rep: String(value.rep || "") };
  } catch {
    return { client: "", rep: "" };
  }
}

function ago(value: string | null): string {
  if (!value) return "never";
  const seconds = Math.max(0, (Date.now() - new Date(value).getTime()) / 1000);
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h ago`;
  return `${Math.round(seconds / 86400)} d ago`;
}

/* ------------------------------------------------------------------ Send dialog */

export function CrmSendDialog({ target, onClose, onDone }: {
  target: CrmTarget; onClose: () => void; onDone?: () => void;
}) {
  const [clients, setClients] = useState<Option[] | null>(null);
  const [reps, setReps] = useState<Option[]>([]);
  const [loadError, setLoadError] = useState("");
  const [clientId, setClientId] = useState(() => readLastChoice().client);
  const [repId, setRepId] = useState(() => readLastChoice().rep);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<PushResult | null>(null);
  const [reply, setReply] = useState<ReplyResult | null>(null);
  const [resend, setResend] = useState(false);

  useEffect(() => {
    let alive = true;
    ringoApi<{ clients: Option[]; reps: Option[] }>("/crm/options")
      .then((data) => {
        if (!alive) return;
        setClients(data.clients);
        setReps(data.reps);
        setClientId((current) => (data.clients.some((c) => c.id === current) ? current : data.clients.length === 1 ? data.clients[0].id : ""));
        setRepId((current) => (data.reps.some((r) => r.id === current) ? current : ""));
      })
      .catch((err) => { if (alive) setLoadError(err instanceof Error ? err.message : "Could not reach RINGO CRM."); });
    return () => { alive = false; };
  }, []);

  async function send() {
    if (!clientId) { setError("Choose the CRM client these leads are for."); return; }
    setBusy(true);
    setError("");
    const clientName = clients?.find((c) => c.id === clientId)?.name || null;
    try { window.localStorage.setItem(LAST_CHOICE, JSON.stringify({ client: clientId, rep: repId })); } catch { /* private mode */ }
    try {
      if (target.kind === "reply") {
        const data = await ringoApi<ReplyResult>("/crm/push-reply", {
          method: "POST", body: JSON.stringify({ message_id: target.messageId, client_id: clientId, client_name: clientName, assigned_to: repId || null }),
        });
        setReply(data);
      } else {
        const data = await ringoApi<PushResult>("/crm/push", {
          method: "POST",
          body: JSON.stringify({
            client_id: clientId, client_name: clientName, assigned_to: repId || null, skip_sent: !resend,
            ...(target.kind === "leads" ? { lead_ids: target.leadIds } : { campaign_id: target.campaignId }),
          }),
        });
        setResult(data);
      }
      onDone?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : "RINGO CRM did not accept the request.");
    } finally {
      setBusy(false);
    }
  }

  const done = result || reply;
  return (
    <div className="sg-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !busy) onClose(); }}>
      <div className="sg-modal crm-modal" role="dialog" aria-modal="true" aria-label="Send to RINGO CRM">
        <header>
          <h3><ArrowLeftRight size={17} /> {target.kind === "reply" ? "Send reply to RINGO CRM" : "Send to RINGO CRM"}</h3>
          <button onClick={onClose} aria-label="Close" disabled={busy}><X size={16} /></button>
        </header>
        <p className="crm-target">{target.label}</p>

        {loadError ? (
          <div className="sg-banner bad"><CircleAlert size={15} /><span>{loadError}</span></div>
        ) : done ? (
          <div className="crm-result">
            <div className="sg-banner good"><Check size={15} /><span>{
              reply
                ? reply.already_logged ? "This reply was already in the CRM. Nothing was added twice."
                  : `Reply logged in the CRM. Lead marked ${reply.temperature || "warm"}${reply.task_created ? " and a “Reply to email” task was created for today" : ""}.`
                : result!.companies === 0 && (result!.already_sent || 0) > 0
                  ? `Nothing sent. ${result!.already_sent} compan${result!.already_sent === 1 ? "y is" : "ies are"} already in the CRM for this client.`
                  : result!.companies === 0
                    ? "Nothing left to send. Every company in this campaign is already in the CRM for this client."
                    : `Done. ${result!.created} new lead${result!.created === 1 ? "" : "s"} added, ${result!.updated} already in the CRM (only blank fields filled), ${result!.skipped} skipped.`
            }</span></div>
            {result && ((result.already_sent || 0) > 0 || typeof result.remaining === "number") && result.companies > 0 && (
              <p className="crm-hint">
                {(result.already_sent || 0) > 0 && <>{result.already_sent} already in the CRM were left out. </>}
                {typeof result.remaining === "number" && (result.remaining > 0
                  ? <>{result.remaining.toLocaleString()} companies in this campaign are not in the CRM yet. Send again for the next batch.</>
                  : <>Every company in this campaign is now in the CRM.</>)}
              </p>
            )}
            {result && result.skipped_details.length > 0 && (
              <details className="crm-skips"><summary>Why {result.skipped} were skipped</summary>
                <ul>{result.skipped_details.map((item, index) => <li key={index}><b>{item.company}</b> · {item.contact}: {item.reason}</li>)}</ul>
              </details>
            )}
            <small className="crm-hint">Your team&apos;s statuses, notes and assignments in the CRM are never overwritten.</small>
            <div className="crm-actions"><button className="button button-primary" onClick={onClose}>Close</button></div>
          </div>
        ) : (
          <>
            <label className="sg-field"><span>CRM client (required)</span>
              <select value={clientId} onChange={(event) => setClientId(event.target.value)} disabled={!clients || busy}>
                <option value="">{clients ? "Choose a client…" : "Loading clients…"}</option>
                {(clients || []).map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </label>
            <label className="sg-field"><span>Assign to SDR (optional)</span>
              <select value={repId} onChange={(event) => setRepId(event.target.value)} disabled={!clients || busy}>
                <option value="">Unassigned</option>
                {reps.map((r) => <option key={r.id} value={r.id}>{r.name}{r.role && r.role !== "sdr" ? ` (${r.role})` : ""}</option>)}
              </select>
            </label>
            <ul className="crm-explain">
              {target.kind === "reply" ? (
                <>
                  <li>If this person isn&apos;t in the CRM yet, they&apos;re added first.</li>
                  <li>The reply is saved on the lead&apos;s activity history, the lead becomes <b>warm</b>, and a <b>“Reply to email”</b> task due today goes to the assigned SDR.</li>
                  <li>The CRM status is left for your team to set.</li>
                </>
              ) : (
                <>
                  <li>Each company becomes <b>one</b> CRM lead. The best decision-maker is the contact; the others are listed on the same lead under <b>Other contacts</b>. Companies with no person go in as <b>“Main line”</b>.</li>
                  <li>Companies already sent to this client (marked <b>In CRM</b>) are left out{target.kind === "campaign" ? ", so each send picks up the next batch (up to 2,000)" : ""}.</li>
                  <li>Already in the CRM (same email, or same name/phone)? Only empty fields are filled in. Nothing is overwritten.</li>
                  <li>Score, AI summary, website issues and signals go into the lead&apos;s extra fields.</li>
                </>
              )}
            </ul>
            {target.kind !== "reply" && (
              <label className="crm-resend"><input type="checkbox" checked={resend} onChange={(event) => setResend(event.target.checked)} disabled={busy} /> Also re-send companies already in the CRM (fills blank fields only)</label>
            )}
            {error && <div className="sg-banner bad"><CircleAlert size={15} /><span>{error}</span></div>}
            <div className="crm-actions">
              <button className="button button-secondary" onClick={onClose} disabled={busy}>Cancel</button>
              <button className="button button-primary" onClick={() => void send()} disabled={busy || !clients || !clientId}>
                {busy ? <Loader2 size={14} className="spin" /> : <Send size={14} />} {busy ? "Sending…" : target.kind === "reply" ? "Send reply" : "Send to CRM"}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ Sync button */

export function CrmSyncButton({ onSynced, compact }: { onSynced?: (result: PullResult) => void; compact?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ kind: "good" | "bad"; text: string } | null>(null);

  async function sync() {
    setBusy(true);
    setNote(null);
    try {
      const data = await ringoApi<PullResult>("/crm/pull", { method: "POST" });
      const parts = [`${data.checked} checked`];
      if (data.stage_changes) parts.push(`${data.stage_changes} stage${data.stage_changes === 1 ? "" : "s"} updated`);
      if (data.blocked) parts.push(`${data.blocked} added to do-not-contact`);
      if (data.stopped_emails) parts.push(`${data.stopped_emails} queued email${data.stopped_emails === 1 ? "" : "s"} stopped`);
      setNote({ kind: "good", text: data.checked ? parts.join(" · ") : "Nothing sent to the CRM yet." });
      onSynced?.(data);
    } catch (err) {
      setNote({ kind: "bad", text: err instanceof Error ? err.message : "Sync failed." });
    } finally {
      setBusy(false);
    }
  }

  return (
    <span className="crm-sync">
      <button className="button button-secondary" onClick={() => void sync()} disabled={busy}
        title="Read lead statuses from RINGO CRM. Won/lost/do-not-call leads stop getting emails.">
        {busy ? <Loader2 size={15} className="spin" /> : <RefreshCw size={15} />} {compact ? "Sync CRM" : busy ? "Syncing…" : "Sync from CRM"}
      </button>
      {note && <small className={`crm-sync-note ${note.kind}`} role="status">{note.kind === "bad" && <CircleAlert size={12} />} {note.text}</small>}
    </span>
  );
}

/* ------------------------------------------------------------------ Links (badges) */

export function useCrmLinks(campaignId: number | null, version = 0): Record<number, CrmLink[]> {
  const [links, setLinks] = useState<Record<number, CrmLink[]>>({});
  useEffect(() => {
    let alive = true;
    if (campaignId === null) return () => { alive = false; };
    ringoApi<CrmLink[]>(`/crm/links?campaign_id=${campaignId}`)
      .then((rows) => {
        if (!alive) return;
        const map: Record<number, CrmLink[]> = {};
        rows.forEach((row) => { (map[row.lead_id] ||= []).push(row); });
        setLinks(map);
      })
      .catch(() => { if (alive) setLinks({}); });
    return () => { alive = false; };
  }, [campaignId, version]);
  return campaignId === null ? {} : links;
}

export function CrmChip({ links }: { links?: CrmLink[] }) {
  if (!links || links.length === 0) return null;
  const best = links.find((l) => crmTone(l.status) === "good") || links.find((l) => crmTone(l.status) === "bad") || links[0];
  const label = best.status ? CRM_STATUS_LABEL[best.status] || best.status.replaceAll("_", " ") : "In CRM";
  return <span className={`crm-chip t-${crmTone(best.status)}`} title={`In RINGO CRM${best.client ? " · " + best.client : ""} · ${links.length} contact${links.length === 1 ? "" : "s"}`}><ArrowLeftRight size={10} /> {label}</span>;
}

export function CrmLeadPanel({ links, onSend }: { links?: CrmLink[]; onSend: () => void }) {
  return (
    <section className="lead-drawer-section crm-panel">
      <h3><ArrowLeftRight size={15} /> RINGO CRM</h3>
      {links && links.length > 0 ? (
        <ul className="crm-contacts">
          {links.map((link) => (
            <li key={link.crm_lead_id + link.contact}>
              <UserRound size={13} />
              <div><b>{link.contact}</b><small>{link.client || "CRM"}{link.assigned_to ? ` · ${link.assigned_to}` : ""} · sent {ago(link.sent_at)}</small></div>
              <span className={`crm-chip t-${crmTone(link.status)}`}>{link.deleted ? "Deleted in CRM" : link.status ? CRM_STATUS_LABEL[link.status] || link.status : "Sent"}</span>
              {link.temperature && link.temperature !== "cold" && <span className={`crm-temp ${link.temperature}`}>{link.temperature}</span>}
            </li>
          ))}
        </ul>
      ) : <p className="lead-drawer-empty">Not in the CRM yet.</p>}
      <button className="button button-secondary" onClick={onSend}><Send size={14} /> {links?.length ? "Send again / update" : "Send to CRM"}</button>
      {links?.some((l) => l.synced_at) && <small className="crm-hint">Statuses as of last sync, {ago(links.map((l) => l.synced_at || "").sort().pop() || null)}. <ExternalLink size={10} /> Open the CRM for the live view.</small>}
    </section>
  );
}
