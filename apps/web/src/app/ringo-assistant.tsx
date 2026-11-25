"use client";

import { Fragment, useEffect, useImperativeHandle, useRef, useState } from "react";
import type { LucideIcon } from "lucide-react";
import {
  ArrowUp, Bot, Building2, Check, CircleAlert, ExternalLink, FilePenLine, Globe2, Kanban, ListPlus, Loader2,
  MessageSquarePlus, Pause, Radar, Search, Sparkles, StickyNote, Target, Wand2, X, Zap,
} from "lucide-react";
import { ringoApi } from "./ringo-auth";
import { SignalCard, type SignalItem } from "./ringo-signals";

/* ------------------------------------------------------------------ types */

export type AssistantClientAction = {
  tool: "open_view" | "open_lead" | "export_csv";
  view?: string;
  campaign_id?: number;
  lead_id?: number;
};

export type AssistantActionResult = {
  id: string | null;
  ok: boolean;
  message: string;
  campaign_id?: number | null;
  created_campaign_id?: number;
  job_id?: number;
  open?: { view: string; campaign_id?: number };
};

export type AssistantHandle = { ask: (text: string) => void };

type ActionState = "pending" | "running" | "done" | "failed" | "skipped";
type ProposedAction = {
  id: string;
  tool: string;
  args: Record<string, unknown>;
  summary: string;
  state: ActionState;
  result?: string;
  open?: { view: string; campaign_id?: number };
};
type LeadRef = {
  id: number;
  campaign_id: number;
  company: string;
  city?: string;
  score?: number;
  stage?: string;
  campaign?: string;
  ai_fit?: number;
};
type Lookup = { tool: string; status: string; label: string };
type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  actions?: ProposedAction[];
  leads?: LeadRef[];
  signals?: SignalItem[];
  lookups?: Lookup[];
  model?: string;
  error?: boolean;
  at: number;
};
type ChatResponse = {
  reply: string;
  actions: Omit<ProposedAction, "state">[];
  client_actions: AssistantClientAction[];
  lookups: Lookup[];
  leads: LeadRef[];
  signals?: SignalItem[];
  model: string;
};

const STORAGE_KEY = "ringo-ai-chat-v1";
const AUTORUN_KEY = "ringo-ai-autorun";

const ACTION_ICONS: Record<string, LucideIcon> = {
  create_campaign: Target,
  update_campaign: FilePenLine,
  set_campaign_status: Pause,
  start_discovery: Zap,
  ai_analyze: Sparkles,
  website_check: Globe2,
  move_leads: Kanban,
  save_note: StickyNote,
  cancel_job: X,
  create_client: Building2,
  update_client: FilePenLine,
  add_signals_to_campaign: ListPlus,
  scan_campaign_signals: Radar,
};

function uid() {
  return Math.random().toString(36).slice(2, 10);
}

function loadMessages(): ChatMessage[] {
  if (typeof window === "undefined") return [];
  try {
    const parsed = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "[]");
    if (!Array.isArray(parsed)) return [];
    // A reload interrupts anything that was running.
    return (parsed as ChatMessage[]).slice(-60).map((message) => ({
      ...message,
      actions: message.actions?.map((action) => (action.state === "running" ? { ...action, state: "pending" as ActionState } : action)),
    }));
  } catch {
    return [];
  }
}

function initials(value: string) {
  return value.trim().split(/\s+/).slice(0, 2).map((part) => part[0] || "").join("").toUpperCase();
}

/* ------------------------------------------------------- tiny rich text */

function inline(text: string) {
  return text.split(/(\*\*[^*]+\*\*)/g).map((part, index) =>
    part.startsWith("**") && part.endsWith("**") && part.length > 4
      ? <strong key={index}>{part.slice(2, -2)}</strong>
      : <Fragment key={index}>{part}</Fragment>,
  );
}

function RichText({ text }: { text: string }) {
  const blocks: React.ReactNode[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  const flush = () => {
    if (!list) return;
    const items = list.items.map((item, index) => <li key={index}>{inline(item)}</li>);
    blocks.push(list.ordered ? <ol key={blocks.length}>{items}</ol> : <ul key={blocks.length}>{items}</ul>);
    list = null;
  };
  for (const raw of text.split("\n")) {
    const line = raw.trimEnd();
    const bullet = line.match(/^\s*[-*•]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (bullet || numbered) {
      const ordered = !!numbered;
      if (!list || list.ordered !== ordered) { flush(); list = { ordered, items: [] }; }
      list.items.push((bullet || numbered)![1]);
      continue;
    }
    flush();
    if (!line.trim()) continue;
    const heading = line.match(/^#{1,4}\s+(.*)$/);
    blocks.push(heading ? <h4 key={blocks.length}>{inline(heading[1])}</h4> : <p key={blocks.length}>{inline(line)}</p>);
  }
  flush();
  return <div className="ai-rich">{blocks}</div>;
}

/* -------------------------------------------------------------- wiring */

function toWire(messages: ChatMessage[]) {
  return messages.filter((message) => !message.error).slice(-20).map((message) => {
    let content = message.content;
    if (message.actions?.length) {
      const lines = message.actions.map((action, index) => {
        const status = action.state === "done" ? `done: ${action.result || "ok"}`
          : action.state === "failed" ? `failed: ${action.result || "error"}`
          : action.state === "skipped" ? "skipped by the user" : "not approved yet";
        return `${index + 1}) ${action.summary} -> ${status}`;
      });
      content += `\n[Proposed actions]\n${lines.join("\n")}`;
    }
    if (message.leads?.length) {
      content += `\n[Leads shown: ${message.leads.slice(0, 12).map((lead) => `${lead.company} (lead ${lead.id}, campaign ${lead.campaign_id})`).join("; ")}]`;
    }
    if (message.signals?.length) {
      content += `\n[Signals shown: ${message.signals.slice(0, 15).map((signal) => `${signal.company}: ${signal.signal_type} (signal ${signal.id})`).join("; ")}]`;
    }
    return { role: message.role, content: content.slice(0, 5500) };
  });
}

/* ----------------------------------------------------------- component */

export function RingoAssistant({
  ref,
  hidden,
  campaignId,
  campaignName,
  view,
  userName,
  aiAvailable,
  onClientAction,
  onChanged,
}: {
  ref?: React.Ref<AssistantHandle>;
  hidden: boolean;
  campaignId: number | null;
  campaignName?: string;
  view: string;
  userName?: string;
  aiAvailable: boolean;
  onClientAction: (action: AssistantClientAction) => void;
  onChanged: (results: AssistantActionResult[]) => void;
}) {
  const [messages, setMessages] = useState<ChatMessage[]>(loadMessages);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [scopeToCampaign, setScopeToCampaign] = useState(true);
  const [autoRun, setAutoRun] = useState(() => typeof window !== "undefined" && window.localStorage.getItem(AUTORUN_KEY) === "1");
  const [createdCampaignId, setCreatedCampaignId] = useState<number | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const messagesRef = useRef(messages);

  useEffect(() => {
    messagesRef.current = messages;
    try { window.localStorage.setItem(STORAGE_KEY, JSON.stringify(messages.slice(-60))); } catch { /* storage full */ }
    const node = scrollRef.current;
    if (node) node.scrollTo({ top: node.scrollHeight, behavior: "smooth" });
  }, [messages, busy]);

  useEffect(() => {
    if (!hidden) inputRef.current?.focus();
  }, [hidden]);

  function patchAction(messageId: string, actionId: string, patch: Partial<ProposedAction>) {
    setMessages((current) => current.map((message) => message.id !== messageId ? message : {
      ...message,
      actions: message.actions?.map((action) => (action.id === actionId ? { ...action, ...patch } : action)),
    }));
  }

  async function runActions(messageId: string, actions: ProposedAction[]) {
    if (!actions.length) return;
    actions.forEach((action) => patchAction(messageId, action.id, { state: "running" }));
    try {
      const response = await ringoApi<{ results: AssistantActionResult[]; created_campaign_id: number | null }>("/ai/assistant/execute", {
        method: "POST",
        body: JSON.stringify({
          actions: actions.map(({ id, tool, args }) => ({ id, tool, args })),
          created_campaign_id: createdCampaignId,
        }),
      });
      if (response.created_campaign_id) setCreatedCampaignId(response.created_campaign_id);
      for (const result of response.results) {
        if (!result.id) continue;
        const idSuffix = result.created_campaign_id ? ` (campaign id ${result.created_campaign_id})` : "";
        patchAction(messageId, result.id, {
          state: result.ok ? "done" : "failed",
          result: result.message + (result.ok ? idSuffix : ""),
          open: result.open,
        });
      }
      onChanged(response.results);
    } catch (error) {
      const message = error instanceof Error ? error.message : "The action failed.";
      actions.forEach((action) => patchAction(messageId, action.id, { state: "failed", result: message }));
    }
  }

  async function send(text: string) {
    const content = text.trim();
    if (!content || busy) return;
    const userMessage: ChatMessage = { id: uid(), role: "user", content, at: Date.now() };
    const next = [...messagesRef.current, userMessage];
    setMessages(next);
    setDraft("");
    setBusy(true);
    try {
      const response = await ringoApi<ChatResponse>("/ai/assistant/chat", {
        method: "POST",
        body: JSON.stringify({ messages: toWire(next), campaign_id: scopeToCampaign ? campaignId : null, view }),
      });
      const reply: ChatMessage = {
        id: uid(),
        role: "assistant",
        content: response.reply,
        actions: response.actions.map((action) => ({ ...action, state: "pending" as ActionState })),
        leads: response.leads,
        signals: response.signals || [],
        lookups: response.lookups,
        model: response.model,
        at: Date.now(),
      };
      setMessages((current) => [...current, reply]);
      response.client_actions.forEach(onClientAction);
      if (autoRun && reply.actions?.length) void runActions(reply.id, reply.actions);
    } catch (error) {
      setMessages((current) => [...current, {
        id: uid(), role: "assistant", error: true, at: Date.now(),
        content: error instanceof Error ? error.message : "RINGO AI couldn't answer right now.",
      }]);
    } finally {
      setBusy(false);
    }
  }

  useImperativeHandle(ref, () => ({ ask: (text: string) => void send(text) }));

  function newChat() {
    setMessages([]);
    setCreatedCampaignId(null);
    inputRef.current?.focus();
  }

  function toggleAutoRun() {
    setAutoRun((value) => {
      try { window.localStorage.setItem(AUTORUN_KEY, value ? "0" : "1"); } catch { /* ignore */ }
      return !value;
    });
  }

  const contextName = scopeToCampaign && campaignId ? campaignName : undefined;
  const suggestions: { icon: LucideIcon; title: string; prompt: string }[] = [
    { icon: Radar, title: "Signals for RINGO", prompt: "Find US companies that need RINGO right now: hiring SDRs, just funded or with a new sales leader" },
    { icon: Wand2, title: "Build a campaign", prompt: "Build a campaign for roofing companies in Houston, TX with weak websites and find 50 of them" },
    { icon: Building2, title: "Check a company", prompt: "Check gusto.com for buying signals: hiring, email setup, funding and news" },
    { icon: Search, title: "Find my best leads", prompt: contextName ? `Show my 10 best leads in ${contextName} that have a phone number` : "Show my 10 best leads that have a phone number" },
    { icon: Globe2, title: "Search the web", prompt: "Search the web: which B2B SaaS companies raised a Series A this month?" },
    { icon: Kanban, title: "Work the pipeline", prompt: "How is my outreach pipeline doing, and what should I do next?" },
  ];

  return (
    <section className="ai-panel" hidden={hidden} aria-label="RINGO AI assistant">
      <header className="assistant-head">
        <div className="assistant-title">
          <span className="assistant-orb"><Bot size={20} /></span>
          <div>
            <h1>RINGO AI</h1>
            <p>Ask anything, search the web, find buying signals or tell me what to build. I&apos;ll ask before changing anything.</p>
          </div>
        </div>
        <div className="assistant-tools">
          <span className={`assistant-status ${aiAvailable ? "on" : ""}`}><i />{aiAvailable ? "Free AI ready" : "AI key not set"}</span>
          <button
            className={`assistant-toggle ${autoRun ? "on" : ""}`}
            onClick={toggleAutoRun}
            role="switch"
            aria-checked={autoRun}
            title="When on, actions run immediately without asking for approval"
          >
            <span className="assistant-switch"><i /></span> Auto-approve
          </button>
          <button className="button button-secondary" onClick={newChat} disabled={busy}><MessageSquarePlus size={15} /> New chat</button>
        </div>
      </header>

      <div className="assistant-scroll" ref={scrollRef}>
        {messages.length === 0 ? (
          <div className="assistant-empty">
            <span className="assistant-orb big"><Sparkles size={30} /></span>
            <h2>How can I help{userName ? `, ${userName}` : ""}?</h2>
            <p>I can search the live internet, hunt buying signals for RINGO and your clients, look things up across your campaigns, build and update campaigns, start discovery, move leads through your pipeline and write outreach. Changes wait for your approval.</p>
            <div className="assistant-suggestions">
              {suggestions.map((item) => (
                <button key={item.title} onClick={() => void send(item.prompt)} disabled={!aiAvailable || busy}>
                  <item.icon size={17} />
                  <b>{item.title}</b>
                  <span>{item.prompt}</span>
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="assistant-thread">
            {messages.map((message) => {
              const pending = message.actions?.filter((action) => action.state === "pending") || [];
              return (
                <article key={message.id} className={`ai-msg ${message.role} ${message.error ? "error" : ""}`}>
                  {message.role === "assistant" && <span className="ai-avatar">{message.error ? <CircleAlert size={16} /> : <Sparkles size={15} />}</span>}
                  <div className="ai-body">
                    {!!message.lookups?.length && (
                      <div className="ai-lookups">
                        {message.lookups.map((lookup, index) => (
                          <span key={index} className={lookup.status === "error" ? "bad" : ""}><Search size={11} /> {lookup.label}</span>
                        ))}
                      </div>
                    )}
                    <div className="ai-bubble">{message.role === "assistant" ? <RichText text={message.content} /> : message.content}</div>

                    {!!message.leads?.length && (
                      <div className="ai-leads">
                        {message.leads.map((lead) => (
                          <button key={lead.id} onClick={() => onClientAction({ tool: "open_lead", lead_id: lead.id, campaign_id: lead.campaign_id })}>
                            <span className="ai-lead-logo">{initials(lead.company)}</span>
                            <span className="ai-lead-copy"><b>{lead.company}</b><small>{[lead.city, lead.campaign].filter(Boolean).join(" · ") || "Open lead"}</small></span>
                            {lead.score != null && <em>{lead.score}</em>}
                          </button>
                        ))}
                      </div>
                    )}

                    {!!message.signals?.length && (
                      <div className="ai-signals">
                        {message.signals.map((signal) => (
                          <SignalCard key={signal.id} signal={signal} compact />
                        ))}
                        <button className="ai-open" onClick={() => onClientAction({ tool: "open_view", view: "signals" })}>
                          Open Signals tab <ExternalLink size={12} />
                        </button>
                      </div>
                    )}

                    {!!message.actions?.length && (
                      <div className="ai-actions">
                        {message.actions.map((action) => {
                          const Icon = ACTION_ICONS[action.tool] || Zap;
                          return (
                            <div key={action.id} className={`ai-action ${action.state}`}>
                              <span className="ai-action-icon">
                                {action.state === "running" ? <Loader2 className="spin" size={15} /> : action.state === "done" ? <Check size={15} /> : action.state === "failed" ? <CircleAlert size={15} /> : <Icon size={15} />}
                              </span>
                              <div className="ai-action-copy">
                                <b>{action.summary}</b>
                                {action.result && <small>{action.result}</small>}
                                {action.state === "skipped" && <small>Skipped</small>}
                              </div>
                              {action.state === "pending" && (
                                <div className="ai-action-buttons">
                                  <button className="ai-skip" onClick={() => patchAction(message.id, action.id, { state: "skipped" })}>Skip</button>
                                  <button className="ai-approve" onClick={() => void runActions(message.id, [action])}><Check size={13} /> Approve</button>
                                </div>
                              )}
                              {action.state === "done" && action.open && (
                                <button className="ai-open" onClick={() => onClientAction({ tool: "open_view", view: action.open!.view, campaign_id: action.open!.campaign_id })}>
                                  Open <ExternalLink size={12} />
                                </button>
                              )}
                            </div>
                          );
                        })}
                        {pending.length > 1 && (
                          <div className="ai-actions-all">
                            <button className="ai-skip" onClick={() => pending.forEach((action) => patchAction(message.id, action.id, { state: "skipped" }))}>Skip all</button>
                            <button className="ai-approve" onClick={() => void runActions(message.id, pending)}><Check size={13} /> Approve all {pending.length}</button>
                          </div>
                        )}
                      </div>
                    )}
                    {message.model && <span className="ai-model">{message.model.replace(/^groq:|^gemini:/, "")}</span>}
                  </div>
                </article>
              );
            })}
            {busy && (
              <article className="ai-msg assistant">
                <span className="ai-avatar"><Sparkles size={15} /></span>
                <div className="ai-body"><div className="ai-bubble ai-typing"><i /><i /><i /><span>Thinking… (web searches can take up to a minute)</span></div></div>
              </article>
            )}
          </div>
        )}
      </div>

      <form className="assistant-composer" onSubmit={(event) => { event.preventDefault(); void send(draft); }}>
        <div className="assistant-context">
          {contextName ? (
            <span className="assistant-chip"><Target size={12} /> Working in {contextName}<button type="button" onClick={() => setScopeToCampaign(false)} aria-label="Stop using this campaign as context"><X size={12} /></button></span>
          ) : (
            <span className="assistant-chip muted">All campaigns{campaignId && !scopeToCampaign ? <button type="button" onClick={() => setScopeToCampaign(true)}>use {campaignName}</button> : null}</span>
          )}
          {autoRun && <span className="assistant-chip warn"><Zap size={12} /> Auto-approve is on</span>}
        </div>
        <div className="assistant-input">
          <textarea
            ref={inputRef}
            value={draft}
            rows={1}
            onChange={(event) => {
              setDraft(event.target.value);
              event.target.style.height = "auto";
              event.target.style.height = `${Math.min(event.target.scrollHeight, 180)}px`;
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                void send(draft);
              }
            }}
            placeholder={aiAvailable ? "Ask RINGO AI or give it a task…" : "Add a free GROQ_API_KEY or GEMINI_API_KEY on Railway to use RINGO AI"}
            disabled={!aiAvailable}
            aria-label="Message RINGO AI"
          />
          <button type="submit" className="assistant-send" disabled={!aiAvailable || busy || !draft.trim()} aria-label="Send">
            {busy ? <Loader2 className="spin" size={18} /> : <ArrowUp size={18} />}
          </button>
        </div>
        <p className="assistant-foot">RINGO AI uses free Groq/Gemini models and can make mistakes. It never deletes data, and it asks before making changes.</p>
      </form>
    </section>
  );
}
