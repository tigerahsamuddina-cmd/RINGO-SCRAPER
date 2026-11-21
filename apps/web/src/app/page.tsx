"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Activity, ArrowDownToLine, ArrowUpRight, BarChart3, Bell, Building2,
  CheckCircle2, ChevronDown, CircleHelp, Clock3, Database, Filter,
  Globe2, LayoutDashboard, ListFilter, LoaderCircle, Mail, MapPin, Phone, Plus,
  RadioTower, Search, Settings2, ShieldCheck, Sparkles, Target, Users,
  XCircle, Zap,
} from "lucide-react";

type Campaign = {
  id: number; name: string; industry: string; location: string; status: string;
};
type Lead = {
  id: number; company_name: string; website: string | null; industry: string | null;
  address: string | null; city: string | null; region: string | null; country: string | null;
  phones: string[]; emails: string[]; score: number; status: string; source_names: string[];
  linkedin_url: string | null; decision_makers: { name?: string; title?: string }[];
};
type Job = {
  id: number; status: string; discovered_count: number; inserted_count: number;
  updated_count: number; providers_used: string[]; provider_logs: { provider: string; status: string; found?: number; message?: string }[];
  error_message: string | null; created_at: string;
};
type Summary = {
  campaigns: number; leads: number; qualified: number; needs_review: number;
  with_email: number; with_phone: number; recent_jobs: Job[];
};

const API = process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000";

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API}/api${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    cache: "no-store",
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail || `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

function StatCard({ label, value, detail, icon: Icon, tone = "green" }: {
  label: string; value: string | number; detail: string; icon: typeof Target; tone?: string;
}) {
  return (
    <div className="stat-card">
      <div className={`stat-icon ${tone}`}><Icon size={18} /></div>
      <div className="stat-label">{label}</div>
      <div className="stat-value">{value}</div>
      <div className="stat-detail">{detail}</div>
    </div>
  );
}

function Pill({ children, tone = "neutral" }: { children: React.ReactNode; tone?: string }) {
  return <span className={`pill ${tone}`}>{children}</span>;
}

export default function DashboardPage() {
  const [health, setHealth] = useState<"checking" | "online" | "offline">("checking");
  const [error, setError] = useState("");
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [activeId, setActiveId] = useState<number | null>(null);
  const [leads, setLeads] = useState<Lead[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [summary, setSummary] = useState<Summary>({ campaigns: 0, leads: 0, qualified: 0, needs_review: 0, with_email: 0, with_phone: 0, recent_jobs: [] });
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [showCreate, setShowCreate] = useState(false);
  const [saving, setSaving] = useState(false);
  const [running, setRunning] = useState(false);
  const [searchLocations, setSearchLocations] = useState("");
  const [campaignForm, setCampaignForm] = useState({ name: "", industry: "HVAC", location: "Houston, TX, USA", description: "" });

  const refreshOverview = useCallback(async () => {
    try {
      const [healthData, campaignData, summaryData] = await Promise.all([
        api<{ status: string }>("/health"), api<Campaign[]>("/campaigns"), api<Summary>("/dashboard/summary"),
      ]);
      setHealth(healthData.status === "ok" ? "online" : "offline");
      setCampaigns(campaignData);
      setSummary(summaryData);
      setError("");
      setActiveId((current) => current ?? campaignData[0]?.id ?? null);
    } catch (err) {
      setHealth("offline");
      setError(err instanceof Error ? err.message : "Could not connect to the local API.");
    }
  }, []);

  const refreshCampaign = useCallback(async (id: number) => {
    try {
      const [leadData, jobData] = await Promise.all([
        api<Lead[]>(`/campaigns/${id}/leads?limit=150`), api<Job[]>(`/campaigns/${id}/jobs`),
      ]);
      setLeads(leadData);
      setJobs(jobData);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load this campaign.");
    }
  }, []);

  useEffect(() => { void refreshOverview(); }, [refreshOverview]);
  useEffect(() => { if (activeId !== null) void refreshCampaign(activeId); else setLeads([]); }, [activeId, refreshCampaign]);
  useEffect(() => {
    const timer = window.setInterval(() => {
      void refreshOverview();
      if (activeId !== null) void refreshCampaign(activeId);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [activeId, refreshOverview, refreshCampaign]);

  const activeCampaign = campaigns.find((campaign) => campaign.id === activeId) || null;
  const activeJob = jobs.find((job) => job.status === "running" || job.status === "queued") || null;
  const filteredLeads = useMemo(() => leads.filter((lead) => {
    const matchesSearch = `${lead.company_name} ${lead.city || ""} ${lead.industry || ""}`.toLowerCase().includes(search.toLowerCase());
    const matchesStatus = statusFilter === "all" || lead.status === statusFilter;
    return matchesSearch && matchesStatus;
  }), [leads, search, statusFilter]);

  async function createCampaign(event: React.FormEvent) {
    event.preventDefault();
    setSaving(true); setError("");
    try {
      const created = await api<Campaign>("/campaigns", { method: "POST", body: JSON.stringify(campaignForm) });
      await refreshOverview();
      setActiveId(created.id); setShowCreate(false);
      setCampaignForm({ name: "", industry: "HVAC", location: "Houston, TX, USA", description: "" });
    } catch (err) { setError(err instanceof Error ? err.message : "Could not create campaign."); }
    finally { setSaving(false); }
  }

  async function runDiscovery() {
    if (!activeId) return;
    setRunning(true); setError("");
    try {
      const locations = searchLocations
        .split(/\\r?\\n/)
        .map((value) => value.trim())
        .filter(Boolean);

      if (locations.length > 10) {
        throw new Error("Maximum 10 locations per discovery run.");
      }

      await api<Job>(`/campaigns/${activeId}/runs`, {
        method: "POST",
        body: JSON.stringify({ limit: 50, locations }),
      });
      await refreshCampaign(activeId); await refreshOverview();
    } catch (err) { setError(err instanceof Error ? err.message : "Could not start discovery."); }
    finally { setRunning(false); }
  }

  return (
    <main className="app-shell">
      <aside className="sidebar">
        <div className="brand-lockup"><div className="brand-mark">R</div><div><div className="brand-name">RINGO</div><div className="brand-product">LEAD INTELLIGENCE</div></div></div>
        <div className="workspace-label">WORKSPACE</div>
        <button className="nav-link active"><LayoutDashboard size={17} /> Overview</button>
        <button className="nav-link" onClick={() => setShowCreate(true)}><Target size={17} /> Campaigns <span className="nav-count">{campaigns.length}</span></button>
        <button className="nav-link" onClick={() => setStatusFilter("qualified")}><Users size={17} /> Qualified leads</button>
        <button className="nav-link" onClick={() => setStatusFilter("needs_review")}><ListFilter size={17} /> Review queue</button>
        <div className="sidebar-divider" />
        <div className="workspace-label">MANAGE</div>
        <button className="nav-link"><RadioTower size={17} /> Data providers</button>
        <button className="nav-link"><BarChart3 size={17} /> Reports</button>
        <button className="nav-link"><Settings2 size={17} /> Settings</button>
        <div className="sidebar-bottom">
          <div className="plan-card"><div className="plan-icon"><Sparkles size={16} /></div><div className="plan-title">Built for better prospecting</div><div className="plan-copy">One workspace for discovery, enrichment and qualification.</div></div>
          <div className="profile-row"><div className="avatar">R</div><div className="profile-copy"><strong>RINGO Agency</strong><span>Local workspace</span></div><ChevronDown size={15} className="muted-icon" /></div>
        </div>
      </aside>

      <section className="main-area">
        <header className="topbar"><div className="breadcrumb">Workspace <span>/</span> <strong>Overview</strong></div><div className="topbar-actions"><div className={`connection-state ${health}`}><span className="status-dot" /> API {health === "online" ? "Connected" : health === "checking" ? "Checking" : "Offline"}</div><button className="icon-button" aria-label="Help"><CircleHelp size={18} /></button><button className="icon-button" aria-label="Notifications"><Bell size={18} /></button><div className="top-avatar">RA</div></div></header>
        <div className="page-content">
          <div className="page-heading"><div><div className="eyebrow">INTELLIGENCE OVERVIEW</div><h1>Find your next best customer.</h1><p>Discover local businesses, build richer prospect profiles, and keep every campaign organized.</p></div><button className="button button-primary" onClick={() => setShowCreate(true)}><Plus size={17} /> New campaign</button></div>

          {error && <div className="alert"><XCircle size={17} /><span>{error}</span><button onClick={() => setError("")} aria-label="Dismiss"><XCircle size={15} /></button></div>}
          {health === "offline" && <div className="connection-banner"><Database size={18} /><div><strong>Connect the local API to get started</strong><span>Start the backend at 127.0.0.1:8000, then refresh this page. Your CRM is not connected or modified.</span></div></div>}

          <div className="stats-grid">
            <StatCard label="Total prospects" value={summary.leads.toLocaleString()} detail="Across all campaigns" icon={Building2} />
            <StatCard label="Qualified leads" value={summary.qualified.toLocaleString()} detail="Score 75 and above" icon={CheckCircle2} tone="blue" />
            <StatCard label="Need review" value={summary.needs_review.toLocaleString()} detail="Worth a closer look" icon={Clock3} tone="amber" />
            <StatCard label="With email" value={summary.with_email.toLocaleString()} detail="Public business emails found" icon={Mail} tone="blue" />
            <StatCard label="With phone" value={summary.with_phone.toLocaleString()} detail="Public business numbers found" icon={Phone} tone="violet" />
            <StatCard label="Campaigns" value={summary.campaigns.toLocaleString()} detail="Active workspaces" icon={Target} tone="violet" />
          </div>

          <div className="content-grid">
            <section className="panel campaign-panel">
              <div className="panel-header"><div><div className="panel-kicker">YOUR PIPELINE</div><h2>Campaigns</h2></div><button className="text-action" onClick={() => setShowCreate(true)}>Create new <ArrowUpRight size={14} /></button></div>
              {campaigns.length === 0 ? <div className="empty-state"><div className="empty-icon"><Target size={22} /></div><strong>No campaigns yet</strong><span>Start with an industry and target location.</span><button className="button button-dark" onClick={() => setShowCreate(true)}><Plus size={15} /> Create first campaign</button></div> : <div className="campaign-list">{campaigns.map((campaign) => <button key={campaign.id} className={`campaign-item ${campaign.id === activeId ? "selected" : ""}`} onClick={() => setActiveId(campaign.id)}><div className="campaign-avatar">{campaign.name.slice(0, 1).toUpperCase()}</div><div className="campaign-info"><strong>{campaign.name}</strong><span>{campaign.industry} <i>·</i> {campaign.location}</span></div><span className="campaign-lead-count">{campaign.id === activeId ? leads.length : "—"}</span></button>)}</div>}
            </section>

            <section className="panel activity-panel">
              <div className="panel-header"><div><div className="panel-kicker">DISCOVERY ACTIVITY</div><h2>Latest runs</h2></div><Pill tone={activeJob ? "blue" : "neutral"}>{activeJob ? "In progress" : "Live updates"}</Pill></div>
              {summary.recent_jobs.length === 0 ? <div className="activity-empty"><div className="activity-graphic"><Activity size={22} /></div><strong>Your activity will appear here</strong><span>Run a campaign to see provider results and discovery progress.</span></div> : <div className="activity-list">{summary.recent_jobs.slice(0, 5).map((job) => <div className="activity-item" key={job.id}><div className={`activity-status ${job.status}`}><Activity size={15} /></div><div className="activity-details"><strong>Discovery run #{job.id}</strong><span>{job.discovered_count} discovered · {job.inserted_count} new · {job.updated_count} updated</span></div><Pill tone={job.status === "completed" ? "green" : job.status === "failed" ? "red" : "blue"}>{job.status}</Pill></div>)}</div>}
            </section>
          </div>

          <section className="panel leads-panel">
            <div className="panel-header leads-heading"><div><div className="panel-kicker">PROSPECT DATABASE</div><h2>{activeCampaign ? activeCampaign.name : "Lead directory"}</h2><p>{activeCampaign ? `${activeCampaign.industry} · ${activeCampaign.location}` : "Select a campaign to view discovered prospects."}</p></div><div className="lead-actions">
              <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 220 }}>
                <span style={{ fontSize: 11, fontWeight: 600 }}>SEARCH LOCATIONS (ONE PER LINE)</span>
                <textarea
                  aria-label="Search locations, one per line"
                  rows={2}
                  placeholder={activeCampaign ? `Default: ${activeCampaign.location}` : "Enter one city per line"}
                  value={searchLocations}
                  onChange={(event) => setSearchLocations(event.target.value)}
                  style={{ width: 230, padding: 8, border: "1px solid #d1d5db", borderRadius: 7, font: "inherit", resize: "vertical" }}
                />
              </div>
              <button className="button button-quiet" disabled={!activeId || leads.length === 0} onClick={() => window.open(`${API}/api/campaigns/${activeId}/export.csv`, "_blank")}><ArrowDownToLine size={16} /> Export CSV</button><button className="button button-primary" disabled={!activeId || running || !!activeJob} onClick={() => void runDiscovery()}>{running || activeJob ? <LoaderCircle size={16} className="spin" /> : <Zap size={16} />} {activeJob ? "Discovering…" : "Run discovery"}</button></div></div>
            <div className="table-toolbar"><div className="search-box"><Search size={16} /><input placeholder="Search companies, city or industry" value={search} onChange={(event) => setSearch(event.target.value)} /></div><div className="toolbar-filters"><div className="filter-select"><Filter size={15} /><select value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}><option value="all">All statuses</option><option value="qualified">Qualified</option><option value="needs_review">Needs review</option><option value="company_only">Company only</option></select></div><span className="row-count">{filteredLeads.length} prospects</span></div></div>
            <div className="table-wrap"><table><thead><tr><th>COMPANY</th><th>LOCATION</th><th>CONTACT DETAILS</th><th>SOURCE</th><th>SCORE</th><th>STATUS</th></tr></thead><tbody>{filteredLeads.length === 0 ? <tr><td colSpan={6}><div className="table-empty"><div className="table-empty-icon"><Globe2 size={20} /></div><strong>{activeCampaign ? "No prospects found yet" : "Choose a campaign"}</strong><span>{activeCampaign ? "Run discovery to start finding businesses that match this campaign." : "Create or select a campaign to review its prospects."}</span></div></td></tr> : filteredLeads.map((lead) => <tr key={lead.id}><td><div className="company-cell"><div className="company-avatar">{lead.company_name.slice(0, 1).toUpperCase()}</div><div><strong>{lead.company_name}</strong><span>{lead.website ? <a href={lead.website.startsWith("http") ? lead.website : `https://${lead.website}`} target="_blank" rel="noreferrer">{lead.website.replace(/^https?:\/\//, "").replace(/^www\./, "")}</a> : "Website not found"}</span></div></div></td><td><div className="location-cell"><MapPin size={14} /><span>{[lead.city, lead.region, lead.country].filter(Boolean).join(", ") || lead.address || "—"}</span></div></td><td><div className="contact-cell">{lead.emails[0] ? <span>{lead.emails[0]}</span> : <span className="missing">No email</span>}{lead.phones[0] ? <span>{lead.phones[0]}</span> : <span className="missing">No phone</span>}</div></td><td><span className="source-label">{lead.source_names[0] || "—"}</span></td><td><div className="score-cell"><div className="score-track"><span style={{ width: `${lead.score}%` }} /></div><strong>{lead.score}</strong></div></td><td><Pill tone={lead.status === "qualified" ? "green" : lead.status === "needs_review" ? "amber" : "neutral"}>{lead.status.replaceAll("_", " ")}</Pill></td></tr>)}</tbody></table></div>
            <div className="table-footer"><span>Lead qualification is explainable and based only on available evidence.</span><span><ShieldCheck size={14} /> RINGO SCRAPER · LOCAL WORKSPACE</span></div>
          </section>
          <footer className="page-footer"><span>RINGO SCRAPER <b>v0.1.0</b></span><span>Independent application · RINGO CRM remains untouched</span></footer>
        </div>
      </section>

      {showCreate && <div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) setShowCreate(false); }}><form className="modal-card" onSubmit={createCampaign}><div className="modal-heading"><div><div className="panel-kicker">NEW WORKSPACE</div><h2>Create campaign</h2><p>Define the businesses you want to discover.</p></div><button type="button" className="icon-button" onClick={() => setShowCreate(false)} aria-label="Close"><XCircle size={19} /></button></div><label>Campaign name<input required minLength={2} placeholder="e.g. Houston HVAC" value={campaignForm.name} onChange={(e) => setCampaignForm({ ...campaignForm, name: e.target.value })} /></label><div className="form-row"><label>Industry<select value={campaignForm.industry} onChange={(e) => setCampaignForm({ ...campaignForm, industry: e.target.value })}><option>HVAC</option><option>Plumbing</option><option>Roofing</option><option>Electrical</option><option>Landscaping</option><option>IT Services</option><option>Construction</option><option>Other</option></select></label><label>Target location<input required placeholder="City, state, country" value={campaignForm.location} onChange={(e) => setCampaignForm({ ...campaignForm, location: e.target.value })} /></label></div><label>Description <span className="optional">OPTIONAL</span><textarea rows={3} placeholder="Ideal company profile, service area or notes…" value={campaignForm.description} onChange={(e) => setCampaignForm({ ...campaignForm, description: e.target.value })} /></label><div className="modal-note"><MapPin size={15} /><span>Discovery uses configured data providers. Results and field coverage vary by provider and location.</span></div><div className="modal-actions"><button type="button" className="button button-quiet" onClick={() => setShowCreate(false)}>Cancel</button><button type="submit" className="button button-primary" disabled={saving || health !== "online"}>{saving ? <LoaderCircle size={16} className="spin" /> : <Plus size={16} />} Create campaign</button></div></form></div>}
    </main>
  );
}
