"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import type { LucideIcon } from "lucide-react";
import {
  BadgeDollarSign, Bot, Briefcase, Building2, Check, Cpu, ExternalLink, Globe2, Handshake, KeyRound, ListPlus,
  Loader2, MailWarning, MessageCircleQuestion, Newspaper, Pencil, Plus, Radar, Rocket, Search, Sparkles, Star,
  Trash2, UserPlus, Wand2, X,
} from "lucide-react";
import { ringoApi } from "./ringo-auth";

/* ------------------------------------------------------------------ types */

export type SignalItem = {
  id: number;
  client_id: number | null;
  client?: string | null;
  campaign_id: number | null;
  lead_id: number | null;
  company: string;
  domain: string | null;
  location: string | null;
  signal_type: string;
  type_label: string;
  title: string;
  summary: string | null;
  why_relevant: string | null;
  url: string | null;
  source: string | null;
  published: string | null;
  strength: number;
  status: string;
  found_by?: string | null;
  created_at: string | null;
};

type ClientProfile = {
  id: number;
  name: string;
  website: string | null;
  offer: string | null;
  icp: string | null;
  signal_types: string[];
  keywords: string[];
  locations: string[];
  is_self: boolean;
  signals_total: number;
  signals_new: number;
};

type SignalType = { id: string; label: string; hint: string; hunt: boolean };
type Meta = { types: SignalType[]; hunt_types: string[]; web_search: { provider: string; has_key: boolean; fallbacks: string[] } };
type HuntResult = { client: string; results_read: number; found: number; new: number; duplicates: number; errors: string[]; queries: string[] };
type CheckResult = {
  company: string;
  domain: string | null;
  facts: { email_provider?: string | null; spf?: boolean | null; dmarc?: boolean | null; dmarc_policy?: string | null; tech?: string[]; open_jobs?: number | null; sales_jobs?: string[] };
  signals: SignalItem[];
  saved: SignalItem[];
};
type Draft = { id?: number; name: string; website: string; offer: string; icp: string; signal_types: string[]; keywords: string; locations: string; is_self?: boolean };

export const SIGNAL_ICONS: Record<string, LucideIcon> = {
  hiring: Briefcase,
  funding: BadgeDollarSign,
  expansion: Building2,
  leadership: UserPlus,
  launch: Rocket,
  contract: Handshake,
  intent: MessageCircleQuestion,
  email_setup: MailWarning,
  tech_stack: Cpu,
  news: Newspaper,
};

const STATUS_TABS = [
  { id: "new", label: "New" },
  { id: "saved", label: "Saved" },
  { id: "added", label: "In campaigns" },
  { id: "dismissed", label: "Dismissed" },
  { id: "all", label: "All" },
];

function errorText(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}

function niceDate(value: string | null | undefined) {
  if (!value) return "";
  const date = new Date(value.length === 10 ? `${value}T12:00:00` : value);
  if (Number.isNaN(date.getTime())) return value;
  const days = Math.round((Date.now() - date.getTime()) / 86_400_000);
  if (days <= 0) return "today";
  if (days === 1) return "yesterday";
  if (days < 30) return `${days} days ago`;
  return date.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

export function SignalCard({
  signal,
  selected,
  onSelect,
  onStatus,
  onAsk,
  compact,
}: {
  signal: SignalItem;
  selected?: boolean;
  onSelect?: (checked: boolean) => void;
  onStatus?: (status: string) => void;
  onAsk?: (prompt: string) => void;
  compact?: boolean;
}) {
  const Icon = SIGNAL_ICONS[signal.signal_type] || Radar;
  const when = signal.published ? niceDate(signal.published) : signal.created_at ? `found ${niceDate(signal.created_at)}` : "";
  return (
    <article className={`sg-card t-${signal.signal_type} ${selected ? "selected" : ""} ${compact ? "compact" : ""}`}>
      {onSelect && (
        <label className="sg-check" aria-label={`Select ${signal.company}`}>
          <input type="checkbox" checked={!!selected} onChange={(event) => onSelect(event.target.checked)} />
          <span><Check size={12} /></span>
        </label>
      )}
      <div className="sg-card-main">
        <div className="sg-card-top">
          <span className="sg-type"><Icon size={12} /> {signal.type_label}</span>
          <b className="sg-company">{signal.company}</b>
          {signal.domain && <a className="sg-domain" href={`https://${signal.domain}`} target="_blank" rel="noreferrer">{signal.domain}</a>}
          <span className="sg-strength" title="Signal strength (fresh, specific and well matched = high)">
            <span className="sg-bar"><i style={{ width: `${Math.max(8, Math.min(100, signal.strength))}%` }} /></span>
            <em>{signal.strength}</em>
          </span>
        </div>
        <p className="sg-title">{signal.title}</p>
        {!compact && signal.summary && signal.summary !== signal.title && <p className="sg-summary">{signal.summary}</p>}
        {signal.why_relevant && <p className="sg-why"><Sparkles size={12} /> {signal.why_relevant}</p>}
        <div className="sg-meta">
          {when && <span>{when}</span>}
          {signal.location && !/^(null|none|unknown|n\/a)$/i.test(signal.location.trim()) && <span>{signal.location}</span>}
          {signal.source && <span>{signal.source}</span>}
          {signal.url && <a href={signal.url} target="_blank" rel="noreferrer">Source <ExternalLink size={11} /></a>}
          {signal.status === "added" && <span className="sg-added"><Check size={11} /> In campaign</span>}
        </div>
      </div>
      {(onStatus || onAsk) && (
        <div className="sg-card-actions">
          {onAsk && (
            <button
              title="Ask RINGO AI to write outreach using this signal"
              onClick={() => onAsk(`Write a short, personal cold email to ${signal.company}${signal.domain ? ` (${signal.domain})` : ""} that opens with this signal: “${signal.title}”${signal.summary ? `. Context: ${signal.summary}` : ""}. Signal id ${signal.id}.`)}
            >
              <Wand2 size={14} />
            </button>
          )}
          {onStatus && signal.status !== "saved" && signal.status !== "added" && (
            <button title="Save" onClick={() => onStatus("saved")}><Star size={14} /></button>
          )}
          {onStatus && signal.status === "saved" && (
            <button title="Saved (click to move back to New)" className="on" onClick={() => onStatus("new")}><Star size={14} fill="currentColor" /></button>
          )}
          {onStatus && signal.status !== "dismissed" && signal.status !== "added" && (
            <button title="Dismiss" onClick={() => onStatus("dismissed")}><X size={14} /></button>
          )}
          {onStatus && signal.status === "dismissed" && (
            <button title="Restore" onClick={() => onStatus("new")}><Check size={14} /></button>
          )}
        </div>
      )}
    </article>
  );
}

/* ----------------------------------------------------------- component */

export function RingoSignals({
  campaigns,
  activeCampaignId,
  aiAvailable,
  onAskAI,
  onOpenCampaign,
  onChanged,
}: {
  campaigns: { id: number; name: string }[];
  activeCampaignId: number | null;
  aiAvailable: boolean;
  onAskAI: (prompt: string) => void;
  onOpenCampaign: (campaignId: number) => void;
  onChanged: () => void;
}) {
  const [meta, setMeta] = useState<Meta | null>(null);
  const [clients, setClients] = useState<ClientProfile[]>([]);
  const [clientId, setClientId] = useState<number | null>(null);
  const [signals, setSignals] = useState<SignalItem[]>([]);
  const [statusTab, setStatusTab] = useState("new");
  const [typeFilter, setTypeFilter] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [huntTypes, setHuntTypes] = useState<string[] | null>(null);
  const [huntLocation, setHuntLocation] = useState("");
  const [huntFocus, setHuntFocus] = useState("");
  const [huntDays, setHuntDays] = useState(30);
  const [hunting, setHunting] = useState(false);
  const [huntResult, setHuntResult] = useState<HuntResult | null>(null);

  const [checkInput, setCheckInput] = useState("");
  const [checking, setChecking] = useState(false);
  const [checkResult, setCheckResult] = useState<CheckResult | null>(null);

  const [selected, setSelected] = useState<number[]>([]);
  const [targetCampaign, setTargetCampaign] = useState<number | "">(activeCampaignId ?? "");
  const [adding, setAdding] = useState(false);

  const [draft, setDraft] = useState<Draft | null>(null);
  const [savingDraft, setSavingDraft] = useState(false);
  const [drafting, setDrafting] = useState(false);

  const client = clients.find((item) => item.id === clientId) || clients[0];
  const typeById = useMemo(() => Object.fromEntries((meta?.types || []).map((type) => [type.id, type])), [meta]);
  const huntable = meta?.hunt_types || ["hiring", "funding", "expansion", "leadership", "launch", "contract", "intent"];
  const activeHuntTypes = huntTypes ?? (client?.signal_types || []).filter((type) => huntable.includes(type));

  const loadClients = useCallback(async () => {
    const rows = await ringoApi<ClientProfile[]>("/signals/clients");
    setClients(rows);
    return rows;
  }, []);

  const loadSignals = useCallback(async (id: number | null | undefined, status: string) => {
    if (!id) return;
    const params = new URLSearchParams({ client_id: String(id), limit: "200" });
    if (status) params.set("status", status);
    setSignals(await ringoApi<SignalItem[]>(`/signals?${params.toString()}`));
  }, []);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const [metaRow, rows] = await Promise.all([ringoApi<Meta>("/signals/meta"), ringoApi<ClientProfile[]>("/signals/clients")]);
        if (!alive) return;
        setMeta(metaRow);
        setClients(rows);
        setClientId((current) => current ?? rows[0]?.id ?? null);
      } catch (err) {
        if (alive) setError(errorText(err, "Could not load signals."));
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => { alive = false; };
  }, []);

  useEffect(() => {
    if (!client?.id) return;
    let alive = true;
    const params = new URLSearchParams({ client_id: String(client.id), limit: "200", status: statusTab });
    ringoApi<SignalItem[]>(`/signals?${params.toString()}`)
      .then((rows) => { if (alive) setSignals(rows); })
      .catch((err) => { if (alive) setError(errorText(err, "Could not load signals.")); });
    return () => { alive = false; };
  }, [client?.id, statusTab]);

  function pickClient(id: number) {
    setClientId(id);
    setHuntTypes(null);
    setHuntResult(null);
    setCheckResult(null);
    setSelected([]);
    setTypeFilter("");
  }

  async function refresh() {
    await Promise.all([loadClients(), loadSignals(client?.id, statusTab)]);
  }

  async function hunt() {
    if (!client) return;
    setHunting(true);
    setError(null);
    setHuntResult(null);
    try {
      const result = await ringoApi<HuntResult>("/signals/hunt", {
        method: "POST",
        body: JSON.stringify({
          client_id: client.id,
          signal_types: activeHuntTypes,
          location: huntLocation || null,
          focus: huntFocus || null,
          days: huntDays,
          limit: 20,
        }),
      });
      setHuntResult(result);
      setStatusTab("new");
      await refresh();
    } catch (err) {
      setError(errorText(err, "The hunt failed."));
    } finally {
      setHunting(false);
    }
  }

  async function checkCompany() {
    const value = checkInput.trim();
    if (!value || !client) return;
    const looksLikeSite = /\.[a-z]{2,}(\/|$)/i.test(value) && !/\s/.test(value);
    setChecking(true);
    setError(null);
    setCheckResult(null);
    try {
      const result = await ringoApi<CheckResult>("/signals/check-company", {
        method: "POST",
        body: JSON.stringify({ company: looksLikeSite ? null : value, website: looksLikeSite ? value : null, client_id: client.id, save: true }),
      });
      setCheckResult(result);
      await refresh();
    } catch (err) {
      setError(errorText(err, "Company check failed."));
    } finally {
      setChecking(false);
    }
  }

  async function setStatus(signal: SignalItem, status: string) {
    try {
      await ringoApi(`/signals/${signal.id}`, { method: "PATCH", body: JSON.stringify({ status }) });
      setSignals((rows) => statusTab === "all" ? rows.map((row) => (row.id === signal.id ? { ...row, status } : row)) : rows.filter((row) => row.id !== signal.id || status === statusTab));
      setSelected((ids) => ids.filter((id) => id !== signal.id));
      void loadClients();
    } catch (err) {
      setError(errorText(err, "Could not update the signal."));
    }
  }

  async function addSelected() {
    if (!selected.length || !targetCampaign) return;
    setAdding(true);
    setError(null);
    try {
      const report = await ringoApi<{ added: number; linked: number; campaign_id: number }>("/signals/add-to-campaign", {
        method: "POST",
        body: JSON.stringify({ signal_ids: selected, campaign_id: targetCampaign }),
      });
      const name = campaigns.find((item) => item.id === targetCampaign)?.name || "the campaign";
      setNotice(`Added ${report.added} new lead(s) to ${name}${report.linked ? ` and linked ${report.linked} existing lead(s)` : ""}.`);
      setSelected([]);
      onChanged();
      await refresh();
    } catch (err) {
      setError(errorText(err, "Could not add the signals."));
    } finally {
      setAdding(false);
    }
  }

  function openEditor(target?: ClientProfile) {
    setDraft(target ? {
      id: target.id,
      name: target.name,
      website: target.website || "",
      offer: target.offer || "",
      icp: target.icp || "",
      signal_types: target.signal_types,
      keywords: target.keywords.join(", "),
      locations: target.locations.join(", "),
      is_self: target.is_self,
    } : { name: "", website: "", offer: "", icp: "", signal_types: ["hiring", "funding", "expansion"], keywords: "", locations: "" });
  }

  async function fillFromWebsite() {
    if (!draft?.website.trim()) return;
    setDrafting(true);
    setError(null);
    try {
      const data = await ringoApi<{ name: string; offer: string; icp: string; signal_types: string[]; keywords: string[]; locations: string[] }>("/signals/clients/draft", {
        method: "POST",
        body: JSON.stringify({ website: draft.website.trim() }),
      });
      setDraft((current) => current && {
        ...current,
        name: current.name || data.name,
        offer: data.offer || current.offer,
        icp: data.icp || current.icp,
        signal_types: data.signal_types.length ? data.signal_types : current.signal_types,
        keywords: data.keywords.join(", ") || current.keywords,
        locations: data.locations.join(", ") || current.locations,
      });
    } catch (err) {
      setError(errorText(err, "Couldn't read that website."));
    } finally {
      setDrafting(false);
    }
  }

  async function saveDraft() {
    if (!draft || !draft.name.trim()) return;
    setSavingDraft(true);
    setError(null);
    const body = JSON.stringify({
      name: draft.name,
      website: draft.website,
      offer: draft.offer,
      icp: draft.icp,
      signal_types: draft.signal_types,
      keywords: draft.keywords,
      locations: draft.locations,
    });
    try {
      const saved = await ringoApi<ClientProfile>(draft.id ? `/signals/clients/${draft.id}` : "/signals/clients", { method: draft.id ? "PUT" : "POST", body });
      await loadClients();
      pickClient(saved.id);
      setDraft(null);
    } catch (err) {
      setError(errorText(err, "Could not save the client."));
    } finally {
      setSavingDraft(false);
    }
  }

  async function deleteClient() {
    if (!draft?.id || draft.is_self) return;
    if (!window.confirm(`Delete ${draft.name} and its saved signals? Leads already added to campaigns stay.`)) return;
    try {
      await ringoApi(`/signals/clients/${draft.id}`, { method: "DELETE" });
      const rows = await loadClients();
      setDraft(null);
      if (rows[0]) pickClient(rows[0].id);
    } catch (err) {
      setError(errorText(err, "Could not delete the client."));
    }
  }

  const visible = signals.filter((signal) => !typeFilter || signal.signal_type === typeFilter);
  const typesInFeed = Array.from(new Set(signals.map((signal) => signal.signal_type)));
  const allSelected = visible.length > 0 && visible.every((signal) => selected.includes(signal.id));

  if (loading) {
    return <section className="sg-panel sg-loading"><Loader2 className="spin" size={22} /> Loading signals…</section>;
  }

  return (
    <section className="sg-panel" aria-label="Signals">
      <header className="sg-head">
        <div className="sg-head-title">
          <span className="sg-orb"><Radar size={20} /></span>
          <div>
            <h1>Signals</h1>
            <p>Companies with a reason to buy <b>right now</b>, found on the live web for RINGO and each of your clients.</p>
          </div>
        </div>
        <div className="sg-head-tools">
          <span className={`sg-web ${meta?.web_search.has_key ? "key" : ""}`} title={`Live web search: ${meta?.web_search.provider}. Backups: ${meta?.web_search.fallbacks.join(", ")}`}>
            <Globe2 size={13} /> Live web · {meta?.web_search.has_key ? "Tavily free key" : "Tavily keyless"}
          </span>
          <button className="button button-secondary" onClick={() => onAskAI(`Find fresh buying signals for ${client?.is_self ? "RINGO" : client?.name || "RINGO"} and tell me the best 5`)} disabled={!aiAvailable}>
            <Bot size={15} /> Ask RINGO AI
          </button>
        </div>
      </header>

      {error && <div className="sg-banner bad"><X size={14} /> {error}<button onClick={() => setError(null)} aria-label="Dismiss"><X size={13} /></button></div>}
      {notice && (
        <div className="sg-banner good">
          <Check size={14} /> {notice}
          {targetCampaign && <button className="sg-link" onClick={() => onOpenCampaign(Number(targetCampaign))}>Open campaign</button>}
          <button onClick={() => setNotice(null)} aria-label="Dismiss"><X size={13} /></button>
        </div>
      )}

      <div className="sg-layout">
        <aside className="sg-clients">
          <span className="sg-label">Hunting for</span>
          {clients.map((item) => (
            <button key={item.id} className={`sg-client ${item.id === client?.id ? "active" : ""}`} onClick={() => pickClient(item.id)}>
              <span className="sg-client-logo">{item.name.slice(0, 2).toUpperCase()}</span>
              <span className="sg-client-copy">
                <b>{item.name}</b>
                <small>{item.is_self ? "Your company" : (item.website || "Client").replace(/^https?:\/\//, "")}</small>
              </span>
              {item.signals_new > 0 && <em>{item.signals_new}</em>}
            </button>
          ))}
          <button className="sg-client add" onClick={() => openEditor()}>
            <span className="sg-client-logo"><Plus size={15} /></span>
            <span className="sg-client-copy"><b>Add a client</b><small>Hunt signals for their offer</small></span>
          </button>
        </aside>

        <div className="sg-main">
          {client && (
            <div className="sg-profile">
              <div className="sg-profile-copy">
                <div className="sg-profile-name">
                  <h2>{client.name}</h2>
                  {client.is_self && <span className="sg-pill">Your company</span>}
                  {client.website && <a href={client.website.startsWith("http") ? client.website : `https://${client.website}`} target="_blank" rel="noreferrer">{client.website.replace(/^https?:\/\//, "")} <ExternalLink size={11} /></a>}
                </div>
                {client.offer && <p><b>Sells:</b> {client.offer}</p>}
                {client.icp && <p><b>Ideal customer:</b> {client.icp}</p>}
              </div>
              <button className="button button-secondary" onClick={() => openEditor(client)}><Pencil size={14} /> Edit profile</button>
            </div>
          )}

          <div className="sg-tools">
            <div className="sg-tool">
              <div className="sg-tool-head"><Radar size={16} /><div><b>Find new signals on the web</b><small>Searches news, job boards and forums, then free AI picks the companies that match.</small></div></div>
              <div className="sg-chips">
                {huntable.map((type) => {
                  const Icon = SIGNAL_ICONS[type] || Radar;
                  const on = activeHuntTypes.includes(type);
                  return (
                    <button
                      key={type}
                      className={`sg-chip t-${type} ${on ? "on" : ""}`}
                      title={typeById[type]?.hint}
                      onClick={() => setHuntTypes(on ? activeHuntTypes.filter((item) => item !== type) : [...activeHuntTypes, type])}
                    >
                      <Icon size={12} /> {typeById[type]?.label || type}
                    </button>
                  );
                })}
              </div>
              <div className="sg-fields">
                <input value={huntLocation} onChange={(event) => setHuntLocation(event.target.value)} placeholder={client?.locations.join(", ") || "Location (e.g. Texas)"} aria-label="Location" />
                <input value={huntFocus} onChange={(event) => setHuntFocus(event.target.value)} placeholder="Focus (e.g. SaaS 20-200 employees)" aria-label="Focus" />
                <select value={huntDays} onChange={(event) => setHuntDays(Number(event.target.value))} aria-label="Look back">
                  <option value={7}>Last 7 days</option>
                  <option value={30}>Last 30 days</option>
                  <option value={90}>Last 90 days</option>
                </select>
              </div>
              <button className="button button-primary sg-go" onClick={() => void hunt()} disabled={hunting || !aiAvailable || !activeHuntTypes.length}>
                {hunting ? <><Loader2 className="spin" size={15} /> Searching the web… (up to a minute)</> : <><Search size={15} /> Find signals</>}
              </button>
              {!aiAvailable && <small className="sg-hint">Needs the free AI key (GROQ_API_KEY or GEMINI_API_KEY).</small>}
              {huntResult && (
                <div className="sg-result">
                  Read <b>{huntResult.results_read}</b> pages · <b>{huntResult.new}</b> new signal(s){huntResult.duplicates ? ` · ${huntResult.duplicates} already known` : ""}
                  {huntResult.errors.length > 0 && <small> · {huntResult.errors.length} search(es) were rate-limited{meta?.web_search.has_key ? "" : ". A free Tavily key makes this more reliable."}</small>}
                </div>
              )}
            </div>

            <div className="sg-tool">
              <div className="sg-tool-head"><Building2 size={16} /><div><b>Check one company</b><small>Open jobs, email setup (SPF/DMARC), tech stack, SEC funding filings and news.</small></div></div>
              <form className="sg-fields single" onSubmit={(event) => { event.preventDefault(); void checkCompany(); }}>
                <input value={checkInput} onChange={(event) => setCheckInput(event.target.value)} placeholder="Company name or website, e.g. gusto.com" aria-label="Company or website" />
                <button className="button button-secondary" disabled={checking || !checkInput.trim()}>
                  {checking ? <Loader2 className="spin" size={15} /> : <Search size={15} />} Check
                </button>
              </form>
              {checkResult && (
                <div className="sg-check-result">
                  <div className="sg-facts">
                    <b>{checkResult.company}</b>{checkResult.domain && <span>{checkResult.domain}</span>}
                    {checkResult.facts.email_provider && <span>Email: {checkResult.facts.email_provider}</span>}
                    {checkResult.facts.spf != null && <span className={checkResult.facts.spf ? "ok" : "bad"}>SPF {checkResult.facts.spf ? "✓" : "missing"}</span>}
                    {checkResult.facts.dmarc != null && <span className={checkResult.facts.dmarc ? "ok" : "bad"}>DMARC {checkResult.facts.dmarc ? (checkResult.facts.dmarc_policy || "✓") : "missing"}</span>}
                    {checkResult.facts.open_jobs != null && <span>{checkResult.facts.open_jobs} open job(s)</span>}
                  </div>
                  <small>{checkResult.signals.length ? `${checkResult.signals.length} signal(s) found and saved below.` : "No signals found for this company."}</small>
                </div>
              )}
            </div>
          </div>

          <div className="sg-feed-head">
            <div className="sg-tabs" role="tablist">
              {STATUS_TABS.map((tab) => (
                <button key={tab.id} role="tab" aria-selected={statusTab === tab.id} className={statusTab === tab.id ? "on" : ""} onClick={() => { setStatusTab(tab.id); setSelected([]); }}>
                  {tab.label}{tab.id === "new" && client?.signals_new ? <em>{client.signals_new}</em> : null}
                </button>
              ))}
            </div>
            <div className="sg-feed-tools">
              <select value={typeFilter} onChange={(event) => setTypeFilter(event.target.value)} aria-label="Signal type">
                <option value="">All types</option>
                {typesInFeed.map((type) => <option key={type} value={type}>{typeById[type]?.label || type}</option>)}
              </select>
              {visible.length > 0 && statusTab !== "added" && (
                <button className="sg-link" onClick={() => setSelected(allSelected ? [] : visible.filter((signal) => signal.status !== "added").map((signal) => signal.id))}>
                  {allSelected ? "Clear selection" : "Select all"}
                </button>
              )}
            </div>
          </div>

          {selected.length > 0 && (
            <div className="sg-bulk">
              <b>{selected.length} selected</b>
              <select value={targetCampaign} onChange={(event) => setTargetCampaign(event.target.value ? Number(event.target.value) : "")} aria-label="Campaign">
                <option value="">Choose a campaign…</option>
                {campaigns.map((campaign) => <option key={campaign.id} value={campaign.id}>{campaign.name}</option>)}
              </select>
              <button className="button button-primary" disabled={!targetCampaign || adding} onClick={() => void addSelected()}>
                {adding ? <Loader2 className="spin" size={14} /> : <ListPlus size={14} />} Add as leads
              </button>
              <button className="sg-link" onClick={() => setSelected([])}>Cancel</button>
            </div>
          )}

          {visible.length === 0 ? (
            <div className="sg-empty">
              <span className="sg-orb big"><Radar size={28} /></span>
              <h3>{statusTab === "new" ? "No new signals yet" : "Nothing here"}</h3>
              <p>{statusTab === "new" ? `Click “Find signals” to search the live web for companies that need ${client?.is_self ? "RINGO" : client?.name || "this client"} right now, or ask RINGO AI in plain words.` : "Signals you save, dismiss or add to campaigns show up in these tabs."}</p>
            </div>
          ) : (
            <div className="sg-feed">
              {visible.map((signal) => (
                <SignalCard
                  key={signal.id}
                  signal={signal}
                  selected={selected.includes(signal.id)}
                  onSelect={signal.status === "added" ? undefined : (checked) => setSelected((ids) => checked ? [...ids, signal.id] : ids.filter((id) => id !== signal.id))}
                  onStatus={(status) => void setStatus(signal, status)}
                  onAsk={aiAvailable ? onAskAI : undefined}
                />
              ))}
            </div>
          )}
          {!meta?.web_search.has_key && (
            <p className="sg-tip"><KeyRound size={12} /> Tip: searches work without a key. For more reliable hunting, create a free Tavily key (1,000 searches/month, no card) and add it on Railway as <code>TAVILY_API_KEY</code>.</p>
          )}
        </div>
      </div>

      {draft && (
        <div className="sg-modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) setDraft(null); }}>
          <div className="sg-modal" role="dialog" aria-modal="true" aria-label={draft.id ? "Edit client" : "Add client"}>
            <header>
              <h3>{draft.id ? `Edit ${draft.is_self ? "your company" : "client"}` : "Add a client"}</h3>
              <button onClick={() => setDraft(null)} aria-label="Close"><X size={16} /></button>
            </header>
            <label className="sg-field">
              <span>Website</span>
              <div className="sg-row">
                <input value={draft.website} onChange={(event) => setDraft({ ...draft, website: event.target.value })} placeholder="https://client.com" />
                <button className="button button-ai" type="button" onClick={() => void fillFromWebsite()} disabled={drafting || !draft.website.trim() || !aiAvailable}>
                  {drafting ? <Loader2 className="spin" size={14} /> : <Sparkles size={14} />} Fill with AI
                </button>
              </div>
            </label>
            <label className="sg-field"><span>Name</span><input value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} placeholder="Client name" /></label>
            <label className="sg-field"><span>What they sell</span><textarea rows={2} value={draft.offer} onChange={(event) => setDraft({ ...draft, offer: event.target.value })} placeholder="e.g. Managed IT and cybersecurity for clinics" /></label>
            <label className="sg-field"><span>Ideal customer</span><textarea rows={2} value={draft.icp} onChange={(event) => setDraft({ ...draft, icp: event.target.value })} placeholder="e.g. Dental and medical clinics with 5-50 staff in Texas" /></label>
            <div className="sg-field">
              <span>Signals that matter</span>
              <div className="sg-chips">
                {(meta?.types || []).map((type) => {
                  const Icon = SIGNAL_ICONS[type.id] || Radar;
                  const on = draft.signal_types.includes(type.id);
                  return (
                    <button type="button" key={type.id} title={type.hint} className={`sg-chip t-${type.id} ${on ? "on" : ""}`}
                      onClick={() => setDraft({ ...draft, signal_types: on ? draft.signal_types.filter((item) => item !== type.id) : [...draft.signal_types, type.id] })}>
                      <Icon size={12} /> {type.label}
                    </button>
                  );
                })}
              </div>
            </div>
            <div className="sg-row two">
              <label className="sg-field"><span>Target keywords</span><input value={draft.keywords} onChange={(event) => setDraft({ ...draft, keywords: event.target.value })} placeholder="dental clinic, medical practice" /></label>
              <label className="sg-field"><span>Locations</span><input value={draft.locations} onChange={(event) => setDraft({ ...draft, locations: event.target.value })} placeholder="Texas, United States" /></label>
            </div>
            <footer>
              {draft.id && !draft.is_self ? <button className="button button-danger" onClick={() => void deleteClient()}><Trash2 size={14} /> Delete</button> : <span />}
              <div>
                <button className="button button-secondary" onClick={() => setDraft(null)}>Cancel</button>
                <button className="button button-primary" onClick={() => void saveDraft()} disabled={savingDraft || !draft.name.trim()}>
                  {savingDraft ? <Loader2 className="spin" size={14} /> : <Check size={14} />} Save
                </button>
              </div>
            </footer>
          </div>
        </div>
      )}
    </section>
  );
}
