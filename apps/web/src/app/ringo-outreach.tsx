"use client";

import { useEffect, useMemo, useState } from "react";
import {
  Ban, Bot, Check, CircleAlert, Clock, Copy, Inbox, KeyRound, ListChecks, Loader2, Mail, MailCheck, MailPlus,
  Pause, Pencil, Play, Plus, RefreshCw, Reply, Send, Server, ShieldCheck, Sparkles, Trash2, Undo2, Upload, X,
} from "lucide-react";
import { ringoApi } from "./ringo-auth";
import { CrmSendDialog, CrmSyncButton } from "./ringo-crm";
import type { CrmTarget } from "./ringo-crm";

/* ------------------------------------------------------------------ types */

type Overview = {
  mailboxes: number; capacity_today: number; sent_today: number; queued: number; to_review: number;
  sent_total: number; replied: number; bounced: number; reply_rate: number | null;
};
type Status = {
  secret_ready: boolean; gmail: boolean; outlook: boolean; smtp: boolean; relay?: boolean;
  redirect_uris: { gmail: string; outlook: string }; public_url: string; deep_verify: boolean; overview: Overview;
};
type MailboxItem = {
  id: number; provider: "gmail" | "outlook" | "smtp"; email: string; display_name: string | null; daily_limit: number;
  min_gap_seconds: number; sent_today: number; status: "active" | "paused" | "error"; last_error: string | null;
  signature: string | null;
};
type Step = { wait_days: number; goal: string };
type Sequence = {
  id: number; name: string; campaign_id: number | null; campaign_name: string | null; client_id: number | null;
  client_name: string | null; brief: string | null; sender_name: string | null; footer: string | null;
  title_keywords: string[]; use_company_emails: boolean; mailbox_ids: number[]; steps: Step[];
  status: string; counts: Record<string, number>;
};
type Message = {
  id: number; sequence_id: number; lead_id: number | null; step: number; to_email: string; to_name: string | null;
  to_title: string | null; company: string | null; subject: string; body: string; status: string;
  verification: string | null; verification_note: string | null; mailbox_id: number | null; error: string | null;
  reply_snippet: string | null; sent_at: string | null; replied_at: string | null;
};
type Recipients = { total: number; people_with_title: number; sample: { email: string; name: string | null; title: string | null; company: string }[] };
type ClientOption = { id: number; name: string; is_self: boolean };
type SuppressionItem = { id: number; value: string; reason: string; note: string | null; created_at: string | null };
type SeqDraft = {
  id?: number; name: string; campaign_id: string; client_id: string; title_keywords: string; use_company_emails: boolean;
  brief: string; sender_name: string; footer: string; mailbox_ids: number[]; steps: Step[];
};

const TABS: { id: string; label: string; statuses: string }[] = [
  { id: "review", label: "To review", statuses: "draft" },
  { id: "queued", label: "Scheduled", statuses: "approved" },
  { id: "sent", label: "Sent", statuses: "sent" },
  { id: "replied", label: "Replied", statuses: "replied" },
  { id: "other", label: "Skipped & bounced", statuses: "skipped,failed,stopped,bounced" },
];
const DEFAULT_STEPS: Step[] = [
  { wait_days: 0, goal: "First email: one specific observation about them, why it matters, soft question." },
  { wait_days: 3, goal: "Short follow-up: new angle or useful idea, easy yes/no question." },
  { wait_days: 5, goal: "Final short break-up note: offer to close the loop, no pressure." },
];

function timeAgo(value: string | null): string {
  if (!value) return "";
  const minutes = Math.round((Date.now() - new Date(value).getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.round(hours / 24)}d ago`;
}

function readUrlNotice(): { kind: "good" | "bad"; text: string } | null {
  if (typeof window === "undefined") return null;
  const params = new URLSearchParams(window.location.search);
  const ok = params.get("mailbox_connected");
  const bad = params.get("mailbox_error");
  if (ok) return { kind: "good", text: `Connected ${ok}. It sends up to 30 emails a day by default; change that in its settings.` };
  if (bad) return { kind: "bad", text: bad };
  return null;
}

/* ------------------------------------------------------------------ component */

export function RingoOutreach({
  campaigns,
  activeCampaignId,
  aiAvailable,
  onAskAI,
  onImport,
  onOpenLead,
}: {
  campaigns: { id: number; name: string }[];
  activeCampaignId: number | null;
  aiAvailable: boolean;
  onAskAI: (prompt?: string) => void;
  onImport: () => void;
  onOpenLead?: (leadId: number) => void;
}) {
  const [status, setStatus] = useState<Status | null>(null);
  const [mailboxes, setMailboxes] = useState<MailboxItem[]>([]);
  const [sequences, setSequences] = useState<Sequence[] | null>(null);
  const [clients, setClients] = useState<ClientOption[]>([]);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [tab, setTab] = useState("review");
  const [messages, setMessages] = useState<Message[]>([]);
  const [recipients, setRecipients] = useState<Recipients | null>(null);
  const [selected, setSelected] = useState<number[]>([]);
  const [version, setVersion] = useState(0);
  const [notice, setNotice] = useState<{ kind: "good" | "bad"; text: string } | null>(readUrlNotice);
  const [busy, setBusy] = useState<string | null>(null);
  const [draftLimit, setDraftLimit] = useState(10);
  const [seqDraft, setSeqDraft] = useState<SeqDraft | null>(null);
  const [boxEdit, setBoxEdit] = useState<MailboxItem | null>(null);
  const [smtpForm, setSmtpForm] = useState<Record<string, string> | null>(null);
  const [showSetup, setShowSetup] = useState(false);
  const [dnc, setDnc] = useState<SuppressionItem[] | null>(null);
  const [showHealth, setShowHealth] = useState(false);
  const [dncInput, setDncInput] = useState("");
  const [crmTarget, setCrmTarget] = useState<CrmTarget | null>(null);

  const reload = () => setVersion((value) => value + 1);
  const sequence = sequences?.find((item) => item.id === selectedId) || null;
  const boxById = useMemo(() => Object.fromEntries(mailboxes.map((box) => [box.id, box])), [mailboxes]);

  // Clean ?mailbox_connected=… from the address bar after reading it.
  useEffect(() => {
    if (typeof window !== "undefined" && window.location.search.includes("mailbox_")) {
      window.history.replaceState(null, "", window.location.pathname);
    }
  }, []);

  // Workspace data.
  useEffect(() => {
    let alive = true;
    Promise.all([
      ringoApi<Status>("/outreach/status"),
      ringoApi<MailboxItem[]>("/outreach/mailboxes"),
      ringoApi<Sequence[]>("/outreach/sequences"),
      ringoApi<ClientOption[]>("/signals/clients").catch(() => [] as ClientOption[]),
    ]).then(([statusData, boxes, seqs, clientRows]) => {
      if (!alive) return;
      setStatus(statusData);
      setMailboxes(boxes);
      setSequences(seqs);
      setClients(clientRows);
      setSelectedId((current) => (current && seqs.some((item) => item.id === current) ? current : seqs[0]?.id ?? null));
    }).catch((error: unknown) => {
      if (alive) setNotice({ kind: "bad", text: error instanceof Error ? error.message : "Could not load outreach." });
    });
    return () => { alive = false; };
  }, [version]);

  // Messages + recipients for the selected sequence.
  useEffect(() => {
    if (!selectedId) return;
    let alive = true;
    const statuses = TABS.find((item) => item.id === tab)?.statuses || "draft";
    Promise.all([
      ringoApi<Message[]>(`/outreach/messages?sequence_id=${selectedId}&status=${statuses}&limit=300`),
      ringoApi<Recipients>(`/outreach/sequences/${selectedId}/recipients`).catch(() => null),
    ]).then(([rows, people]) => {
      if (!alive) return;
      setMessages(rows);
      setRecipients(people);
      setSelected((current) => current.filter((id) => rows.some((row) => row.id === id)));
    }).catch(() => undefined);
    return () => { alive = false; };
  }, [selectedId, tab, version]);

  // While emails are queued, refresh every 20s so the user sees them go out.
  const queued = status?.overview.queued || 0;
  useEffect(() => {
    if (!queued) return;
    const timer = window.setInterval(() => setVersion((value) => value + 1), 20000);
    return () => window.clearInterval(timer);
  }, [queued]);

  async function run<T>(label: string, task: () => Promise<T>, success?: (result: T) => string | null) {
    setBusy(label);
    try {
      const result = await task();
      const text = success ? success(result) : null;
      if (text) setNotice({ kind: "good", text });
      reload();
      return result;
    } catch (error) {
      setNotice({ kind: "bad", text: error instanceof Error ? error.message : "Something went wrong." });
      return null;
    } finally {
      setBusy(null);
    }
  }

  /* ---------------------------------------------------------------- inboxes */

  async function connect(provider: "gmail" | "outlook") {
    const ready = provider === "gmail" ? status?.gmail : status?.outlook;
    if (!status?.secret_ready || !ready) { setShowSetup(true); return; }
    setBusy(`connect-${provider}`);
    try {
      const data = await ringoApi<{ url: string }>(`/outreach/oauth/${provider}/start`, { method: "POST" });
      window.location.href = data.url;
    } catch (error) {
      setNotice({ kind: "bad", text: error instanceof Error ? error.message : "Could not start sign-in." });
      setBusy(null);
    }
  }

  async function saveBox() {
    if (!boxEdit) return;
    const { id, daily_limit, min_gap_seconds, display_name, signature } = boxEdit;
    await run("box", () => ringoApi(`/outreach/mailboxes/${id}`, { method: "PATCH", body: JSON.stringify({ daily_limit, min_gap_seconds, display_name, signature }) }), () => "Inbox settings saved.");
    setBoxEdit(null);
  }

  /* ---------------------------------------------------------------- sequences */

  function newSequence() {
    const self = clients.find((client) => client.is_self);
    setSeqDraft({
      name: "", campaign_id: activeCampaignId ? String(activeCampaignId) : campaigns[0] ? String(campaigns[0].id) : "",
      client_id: self ? String(self.id) : "", title_keywords: "Owner, CEO, Founder, President", use_company_emails: true,
      brief: "", sender_name: "", footer: "", mailbox_ids: mailboxes.filter((box) => box.status === "active").map((box) => box.id),
      steps: DEFAULT_STEPS.map((step) => ({ ...step })),
    });
  }

  function editSequence(item: Sequence) {
    setSeqDraft({
      id: item.id, name: item.name, campaign_id: item.campaign_id ? String(item.campaign_id) : "",
      client_id: item.client_id ? String(item.client_id) : "", title_keywords: item.title_keywords.join(", "),
      use_company_emails: item.use_company_emails, brief: item.brief || "", sender_name: item.sender_name || "",
      footer: item.footer || "", mailbox_ids: item.mailbox_ids, steps: item.steps.length ? item.steps : DEFAULT_STEPS,
    });
  }

  async function saveSequence() {
    if (!seqDraft) return;
    const body = {
      name: seqDraft.name.trim(), campaign_id: seqDraft.campaign_id ? Number(seqDraft.campaign_id) : null,
      client_id: seqDraft.client_id ? Number(seqDraft.client_id) : null, title_keywords: seqDraft.title_keywords,
      use_company_emails: seqDraft.use_company_emails, brief: seqDraft.brief, sender_name: seqDraft.sender_name,
      footer: seqDraft.footer, mailbox_ids: seqDraft.mailbox_ids, steps: seqDraft.steps,
    };
    const result = await run("seq", () => ringoApi<Sequence>(seqDraft.id ? `/outreach/sequences/${seqDraft.id}` : "/outreach/sequences", {
      method: seqDraft.id ? "PUT" : "POST", body: JSON.stringify(body),
    }), () => (seqDraft.id ? "Sequence saved." : "Sequence created. Next: write drafts with AI."));
    if (result) { setSelectedId(result.id); setSeqDraft(null); setTab("review"); }
  }

  async function togglePause(item: Sequence) {
    await run("pause", () => ringoApi(`/outreach/sequences/${item.id}`, { method: "PUT", body: JSON.stringify({ status: item.status === "active" ? "paused" : "active" }) }),
      () => (item.status === "active" ? "Sequence paused. Nothing will be sent until you resume." : "Sequence resumed."));
  }

  async function writeDrafts() {
    if (!sequence) return;
    await run("draft", () => ringoApi<{ drafted: number; skipped_invalid: number; remaining: number; errors: string[] }>(
      `/outreach/sequences/${sequence.id}/draft`, { method: "POST", body: JSON.stringify({ limit: draftLimit }) },
    ), (result) => {
      setTab("review");
      const parts = [`AI wrote ${result.drafted} email${result.drafted === 1 ? "" : "s"} for you to review`];
      if (result.skipped_invalid) parts.push(`${result.skipped_invalid} bad address${result.skipped_invalid === 1 ? "" : "es"} skipped`);
      if (result.remaining) parts.push(`${result.remaining} more people left`);
      if (result.errors.length) parts.push(result.errors[0]);
      return parts.join(" · ") + ".";
    });
  }

  /* ---------------------------------------------------------------- messages */

  async function saveMessage(message: Message, patch: Partial<Message>) {
    setMessages((rows) => rows.map((row) => (row.id === message.id ? { ...row, ...patch } : row)));
    try {
      await ringoApi(`/outreach/messages/${message.id}`, { method: "PATCH", body: JSON.stringify(patch) });
    } catch (error) {
      setNotice({ kind: "bad", text: error instanceof Error ? error.message : "Could not save the edit." });
    }
  }

  async function changeRecipient(message: Message, patch: RecipientPatch): Promise<boolean> {
    try {
      const updated = await ringoApi<Message>(`/outreach/messages/${message.id}`, { method: "PATCH", body: JSON.stringify(patch) });
      setMessages((rows) => rows.map((row) => (row.id === message.id ? { ...row, ...updated } : row)));
      setNotice({
        kind: "good",
        text: updated.to_email === message.to_email
          ? `Name updated to ${updated.to_name || "none"}.`
          : `This email will now go to ${updated.to_email}. Run Verify before approving.`,
      });
      return true;
    } catch (error) {
      setNotice({ kind: "bad", text: error instanceof Error ? error.message : "Could not change the address." });
      return false;
    }
  }

  async function bulk(action: "approve" | "skip" | "verify" | "unapprove", ids: number[]) {
    if (!ids.length) return;
    const labels = { approve: "approve", skip: "skip", verify: "verify", unapprove: "unapprove" } as const;
    await run(labels[action], () => ringoApi<Record<string, unknown>>(`/outreach/messages/${action}`, {
      method: "POST", body: JSON.stringify({ ids, deep: !!status?.deep_verify }),
    }), (result) => {
      setSelected([]);
      if (action === "approve") {
        const approved = Number(result.approved || 0);
        const reasons = (result.reasons as string[] | undefined) || [];
        return `${approved} email${approved === 1 ? "" : "s"} approved and scheduled. RINGO sends them gradually within your inbox limits.`
          + (reasons.length ? ` Not approved: ${reasons.slice(0, 2).join("; ")}` : "");
      }
      if (action === "skip") return `Skipped ${result.skipped} email(s).`;
      if (action === "unapprove") return `Moved ${result.returned_to_review} email(s) back to review.`;
      return "Verification: " + Object.entries(result).map(([key, value]) => `${value} ${key}`).join(", ") + ".";
    });
  }

  async function openDnc() {
    try {
      setDnc(await ringoApi<SuppressionItem[]>("/outreach/suppressions"));
    } catch (error) {
      setNotice({ kind: "bad", text: error instanceof Error ? error.message : "Could not load the list." });
    }
  }

  async function addDnc() {
    if (!dncInput.trim()) return;
    await run("dnc", () => ringoApi("/outreach/suppressions", { method: "POST", body: JSON.stringify({ values: dncInput }) }), () => "Added to do-not-contact.");
    setDncInput("");
    void openDnc();
  }

  /* ---------------------------------------------------------------- render */

  if (!status || sequences === null) {
    return <section className="sg-panel sg-loading"><Loader2 className="spin" size={18} /> Loading outreach…</section>;
  }

  const ov = status.overview;
  const reviewable = messages.filter((message) => message.status === "draft");
  const allSelected = reviewable.length > 0 && reviewable.every((message) => selected.includes(message.id));
  const capacityLeft = Math.max(0, ov.capacity_today - ov.sent_today);
  const noInbox = mailboxes.length === 0;

  return (
    <section className="sg-panel ob-panel">
      <header className="sg-head">
        <div className="sg-head-title">
          <span className="sg-orb ob-orb"><Send size={22} /></span>
          <div>
            <h1>Outreach</h1>
            <p>AI writes a <b>personal email</b> for each prospect, you approve, RINGO sends slowly from your own inboxes and stops when they reply.</p>
          </div>
        </div>
        <div className="sg-head-tools">
          <span className="ob-stat"><Send size={13} /> <b>{ov.sent_today}</b>/{ov.capacity_today} today</span>
          <span className="ob-stat"><Reply size={13} /> <b>{ov.replied}</b> replies{ov.reply_rate !== null && <> · {ov.reply_rate}%</>}</span>
          <CrmSyncButton onSynced={() => reload()} />
          <button className="button button-secondary" onClick={onImport}><Upload size={15} /> Import leads</button>
          <button className="button button-secondary" onClick={() => onAskAI("Set up an email sequence for my best campaign: target owners and CEOs, and write the first drafts.")}><Bot size={15} /> Ask RINGO AI</button>
        </div>
      </header>

      {notice && (
        <div className={`sg-banner ${notice.kind}`}>
          {notice.kind === "good" ? <Check size={15} /> : <CircleAlert size={15} />}<span>{notice.text}</span>
          <button onClick={() => setNotice(null)} aria-label="Dismiss"><X size={14} /></button>
        </div>
      )}

      {(noInbox || !status.secret_ready) && (
        <div className="ob-setup">
          <div className="ob-setup-copy">
            <b><Inbox size={16} /> Connect the inboxes you send from</b>
            <span>Use Gmail / Google Workspace, Outlook / Microsoft 365, or Hostinger and other SMTP mailboxes (through the free mail relay). Several inboxes take turns, each with its own daily limit.</span>
          </div>
          <button className="button button-secondary" onClick={() => setShowSetup(true)}><KeyRound size={15} /> One-time setup guide</button>
        </div>
      )}

      <div className="sg-layout">
        <aside className="sg-clients ob-side">
          <p className="sg-label">Inboxes</p>
          {mailboxes.map((box) => (
            <button key={box.id} className={`ob-box ${box.status}`} onClick={() => setBoxEdit(box)} title={box.last_error || box.email}>
              <span className={`ob-box-icon p-${box.provider}`}>{box.provider === "smtp" ? <Server size={14} /> : <Mail size={14} />}</span>
              <span className="sg-client-copy">
                <b>{box.email}</b>
                <small>{box.status === "error" ? "Needs attention" : box.status === "paused" ? "Paused" : `${box.sent_today}/${box.daily_limit} sent today`}</small>
                <i className="ob-meter"><i style={{ width: `${Math.min(100, (100 * box.sent_today) / Math.max(1, box.daily_limit))}%` }} /></i>
              </span>
            </button>
          ))}
          <div className="ob-connect">
            <button onClick={() => void connect("gmail")} disabled={busy === "connect-gmail"}>{busy === "connect-gmail" ? <Loader2 size={13} className="spin" /> : <MailPlus size={13} />} Gmail</button>
            <button onClick={() => void connect("outlook")} disabled={busy === "connect-outlook"}>{busy === "connect-outlook" ? <Loader2 size={13} className="spin" /> : <MailPlus size={13} />} Outlook</button>
            <button onClick={() => setSmtpForm({ ...MAIL_PRESETS.hostinger.fields, preset: "hostinger", email: "", display_name: "", username: "", password: "" })} title="Hostinger, Titan, cPanel or any SMTP/IMAP mailbox"><Server size={13} /> Hostinger</button>
          </div>

          <button className="ob-health-link" onClick={() => setShowHealth(true)}>
            <ShieldCheck size={14} /><span><b>Inbox health</b><small>SPF · DKIM · DMARC · blocklists</small></span>
          </button>

          <p className="sg-label ob-gap">Sequences</p>
          {sequences.map((item) => {
            const review = item.counts.draft || 0;
            return (
              <button key={item.id} className={`sg-client ${item.id === selectedId ? "active" : ""}`} onClick={() => { setSelectedId(item.id); setSelected([]); }}>
                <span className="sg-client-logo">{item.status === "paused" ? <Pause size={13} /> : <Send size={13} />}</span>
                <span className="sg-client-copy">
                  <b>{item.name}</b>
                  <small>{item.campaign_name || "No campaign"} · {(item.counts.sent || 0) + (item.counts.replied || 0)} sent</small>
                </span>
                {review > 0 && <em title="To review">{review}</em>}
              </button>
            );
          })}
          <button className="sg-client add" onClick={newSequence}>
            <span className="sg-client-logo"><Plus size={14} /></span>
            <span className="sg-client-copy"><b>New sequence</b><small>Pick a campaign &amp; job titles</small></span>
          </button>
          <button className="sg-link ob-dnc-link" onClick={() => void openDnc()}><Ban size={12} /> Do-not-contact list</button>
        </aside>

        <div className="sg-main">
          {!sequence ? (
            <div className="ob-empty">
              <span className="sg-orb big ob-orb"><Send size={26} /></span>
              <h2>Create your first email sequence</h2>
              <p>Pick a campaign (or import leads), choose the job titles to email, and AI writes a personal email for each person. You review every email before anything is sent.</p>
              <div className="ob-empty-actions">
                <button className="button button-secondary" onClick={onImport}><Upload size={15} /> Import leads</button>
                <button className="button button-primary" onClick={newSequence}><Plus size={15} /> New sequence</button>
              </div>
            </div>
          ) : (
            <>
              <div className="sg-profile">
                <div className="sg-profile-copy">
                  <div className="sg-profile-name">
                    <h2>{sequence.name}</h2>
                    <span className={`sg-pill ${sequence.status === "paused" ? "ob-paused" : ""}`}>{sequence.status === "paused" ? "Paused" : "Active"}</span>
                  </div>
                  <p><b>Prospects:</b> {sequence.campaign_name || "no campaign"} · <b>Titles:</b> {sequence.title_keywords.join(", ") || "anyone with an email"}{sequence.use_company_emails ? " (or company inbox)" : ""}</p>
                  <p><b>Pitching:</b> {sequence.client_name || "RINGO"} · <b>Steps:</b> {sequence.steps.map((step, index) => (index === 0 ? "Day 0" : `+${step.wait_days}d`)).join(" → ")} · <b>Inboxes:</b> {sequence.mailbox_ids.map((id) => boxById[id]?.email).filter(Boolean).join(", ") || <span className="ob-warn">none selected</span>}</p>
                </div>
                <div className="ob-profile-tools">
                  <button className="button button-secondary" onClick={() => void togglePause(sequence)} disabled={!!busy}>{sequence.status === "active" ? <><Pause size={14} /> Pause</> : <><Play size={14} /> Resume</>}</button>
                  <button className="button button-secondary" onClick={() => editSequence(sequence)}><Pencil size={14} /> Edit</button>
                </div>
              </div>

              <div className="sg-tool ob-write">
                <div className="sg-tool-head">
                  <Sparkles size={18} />
                  <div>
                    <b>{recipients ? `${recipients.total} ${recipients.total === 1 ? "person" : "people"} ready to email` : "Checking prospects…"}</b>
                    <small>
                      {recipients && recipients.total === 0
                        ? "Nobody left with a matching title and email. Import leads with emails, run “Find business emails” on the campaign, or widen the job titles."
                        : "People in the campaign with an email and a matching job title who haven't been emailed yet. AI writes each email using their company, role, website and signals."}
                    </small>
                  </div>
                </div>
                <div className="ob-write-row">
                  <select value={draftLimit} onChange={(event) => setDraftLimit(Number(event.target.value))} aria-label="How many drafts">
                    {[5, 10, 15, 25].map((value) => <option key={value} value={value}>Next {value}</option>)}
                  </select>
                  <button className="button button-ai" onClick={() => void writeDrafts()} disabled={busy === "draft" || !aiAvailable || !recipients?.total}>
                    {busy === "draft" ? <Loader2 size={15} className="spin" /> : <Sparkles size={15} />} {busy === "draft" ? "AI is writing…" : "Write drafts with AI"}
                  </button>
                  {!aiAvailable && <small className="sg-hint">Free AI is not configured.</small>}
                  {ov.queued > 0 && <small className="sg-hint ob-eta"><Clock size={12} /> {ov.queued} scheduled · {capacityLeft} more can go out today</small>}
                </div>
              </div>

              <div className="sg-feed-head">
                <div className="sg-tabs">
                  {TABS.map((item) => {
                    const count = item.statuses.split(",").reduce((total, key) => total + (sequence.counts[key] || 0), 0);
                    return (
                      <button key={item.id} className={tab === item.id ? "on" : ""} onClick={() => { setTab(item.id); setSelected([]); }}>
                        {item.label}{count > 0 && <em>{count}</em>}
                      </button>
                    );
                  })}
                </div>
                <div className="sg-feed-tools">
                  <button className="sg-link" onClick={() => void run("process", () => ringoApi<{ sent: number; replies: { replies: number; bounces: number } }>("/outreach/process", { method: "POST" }),
                    (result) => `Sent ${result.sent} now · found ${result.replies.replies} new repl${result.replies.replies === 1 ? "y" : "ies"} and ${result.replies.bounces} bounce(s).`)} disabled={!!busy}>
                    <RefreshCw size={12} className={busy === "process" ? "spin" : ""} /> Check replies now
                  </button>
                </div>
              </div>

              {tab === "review" && reviewable.length > 0 && (
                <div className="sg-bulk ob-bulk">
                  <label className="ob-check-all"><input type="checkbox" checked={allSelected} onChange={() => setSelected(allSelected ? [] : reviewable.map((message) => message.id))} /> <b>{selected.length ? `${selected.length} selected` : "Select all"}</b></label>
                  <button className="button button-primary" disabled={!selected.length || !!busy} onClick={() => void bulk("approve", selected)}>
                    {busy === "approve" ? <Loader2 size={14} className="spin" /> : <Send size={14} />} Approve &amp; send {selected.length || ""}
                  </button>
                  <button className="button button-secondary" disabled={!selected.length || !!busy} onClick={() => void bulk("verify", selected)} title={status.deep_verify ? "Deep check with Reoon (uses free daily credits)" : "Free checks: format, mail server, disposable, shared inbox"}>
                    {busy === "verify" ? <Loader2 size={14} className="spin" /> : <ShieldCheck size={14} />} {status.deep_verify ? "Deep-verify" : "Verify"}
                  </button>
                  <button className="button button-secondary" disabled={!selected.length || !!busy} onClick={() => void bulk("skip", selected)}><Ban size={14} /> Skip</button>
                </div>
              )}
              {tab === "queued" && messages.length > 0 && (
                <div className="sg-bulk ob-bulk">
                  <span><Clock size={14} /> These go out one at a time, rotating inboxes, with a random gap and within each inbox&apos;s daily limit.</span>
                  <button className="button button-secondary" disabled={!!busy} onClick={() => void bulk("unapprove", messages.map((message) => message.id))}><Undo2 size={14} /> Move all back to review</button>
                </div>
              )}

              <div className="sg-feed">
                {messages.length === 0 && (
                  <div className="ob-none">
                    {tab === "review" ? <><ListChecks size={18} /> Nothing to review. Click <b>Write drafts with AI</b> to create emails.</> :
                      tab === "queued" ? <><Clock size={18} /> Nothing scheduled.</> :
                        tab === "replied" ? <><Reply size={18} /> No replies yet. RINGO checks your inboxes every 10 minutes.</> :
                          <><Mail size={18} /> Nothing here yet.</>}
                  </div>
                )}
                {messages.map((message) => (
                  <MessageCard
                    key={`${message.id}:${message.to_email}:${message.to_name || ""}`}
                    message={message}
                    mailbox={message.mailbox_id ? boxById[message.mailbox_id] : undefined}
                    selected={selected.includes(message.id)}
                    onToggle={() => setSelected((current) => (current.includes(message.id) ? current.filter((id) => id !== message.id) : [...current, message.id]))}
                    onSave={(patch) => void saveMessage(message, patch)}
                    onChangeRecipient={(patch) => changeRecipient(message, patch)}
                    onApprove={() => void bulk("approve", [message.id])}
                    onSkip={() => void bulk("skip", [message.id])}
                    onRestore={() => void saveMessage(message, { status: "draft" }).then(reload)}
                    onOpenLead={onOpenLead}
                    onSendToCrm={message.status === "replied" && message.lead_id ? () => setCrmTarget({
                      kind: "reply", messageId: message.id,
                      label: `Reply from ${message.to_name || message.to_email}${message.company ? " at " + message.company : ""}`,
                    }) : undefined}
                    busy={!!busy}
                  />
                ))}
              </div>
            </>
          )}
        </div>
      </div>

      {crmTarget && <CrmSendDialog target={crmTarget} onClose={() => setCrmTarget(null)} />}

      {/* ------------------------------------------------------------ sequence editor */}
      {seqDraft && (
        <div className="sg-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setSeqDraft(null); }}>
          <div className="sg-modal ob-modal-wide" role="dialog" aria-modal="true" aria-label="Email sequence">
            <header><h3>{seqDraft.id ? "Edit sequence" : "New email sequence"}</h3><button onClick={() => setSeqDraft(null)} aria-label="Close"><X size={16} /></button></header>
            <div className="sg-row two">
              <label className="sg-field"><span>Name</span><input value={seqDraft.name} onChange={(event) => setSeqDraft({ ...seqDraft, name: event.target.value })} placeholder="e.g. Dallas HVAC owners: appointment setting" /></label>
              <label className="sg-field"><span>Prospects from campaign</span>
                <select value={seqDraft.campaign_id} onChange={(event) => setSeqDraft({ ...seqDraft, campaign_id: event.target.value })}>
                  <option value="">Choose…</option>
                  {campaigns.map((campaign) => <option key={campaign.id} value={campaign.id}>{campaign.name}</option>)}
                </select>
              </label>
            </div>
            <div className="sg-row two">
              <label className="sg-field"><span>Email people with these job titles</span><input value={seqDraft.title_keywords} onChange={(event) => setSeqDraft({ ...seqDraft, title_keywords: event.target.value })} placeholder="Owner, CEO, Founder, VP Sales" /></label>
              <label className="sg-field"><span>Pitching for</span>
                <select value={seqDraft.client_id} onChange={(event) => setSeqDraft({ ...seqDraft, client_id: event.target.value })}>
                  {clients.length === 0 && <option value="">RINGO</option>}
                  {clients.map((client) => <option key={client.id} value={client.id}>{client.name}{client.is_self ? " (your company)" : ""}</option>)}
                </select>
              </label>
            </div>
            <label className="ob-toggle"><input type="checkbox" checked={seqDraft.use_company_emails} onChange={(event) => setSeqDraft({ ...seqDraft, use_company_emails: event.target.checked })} /> If a company has no matching person, email its company address (e.g. info@)</label>
            <label className="sg-field"><span>Brief for the AI (offer angle, proof, call to action)</span><textarea rows={3} value={seqDraft.brief} onChange={(event) => setSeqDraft({ ...seqDraft, brief: event.target.value })} placeholder="e.g. We book 10-15 qualified HVAC maintenance appointments a month with commercial property managers. Ask for a 15-minute call next week." /></label>
            <div className="sg-field">
              <span>Steps (each follow-up is drafted for your review when it&apos;s due, and stops automatically if they reply)</span>
              <div className="ob-steps-edit">
                {seqDraft.steps.map((step, index) => (
                  <div key={index} className="ob-step-row">
                    <b>{index === 0 ? "Email 1" : `Follow-up ${index}`}</b>
                    {index === 0 ? <small>Day 0</small> : (
                      <label>wait <input type="number" min={1} max={30} value={step.wait_days} onChange={(event) => setSeqDraft({ ...seqDraft, steps: seqDraft.steps.map((item, i) => (i === index ? { ...item, wait_days: Number(event.target.value) || 1 } : item)) })} /> days</label>
                    )}
                    <input value={step.goal} onChange={(event) => setSeqDraft({ ...seqDraft, steps: seqDraft.steps.map((item, i) => (i === index ? { ...item, goal: event.target.value } : item)) })} />
                    {index > 0 && <button type="button" aria-label="Remove step" onClick={() => setSeqDraft({ ...seqDraft, steps: seqDraft.steps.filter((_, i) => i !== index) })}><Trash2 size={13} /></button>}
                  </div>
                ))}
                {seqDraft.steps.length < 4 && <button type="button" className="sg-link" onClick={() => setSeqDraft({ ...seqDraft, steps: [...seqDraft.steps, { wait_days: 4, goal: "Short follow-up with a new angle." }] })}><Plus size={12} /> Add follow-up</button>}
              </div>
            </div>
            <div className="sg-field">
              <span>Send from (inboxes take turns)</span>
              <div className="sg-chips">
                {mailboxes.length === 0 && <small className="sg-hint">No inbox connected yet. You can still write and review drafts.</small>}
                {mailboxes.map((box) => {
                  const on = seqDraft.mailbox_ids.includes(box.id);
                  return <button type="button" key={box.id} className={`sg-chip ${on ? "on" : ""}`} onClick={() => setSeqDraft({ ...seqDraft, mailbox_ids: on ? seqDraft.mailbox_ids.filter((id) => id !== box.id) : [...seqDraft.mailbox_ids, box.id] })}><Mail size={12} /> {box.email}</button>;
                })}
              </div>
            </div>
            <div className="sg-row two">
              <label className="sg-field"><span>Sign-off name (if the inbox has no signature)</span><input value={seqDraft.sender_name} onChange={(event) => setSeqDraft({ ...seqDraft, sender_name: event.target.value })} placeholder="Ahsam, RINGO" /></label>
              <label className="sg-field"><span>Footer: company &amp; postal address (required by US law)</span><input value={seqDraft.footer} onChange={(event) => setSeqDraft({ ...seqDraft, footer: event.target.value })} placeholder="RINGO Outbound · 123 Main St, City, Country" /></label>
            </div>
            <small className="sg-hint">An unsubscribe link is added to every email automatically. Anyone who unsubscribes, bounces or replies “stop” goes on the do-not-contact list.</small>
            <footer>
              {seqDraft.id ? <button className="button button-danger" onClick={() => void run("archive", () => ringoApi(`/outreach/sequences/${seqDraft.id}`, { method: "DELETE" }), () => "Sequence archived; unsent emails were stopped.").then(() => { setSeqDraft(null); setSelectedId(null); })}><Trash2 size={14} /> Archive</button> : <span />}
              <div>
                <button className="button button-secondary" onClick={() => setSeqDraft(null)}>Cancel</button>
                <button className="button button-primary" onClick={() => void saveSequence()} disabled={busy === "seq" || !seqDraft.name.trim() || !seqDraft.campaign_id}>{busy === "seq" ? <Loader2 size={14} className="spin" /> : <Check size={14} />} Save</button>
              </div>
            </footer>
          </div>
        </div>
      )}

      {/* ------------------------------------------------------------ inbox settings */}
      {boxEdit && (
        <div className="sg-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setBoxEdit(null); }}>
          <div className="sg-modal" role="dialog" aria-modal="true" aria-label="Inbox settings">
            <header><h3>{boxEdit.email}</h3><button onClick={() => setBoxEdit(null)} aria-label="Close"><X size={16} /></button></header>
            {boxEdit.last_error && <div className="sg-banner bad"><CircleAlert size={15} /><span>{boxEdit.last_error}</span></div>}
            <div className="sg-row two">
              <label className="sg-field"><span>Emails per day</span><input type="number" min={1} max={500} value={boxEdit.daily_limit} onChange={(event) => setBoxEdit({ ...boxEdit, daily_limit: Number(event.target.value) || 1 })} /></label>
              <label className="sg-field"><span>Minimum gap between emails (seconds)</span><input type="number" min={30} max={3600} value={boxEdit.min_gap_seconds} onChange={(event) => setBoxEdit({ ...boxEdit, min_gap_seconds: Number(event.target.value) || 30 })} /></label>
            </div>
            {boxEdit.daily_limit > 50 && <small className="ob-warn">More than 50 cold emails a day from one inbox often lands in spam. Add more inboxes instead.</small>}
            <label className="sg-field"><span>Sender name</span><input value={boxEdit.display_name || ""} onChange={(event) => setBoxEdit({ ...boxEdit, display_name: event.target.value })} placeholder="Ahsam from RINGO" /></label>
            <label className="sg-field"><span>Signature (added under every email)</span><textarea rows={3} value={boxEdit.signature || ""} onChange={(event) => setBoxEdit({ ...boxEdit, signature: event.target.value })} placeholder={"Ahsam Uddin\nRINGO · ringooutbound.com"} /></label>
            <footer>
              <div>
                <button className="button button-danger" onClick={() => { if (window.confirm(`Remove ${boxEdit.email}? Scheduled emails will move to another inbox.`)) void run("rm", () => ringoApi(`/outreach/mailboxes/${boxEdit.id}`, { method: "DELETE" }), () => "Inbox removed.").then(() => setBoxEdit(null)); }}><Trash2 size={14} /> Remove</button>
                <button className="button button-secondary" onClick={() => void run("test", () => ringoApi<{ message: string }>(`/outreach/mailboxes/${boxEdit.id}/test`, { method: "POST" }), (result) => result.message)} disabled={!!busy}>{busy === "test" ? <Loader2 size={14} className="spin" /> : <MailCheck size={14} />} Test</button>
                {boxEdit.provider !== "smtp" && boxEdit.status === "error" && <button className="button button-secondary" onClick={() => void connect(boxEdit.provider as "gmail" | "outlook")}><RefreshCw size={14} /> Reconnect</button>}
                <button className="button button-secondary" onClick={() => void run("pausebox", () => ringoApi(`/outreach/mailboxes/${boxEdit.id}`, { method: "PATCH", body: JSON.stringify({ status: boxEdit.status === "paused" ? "active" : "paused" }) }), () => (boxEdit.status === "paused" ? "Inbox resumed." : "Inbox paused.")).then(() => setBoxEdit(null))}>{boxEdit.status === "paused" ? <><Play size={14} /> Resume</> : <><Pause size={14} /> Pause</>}</button>
              </div>
              <button className="button button-primary" onClick={() => void saveBox()} disabled={busy === "box"}><Check size={14} /> Save</button>
            </footer>
          </div>
        </div>
      )}

      {/* ------------------------------------------------------------ SMTP */}
      {smtpForm && (
        <div className="sg-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setSmtpForm(null); }}>
          <div className="sg-modal mr-modal" role="dialog" aria-modal="true" aria-label="Connect SMTP inbox">
            <header><h3>Connect a mailbox (Hostinger / SMTP)</h3><button onClick={() => setSmtpForm(null)} aria-label="Close"><X size={16} /></button></header>
            <div className="mr-presets" role="group" aria-label="Mail provider">
              {Object.entries(MAIL_PRESETS).map(([id, preset]) => (
                <button key={id} type="button" className={smtpForm.preset === id ? "active" : ""} onClick={() => setSmtpForm({ ...smtpForm, ...preset.fields, preset: id })}>{preset.label}</button>
              ))}
            </div>
            {status.relay
              ? <div className="sg-banner good"><ShieldCheck size={15} /><span>Mail relay connected. This mailbox sends and checks replies through your free Cloudflare Worker, so it works on Railway&apos;s Hobby plan.</span></div>
              : <RelaySetup />}
            {[["email", "Email address", "ali@clientdomain.com"], ["display_name", "Sender name", "Ali from Client Co"], ["smtp_host", "SMTP server", "smtp.hostinger.com"], ["smtp_port", "SMTP port (465 or 587)", "465"], ["imap_host", "IMAP server (to detect replies)", "imap.hostinger.com"], ["username", "Username (if not the email)", ""], ["password", smtpForm.preset === "hostinger" ? "Mailbox password" : "Password or app password", ""]].map(([key, label, placeholder]) => (
              <label key={key} className="sg-field"><span>{label}</span><input type={key === "password" ? "password" : "text"} value={smtpForm[key] || ""} placeholder={placeholder} onChange={(event) => setSmtpForm({ ...smtpForm, [key]: event.target.value })} autoComplete="off" /></label>
            ))}
            {smtpForm.preset === "hostinger" && <p className="mr-hint">Use the password set for this mailbox in Hostinger hPanel → Emails → Email accounts. Business Starter allows 1,000 emails a day, but keep cold email to 20–40 a day per mailbox.</p>}
            <footer>
              <span />
              <div>
                <button className="button button-secondary" onClick={() => setSmtpForm(null)}>Cancel</button>
                <button className="button button-primary" disabled={busy === "smtp" || !smtpForm.email || !smtpForm.smtp_host || !smtpForm.password} onClick={() => void run("smtp", () => ringoApi("/outreach/mailboxes/smtp", { method: "POST", body: JSON.stringify({ ...smtpForm, preset: undefined, smtp_port: Number(smtpForm.smtp_port) || 587 }) }), () => "Inbox saved. Click it and press Test.").then((ok) => { if (ok) setSmtpForm(null); })}>
                  <Check size={14} /> Save
                </button>
              </div>
            </footer>
          </div>
        </div>
      )}

      {/* ------------------------------------------------------------ setup guide */}
      {showSetup && (
        <div className="sg-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setShowSetup(false); }}>
          <div className="sg-modal ob-modal-wide" role="dialog" aria-modal="true" aria-label="Setup guide">
            <header><h3>One-time setup (free, about 10 minutes)</h3><button onClick={() => setShowSetup(false)} aria-label="Close"><X size={16} /></button></header>
            <ol className="ob-guide">
              <li className={status.secret_ready ? "done" : ""}>
                <b>{status.secret_ready ? <Check size={14} /> : "1"} Encryption key</b>
                <span>Railway → ringo-api → Variables → add <code>RINGO_SECRET_KEY</code> with any long random text (40+ characters). It encrypts inbox logins. {status.secret_ready && <strong>Done.</strong>}</span>
              </li>
              <li className={status.gmail ? "done" : ""}>
                <b>{status.gmail ? <Check size={14} /> : "2"} Gmail / Google Workspace</b>
                <span>
                  In <a href="https://console.cloud.google.com/apis/library/gmail.googleapis.com" target="_blank" rel="noreferrer">Google Cloud Console</a> (free, no card): create a project → enable <b>Gmail API</b> → OAuth consent screen (<i>Internal</i> if you use Google Workspace, otherwise <i>External</i> and add your sending addresses as test users) → Credentials → <b>OAuth client ID</b> (Web application) with this redirect URI:
                  <CopyLine value={status.redirect_uris.gmail} />
                  Then add <code>GOOGLE_OAUTH_CLIENT_ID</code> and <code>GOOGLE_OAUTH_CLIENT_SECRET</code> in Railway. With a personal Gmail “External/testing” app Google asks you to reconnect every 7 days; Workspace “Internal” apps don&apos;t expire.
                </span>
              </li>
              <li className={status.outlook ? "done" : ""}>
                <b>{status.outlook ? <Check size={14} /> : "3"} Outlook / Microsoft 365 (optional)</b>
                <span>
                  In <a href="https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade" target="_blank" rel="noreferrer">Microsoft Entra → App registrations</a>: New registration (any organization + personal accounts) with redirect URI (Web):
                  <CopyLine value={status.redirect_uris.outlook} />
                  Add API permissions <i>Mail.Send, Mail.Read, User.Read, offline_access</i>, create a client secret, then add <code>MICROSOFT_OAUTH_CLIENT_ID</code> and <code>MICROSOFT_OAUTH_CLIENT_SECRET</code> in Railway.
                </span>
              </li>
              <li className={status.deep_verify ? "done" : ""}>
                <b>{status.deep_verify ? <Check size={14} /> : "4"} Deep email verification (optional)</b>
                <span>Free <a href="https://emailverifier.reoon.com/register/" target="_blank" rel="noreferrer">Reoon</a> account (no card, 20 checks/day) → API key → add <code>REOON_API_KEY</code> in Railway. Without it RINGO still checks format, mail server, disposable and shared inboxes.</span>
              </li>
              <li>
                <b>5 Protect your domain</b>
                <span>Send cold email from separate domains/inboxes (e.g. tryringo.com), not your main one; set up SPF, DKIM and DMARC; warm new inboxes up for 2-3 weeks; keep each inbox around 30/day.</span>
              </li>
            </ol>
            <small className="sg-hint">After adding Railway variables the API restarts by itself (about a minute). Then come back and click Gmail or Outlook.</small>
            <footer><span /><button className="button button-primary" onClick={() => { setShowSetup(false); reload(); }}><Check size={14} /> Done</button></footer>
          </div>
        </div>
      )}

      {showHealth && <InboxHealthModal onClose={() => setShowHealth(false)} />}

      {/* ------------------------------------------------------------ do-not-contact */}
      {dnc && (
        <div className="sg-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setDnc(null); }}>
          <div className="sg-modal" role="dialog" aria-modal="true" aria-label="Do-not-contact list">
            <header><h3>Do-not-contact ({dnc.length})</h3><button onClick={() => setDnc(null)} aria-label="Close"><X size={16} /></button></header>
            <label className="sg-field"><span>Add emails or whole domains (one per line or comma separated)</span>
              <div className="sg-row"><input value={dncInput} onChange={(event) => setDncInput(event.target.value)} placeholder="ceo@company.com, competitor.com" /><button className="button button-secondary" onClick={() => void addDnc()} disabled={!dncInput.trim()}><Plus size={14} /> Add</button></div>
            </label>
            <div className="ob-dnc">
              {dnc.length === 0 && <small className="sg-hint">Empty. Unsubscribes, bounces and “stop” replies are added automatically.</small>}
              {dnc.map((item) => (
                <div key={item.id} className="ob-dnc-row">
                  <b>{item.value}</b><span className={`ob-reason r-${item.reason}`}>{item.reason.replace(/_/g, " ")}</span><small>{timeAgo(item.created_at)}</small>
                  <button aria-label="Remove" onClick={() => void ringoApi(`/outreach/suppressions/${item.id}`, { method: "DELETE" }).then(() => openDnc())}><X size={13} /></button>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}

type HealthCheck = { id: string; label: string; status: "pass" | "warn" | "fail" | "info"; summary: string; detail: string;
  fix: { type: string; host: string; value: string; copy: boolean; note?: string } | null };
type HealthReport = { domain: string; managed?: boolean; provider: string | null; score: number | null; grade: string;
  checks: HealthCheck[]; mailboxes: string[]; fixes?: number; error?: string; checked_at?: string };

const HEALTH_ICON: Record<string, string> = { pass: "✓", warn: "!", fail: "✕", info: "i" };

function HealthCard({ report, onRecheck, busy }: { report: HealthReport; onRecheck?: () => void; busy?: boolean }) {
  const tone = report.error ? "risk" : report.managed ? "managed" : report.score === null || report.score === undefined ? "managed" : report.score >= 90 ? "great" : report.score >= 70 ? "good" : report.score >= 45 ? "work" : "risk";
  const problems = report.checks.filter((check) => check.status === "fail" || check.status === "warn");
  return (
    <div className={`ih-card t-${tone}`}>
      <div className="ih-card-head">
        <div className={`ih-score t-${tone}`}>
          {report.error ? <CircleAlert size={20} /> : report.score === null || report.score === undefined ? <ShieldCheck size={20} /> : <b>{report.score}</b>}
          <small>{report.error ? "Can't check" : report.grade}</small>
        </div>
        <div className="ih-card-copy">
          <b>{report.domain}</b>
          <small>
            {report.provider ? `${report.provider} · ` : ""}
            {report.mailboxes.length ? `${report.mailboxes.length} inbox${report.mailboxes.length === 1 ? "" : "es"}: ${report.mailboxes.join(", ")}` : "Not connected yet"}
          </small>
          {!report.managed && !report.error && <small className={problems.length ? "ih-todo" : "ih-ok"}>{problems.length ? `${problems.length} thing${problems.length === 1 ? "" : "s"} to fix` : "Nothing to fix"}</small>}
        </div>
        {onRecheck && <button type="button" className="button button-secondary ih-recheck" onClick={onRecheck} disabled={busy}>{busy ? <Loader2 size={13} className="spin" /> : <RefreshCw size={13} />} Re-check</button>}
      </div>
      {report.error && <small className="ob-error"><CircleAlert size={12} /> {report.error}</small>}
      <div className="ih-checks">
        {report.checks.map((check) => (
          <div key={check.id} className={`ih-check s-${check.status}`}>
            <span className="ih-dot" aria-label={check.status}>{HEALTH_ICON[check.status]}</span>
            <div className="ih-check-copy">
              <div className="ih-check-line"><b>{check.label}</b><span>{check.summary}</span></div>
              {check.detail && (check.status !== "pass" || check.id === "spf" || check.id === "dmarc") && <small>{check.detail}</small>}
              {check.fix && check.status !== "pass" && (
                <div className="ih-fix">
                  <div className="ih-fix-head"><em>Add in your DNS</em><span>Type <b>{check.fix.type}</b></span><span>Name/Host <b>{check.fix.host}</b></span></div>
                  {check.fix.copy ? <CopyLine value={check.fix.value} /> : <code className="ih-fix-plain">{check.fix.value}</code>}
                  {check.fix.note && <small>{check.fix.note}</small>}
                </div>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function InboxHealthModal({ onClose }: { onClose: () => void }) {
  const [reports, setReports] = useState<HealthReport[] | null>(null);
  const [failed, setFailed] = useState("");
  const [domain, setDomain] = useState("");
  const [extra, setExtra] = useState<HealthReport | null>(null);
  const [checking, setChecking] = useState("");

  useEffect(() => {
    let alive = true;
    ringoApi<{ domains: HealthReport[] }>("/outreach/inbox-health")
      .then((result) => { if (alive) setReports(result.domains); })
      .catch((error) => { if (alive) setFailed(error instanceof Error ? error.message : "Could not check your domains."); });
    return () => { alive = false; };
  }, []);

  async function check(target: string, refresh = false) {
    setChecking(target);
    setFailed("");
    try {
      const report = await ringoApi<HealthReport>(`/outreach/inbox-health/check?domain=${encodeURIComponent(target)}${refresh ? "&refresh=true" : ""}`);
      setReports((rows) => (rows && rows.some((row) => row.domain === report.domain)
        ? rows.map((row) => (row.domain === report.domain ? { ...report, mailboxes: row.mailboxes } : row)) : rows));
      if (!reports?.some((row) => row.domain === report.domain)) setExtra(report);
    } catch (error) {
      setFailed(error instanceof Error ? error.message : "Could not check that domain.");
    } finally {
      setChecking("");
    }
  }

  return (
    <div className="sg-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <div className="sg-modal ob-modal-wide ih-modal" role="dialog" aria-modal="true" aria-label="Inbox health">
        <header><h3><ShieldCheck size={18} /> Inbox health</h3><button onClick={onClose} aria-label="Close"><X size={16} /></button></header>
        <p className="ih-intro">Checks the public DNS records inboxes look at before trusting your emails: <b>SPF</b>, <b>DKIM</b>, <b>DMARC</b>, blocklists and domain age. Each problem shows the exact record to add at your domain registrar.</p>
        <div className="ih-search">
          <input value={domain} onChange={(event) => setDomain(event.target.value)} placeholder="Check any domain, e.g. ringooutbound.com"
            onKeyDown={(event) => { if (event.key === "Enter" && domain.trim()) void check(domain.trim()); }} aria-label="Domain to check" />
          <button className="button button-primary" onClick={() => void check(domain.trim())} disabled={!domain.trim() || !!checking}>
            {checking && checking === domain.trim() ? <Loader2 size={14} className="spin" /> : <ShieldCheck size={14} />} Check domain
          </button>
        </div>
        {failed && <small className="ob-error"><CircleAlert size={12} /> {failed}</small>}
        {extra && <HealthCard report={extra} onRecheck={() => void check(extra.domain, true)} busy={checking === extra.domain} />}
        {!reports && !failed && <div className="ob-pick-loading"><Loader2 size={14} className="spin" /> Checking your sending domains…</div>}
        {reports && reports.length === 0 && !extra && <small className="sg-hint">No inboxes connected yet. Type the domain you plan to send from above.</small>}
        {reports?.map((report) => (
          <HealthCard key={report.domain} report={report} busy={checking === report.domain}
            onRecheck={report.managed ? undefined : () => void check(report.domain, true)} />
        ))}
        <small className="ih-foot">DNS changes can take up to an hour to show. Free public lookups: nothing is sent from your inboxes.</small>
      </div>
    </div>
  );
}

const MAIL_PRESETS: Record<string, { label: string; fields: Record<string, string> }> = {
  hostinger: { label: "Hostinger", fields: { smtp_host: "smtp.hostinger.com", smtp_port: "465", imap_host: "imap.hostinger.com" } },
  titan: { label: "Titan", fields: { smtp_host: "smtp.titan.email", smtp_port: "465", imap_host: "imap.titan.email" } },
  other: { label: "Other", fields: { smtp_host: "", smtp_port: "587", imap_host: "" } },
};

const RELAY_SOURCE = "https://github.com/tigerahsamuddina-cmd/RINGO-SCRAPER/blob/feat/ringo-intelligence-platform/apps/mail-relay/worker.js";

function newRelaySecret() {
  const bytes = new Uint8Array(24);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

function RelaySetup() {
  const [open, setOpen] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  return (
    <div className="mr-setup">
      <button type="button" className="mr-setup-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <CircleAlert size={15} />
        <span><b>One-time step: set up the free mail relay</b><small>Railway&apos;s Hobby plan blocks mail ports. A free Cloudflare Worker passes mail on over HTTPS. About 5 minutes.</small></span>
        <em>{open ? "Hide" : "Show steps"}</em>
      </button>
      {open && (
        <ol className="mr-steps">
          <li>In Cloudflare, open <b>Workers &amp; Pages → Create → Start with Hello World</b>. Name it <code>ringo-mail-relay</code> and press <b>Deploy</b>.</li>
          <li>Press <b>Edit code</b>, delete everything, and paste the code from <a href={RELAY_SOURCE} target="_blank" rel="noreferrer">apps/mail-relay/worker.js</a>. Press <b>Deploy</b>.</li>
          <li>
            Make a relay secret (it stays in your browser):{" "}
            {secret ? <CopyLine value={secret} /> : <button type="button" className="mr-gen" onClick={() => setSecret(newRelaySecret())}><KeyRound size={12} /> Generate</button>}
          </li>
          <li>In the Worker&apos;s <b>Settings → Variables and Secrets</b>, add a <b>Secret</b> named <code>RELAY_SECRET</code> with that value.</li>
          <li>In Railway → <b>ringo-api → Variables</b>, add <code>MAIL_RELAY_URL</code> (the Worker&apos;s <code>https://…workers.dev</code> address) and <code>MAIL_RELAY_SECRET</code> (the same secret). Railway redeploys by itself.</li>
        </ol>
      )}
    </div>
  );
}

function CopyLine({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <span className="ob-copy">
      <code>{value}</code>
      <button type="button" onClick={() => { void navigator.clipboard?.writeText(value); setCopied(true); window.setTimeout(() => setCopied(false), 1500); }}>{copied ? <Check size={12} /> : <Copy size={12} />}</button>
    </span>
  );
}

const VERIFY_LABEL: Record<string, string> = { valid: "Verified", risky: "Risky", invalid: "Invalid", unknown: "Not deep-checked" };
const STATUS_LABEL: Record<string, string> = {
  draft: "To review", approved: "Scheduled", sent: "Sent", replied: "Replied", bounced: "Bounced", skipped: "Skipped",
  failed: "Failed", stopped: "Stopped",
};

type AddressOption = {
  email: string; name: string | null; title: string | null; kind: "person" | "company" | "other";
  verification: string | null; current: boolean; blocked: boolean; blocked_reason: string | null; used: boolean;
};
type AddressChoices = { current: string; can_change: boolean; reason: string | null; company: string | null; options: AddressOption[] };
type RecipientPatch = { to_email: string; to_name?: string | null };

const OPTION_KIND: Record<string, string> = { person: "Decision-maker", company: "Company inbox", other: "Added by you" };

function RecipientPicker({ messageId, onPick, onClose }: {
  messageId: number; onPick: (patch: RecipientPatch) => Promise<boolean>; onClose: () => void;
}) {
  const [data, setData] = useState<AddressChoices | null>(null);
  const [failed, setFailed] = useState("");
  const [choice, setChoice] = useState("");
  const [otherEmail, setOtherEmail] = useState("");
  const [otherName, setOtherName] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let alive = true;
    ringoApi<AddressChoices>(`/outreach/messages/${messageId}/addresses`)
      .then((result) => {
        if (!alive) return;
        setData(result);
        setChoice(result.options.find((option) => option.current)?.email || "__other");
      })
      .catch((error) => { if (alive) setFailed(error instanceof Error ? error.message : "Could not load the addresses."); });
    return () => { alive = false; };
  }, [messageId]);

  const otherValid = /^[^@\s<>(),;:"']+@[^@\s]+\.[^@\s]+$/.test(otherEmail.trim());
  const picked = data?.options.find((option) => option.email === choice);
  const unchanged = choice !== "__other" && !!picked?.current;
  const canSave = !saving && (choice === "__other" ? otherValid : !!picked && !picked.blocked && !picked.used && !unchanged);

  async function save() {
    if (!canSave) return;
    setSaving(true);
    const patch: RecipientPatch = choice === "__other"
      ? { to_email: otherEmail.trim(), to_name: otherName.trim() || null }
      : { to_email: choice };
    const ok = await onPick(patch);
    setSaving(false);
    if (ok) onClose();
  }

  return (
    <div className="ob-pick" role="group" aria-label="Choose who receives this email">
      <div className="ob-pick-head">
        <b><Mail size={13} /> Send this email to</b>
        <button type="button" className="ob-pick-x" onClick={onClose} aria-label="Close"><X size={14} /></button>
      </div>
      {failed && <small className="ob-error"><CircleAlert size={12} /> {failed}</small>}
      {!data && !failed && <div className="ob-pick-loading"><Loader2 size={14} className="spin" /> Loading addresses…</div>}
      {data && !data.can_change && <small className="ob-pick-note">{data.reason}</small>}
      {data && data.can_change && (
        <>
          <div className="ob-pick-list">
            {data.options.map((option) => {
              const off = option.blocked || option.used;
              return (
                <label key={option.email} className={`ob-pick-opt ${choice === option.email ? "on" : ""} ${off ? "off" : ""}`}>
                  <input type="radio" name={`to-${messageId}`} value={option.email} checked={choice === option.email}
                    disabled={off} onChange={() => setChoice(option.email)} />
                  <span className="ob-pick-copy">
                    <b>{option.name || (option.kind === "company" ? "Company inbox" : option.email)}</b>
                    <small>{option.email}{option.title ? ` · ${option.title}` : ""}</small>
                  </span>
                  <span className="ob-pick-tags">
                    {option.current && <em className="cur">Current</em>}
                    <em>{OPTION_KIND[option.kind] || option.kind}</em>
                    {option.verification && ["valid", "verified", "deliverable"].includes(option.verification) && <em className="ok">Verified</em>}
                    {option.verification && ["invalid", "undeliverable"].includes(option.verification) && <em className="bad">Failed check</em>}
                    {option.blocked && <em className="bad">Do not contact</em>}
                    {option.used && <em>Already in this sequence</em>}
                  </span>
                </label>
              );
            })}
            <label className={`ob-pick-opt ${choice === "__other" ? "on" : ""}`}>
              <input type="radio" name={`to-${messageId}`} value="__other" checked={choice === "__other"} onChange={() => setChoice("__other")} />
              <span className="ob-pick-copy"><b>Another email address</b><small>Type any address, for example someone the company told you to contact</small></span>
            </label>
          </div>
          {choice === "__other" && (
            <div className="ob-pick-other">
              <input type="email" value={otherEmail} onChange={(event) => setOtherEmail(event.target.value)} placeholder="name@company.com"
                aria-label="Email address" autoFocus onKeyDown={(event) => { if (event.key === "Enter") void save(); }} />
              <input value={otherName} onChange={(event) => setOtherName(event.target.value)} placeholder="Their name (optional, used in “Hi …,”)"
                aria-label="Their name" onKeyDown={(event) => { if (event.key === "Enter") void save(); }} />
            </div>
          )}
          <div className="ob-pick-foot">
            <small>The greeting updates to the new name. Use <b>Verify</b> before approving.</small>
            <div>
              <button type="button" className="button button-secondary" onClick={onClose}>Cancel</button>
              <button type="button" className="button button-primary" onClick={() => void save()} disabled={!canSave}>
                {saving ? <Loader2 size={13} className="spin" /> : <Check size={13} />} Use this address
              </button>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

function MessageCard({
  message, mailbox, selected, onToggle, onSave, onChangeRecipient, onApprove, onSkip, onRestore, onOpenLead, onSendToCrm, busy,
}: {
  message: Message; mailbox?: MailboxItem; selected: boolean; onToggle: () => void; onSave: (patch: Partial<Message>) => void;
  onChangeRecipient: (patch: RecipientPatch) => Promise<boolean>;
  onApprove: () => void; onSkip: () => void; onRestore: () => void; onOpenLead?: (leadId: number) => void;
  onSendToCrm?: () => void; busy: boolean;
}) {
  const editable = message.status === "draft";
  const [subject, setSubject] = useState(message.subject);
  const [body, setBody] = useState(message.body);
  const [picking, setPicking] = useState(false);
  const words = body.trim() ? body.trim().split(/\s+/).length : 0;
  const canPick = message.step === 1 && ["draft", "skipped", "failed"].includes(message.status);
  return (
    <article className={`ob-msg s-${message.status} ${selected ? "selected" : ""}`}>
      {editable && <label className="sg-check"><input type="checkbox" checked={selected} onChange={onToggle} aria-label={`Select email to ${message.to_email}`} /><span><Check size={12} /></span></label>}
      <div className="ob-msg-main">
        <div className="ob-msg-top">
          <div className="ob-to">
            <b>{message.to_name || message.to_email}</b>
            {message.to_title && <span>{message.to_title}</span>}
            {message.company && (message.lead_id && onOpenLead
              ? <button className="ob-company" onClick={() => onOpenLead(message.lead_id as number)}>{message.company}</button>
              : <span className="ob-company">{message.company}</span>)}
          </div>
          <div className="ob-badges">
            {message.step > 1 && <span className="ob-badge step">Follow-up {message.step - 1}</span>}
            {message.verification && <span className={`ob-badge v-${message.verification}`} title={message.verification_note || ""}>{VERIFY_LABEL[message.verification] || message.verification}</span>}
            {!editable && <span className={`ob-badge st-${message.status}`}>{STATUS_LABEL[message.status] || message.status}</span>}
          </div>
        </div>
        <div className="ob-email-row">
          <small className="ob-email"><AtSignIcon /> {message.step === 1 && canPick && <span className="ob-to-label">To</span>} {message.to_email}{mailbox && <> · from {mailbox.email}</>}{message.sent_at && <> · sent {timeAgo(message.sent_at)}</>}</small>
          {canPick && !picking && (
            <button type="button" className="ob-change-to" onClick={() => setPicking(true)} disabled={busy} title="Send this email to a different address">
              <Pencil size={11} /> Change
            </button>
          )}
        </div>
        {picking && <RecipientPicker messageId={message.id} onPick={onChangeRecipient} onClose={() => setPicking(false)} />}
        {editable ? (
          <>
            <input className="ob-subject" value={subject} onChange={(event) => setSubject(event.target.value)} onBlur={() => subject !== message.subject && onSave({ subject })} aria-label="Subject" />
            <textarea className="ob-body-edit" rows={Math.min(12, Math.max(5, body.split("\n").length + 1))} value={body} onChange={(event) => setBody(event.target.value)} onBlur={() => body !== message.body && onSave({ body })} aria-label="Email body" />
            <div className="ob-msg-foot">
              <small>{words} words · signature, footer &amp; unsubscribe link are added when sent</small>
              <div>
                <button className="button button-secondary" onClick={onSkip} disabled={busy}><Ban size={13} /> Skip</button>
                <button className="button button-primary" onClick={onApprove} disabled={busy}><Send size={13} /> Approve</button>
              </div>
            </div>
          </>
        ) : (
          <>
            <p className="ob-subject-ro">{message.subject}</p>
            <p className="ob-body-ro">{message.body}</p>
            {message.reply_snippet && <div className="ob-reply"><Reply size={13} /> {message.reply_snippet}</div>}
            {onSendToCrm && (
              <div className="ob-msg-foot"><small>Hand this reply to your callers in RINGO CRM.</small><button className="button button-primary" onClick={onSendToCrm} disabled={busy}><Send size={13} /> Send reply to CRM</button></div>
            )}
            {message.error && message.status !== "replied" && <small className="ob-error"><CircleAlert size={12} /> {message.error}</small>}
            {["skipped", "failed"].includes(message.status) && message.verification !== "invalid" && (
              <div className="ob-msg-foot"><span /><button className="button button-secondary" onClick={onRestore} disabled={busy}><Undo2 size={13} /> Back to review</button></div>
            )}
          </>
        )}
      </div>
    </article>
  );
}

function AtSignIcon() {
  return <Mail size={11} />;
}
