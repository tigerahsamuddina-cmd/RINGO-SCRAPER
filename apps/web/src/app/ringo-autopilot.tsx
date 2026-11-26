"use client";

import { useEffect, useMemo, useState } from "react";
import {
  ArrowLeft, Ban, Bot, CalendarCheck, CalendarDays, Check, CircleAlert, Clock, Inbox, Lightbulb, Loader2, Mail,
  MapPin, Pause, Pencil, Play, Plus, RefreshCw, Reply, Rocket, Send, ShieldCheck, Sparkles, Square, Target, Trash2,
  Video, X,
} from "lucide-react";
import { ringoApi } from "./ringo-auth";

/* ------------------------------------------------------------------ types */

type Angle = { key: string; name: string; pitch: string; weight?: number; sequence_id?: number; paused?: boolean };
type Step = { wait_days: number; goal: string };
type Meetings = { calendar: "google" | "zoho" | "none"; video: "meet" | "zoom" | "none"; booking_url: string; duration: number };
type Plan = {
  industry: string; location: string; cities: string[]; states: string[]; country: string; keywords: string[];
  titles: string[]; require_website: boolean; client_id: number | null; client_name: string | null; offer: string | null;
  mailbox_ids: number[]; daily_cap: number; prospect_tz: string; send_window: number[]; steps: Step[]; angles: Angle[];
  meetings: Meetings; crm: { client_id: string | null; client_name: string | null; assigned_to: string | null };
  rates?: Record<string, number>;
};
type MathOut = {
  found: number; qualified: number; owners: number; contacts: number; replies: number; meetings: number;
  daily_cap: number; send_days: number; contacted_by: string; buffer_days: number; realistic: boolean;
};
type Draft = {
  id?: number; name: string; goal_text: string; target_meetings: number; deadline: string | null; plan: Plan; math?: MathOut;
  warnings?: string[];
};
type Needs = {
  drafts: number; first_emails: number; follow_ups: number; batch_number: number | null; replies: number; decisions: number;
};
type Funnel = {
  found: number; qualified: number; owners: number; verified: number; emailed: number; replied: number;
  interested: number; meetings: number;
};
type AngleStat = {
  key: string; name: string; pitch: string | null; weight: number; paused: boolean; sent: number; replies: number;
  reply_rate: number | null; meetings: number;
};
type BoxStat = { id: number; email: string; status: string; daily_limit: number; sent_today: number; sent_total?: number; bounce_rate?: number | null };
type Stats = {
  funnel: Funnel; reply_rate: number | null; bounce_rate: number | null; sent_today: number; daily_cap: number;
  pipeline_days: number | null; pipeline_left: number; angles: AngleStat[]; pace: number | null; forecast: string | null;
  mailboxes: BoxStat[]; days: { day: string; sent: number; replies: number }[]; math: MathOut | null;
};
type EventItem = { id: number; kind: string; title: string; detail: string | null; created_at: string | null };
type Mission = {
  id: number; name: string; goal_text: string | null; status: "draft" | "running" | "paused" | "done" | "stopped";
  target_meetings: number; deadline: string | null; plan: Plan; campaign_id: number | null; angles: Angle[];
  busy: string | null; last_daily_run: string | null; launched_at: string | null; needs: Needs; day?: number;
  total_days?: number; meetings_booked: number; stats?: Stats; events?: EventItem[]; learned?: string | null;
  running_now?: boolean;
};
type DraftEmail = {
  id: number; to_email: string; to_name: string | null; to_title: string | null; company: string | null; subject: string;
  body: string; step: number; angle: string | null; angle_name: string | null; city: string | null; why: string[];
  risky: boolean; lead_score: number | null; lead_id: number | null; verification: string | null;
};
type ReplyItem = {
  id: number; category: string; summary: string | null; proposed_time: string | null; slots: string[] | null;
  subject: string | null; body: string | null; status: string; error: string | null; to_email: string | null;
  to_name: string | null; company: string | null; their_reply: string | null; lead_id: number | null;
};
type Decision = {
  id: number; kind: string; title: string; detail: string | null; payload: Record<string, unknown> | null; status: string;
};
type Approvals = {
  drafts: DraftEmail[]; batch: { number: number; status: string } | null; replies: ReplyItem[]; decisions: Decision[];
  send_window: number[]; prospect_tz: string | null; next_window: string;
};
type MeetingItem = {
  id: number; email: string | null; name: string | null; company: string | null; start_at: string | null;
  source: string; calendar_provider: string | null; video_provider: string | null; join_url: string | null;
  status: string; crm_logged: boolean;
};
type CalProvider = {
  provider: "google" | "zoom" | "zoho"; label: string; configured: boolean; redirect_uri: string;
  connection: { email: string | null; status: string; last_error: string | null } | null;
};
type CalStatus = { secret_ready: boolean; calcom_webhook: boolean; calcom_webhook_url: string; providers: CalProvider[] };
type ApStatus = {
  enabled: boolean; ai_available: boolean; crm_configured: boolean; calendars: CalStatus;
  mailboxes: { id: number; email: string; daily_limit: number; provider: string }[];
};
type Notice = { kind: "good" | "bad"; text: string } | null;

const EXAMPLES = [
  "Book 10 meetings with roofing companies in Miami this month for BrightPath",
  "Get 6 calls with dental clinics in Austin, TX by the end of next month",
  "Book 15 meetings with HVAC contractors in Phoenix and Tucson for our agency",
];
const STAGES: { key: keyof Funnel; label: string }[] = [
  { key: "found", label: "Found" }, { key: "qualified", label: "Qualified" }, { key: "owners", label: "Owners" },
  { key: "verified", label: "Verified" }, { key: "emailed", label: "Emailed" }, { key: "replied", label: "Replied" },
  { key: "interested", label: "Interested" }, { key: "meetings", label: "Meetings" },
];
const CATEGORY_LABEL: Record<string, string> = {
  interested: "Interested", question: "Question", meeting_time: "Agreed a time", not_now: "Not now",
  not_interested: "Not interested", out_of_office: "Out of office", referral: "Referral", unsubscribe: "Unsubscribe",
  other: "Other",
};
const EVENT_ICON: Record<string, typeof Mail> = {
  meeting: CalendarCheck, reply: Reply, answered: Reply, approved: Send, wrote: Pencil, found: MapPin, people: Target,
  learned: Lightbulb, launched: Rocket, goal: Target, paused: Pause, resumed: Play, stopped: Square, error: CircleAlert,
  waiting: Clock, empty: CircleAlert, rejected: Ban, changed: Pencil,
};

const errText = (error: unknown) => (error instanceof Error ? error.message : "Something went wrong.");
const list = (value: string) => value.split(/[,\n]/).map((item) => item.trim()).filter(Boolean);
const fmtDate = (iso: string | null | undefined) =>
  iso ? new Date(iso.length === 10 ? `${iso}T12:00:00` : iso).toLocaleDateString(undefined, { month: "short", day: "numeric" }) : "—";
const fmtTime = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : "";
const fmtWhen = (iso: string | null | undefined, tz?: string | null) => {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString(undefined, {
      weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZone: tz || undefined,
    });
  } catch {
    return new Date(iso).toLocaleString();
  }
};
const hour12 = (h: number) => `${h % 12 || 12} ${h < 12 || h === 24 ? "AM" : "PM"}`;
const fmtWindow = (w: number[] | null | undefined) => {
  if (!w || w.length < 2) return "8–11 AM";
  const [a, b] = w;
  return (a < 12) === (b < 12 || b === 24) ? `${a % 12 || 12}–${hour12(b)}` : `${hour12(a)}–${hour12(b)}`;
};
const firstName = (name: string | null | undefined) => (name || "").split(" ")[0] || "them";

/* ================================================================== main */

export function RingoAutopilot({ onOpenLead }: { onOpenLead?: (leadId: number) => void }) {
  const [status, setStatus] = useState<ApStatus | null>(null);
  const [missions, setMissions] = useState<Mission[] | null>(null);
  const [screen, setScreen] = useState<"home" | "new" | "control" | "approvals">("home");
  const [missionId, setMissionId] = useState<number | null>(null);
  const [mission, setMission] = useState<Mission | null>(null);
  const [editing, setEditing] = useState<Draft | null>(null);
  const [version, setVersion] = useState(0);
  const [notice, setNotice] = useState<Notice>(readUrlNotice);
  const [busy, setBusy] = useState<string | null>(null);
  const [approvalsTab, setApprovalsTab] = useState<"batch" | "replies" | "decisions">("batch");

  const reload = () => setVersion((value) => value + 1);

  useEffect(() => {
    if (typeof window !== "undefined" && window.location.search.includes("calendar_")) {
      window.history.replaceState(null, "", `${window.location.pathname}?view=autopilot`);
    }
  }, []);

  useEffect(() => {
    let alive = true;
    Promise.all([ringoApi<ApStatus>("/autopilot/status"), ringoApi<Mission[]>("/autopilot/missions")])
      .then(([statusData, rows]) => {
        if (!alive) return;
        setStatus(statusData);
        setMissions(rows);
      })
      .catch((error: unknown) => { if (alive) setNotice({ kind: "bad", text: errText(error) }); });
    return () => { alive = false; };
  }, [version]);

  useEffect(() => {
    if (!missionId || (screen !== "control" && screen !== "approvals")) return;
    let alive = true;
    ringoApi<Mission>(`/autopilot/missions/${missionId}`)
      .then((data) => { if (alive) setMission(data); })
      .catch((error: unknown) => { if (alive) setNotice({ kind: "bad", text: errText(error) }); });
    return () => { alive = false; };
  }, [missionId, screen, version]);

  // While Autopilot is working, refresh every 8 seconds.
  const working = Boolean(mission?.running_now || mission?.busy);
  useEffect(() => {
    if (!working) return;
    const timer = window.setInterval(() => setVersion((value) => value + 1), 8000);
    return () => window.clearInterval(timer);
  }, [working]);

  async function run<T>(label: string, task: () => Promise<T>, success?: (result: T) => string | null) {
    setBusy(label);
    try {
      const result = await task();
      const text = success ? success(result) : null;
      if (text) setNotice({ kind: "good", text });
      reload();
      return result;
    } catch (error) {
      setNotice({ kind: "bad", text: errText(error) });
      return null;
    } finally {
      setBusy(null);
    }
  }

  function openMission(id: number, to: "control" | "approvals" = "control", tab?: "batch" | "replies" | "decisions") {
    if (id !== missionId) setMission(null);
    setMissionId(id);
    if (tab) setApprovalsTab(tab);
    setScreen(to);
  }

  async function missionAction(action: string) {
    if (!mission) return;
    if (action === "stop" && !window.confirm("Stop this mission? Scheduled emails will not be sent.")) return;
    await run(action, () => ringoApi<Mission>(`/autopilot/missions/${mission.id}/${action}`, { method: "POST" }), () => ({
      launch: "Autopilot launched. It's finding companies and writing the first batch now.",
      pause: "Paused. Nothing new will be found, written or sent.",
      resume: "Resumed.", stop: "Mission stopped.",
      run: "Autopilot is working on today's batch. This page updates by itself.",
    }[action] || null));
  }

  const header = (
    <>
      {notice && (
        <div className={`ap-notice ${notice.kind}`}>
          {notice.kind === "good" ? <Check size={15} /> : <CircleAlert size={15} />}
          <span>{notice.text}</span>
          <button type="button" aria-label="Close" onClick={() => setNotice(null)}><X size={14} /></button>
        </div>
      )}
      {status && !status.ai_available && (
        <div className="ap-notice bad">
          <CircleAlert size={15} />
          <span>Autopilot needs the free AI (Groq or Gemini key in Railway) to plan, write and sort replies.</span>
        </div>
      )}
    </>
  );

  if (screen === "new") {
    return (
      <div className="ap-root">
        {header}
        <NewMission
          status={status}
          editing={editing}
          busy={busy}
          onBack={() => { setEditing(null); setScreen(mission ? "control" : "home"); }}
          onNotice={setNotice}
          onSaved={(saved, launched) => {
            setEditing(null);
            setNotice({ kind: "good", text: launched ? "Autopilot launched. It's finding companies and writing the first batch now." : "Saved." });
            reload();
            openMission(saved.id);
          }}
          onCalendarChange={reload}
        />
      </div>
    );
  }

  if ((screen === "control" || screen === "approvals") && missionId) {
    if (!mission) {
      return <div className="ap-root">{header}<div className="ap-loading"><Loader2 className="spin" size={20} /> Loading mission…</div></div>;
    }
    return (
      <div className="ap-root">
        {header}
        <MissionHead
          mission={mission}
          busy={busy}
          onBack={() => setScreen(screen === "approvals" ? "control" : "home")}
          onAction={missionAction}
          onEdit={() => {
            setEditing({ id: mission.id, name: mission.name, goal_text: mission.goal_text || "", target_meetings: mission.target_meetings,
              deadline: mission.deadline, plan: mission.plan });
            setScreen("new");
          }}
        />
        {screen === "control" ? (
          <MissionControl
            mission={mission}
            onReview={(tab) => openMission(mission.id, "approvals", tab)}
            onDecide={(decision, accept) => run(`decision-${decision}`, () => ringoApi(`/autopilot/decisions/${decision}`, {
              method: "POST", body: JSON.stringify({ accept }) }), () => (accept ? "Done." : "Okay, no change."))}
            onAngle={(angleKey, paused) => run(`angle-${angleKey}`, () => ringoApi(`/autopilot/missions/${mission.id}/angles/${angleKey}`, {
              method: "POST", body: JSON.stringify({ paused }) }), () => (paused ? `Angle ${angleKey} paused.` : `Angle ${angleKey} is back on.`))}
            onOpenLead={onOpenLead}
          />
        ) : (
          <ApprovalsView
            mission={mission}
            tab={approvalsTab}
            setTab={setApprovalsTab}
            version={version}
            onChanged={reload}
            onNotice={setNotice}
            onOpenLead={onOpenLead}
          />
        )}
      </div>
    );
  }

  return (
    <div className="ap-root">
      {header}
      <Home
        status={status}
        missions={missions}
        onNew={() => { setEditing(null); setScreen("new"); }}
        onOpen={(id, tab) => (tab ? openMission(id, "approvals", tab) : openMission(id))}
        onDelete={(id) => run(`delete-${id}`, () => ringoApi(`/autopilot/missions/${id}`, { method: "DELETE" }), () => "Deleted.")}
        onCalendarChange={reload}
        onNotice={setNotice}
      />
    </div>
  );
}

function readUrlNotice(): Notice {
  if (typeof window === "undefined") return null;
  const params = new URLSearchParams(window.location.search);
  if (params.get("calendar_connected")) return { kind: "good", text: `${params.get("calendar_connected")} connected.` };
  if (params.get("calendar_error")) return { kind: "bad", text: `Calendar not connected: ${params.get("calendar_error")}` };
  return null;
}

/* ================================================================== home */

function Home({ status, missions, onNew, onOpen, onDelete, onCalendarChange, onNotice }: {
  status: ApStatus | null; missions: Mission[] | null; onNew: () => void;
  onOpen: (id: number, tab?: "batch" | "replies" | "decisions") => void; onDelete: (id: number) => void;
  onCalendarChange: () => void; onNotice: (notice: Notice) => void;
}) {
  return (
    <div className="ap-home">
      <section className="ap-hero">
        <div className="ap-hero-orb"><Bot size={26} /></div>
        <div className="ap-hero-copy">
          <h2>Autopilot AI SDR</h2>
          <p>Type one goal. Autopilot finds the companies, finds the owners, checks every email, writes personal emails
            every morning, sorts replies and books the meetings. <b>Nothing is sent until you approve it.</b></p>
        </div>
        <button type="button" className="button button-primary" onClick={onNew}><Plus size={15} /> New mission</button>
      </section>

      {missions === null ? (
        <div className="ap-loading"><Loader2 className="spin" size={18} /> Loading…</div>
      ) : missions.length === 0 ? (
        <div className="ap-empty">
          <Rocket size={28} />
          <h3>No missions yet</h3>
          <p>Try: “{EXAMPLES[0]}”.</p>
          <button type="button" className="button button-primary" onClick={onNew}><Sparkles size={15} /> Plan my first mission</button>
        </div>
      ) : (
        <div className="ap-missions">
          {missions.map((item) => {
            const pct = Math.min(100, Math.round((100 * item.meetings_booked) / Math.max(1, item.target_meetings)));
            const waiting = item.needs.drafts + item.needs.replies + item.needs.decisions;
            return (
              <article key={item.id} className="ap-mission-card" onClick={() => onOpen(item.id)}>
                <div className="ap-mini-ring" style={{ ["--p" as string]: `${pct}` }}>
                  <b>{item.meetings_booked}</b><small>/{item.target_meetings}</small>
                </div>
                <div className="ap-mission-copy">
                  <div className="ap-row-gap">
                    <strong>{item.name}</strong>
                    <StatusPill status={item.status} busy={item.busy} />
                  </div>
                  <span>{item.goal_text}</span>
                  <small>
                    {item.plan.client_name ? `${item.plan.client_name} · ` : ""}
                    {item.deadline ? `by ${fmtDate(item.deadline)}` : "no deadline"}
                    {item.day ? ` · day ${item.day}${item.total_days ? ` of ${item.total_days}` : ""}` : ""}
                  </small>
                </div>
                <div className="ap-mission-side" onClick={(event) => event.stopPropagation()}>
                  {waiting > 0 && (
                    <button type="button" className="button button-primary" onClick={() => onOpen(item.id,
                      item.needs.drafts ? "batch" : item.needs.replies ? "replies" : "decisions")}>
                      Review {waiting}
                    </button>
                  )}
                  {(item.status === "draft" || item.status === "stopped" || item.status === "done") && (
                    <button type="button" className="ap-icon-btn" aria-label="Delete mission"
                      onClick={() => window.confirm("Delete this mission?") && onDelete(item.id)}><Trash2 size={15} /></button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}

      <CalendarPanel status={status?.calendars || null} onChange={onCalendarChange} onNotice={onNotice} />
    </div>
  );
}

function StatusPill({ status, busy }: { status: Mission["status"]; busy?: string | null }) {
  const label = { draft: "Draft", running: "Running", paused: "Paused", done: "Goal reached", stopped: "Stopped" }[status];
  return (
    <span className={`ap-pill s-${status}`}>
      <i />{label}{busy && status === "running" ? ` · ${busy}` : ""}
    </span>
  );
}

/* ================================================================== calendars */

function CalendarPanel({ status, onChange, onNotice, compact }: {
  status: CalStatus | null; onChange: () => void; onNotice: (notice: Notice) => void; compact?: boolean;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  const [help, setHelp] = useState<CalProvider | null>(null);
  if (!status) return null;

  async function connect(item: CalProvider) {
    if (!status?.secret_ready || !item.configured) { setHelp(item); return; }
    setBusy(item.provider);
    try {
      const data = await ringoApi<{ url: string }>(`/autopilot/calendar/${item.provider}/start`, { method: "POST" });
      window.location.assign(data.url);
    } catch (error) {
      onNotice({ kind: "bad", text: errText(error) });
      setBusy(null);
    }
  }

  async function disconnect(item: CalProvider) {
    if (!window.confirm(`Disconnect ${item.label}?`)) return;
    setBusy(item.provider);
    try {
      await ringoApi(`/autopilot/calendar/${item.provider}`, { method: "DELETE" });
      onChange();
    } catch (error) {
      onNotice({ kind: "bad", text: errText(error) });
    } finally {
      setBusy(null);
    }
  }

  const blurb: Record<string, string> = {
    google: "Recommended. Free slots from your calendar, Meet link added, invite sent.",
    zoom: "Adds a Zoom link. Free Zoom ends meetings at 40 minutes.",
    zoho: "Books into Zoho Calendar with the invite.",
  };

  return (
    <section className={`ap-card ap-cal ${compact ? "compact" : ""}`}>
      <div className="ap-card-head">
        <h3><CalendarDays size={16} /> Calendars</h3>
        <span className="ap-faint">Autopilot offers your real free times and books the meeting when they say yes</span>
      </div>
      <div className="ap-cal-grid">
        {status.providers.map((item) => {
          const conn = item.connection;
          return (
            <div key={item.provider} className={`ap-cal-item ${conn ? (conn.status === "active" ? "on" : "err") : ""}`}>
              <div className={`ap-cal-logo p-${item.provider}`}>
                {item.provider === "zoom" ? <Video size={16} /> : <CalendarDays size={16} />}
              </div>
              <div className="ap-cal-copy">
                <strong>{item.label}</strong>
                <small>{conn ? (conn.status === "active" ? conn.email || "Connected" : conn.last_error || "Needs reconnecting") : blurb[item.provider]}</small>
              </div>
              {conn ? (
                <div className="ap-row-gap">
                  {conn.status !== "active" && (
                    <button type="button" className="button button-secondary" onClick={() => connect(item)}>Reconnect</button>
                  )}
                  <button type="button" className="ap-icon-btn" aria-label={`Disconnect ${item.label}`} disabled={busy === item.provider}
                    onClick={() => disconnect(item)}>{busy === item.provider ? <Loader2 className="spin" size={14} /> : <X size={14} />}</button>
                </div>
              ) : (
                <button type="button" className="button button-secondary" disabled={busy === item.provider} onClick={() => connect(item)}>
                  {busy === item.provider ? <Loader2 className="spin" size={14} /> : null} Connect
                </button>
              )}
            </div>
          );
        })}
        <div className={`ap-cal-item ${status.calcom_webhook ? "on" : ""}`}>
          <div className="ap-cal-logo p-calcom"><CalendarCheck size={16} /></div>
          <div className="ap-cal-copy">
            <strong>Cal.com booking link</strong>
            <small>{status.calcom_webhook ? "Bookings are detected automatically." : "Optional: free booking link; bookings show up here by themselves."}</small>
          </div>
          <button type="button" className="button button-secondary" onClick={() => setHelp({ provider: "google", label: "Cal.com", configured: true,
            redirect_uri: status.calcom_webhook_url, connection: null })}>Setup</button>
        </div>
      </div>
      {help && (
        <div className="sg-modal-backdrop" onClick={() => setHelp(null)}>
          <div className="sg-modal" onClick={(event) => event.stopPropagation()}>
            <header><h3>Set up {help.label}</h3><button type="button" onClick={() => setHelp(null)}><X size={16} /></button></header>
            <CalendarHelp item={help} status={status} />
            <footer><span /><button type="button" className="button button-primary" onClick={() => setHelp(null)}>Got it</button></footer>
          </div>
        </div>
      )}
    </section>
  );
}

function CalendarHelp({ item, status }: { item: CalProvider; status: CalStatus }) {
  if (item.label === "Cal.com") {
    return (
      <ol className="ap-help">
        <li>Make a free account at cal.com and connect your Google, Zoho or Zoom calendar there.</li>
        <li>Copy your booking link (e.g. cal.com/you/15min) into the mission plan under <b>Meetings</b>.</li>
        <li>In Cal.com → Settings → Developer → Webhooks, add this URL:<code>{status.calcom_webhook_url}</code></li>
        <li>Make up a secret, put it in the webhook form, and put the same text in Railway → ringo-api → Variables as <code>CALCOM_WEBHOOK_SECRET</code>.</li>
      </ol>
    );
  }
  const steps: Record<string, React.ReactNode> = {
    google: (
      <>
        <li>Google Cloud console → project <b>RINGO SCRAPER</b> → APIs &amp; Services → Library → enable <b>Google Calendar API</b>.</li>
        <li>Credentials → your existing OAuth client → Authorized redirect URIs → add:<code>{item.redirect_uri}</code></li>
        <li>OAuth consent screen → Data access → add the scope <code>.../auth/calendar.events</code>. (Uses the same Google keys as Gmail.)</li>
      </>
    ),
    zoom: (
      <>
        <li>marketplace.zoom.us → Develop → Build App → <b>General App</b> (user-managed, free).</li>
        <li>Redirect URL and allow list:<code>{item.redirect_uri}</code></li>
        <li>Scopes: <code>meeting:write:meeting</code> and <code>user:read:user</code>.</li>
        <li>Put the Client ID and Secret in Railway as <code>ZOOM_OAUTH_CLIENT_ID</code> and <code>ZOOM_OAUTH_CLIENT_SECRET</code>.</li>
      </>
    ),
    zoho: (
      <>
        <li>api-console.zoho.com → Add Client → <b>Server-based Applications</b>.</li>
        <li>Authorized Redirect URI:<code>{item.redirect_uri}</code></li>
        <li>Put the Client ID and Secret in Railway as <code>ZOHO_OAUTH_CLIENT_ID</code> and <code>ZOHO_OAUTH_CLIENT_SECRET</code>.</li>
        <li>If Zoho&apos;s free plan blocks the API, use Cal.com with Zoho connected instead. It works the same.</li>
      </>
    ),
  };
  return (
    <ol className="ap-help">
      {!status.secret_ready && <li>Add <code>RINGO_SECRET_KEY</code> (any long random text) in Railway → ringo-api → Variables.</li>}
      {steps[item.provider]}
      <li>Redeploy happens by itself after saving variables; then press <b>Connect</b> again.</li>
    </ol>
  );
}

/* ================================================================== new mission / edit plan */

function NewMission({ status, editing, busy, onBack, onSaved, onNotice, onCalendarChange }: {
  status: ApStatus | null; editing: Draft | null; busy: string | null; onBack: () => void;
  onSaved: (mission: Mission, launched: boolean) => void; onNotice: (notice: Notice) => void; onCalendarChange: () => void;
}) {
  const editingId = editing?.id;
  const [goal, setGoal] = useState(editing?.goal_text || "");
  const [draft, setDraft] = useState<Draft | null>(editing);
  const [math, setMath] = useState<MathOut | null>(editing?.math || null);
  const [working, setWorking] = useState<string | null>(null);
  const isEdit = Boolean(editing);

  // Recalculate the funnel when the numbers change.
  const mathKey = draft ? JSON.stringify([draft.target_meetings, draft.deadline, draft.plan.daily_cap, draft.plan.steps.length]) : "";
  useEffect(() => {
    if (!draft) return;
    let alive = true;
    const timer = window.setTimeout(() => {
      ringoApi<MathOut>("/autopilot/math", { method: "POST", body: JSON.stringify({ plan: draft.plan,
        target_meetings: draft.target_meetings, deadline: draft.deadline }) })
        .then((data) => { if (alive) setMath(data); }).catch(() => undefined);
    }, 350);
    return () => { alive = false; window.clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mathKey]);

  async function planIt() {
    setWorking("plan");
    try {
      const data = await ringoApi<Draft>("/autopilot/plan", { method: "POST", body: JSON.stringify({ goal }) });
      setDraft(data);
      setMath(data.math || null);
    } catch (error) {
      onNotice({ kind: "bad", text: errText(error) });
    } finally {
      setWorking(null);
    }
  }

  async function save(launch: boolean) {
    if (!draft) return;
    setWorking(launch ? "launch" : "save");
    try {
      const body = JSON.stringify({ name: draft.name, goal_text: draft.goal_text || goal, target_meetings: draft.target_meetings,
        deadline: draft.deadline, plan: draft.plan, launch });
      const saved = editingId
        ? await ringoApi<Mission>(`/autopilot/missions/${editingId}`, { method: "PUT", body })
        : await ringoApi<Mission>("/autopilot/missions", { method: "POST", body });
      onSaved(saved, launch);
    } catch (error) {
      onNotice({ kind: "bad", text: errText(error) });
    } finally {
      setWorking(null);
    }
  }

  const setPlan = (patch: Partial<Plan>) => setDraft((current) => (current ? { ...current, plan: { ...current.plan, ...patch } } : current));
  const boxes = status?.mailboxes || [];
  const plan = draft?.plan;
  const connected = new Set((status?.calendars.providers || []).filter((p) => p.connection?.status === "active").map((p) => p.provider));
  const maxCap = plan ? boxes.filter((b) => plan.mailbox_ids.includes(b.id)).reduce((sum, b) => sum + b.daily_limit, 0) : 0;

  return (
    <div className="ap-new">
      <div className="ap-topline">
        <button type="button" className="ap-back" onClick={onBack}><ArrowLeft size={15} /> Autopilot</button>
        <span className="ap-faint">/ {isEdit ? "Edit plan" : "New mission"}</span>
      </div>

      {!isEdit && (
        <section className="ap-goal">
          <label htmlFor="ap-goal">What do you want?</label>
          <div className="ap-goal-box">
            <Sparkles size={18} />
            <textarea id="ap-goal" rows={2} value={goal} placeholder={EXAMPLES[0]} onChange={(event) => setGoal(event.target.value)}
              onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); if (goal.trim().length > 7) void planIt(); } }} />
            <button type="button" className="button button-primary" disabled={goal.trim().length < 8 || working === "plan"} onClick={planIt}>
              {working === "plan" ? <Loader2 className="spin" size={15} /> : <Bot size={15} />} {draft ? "Re-plan" : "Plan it"}
            </button>
          </div>
          {!draft && (
            <div className="ap-examples">
              {EXAMPLES.map((text) => <button key={text} type="button" onClick={() => setGoal(text)}>{text}</button>)}
            </div>
          )}
        </section>
      )}

      {draft && plan && (
        <div className="ap-plan-grid">
          <section className="ap-card ap-plan">
            <div className="ap-card-head">
              <h3><Target size={16} /> The plan</h3>
              <span className="ap-faint">Autopilot wrote this. Change anything.</span>
            </div>
            {(draft.warnings || []).map((text) => <div key={text} className="ap-warn"><CircleAlert size={14} /> {text}</div>)}

            <div className="ap-fields three">
              <Field label="Mission name"><input value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} /></Field>
              <Field label="Meetings wanted">
                <input type="number" min={1} max={200} value={draft.target_meetings}
                  onChange={(e) => setDraft({ ...draft, target_meetings: Math.max(1, Number(e.target.value) || 1) })} />
              </Field>
              <Field label="By"><input type="date" value={draft.deadline || ""} onChange={(e) => setDraft({ ...draft, deadline: e.target.value || null })} /></Field>
            </div>

            <PlanRow icon={<MapPin size={15} />} title="Who">
              <div className="ap-fields two">
                <Field label="Business type"><input value={plan.industry} onChange={(e) => setPlan({ industry: e.target.value })} /></Field>
                <Field label="Area"><input value={plan.location} onChange={(e) => setPlan({ location: e.target.value })} /></Field>
                <Field label="Cities (comma separated)">
                  <input value={plan.cities.join(", ")} onChange={(e) => setPlan({ cities: list(e.target.value) })} />
                </Field>
                <Field label="Search words"><input value={plan.keywords.join(", ")} onChange={(e) => setPlan({ keywords: list(e.target.value) })} /></Field>
              </div>
            </PlanRow>

            <PlanRow icon={<Target size={15} />} title="Talk to">
              <Field label="Job titles, best first"><input value={plan.titles.join(", ")} onChange={(e) => setPlan({ titles: list(e.target.value) })} /></Field>
            </PlanRow>

            <PlanRow icon={<Sparkles size={15} />} title="Offer">
              <div className="ap-fields two">
                <Field label="Client"><input value={plan.client_name || ""} placeholder="Your agency" onChange={(e) => setPlan({ client_name: e.target.value || null, client_id: null })} /></Field>
                <Field label="What you offer"><input value={plan.offer || ""} placeholder="e.g. more booked jobs from Google" onChange={(e) => setPlan({ offer: e.target.value || null })} /></Field>
              </div>
              <div className="ap-angles-edit">
                {plan.angles.map((angle, index) => (
                  <div key={angle.key} className="ap-angle-edit">
                    <span className={`ap-angle-tag a-${angle.key}`}>{angle.key}</span>
                    <input value={angle.name} aria-label={`Angle ${angle.key} name`}
                      onChange={(e) => setPlan({ angles: plan.angles.map((a, i) => (i === index ? { ...a, name: e.target.value } : a)) })} />
                    <textarea rows={2} value={angle.pitch} aria-label={`Angle ${angle.key} pitch`} className="wide"
                      onChange={(e) => setPlan({ angles: plan.angles.map((a, i) => (i === index ? { ...a, pitch: e.target.value } : a)) })} />
                  </div>
                ))}
                <small className="ap-faint">Each angle gets an equal share. Autopilot tells you which one wins and asks before shifting more sends to it.</small>
              </div>
            </PlanRow>

            <PlanRow icon={<Mail size={15} />} title="Send from">
              {boxes.length === 0 ? (
                <div className="ap-warn"><CircleAlert size={14} /> Connect a mailbox in Outreach first.</div>
              ) : (
                <div className="ap-boxes">
                  {boxes.map((box) => (
                    <label key={box.id} className={`ap-box-chip ${plan.mailbox_ids.includes(box.id) ? "on" : ""}`}>
                      <input type="checkbox" checked={plan.mailbox_ids.includes(box.id)}
                        onChange={(e) => setPlan({ mailbox_ids: e.target.checked ? [...plan.mailbox_ids, box.id] : plan.mailbox_ids.filter((id) => id !== box.id) })} />
                      {box.email} <small>{box.daily_limit}/day</small>
                    </label>
                  ))}
                </div>
              )}
              <div className="ap-fields three">
                <Field label={`Emails per day (max ${maxCap || "—"})`}>
                  <input type="number" min={1} max={maxCap || 1000} value={plan.daily_cap}
                    onChange={(e) => setPlan({ daily_cap: Math.max(1, Number(e.target.value) || 1) })} />
                </Field>
                <Field label="Send between (their time)">
                  <div className="ap-inline">
                    <input type="number" min={5} max={20} value={plan.send_window[0]} onChange={(e) => setPlan({ send_window: [Number(e.target.value), plan.send_window[1]] })} />
                    <span>–</span>
                    <input type="number" min={6} max={22} value={plan.send_window[1]} onChange={(e) => setPlan({ send_window: [plan.send_window[0], Number(e.target.value)] })} />
                  </div>
                </Field>
                <Field label="Their time zone"><input value={plan.prospect_tz} onChange={(e) => setPlan({ prospect_tz: e.target.value })} /></Field>
              </div>
            </PlanRow>

            <PlanRow icon={<Inbox size={15} />} title="Sequence">
              <div className="ap-steps">
                {plan.steps.map((step, index) => (
                  <div key={index} className="ap-step">
                    <b>Email {index + 1}</b>
                    {index === 0 ? <small>day 0</small> : (
                      <label>wait <input type="number" min={1} max={30} value={step.wait_days}
                        onChange={(e) => setPlan({ steps: plan.steps.map((s, i) => (i === index ? { ...s, wait_days: Number(e.target.value) || 1 } : s)) })} /> days</label>
                    )}
                    {plan.steps.length > 1 && index > 0 && (
                      <button type="button" className="ap-icon-btn" aria-label="Remove step"
                        onClick={() => setPlan({ steps: plan.steps.filter((_, i) => i !== index) })}><X size={12} /></button>
                    )}
                  </div>
                ))}
                {plan.steps.length < 4 && (
                  <button type="button" className="button button-secondary" onClick={() => setPlan({ steps: [...plan.steps, { wait_days: 5, goal: "Short, friendly follow-up." }] })}>
                    <Plus size={13} /> Step
                  </button>
                )}
              </div>
              <small className="ap-faint">Follow-ups stop the moment someone replies.</small>
            </PlanRow>

            <PlanRow icon={<CalendarCheck size={15} />} title="Meetings go to">
              <div className="ap-fields three">
                <Field label="Calendar">
                  <select value={plan.meetings.calendar} onChange={(e) => setPlan({ meetings: { ...plan.meetings, calendar: e.target.value as Meetings["calendar"] } })}>
                    <option value="google">Google Calendar{connected.has("google") ? "" : " (not connected)"}</option>
                    <option value="zoho">Zoho Calendar{connected.has("zoho") ? "" : " (not connected)"}</option>
                    <option value="none">None, just log it</option>
                  </select>
                </Field>
                <Field label="Video">
                  <select value={plan.meetings.video} onChange={(e) => setPlan({ meetings: { ...plan.meetings, video: e.target.value as Meetings["video"] } })}>
                    <option value="meet">Google Meet</option>
                    <option value="zoom">Zoom{connected.has("zoom") ? "" : " (not connected)"}</option>
                    <option value="none">No video link</option>
                  </select>
                </Field>
                <Field label="Length">
                  <select value={plan.meetings.duration} onChange={(e) => setPlan({ meetings: { ...plan.meetings, duration: Number(e.target.value) } })}>
                    <option value={15}>15 min</option><option value={30}>30 min</option><option value={45}>45 min</option>
                  </select>
                </Field>
              </div>
              <Field label="Booking link (optional, e.g. Cal.com)">
                <input value={plan.meetings.booking_url} placeholder="https://cal.com/you/15min"
                  onChange={(e) => setPlan({ meetings: { ...plan.meetings, booking_url: e.target.value } })} />
              </Field>
              {plan.meetings.video === "zoom" && plan.meetings.duration > 40 && (
                <div className="ap-warn"><CircleAlert size={14} /> Free Zoom ends meetings at 40 minutes.</div>
              )}
              <small className="ap-faint">Every meeting is logged in the CRM as a warm deal with a “Prep call” task.</small>
            </PlanRow>
          </section>

          <aside className="ap-plan-side">
            <section className="ap-card">
              <div className="ap-card-head"><h3>The math</h3>
                {math && <span className={`ap-pill ${math.realistic ? "s-running" : "s-paused"}`}><i />{math.realistic ? "Realistic" : "Tight"}</span>}
              </div>
              {math ? (
                <>
                  <div className="ap-funnel">
                    {[["Find", math.found], ["Qualify", math.qualified], ["Owners", math.owners], ["Email", math.contacts],
                      ["Replies", math.replies], ["Meetings", math.meetings]].map(([label, value], index) => (
                      <div key={label} className="ap-funnel-row">
                        <span>{label}</span>
                        <div><i style={{ width: `${Math.max(6, 100 - index * 16)}%` }} /></div>
                        <b>~{Number(value).toLocaleString()}</b>
                      </div>
                    ))}
                  </div>
                  <p className="ap-math-note">
                    At <b>{math.daily_cap}/day</b>, everyone is contacted in about <b>{math.send_days} sending days</b> (by {fmtDate(math.contacted_by)}),
                    {math.buffer_days >= 0 ? ` leaving ${math.buffer_days} days for replies and meetings.` : " which is after the deadline. Add mailboxes or move the date."}
                  </p>
                </>
              ) : <div className="ap-loading"><Loader2 className="spin" size={16} /></div>}
            </section>
            <section className="ap-card">
              <div className="ap-card-head"><h3><ShieldCheck size={16} /> Rules</h3></div>
              <ul className="ap-rules">
                <li><Check size={14} /> You approve every batch and every reply</li>
                <li><Check size={14} /> Stops when the goal is reached</li>
                <li><Check size={14} /> Pauses a mailbox above 3% bounces</li>
                <li><Check size={14} /> Skips CRM clients and do-not-contact list</li>
                <li><Check size={14} /> Changes to the plan are asked, never automatic</li>
                <li><Check size={14} /> Cost: $0</li>
              </ul>
            </section>
            <CalendarPanel status={status?.calendars || null} onChange={onCalendarChange} onNotice={onNotice} compact />
            <div className="ap-launch">
              <button type="button" className="button button-secondary" disabled={Boolean(working || busy)} onClick={() => save(false)}>
                {working === "save" ? <Loader2 className="spin" size={15} /> : null} Save {isEdit ? "changes" : "draft"}
              </button>
              {!isEdit && (
                <button type="button" className="button button-primary" disabled={Boolean(working || busy) || !plan.mailbox_ids.length} onClick={() => save(true)}>
                  {working === "launch" ? <Loader2 className="spin" size={15} /> : <Rocket size={15} />} Launch Autopilot
                </button>
              )}
            </div>
          </aside>
        </div>
      )}
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return <label className="ap-field"><span>{label}</span>{children}</label>;
}

function PlanRow({ icon, title, children }: { icon: React.ReactNode; title: string; children: React.ReactNode }) {
  return (
    <div className="ap-plan-row">
      <div className="ap-plan-label">{icon}<b>{title}</b></div>
      <div className="ap-plan-body">{children}</div>
    </div>
  );
}

/* ================================================================== mission header */

function MissionHead({ mission, busy, onBack, onAction, onEdit }: {
  mission: Mission; busy: string | null; onBack: () => void; onAction: (action: string) => void; onEdit: () => void;
}) {
  const working = mission.running_now || mission.busy;
  return (
    <div className="ap-mission-head">
      <div className="ap-topline">
        <button type="button" className="ap-back" onClick={onBack}><ArrowLeft size={15} /> Autopilot</button>
        <span className="ap-faint">/</span>
        <strong>{mission.name}</strong>
        {mission.plan.client_name && <span className="ap-faint">· {mission.plan.client_name}</span>}
        <StatusPill status={mission.status} />
        {mission.day && mission.status === "running" && <span className="ap-faint">day {mission.day}{mission.total_days ? ` of ${mission.total_days}` : ""}</span>}
        {working && <span className="ap-working"><Loader2 className="spin" size={13} /> {mission.busy || "working"}…</span>}
      </div>
      <div className="ap-row-gap">
        {mission.status === "draft" && (
          <button type="button" className="button button-primary" disabled={Boolean(busy)} onClick={() => onAction("launch")}><Rocket size={14} /> Launch</button>
        )}
        {mission.status === "running" && (
          <>
            <button type="button" className="button button-secondary" disabled={Boolean(busy || working)} onClick={() => onAction("run")}
              title="Find, check and write the next batch now"><RefreshCw size={14} /> Run now</button>
            <button type="button" className="button button-secondary" disabled={Boolean(busy)} onClick={() => onAction("pause")}><Pause size={14} /> Pause</button>
          </>
        )}
        {mission.status === "paused" && (
          <button type="button" className="button button-primary" disabled={Boolean(busy)} onClick={() => onAction("resume")}><Play size={14} /> Resume</button>
        )}
        {(mission.status === "running" || mission.status === "paused") && (
          <button type="button" className="ap-icon-btn" aria-label="Stop mission" title="Stop mission" disabled={Boolean(busy)} onClick={() => onAction("stop")}><Square size={14} /></button>
        )}
        {mission.status !== "done" && mission.status !== "stopped" && (
          <button type="button" className="button button-secondary" onClick={onEdit}><Pencil size={14} /> Edit plan</button>
        )}
      </div>
    </div>
  );
}

/* ================================================================== mission control */

function MissionControl({ mission, onReview, onDecide, onAngle, onOpenLead }: {
  mission: Mission; onReview: (tab: "batch" | "replies" | "decisions") => void;
  onDecide: (id: number, accept: boolean) => void; onAngle: (key: string, paused: boolean) => void;
  onOpenLead?: (leadId: number) => void;
}) {
  void onOpenLead;
  const stats = mission.stats;
  const [meetings, setMeetings] = useState<MeetingItem[]>([]);
  const [decisions, setDecisions] = useState<Decision[]>([]);
  useEffect(() => {
    let alive = true;
    Promise.all([
      ringoApi<MeetingItem[]>(`/autopilot/meetings?mission_id=${mission.id}`),
      mission.needs.decisions ? ringoApi<Approvals>(`/autopilot/missions/${mission.id}/approvals`).then((a) => a.decisions) : Promise.resolve([] as Decision[]),
    ]).then(([rows, decs]) => { if (!alive) return; setMeetings(rows); setDecisions(decs); }).catch(() => undefined);
    return () => { alive = false; };
  }, [mission]);

  if (!stats) return null;
  const pct = Math.min(100, (100 * mission.meetings_booked) / Math.max(1, mission.target_meetings));
  const maxDay = Math.max(1, ...stats.days.map((d) => d.sent));
  const maxRate = Math.max(1, ...stats.angles.map((a) => a.reply_rate || 0));
  const needs = mission.needs;
  const needCount = (needs.drafts ? 1 : 0) + (needs.replies ? 1 : 0) + needs.decisions;

  return (
    <div className="ap-control">
      <div className="ap-top-grid">
        <section className="ap-card ap-goal-card">
          <span className="ap-eyebrow">Goal</span>
          <div className="ap-ring" style={{ ["--p" as string]: `${pct}` }}>
            <div><b>{mission.meetings_booked}</b><small>/{mission.target_meetings}</small><span>meetings booked</span></div>
          </div>
          {stats.pace !== null && (
            <span className={`ap-pill ${stats.pace >= 0 ? "s-running" : "s-paused"}`}><i />
              {stats.pace >= 0 ? `Ahead of pace · +${stats.pace}` : `Behind pace · ${stats.pace}`}</span>
          )}
          <small className="ap-faint">{stats.forecast ? <>Forecast: goal hit around <b>{fmtDate(stats.forecast)}</b></> : mission.deadline ? `Deadline ${fmtDate(mission.deadline)}` : ""}</small>
        </section>

        <section className={`ap-card ap-needs ${needCount ? "hot" : ""}`}>
          <div className="ap-card-head"><h3>Needs you today {needCount > 0 && <span className="ap-count">{needCount}</span>}</h3></div>
          {needCount === 0 && <p className="ap-faint ap-calm"><Check size={15} /> Nothing waiting. Autopilot writes the next batch tomorrow morning.</p>}
          {needs.drafts > 0 && (
            <NeedRow icon={<Mail size={16} />} title={`${needs.batch_number ? `Batch #${needs.batch_number} · ` : ""}${needs.drafts} emails`}
              detail={`${needs.first_emails} first emails${needs.follow_ups ? ` · ${needs.follow_ups} follow-ups` : ""}`}
              action={<button type="button" className="button button-primary" onClick={() => onReview("batch")}>Review</button>} />
          )}
          {needs.replies > 0 && (
            <NeedRow icon={<Reply size={16} />} title={`${needs.replies} reply draft${needs.replies === 1 ? "" : "s"}`} detail="Answers ready, waiting for you"
              action={<button type="button" className="button button-secondary" onClick={() => onReview("replies")}>Review</button>} />
          )}
          {decisions.map((decision) => (
            <NeedRow key={decision.id} icon={<Lightbulb size={16} />} title={decision.title} detail={decision.detail || ""}
              action={decision.kind === "confirm_meeting" ? (
                <button type="button" className="button button-secondary" onClick={() => onReview("decisions")}>Check</button>
              ) : (
                <div className="ap-row-gap">
                  <button type="button" className="button button-primary" onClick={() => onDecide(decision.id, true)}>Yes</button>
                  <button type="button" className="button button-secondary" onClick={() => onDecide(decision.id, false)}>No</button>
                </div>
              )} />
          ))}
        </section>

      </div>

      <section className="ap-card ap-pipeline">
        <div className="ap-card-head">
          <h3>Pipeline <span className="ap-faint">live</span></h3>
          <div className="ap-row-gap">
            <span className="ap-chip">Reply rate <b className="good">{stats.reply_rate ?? "—"}{stats.reply_rate !== null ? "%" : ""}</b></span>
            <span className="ap-chip">Bounce <b className={(stats.bounce_rate || 0) > 3 ? "bad" : "good"}>{stats.bounce_rate ?? "—"}{stats.bounce_rate !== null ? "%" : ""}</b></span>
          </div>
        </div>
        <div className="ap-stages">
          {STAGES.map((stage) => (
            <div key={stage.key} className={`ap-stage ${stage.key === "meetings" ? "gold" : ""}`}>
              <b>{stats.funnel[stage.key].toLocaleString()}</b><small>{stage.label}</small>
            </div>
          ))}
        </div>
        <div className="ap-kpis">
          <div><span>Sent today</span><b>{stats.sent_today}<small> / {stats.daily_cap} cap</small></b></div>
          <div><span>Pipeline left</span><b>{stats.pipeline_days ?? "—"} days<small> {stats.pipeline_left} ready</small></b></div>
          <div><span>Spend</span><b className="good">$0.00</b></div>
        </div>
        <div className="ap-chart">
          <div className="ap-card-head"><span className="ap-eyebrow">Last {stats.days.length} days</span>
            <span className="ap-legend"><i className="t" />sent <i className="g" />replies</span></div>
          <div className="ap-bars">
            {stats.days.map((day) => (
              <div key={day.day} className="ap-bar" title={`${fmtDate(day.day)}: ${day.sent} sent, ${day.replies} replies`}>
                <div className="ap-bar-pair">
                  <i className="t" style={{ height: `${Math.max(2, (100 * day.sent) / maxDay)}%` }} />
                  <i className="g" style={{ height: `${Math.max(2, (100 * day.replies) / Math.max(1, maxDay / 6))}%` }} />
                </div>
                <small>{new Date(`${day.day}T12:00:00`).getDate()}</small>
              </div>
            ))}
          </div>
        </div>
      </section>

      <div className="ap-bottom-grid">
        <section className="ap-card ap-timeline">
          <div className="ap-card-head"><h3>What Autopilot did</h3><span className="ap-faint">latest first</span></div>
          {(mission.events || []).length === 0 && <p className="ap-faint">Nothing yet.</p>}
          <ol>
            {(mission.events || []).slice(0, 14).map((event) => {
              const Icon = EVENT_ICON[event.kind] || Bot;
              return (
                <li key={event.id} className={`k-${event.kind}`}>
                  <time>{event.created_at ? (new Date(event.created_at).toDateString() === new Date().toDateString() ? fmtTime(event.created_at) : fmtDate(event.created_at)) : ""}</time>
                  <span className="ap-tl-icon"><Icon size={13} /></span>
                  <div><b>{event.title}</b>{event.detail && <small>{event.detail}</small>}</div>
                </li>
              );
            })}
          </ol>
          {mission.learned && (
            <div className="ap-learned"><b><Lightbulb size={14} /> Learned</b><p>{mission.learned}</p></div>
          )}
        </section>

        <div className="ap-side-stack">
          <section className="ap-card">
            <div className="ap-card-head"><h3>Angles</h3><span className="ap-faint">reply rate · meetings</span></div>
            {stats.angles.map((angle) => {
              const best = stats.angles.every((a) => (a.reply_rate || 0) <= (angle.reply_rate || 0)) && (angle.sent >= 30);
              return (
                <div key={angle.key} className={`ap-angle ${angle.paused ? "paused" : ""}`}>
                  <span className={`ap-angle-tag a-${angle.key}`}>{angle.key}</span>
                  <div className="ap-angle-main">
                    <div className="ap-row-gap"><b>{angle.name}</b>
                      {best && <span className="ap-tag gold">winning</span>}
                      {angle.sent < 30 && <span className="ap-tag">testing</span>}
                      <small className="ap-faint">{Math.round(angle.weight * 100)}% of sends</small>
                    </div>
                    <div className="ap-meter"><i className={`a-${angle.key}`} style={{ width: `${(100 * (angle.reply_rate || 0)) / maxRate}%` }} /></div>
                  </div>
                  <b className="ap-num">{angle.reply_rate ?? "—"}{angle.reply_rate !== null ? "%" : ""}</b>
                  <span className="ap-num ap-faint">{angle.meetings} mtg</span>
                  <button type="button" className="ap-icon-btn" title={angle.paused ? "Use this angle again" : "Stop using this angle"}
                    onClick={() => onAngle(angle.key, !angle.paused)}>{angle.paused ? <Play size={12} /> : <Pause size={12} />}</button>
                </div>
              );
            })}
          </section>

          <section className="ap-card">
            <div className="ap-card-head"><h3>Mailboxes</h3>
              {stats.mailboxes.every((b) => b.status === "active" && (b.bounce_rate || 0) <= 3)
                ? <span className="ap-pill s-running"><i />all healthy</span>
                : <span className="ap-pill s-paused"><i />check</span>}
            </div>
            {stats.mailboxes.map((box) => (
              <div key={box.id} className="ap-box-row">
                <span>{box.email}</span>
                <small>{box.sent_today} / {box.daily_limit}</small>
                <b className={(box.bounce_rate || 0) > 3 ? "bad" : "good"}>{box.status !== "active" ? box.status : box.bounce_rate !== null && box.bounce_rate !== undefined ? `${box.bounce_rate}%` : "—"}</b>
              </div>
            ))}
          </section>

          <section className="ap-card">
            <div className="ap-card-head"><h3>Meetings</h3><span className="ap-faint">{meetings.length}</span></div>
            {meetings.length === 0 && <p className="ap-faint">None yet. They show up here when booked.</p>}
            {meetings.slice(0, 8).map((item) => (
              <div key={item.id} className={`ap-meeting s-${item.status}`}>
                <CalendarCheck size={15} />
                <div>
                  <b>{item.name || item.email}{item.company ? ` · ${item.company}` : ""}</b>
                  <small>{fmtWhen(item.start_at)} · {item.source === "calcom" ? "Cal.com" : item.calendar_provider || "logged"}{item.status !== "booked" ? ` · ${item.status}` : ""}</small>
                </div>
                {item.join_url && <a href={item.join_url} target="_blank" rel="noreferrer" className="ap-link"><Video size={13} /></a>}
                {item.status === "booked" && <MeetingMenu item={item} />}
              </div>
            ))}
          </section>
        </div>
      </div>
    </div>
  );
}

function MeetingMenu({ item }: { item: MeetingItem }) {
  const [state, setState] = useState(item.status);
  async function set(status: string) {
    try {
      await ringoApi(`/autopilot/meetings/${item.id}`, { method: "POST", body: JSON.stringify({ status }) });
      setState(status);
    } catch { /* shown on next load */ }
  }
  if (state !== "booked") return <small className="ap-faint">{state}</small>;
  return (
    <select className="ap-mini-select" aria-label="Meeting result" value="" onChange={(e) => e.target.value && set(e.target.value)}>
      <option value="">…</option><option value="done">Happened</option><option value="no_show">No-show</option><option value="cancelled">Cancelled</option>
    </select>
  );
}

function NeedRow({ icon, title, detail, action }: { icon: React.ReactNode; title: string; detail: string; action: React.ReactNode }) {
  return (
    <div className="ap-need">
      <span className="ap-need-icon">{icon}</span>
      <div><b>{title}</b><small>{detail}</small></div>
      {action}
    </div>
  );
}

/* ================================================================== approvals */

function ApprovalsView({ mission, tab, setTab, version, onChanged, onNotice, onOpenLead }: {
  mission: Mission; tab: "batch" | "replies" | "decisions"; setTab: (tab: "batch" | "replies" | "decisions") => void;
  version: number; onChanged: () => void; onNotice: (notice: Notice) => void; onOpenLead?: (leadId: number) => void;
}) {
  const [data, setData] = useState<Approvals | null>(null);
  const [picked, setPicked] = useState<number[]>([]);
  const [activeId, setActiveId] = useState<number | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    ringoApi<Approvals>(`/autopilot/missions/${mission.id}/approvals`).then((result) => {
      if (!alive) return;
      setData(result);
      setPicked(result.drafts.filter((d) => !d.risky).map((d) => d.id));
      setActiveId((current) => (current && result.drafts.some((d) => d.id === current) ? current : result.drafts[0]?.id ?? null));
    }).catch((error: unknown) => { if (alive) onNotice({ kind: "bad", text: errText(error) }); });
    return () => { alive = false; };
  }, [mission.id, version, onNotice]);

  async function act(label: string, task: () => Promise<unknown>, success: string) {
    setBusy(label);
    try {
      await task();
      onNotice({ kind: "good", text: success });
      onChanged();
    } catch (error) {
      onNotice({ kind: "bad", text: errText(error) });
    } finally {
      setBusy(null);
    }
  }

  if (!data) return <div className="ap-loading"><Loader2 className="spin" size={18} /> Loading…</div>;
  const active = data.drafts.find((d) => d.id === activeId) || null;
  const pendingReplies = data.replies.filter((r) => r.status === "pending" || r.status === "failed");
  const pendingDecisions = data.decisions.filter((d) => d.status === "pending");

  return (
    <div className="ap-approvals">
      <div className="ap-tabs">
        <button type="button" className={tab === "batch" ? "on" : ""} onClick={() => setTab("batch")}>
          {data.batch ? `Batch #${data.batch.number}` : "Emails"} <span>{data.drafts.length}</span></button>
        <button type="button" className={tab === "replies" ? "on" : ""} onClick={() => setTab("replies")}>Replies <span>{pendingReplies.length}</span></button>
        <button type="button" className={tab === "decisions" ? "on" : ""} onClick={() => setTab("decisions")}>Decisions <span>{pendingDecisions.length}</span></button>
        <small className="ap-faint">Sends {fmtWindow(data.send_window)} their time · next window {fmtWhen(data.next_window, data.prospect_tz)}</small>
      </div>

      {tab === "batch" && (data.drafts.length === 0 ? (
        <div className="ap-empty small"><Check size={22} /><h3>No emails waiting</h3><p>The next batch is written tomorrow morning, or press Run now.</p></div>
      ) : (
        <>
          <div className="ap-batch">
            <div className="ap-recipients">
              <label className="ap-check-all">
                <input type="checkbox" checked={picked.length === data.drafts.length}
                  onChange={(e) => setPicked(e.target.checked ? data.drafts.map((d) => d.id) : [])} />
                {picked.length} of {data.drafts.length} picked
              </label>
              {data.drafts.map((item) => (
                <div key={item.id} className={`ap-recipient ${item.id === activeId ? "active" : ""} ${item.risky ? "risky" : ""}`} onClick={() => setActiveId(item.id)}>
                  <input type="checkbox" checked={picked.includes(item.id)} onClick={(e) => e.stopPropagation()}
                    onChange={(e) => setPicked(e.target.checked ? [...picked, item.id] : picked.filter((id) => id !== item.id))} />
                  <div>
                    <b>{item.to_name || item.to_email}</b>
                    <small>{[item.to_title, item.company, item.city].filter(Boolean).join(" · ")}</small>
                  </div>
                  {item.step > 1 && <span className="ap-tag">F{item.step - 1}</span>}
                  {item.angle && <span className={`ap-angle-tag sm a-${item.angle}`}>{item.angle}</span>}
                  {item.risky && <span className="ap-tag bad">risky</span>}
                </div>
              ))}
            </div>
            {active && (
              <EmailPreview key={active.id} item={active} busy={busy}
                onSave={(subject, body) => act("save", () => ringoApi(`/outreach/messages/${active.id}`, { method: "PATCH", body: JSON.stringify({ subject, body }) }), "Saved.")}
                onSkip={() => act("skip", () => ringoApi(`/autopilot/missions/${mission.id}/reject`, { method: "POST", body: JSON.stringify({ ids: [active.id] }) }), "Skipped.")}
                onOpenLead={onOpenLead} />
            )}
          </div>
          <div className="ap-sticky">
            <span>
              <b>{picked.length}</b> emails · sent {fmtWindow(data.send_window)} their time from your mailboxes
              {data.drafts.some((d) => d.risky) && <span className="ap-faint"> · risky addresses are unticked</span>}
            </span>
            <div className="ap-row-gap">
              <button type="button" className="button button-secondary" disabled={Boolean(busy)}
                onClick={() => window.confirm("Skip the whole batch?") && act("reject", () => ringoApi(`/autopilot/missions/${mission.id}/reject`, { method: "POST", body: JSON.stringify({ ids: [] }) }), "Batch skipped.")}>
                Skip all
              </button>
              <button type="button" className="button button-primary" disabled={!picked.length || Boolean(busy)}
                onClick={() => act("approve", () => ringoApi(`/autopilot/missions/${mission.id}/approve`, { method: "POST", body: JSON.stringify({ ids: picked }) }),
                  `Approved ${picked.length} emails. They go out in the next send window.`)}>
                {busy === "approve" ? <Loader2 className="spin" size={15} /> : <Check size={15} />} Approve {picked.length} emails
              </button>
            </div>
          </div>
        </>
      ))}

      {tab === "replies" && (
        <div className="ap-replies">
          {pendingReplies.length === 0 && <div className="ap-empty small"><Inbox size={22} /><h3>No replies waiting</h3><p>Autopilot checks your inboxes every few minutes.</p></div>}
          {pendingReplies.map((reply) => (
            <ReplyCard key={reply.id} reply={reply} tz={mission.plan.prospect_tz} busy={busy} onOpenLead={onOpenLead}
              onSend={(subject, body) => act(`send-${reply.id}`, () => ringoApi(`/autopilot/replies/${reply.id}/send`, { method: "POST", body: JSON.stringify({ subject, body }) }), "Reply sent.")}
              onDismiss={() => act(`dismiss-${reply.id}`, () => ringoApi(`/autopilot/replies/${reply.id}/dismiss`, { method: "POST" }), "Dismissed.")}
              onBook={(start) => act(`book-${reply.id}`, () => ringoApi(`/autopilot/replies/${reply.id}/meeting`, { method: "POST", body: JSON.stringify({ start }) }), "Meeting booked and logged in the CRM.")} />
          ))}
          {data.replies.filter((r) => r.status === "info").length > 0 && (
            <details className="ap-info-replies">
              <summary>{data.replies.filter((r) => r.status === "info").length} handled automatically (out of office, unsubscribe, not interested)</summary>
              {data.replies.filter((r) => r.status === "info").map((r) => (
                <div key={r.id}><span className="ap-tag">{CATEGORY_LABEL[r.category] || r.category}</span> <b>{r.to_name || r.to_email}</b> <small className="ap-faint">{r.summary}</small></div>
              ))}
            </details>
          )}
        </div>
      )}

      {tab === "decisions" && (
        <div className="ap-decisions">
          {pendingDecisions.length === 0 && <div className="ap-empty small"><Lightbulb size={22} /><h3>No decisions waiting</h3><p>Autopilot asks here before changing anything.</p></div>}
          {pendingDecisions.map((decision) => (
            <DecisionCard key={decision.id} decision={decision} busy={busy}
              onDecide={(accept, start) => act(`dec-${decision.id}`, () => ringoApi(`/autopilot/decisions/${decision.id}`, { method: "POST", body: JSON.stringify({ accept, start }) }),
                accept ? (decision.kind === "confirm_meeting" ? "Meeting booked and logged in the CRM." : "Done.") : "Okay, no change.")} />
          ))}
        </div>
      )}
    </div>
  );
}

function EmailPreview({ item, busy, onSave, onSkip, onOpenLead }: {
  item: DraftEmail; busy: string | null; onSave: (subject: string, body: string) => void; onSkip: () => void;
  onOpenLead?: (leadId: number) => void;
}) {
  const [edit, setEdit] = useState(false);
  const [subject, setSubject] = useState(item.subject);
  const [body, setBody] = useState(item.body);
  return (
    <div className="ap-card ap-preview">
      <div className="ap-preview-head">
        <div>
          <b>{item.to_name || item.to_email}</b>
          <small>{item.to_email}{item.verification ? ` · ${item.verification}` : ""}</small>
        </div>
        <div className="ap-row-gap">
          {item.lead_id && onOpenLead && <button type="button" className="button button-secondary" onClick={() => onOpenLead(item.lead_id as number)}>Lead</button>}
          {edit ? (
            <button type="button" className="button button-primary" disabled={Boolean(busy)} onClick={() => { onSave(subject, body); setEdit(false); }}><Check size={14} /> Save</button>
          ) : (
            <button type="button" className="button button-secondary" onClick={() => setEdit(true)}><Pencil size={14} /> Edit</button>
          )}
          <button type="button" className="button button-secondary" disabled={Boolean(busy)} onClick={onSkip}><Ban size={14} /> Skip</button>
        </div>
      </div>
      {item.why.length > 0 && (
        <div className="ap-why"><span>Why {firstName(item.to_name)}</span>{item.why.map((chip) => <i key={chip}>{chip}</i>)}</div>
      )}
      {item.angle_name && <small className="ap-faint">Angle {item.angle} · {item.angle_name}{item.step > 1 ? ` · follow-up ${item.step - 1}` : ""}</small>}
      {edit ? (
        <>
          <input className="ap-subject-input" value={subject} onChange={(e) => setSubject(e.target.value)} />
          <textarea className="ap-body-input" rows={12} value={body} onChange={(e) => setBody(e.target.value)} />
        </>
      ) : (
        <>
          <div className="ap-subject">{item.subject}</div>
          <div className="ap-body">{item.body}</div>
        </>
      )}
    </div>
  );
}

function ReplyCard({ reply, tz, busy, onSend, onDismiss, onBook, onOpenLead }: {
  reply: ReplyItem; tz: string; busy: string | null; onSend: (subject: string, body: string) => void; onDismiss: () => void;
  onBook: (start: string) => void; onOpenLead?: (leadId: number) => void;
}) {
  const [subject, setSubject] = useState(reply.subject || "");
  const [body, setBody] = useState(reply.body || "");
  const [when, setWhen] = useState<string>(reply.proposed_time || reply.slots?.[0] || "");
  const times = useMemo(() => Array.from(new Set([reply.proposed_time, ...(reply.slots || [])].filter(Boolean) as string[])), [reply]);
  const positive = ["interested", "question", "meeting_time", "referral"].includes(reply.category);
  return (
    <article className={`ap-card ap-reply c-${reply.category}`}>
      <div className="ap-reply-head">
        <div>
          <span><b>{reply.to_name || reply.to_email}</b>{reply.company && <span className="ap-faint"> · {reply.company}</span>}</span>
          <small>{reply.summary}</small>
        </div>
        <span className={`ap-tag ${positive ? "good" : ""}`}>{CATEGORY_LABEL[reply.category] || reply.category}</span>
        {reply.lead_id && onOpenLead && <button type="button" className="ap-icon-btn" title="Open lead" onClick={() => onOpenLead(reply.lead_id as number)}><Target size={13} /></button>}
      </div>
      {reply.their_reply && <blockquote>{reply.their_reply}</blockquote>}
      {reply.error && <div className="ap-warn"><CircleAlert size={14} /> {reply.error}</div>}
      <div className="ap-reply-draft">
        <span className="ap-eyebrow">Autopilot&apos;s answer</span>
        <input value={subject} onChange={(e) => setSubject(e.target.value)} aria-label="Subject" />
        <textarea rows={9} value={body} onChange={(e) => setBody(e.target.value)} aria-label="Answer" />
      </div>
      {positive && times.length > 0 && (
        <div className="ap-slots">
          <span className="ap-eyebrow">{reply.proposed_time ? "They agreed to" : "Free times offered"}</span>
          <div className="ap-row-gap wrap">
            {times.map((time) => (
              <button key={time} type="button" className={`ap-slot ${when === time ? "on" : ""}`} onClick={() => setWhen(time)}>
                <Clock size={12} /> {fmtWhen(time, tz)}
              </button>
            ))}
          </div>
        </div>
      )}
      <div className="ap-reply-foot">
        <button type="button" className="button button-secondary" disabled={Boolean(busy)} onClick={onDismiss}><X size={14} /> Dismiss</button>
        {positive && when && (
          <button type="button" className="button button-secondary" disabled={Boolean(busy)}
            onClick={() => window.confirm(`Book a meeting with ${reply.to_name || reply.to_email} on ${fmtWhen(when, tz)}?`) && onBook(when)}>
            <CalendarCheck size={14} /> Book {fmtWhen(when, tz)}
          </button>
        )}
        <button type="button" className="button button-primary" disabled={Boolean(busy) || !body.trim()} onClick={() => onSend(subject, body)}>
          {busy === `send-${reply.id}` ? <Loader2 className="spin" size={14} /> : <Send size={14} />} Approve &amp; send
        </button>
      </div>
    </article>
  );
}

function DecisionCard({ decision, busy, onDecide }: {
  decision: Decision; busy: string | null; onDecide: (accept: boolean, start?: string) => void;
}) {
  const payload = decision.payload || {};
  const proposed = typeof payload.start === "string" ? payload.start : "";
  const [start, setStart] = useState(proposed ? proposed.slice(0, 16) : "");
  return (
    <article className="ap-card ap-decision">
      <span className="ap-need-icon">{decision.kind === "confirm_meeting" ? <CalendarCheck size={16} /> : <Lightbulb size={16} />}</span>
      <div className="ap-decision-copy">
        <b>{decision.title}</b>
        {decision.detail && <p>{decision.detail}</p>}
        {decision.kind === "confirm_meeting" && (
          <label className="ap-field inline"><span>Time</span>
            <input type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)} /></label>
        )}
      </div>
      <div className="ap-row-gap">
        <button type="button" className="button button-secondary" disabled={Boolean(busy)} onClick={() => onDecide(false)}>No</button>
        <button type="button" className="button button-primary" disabled={Boolean(busy)}
          onClick={() => onDecide(true, decision.kind === "confirm_meeting" && start && start !== proposed.slice(0, 16) ? new Date(start).toISOString() : undefined)}>
          Yes
        </button>
      </div>
    </article>
  );
}
