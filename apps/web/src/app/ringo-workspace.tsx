"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { DragEvent, FormEvent, KeyboardEvent as ReactKeyboardEvent } from "react";
import type { LucideIcon } from "lucide-react";
import {
  ArrowRight, Bot, CornerDownLeft, ExternalLink, Gauge, Globe2, LoaderCircle,
  MapPin, Search, Sparkles, Wand2, X,
} from "lucide-react";

/* ------------------------------------------------------------------ */
/* Shared types                                                         */
/* ------------------------------------------------------------------ */

export type OutreachStage = "new" | "contacted" | "replied" | "meeting" | "won" | "lost";

export const OUTREACH_STAGES: { id: OutreachStage; label: string; color: string; hint: string }[] = [
  { id: "new", label: "New", color: "#94a3b8", hint: "Not contacted yet" },
  { id: "contacted", label: "Contacted", color: "#f0c674", hint: "First email or call sent" },
  { id: "replied", label: "Replied", color: "#4fd1c5", hint: "They answered" },
  { id: "meeting", label: "Meeting booked", color: "#a78bfa", hint: "Call or demo scheduled" },
  { id: "won", label: "Won", color: "#5ee0a8", hint: "Became a client" },
  { id: "lost", label: "Lost", color: "#f47f8c", hint: "Not interested" },
];

export type PipelineLead = {
  id: number;
  company_name: string;
  city: string | null;
  region: string | null;
  score: number;
  website: string | null;
  decision_makers: { name?: string | null; title?: string | null }[];
  ai_industry_match?: boolean | null;
  ai_confidence?: number | null;
  outreach_stage?: string | null;
  outreach_note?: string | null;
};

export type AIUsageItem = {
  provider: string;
  label: string;
  configured: boolean;
  requests: number;
  daily_limit: number | null;
};

function initialsOf(value: string) {
  return value
    .split(/\s+/)
    .filter((word) => /[a-z0-9]/i.test(word))
    .slice(0, 2)
    .map((word) => word[0]?.toUpperCase() || "")
    .join("") || "R";
}

export function stageOf(lead: { outreach_stage?: string | null }): OutreachStage {
  const value = (lead.outreach_stage || "new") as OutreachStage;
  return OUTREACH_STAGES.some((stage) => stage.id === value) ? value : "new";
}

/* ------------------------------------------------------------------ */
/* Command palette (⌘K)                                                 */
/* ------------------------------------------------------------------ */

export type PaletteAction = {
  id: string;
  label: string;
  group: string;
  icon: LucideIcon;
  hint?: string;
  keywords?: string;
  disabled?: boolean;
  run: () => void;
};

export function CommandPalette(props: {
  open: boolean;
  onClose: () => void;
  actions: PaletteAction[];
  onAskAI: (prompt: string) => void;
  aiAvailable: boolean;
}) {
  // Mounting fresh each time it opens resets the query and cursor.
  return props.open ? <PaletteInner {...props} /> : null;
}

function PaletteInner({
  onClose,
  actions,
  onAskAI,
  aiAvailable,
}: {
  open: boolean;
  onClose: () => void;
  actions: PaletteAction[];
  onAskAI: (prompt: string) => void;
  aiAvailable: boolean;
}) {
  const [query, setQuery] = useState("");
  const [cursor, setCursor] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => inputRef.current?.focus(), 10);
    return () => window.clearTimeout(timer);
  }, []);

  const items = useMemo(() => {
    const term = query.trim().toLowerCase();
    const matched = actions.filter((action) => {
      if (!term) return true;
      return `${action.label} ${action.group} ${action.keywords || ""}`.toLowerCase().includes(term);
    });
    const list: PaletteAction[] = [];
    if (term.length >= 4) {
      list.push({
        id: "ask-ai",
        label: `Ask RINGO AI: “${query.trim()}”`,
        group: "AI",
        icon: Sparkles,
        hint: aiAvailable ? "Drafts a campaign from your words" : "Add a free AI key to use this",
        disabled: !aiAvailable,
        run: () => onAskAI(query.trim()),
      });
    }
    return [...list, ...matched].slice(0, 12);
  }, [actions, query, aiAvailable, onAskAI]);


  function choose(action: PaletteAction | undefined) {
    if (!action || action.disabled) return;
    onClose();
    action.run();
  }

  function onKeyDown(event: ReactKeyboardEvent<HTMLInputElement>) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setCursor((value) => Math.min(items.length - 1, value + 1));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setCursor((value) => Math.max(0, value - 1));
    } else if (event.key === "Enter") {
      event.preventDefault();
      choose(items[cursor]);
    } else if (event.key === "Escape") {
      onClose();
    }
  }

  let lastGroup = "";
  return (
    <div className="palette-layer" role="dialog" aria-modal="true" aria-label="Quick actions">
      <button className="palette-scrim" onClick={onClose} aria-label="Close quick actions" />
      <div className="palette">
        <div className="palette-search">
          <Search size={18} />
          <input
            ref={inputRef}
            value={query}
            onChange={(event) => { setQuery(event.target.value); setCursor(0); }}
            onKeyDown={onKeyDown}
            placeholder="Type a command, a campaign, or ask AI…"
            aria-label="Search quick actions"
          />
          <kbd>Esc</kbd>
        </div>
        <div className="palette-list" role="listbox">
          {items.length === 0 && <div className="palette-empty">No matching actions. Type at least 4 characters to ask RINGO AI.</div>}
          {items.map((action, index) => {
            const Icon = action.icon;
            const header = action.group !== lastGroup ? <div className="palette-group" key={`g-${action.group}`}>{action.group}</div> : null;
            lastGroup = action.group;
            return (
              <div key={action.id}>
                {header}
                <button
                  role="option"
                  aria-selected={index === cursor}
                  className={`palette-item ${index === cursor ? "active" : ""} ${action.id === "ask-ai" ? "ai" : ""}`}
                  disabled={action.disabled}
                  onMouseEnter={() => setCursor(index)}
                  onClick={() => choose(action)}
                >
                  <span className="palette-icon"><Icon size={16} /></span>
                  <span className="palette-label">{action.label}</span>
                  {action.hint && <small>{action.hint}</small>}
                  {index === cursor && <CornerDownLeft size={14} className="palette-enter" />}
                </button>
              </div>
            );
          })}
        </div>
        <div className="palette-foot"><span><kbd>↑</kbd><kbd>↓</kbd> navigate</span><span><kbd>Enter</kbd> run</span><span><kbd>⌘</kbd><kbd>K</kbd> toggle</span></div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Ask RINGO AI box                                                     */
/* ------------------------------------------------------------------ */

const AI_EXAMPLES = [
  "Roofing companies in Houston with slow websites",
  "Dentists in Phoenix without a website",
  "IT support firms in Austin with 10–50 staff",
];

export function AskAIBox({
  onAsk,
  busy,
  available,
  compact = false,
}: {
  onAsk: (prompt: string) => void;
  busy: boolean;
  available: boolean;
  compact?: boolean;
}) {
  const [prompt, setPrompt] = useState("");

  function submit(event: FormEvent) {
    event.preventDefault();
    if (prompt.trim().length >= 4 && !busy) onAsk(prompt.trim());
  }

  return (
    <form className={`ask-ai ${compact ? "compact" : ""}`} onSubmit={submit}>
      <div className="ask-ai-head">
        <span className="ask-ai-title"><Bot size={16} /> Ask RINGO AI</span>
        <span className={`ask-ai-status ${available ? "on" : ""}`}><i />{available ? "Free AI online" : "AI key not set"}</span>
      </div>
      <div className="ask-ai-input">
        <Wand2 size={17} />
        <input
          value={prompt}
          onChange={(event) => setPrompt(event.target.value)}
          placeholder="Describe the companies you want, e.g. roofers in Houston with slow websites"
          aria-label="Describe the companies you want to find"
          maxLength={400}
          disabled={busy}
        />
        <button type="submit" className="ask-ai-go" disabled={busy || prompt.trim().length < 4 || !available} aria-label="Draft campaign with AI">
          {busy ? <LoaderCircle size={16} className="spin" /> : <ArrowRight size={16} />}
        </button>
      </div>
      {!compact && (
        <div className="ask-ai-chips">
          {AI_EXAMPLES.map((example) => (
            <button type="button" key={example} onClick={() => setPrompt(example)} disabled={busy}>{example}</button>
          ))}
        </div>
      )}
      {!available && <p className="ask-ai-note">Add a free <b>GROQ_API_KEY</b> or <b>GEMINI_API_KEY</b> to the API on Railway to turn this on.</p>}
    </form>
  );
}

/* ------------------------------------------------------------------ */
/* AI usage meter                                                       */
/* ------------------------------------------------------------------ */

export function AIUsageMeter({ usage, available }: { usage: AIUsageItem[]; available: boolean }) {
  const colors = ["var(--a-teal)", "var(--a-violet)", "var(--a-gold)"];
  return (
    <div className="ai-meter">
      <strong><Bot size={15} /> Free AI usage</strong>
      {available ? (
        <p>Resets daily. RINGO switches provider automatically if one is busy.</p>
      ) : (
        <p>AI is off. Add a free Groq or Gemini key on Railway to switch it on.</p>
      )}
      {usage.map((item, index) => {
        const limit = item.daily_limit || 0;
        const pct = limit ? Math.min(100, (item.requests / limit) * 100) : 0;
        return (
          <div className={`ai-meter-row ${item.configured ? "" : "off"}`} key={item.provider}>
            <div><span>{item.label}</span><em>{item.configured ? `${item.requests.toLocaleString()}${limit ? ` / ${limit.toLocaleString()}` : ""}` : "No key"}</em></div>
            <div className="ai-meter-bar"><i style={{ width: `${pct}%`, background: colors[index % colors.length] }} /></div>
          </div>
        );
      })}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Outreach pipeline board                                              */
/* ------------------------------------------------------------------ */

function LeadCard({
  lead,
  color,
  moving,
  onOpen,
  onMove,
  compact,
}: {
  lead: PipelineLead;
  color: string;
  moving: boolean;
  onOpen: (id: number) => void;
  onMove?: (id: number, stage: OutreachStage) => void;
  compact?: boolean;
}) {
  const person = lead.decision_makers?.find((item) => item?.name);
  const fit = lead.ai_industry_match && typeof lead.ai_confidence === "number" ? Math.round(lead.ai_confidence * 100) : null;
  const place = [lead.city, lead.region].filter(Boolean).join(", ");

  function onDragStart(event: DragEvent<HTMLElement>) {
    event.dataTransfer.setData("text/ringo-lead", String(lead.id));
    event.dataTransfer.effectAllowed = "move";
  }

  return (
    <article className={`lead-card ${moving ? "moving" : ""}`} draggable={!!onMove} onDragStart={onDragStart}>
      <button className="lead-card-main" onClick={() => onOpen(lead.id)}>
        <span className="lead-card-logo">{initialsOf(lead.company_name)}</span>
        <span className="lead-card-copy">
          <b>{lead.company_name}</b>
          <small>{person ? `${person.name}${person.title ? ` · ${person.title}` : ""}` : place || "No contact yet"}</small>
        </span>
      </button>
      <div className="lead-card-foot">
        {fit !== null ? <span className="lead-card-fit"><Sparkles size={11} /> AI fit {fit}%</span> : <span className="lead-card-place">{place ? <><MapPin size={11} /> {place}</> : "—"}</span>}
        <span className="lead-card-score" style={{ ["--c" as string]: color }}><i style={{ width: `${Math.max(4, Math.min(100, lead.score))}%` }} /></span>
        <b>{lead.score}</b>
      </div>
      {!compact && onMove && (
        <label className="lead-card-stage">
          <span className="sr-only">Move {lead.company_name} to stage</span>
          <select value={stageOf(lead)} onChange={(event) => onMove(lead.id, event.target.value as OutreachStage)} disabled={moving}>
            {OUTREACH_STAGES.map((stage) => <option key={stage.id} value={stage.id}>{stage.label}</option>)}
          </select>
        </label>
      )}
      {moving && <LoaderCircle size={14} className="spin lead-card-spinner" />}
    </article>
  );
}

export function PipelineBoard({
  leads,
  onMove,
  onOpen,
  movingId,
  stages = OUTREACH_STAGES.map((stage) => stage.id),
  perColumn = 40,
  compact = false,
}: {
  leads: PipelineLead[];
  onMove?: (id: number, stage: OutreachStage) => void;
  onOpen: (id: number) => void;
  movingId: number | null;
  stages?: OutreachStage[];
  perColumn?: number;
  compact?: boolean;
}) {
  const [dragOver, setDragOver] = useState<OutreachStage | null>(null);
  const grouped = useMemo(() => {
    const map: Record<OutreachStage, PipelineLead[]> = { new: [], contacted: [], replied: [], meeting: [], won: [], lost: [] };
    leads.forEach((lead) => map[stageOf(lead)].push(lead));
    (Object.keys(map) as OutreachStage[]).forEach((key) => map[key].sort((a, b) => b.score - a.score));
    return map;
  }, [leads]);

  return (
    <div className={`pipeline-board cols-${stages.length} ${compact ? "compact" : ""}`}>
      {OUTREACH_STAGES.filter((stage) => stages.includes(stage.id)).map((stage) => {
        const items = grouped[stage.id];
        return (
          <section
            key={stage.id}
            className={`pipeline-col ${dragOver === stage.id ? "over" : ""}`}
            onDragOver={(event) => { if (onMove) { event.preventDefault(); setDragOver(stage.id); } }}
            onDragLeave={() => setDragOver((value) => (value === stage.id ? null : value))}
            onDrop={(event) => {
              event.preventDefault();
              setDragOver(null);
              const id = Number(event.dataTransfer.getData("text/ringo-lead"));
              if (id && onMove) onMove(id, stage.id);
            }}
            aria-label={`${stage.label}: ${items.length} leads`}
          >
            <header className="pipeline-col-head">
              <i style={{ background: stage.color }} />
              <span>{stage.label}</span>
              <em>{items.length}</em>
            </header>
            {items.length === 0 ? (
              <div className="pipeline-empty">{onMove ? "Drop leads here" : stage.hint}</div>
            ) : (
              items.slice(0, perColumn).map((lead) => (
                <LeadCard key={lead.id} lead={lead} color={stage.color} moving={movingId === lead.id} onOpen={onOpen} onMove={onMove} compact={compact} />
              ))
            )}
            {items.length > perColumn && <div className="pipeline-more">+{items.length - perColumn} more</div>}
          </section>
        );
      })}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Website audits                                                       */
/* ------------------------------------------------------------------ */

export type AuditLead = PipelineLead & {
  website_status: string;
  website_status_reason: string | null;
  website_evidence: Record<string, unknown>;
};

const AUDIT_GROUPS: { id: string; label: string; tone: string; statuses: string[]; pitch: string }[] = [
  { id: "broken", label: "Broken or unreachable", tone: "rose", statuses: ["broken_website", "listed_url_unavailable"], pitch: "Strong pitch: their site is losing customers right now." },
  { id: "none", label: "No website listed", tone: "gold", statuses: ["no_website_listed"], pitch: "Offer a fast, simple website to get found online." },
  { id: "weak", label: "Needs improvement", tone: "violet", statuses: ["needs_improvement"], pitch: "Lead with their PageSpeed score and quick wins." },
  { id: "pending", label: "Verification pending", tone: "slate", statuses: ["verification_pending"], pitch: "Run the checks again to confirm before reaching out." },
];

export function pageSpeedScore(evidence: Record<string, unknown>): number | null {
  const report = evidence?.external_verification as Record<string, unknown> | undefined;
  const providers = report?.providers as Record<string, unknown> | undefined;
  const pagespeed = providers?.pagespeed as Record<string, unknown> | undefined;
  const scores = pagespeed?.scores as Record<string, unknown> | undefined;
  const value = scores?.performance;
  return typeof value === "number" ? Math.round(value) : null;
}

export function WebsiteAudits({
  leads,
  onOpen,
}: {
  leads: AuditLead[];
  onOpen: (id: number) => void;
}) {
  const groups = AUDIT_GROUPS.map((group) => ({
    ...group,
    items: leads.filter((lead) => group.statuses.includes(lead.website_status)).sort((a, b) => b.score - a.score),
  }));
  const total = groups.reduce((sum, group) => sum + group.items.length, 0);

  if (total === 0) {
    return (
      <div className="audit-empty">
        <Globe2 size={26} />
        <h3>No website problems found yet</h3>
        <p>Run <b>Check websites</b> and <b>Analyze site quality</b> to find businesses with broken, missing or slow websites. They are your easiest sales.</p>
      </div>
    );
  }

  return (
    <div className="audit-groups">
      {groups.filter((group) => group.items.length > 0).map((group) => (
        <section className={`audit-group tone-${group.tone}`} key={group.id}>
          <header>
            <div><h3>{group.label}<em>{group.items.length}</em></h3><p>{group.pitch}</p></div>
          </header>
          <div className="audit-list">
            {group.items.slice(0, 60).map((lead) => {
              const speed = pageSpeedScore(lead.website_evidence || {});
              return (
                <button className="audit-row" key={lead.id} onClick={() => onOpen(lead.id)}>
                  <span className="lead-card-logo">{initialsOf(lead.company_name)}</span>
                  <span className="audit-copy">
                    <b>{lead.company_name}</b>
                    <small>{lead.website_status_reason || lead.website || "No website on record"}</small>
                  </span>
                  {speed !== null && (
                    <span className={`audit-speed ${speed < 50 ? "bad" : speed < 90 ? "mid" : "good"}`} title="Mobile PageSpeed performance score">
                      <Gauge size={13} /> {speed}
                    </span>
                  )}
                  {lead.website && (
                    <a className="audit-link" href={lead.website.startsWith("http") ? lead.website : `https://${lead.website}`} target="_blank" rel="noreferrer" onClick={(event) => event.stopPropagation()} aria-label={`Open ${lead.company_name} website`}>
                      <ExternalLink size={14} />
                    </a>
                  )}
                  <span className="audit-score">{lead.score}</span>
                </button>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Small AI draft banner shown in the campaign editor                   */
/* ------------------------------------------------------------------ */

export function AIDraftBanner({ prompt, model, onDismiss }: { prompt: string; model: string; onDismiss: () => void }) {
  return (
    <div className="ai-draft-banner" role="status">
      <Sparkles size={16} />
      <div>
        <b>Drafted by RINGO AI. Review it, then save.</b>
        <small>From “{prompt}”{model ? ` · ${model.replace(/^[a-z]+:/, "")}` : ""}</small>
      </div>
      <button type="button" onClick={onDismiss} aria-label="Dismiss AI draft note"><X size={15} /></button>
    </div>
  );
}
