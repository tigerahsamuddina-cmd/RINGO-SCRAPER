"use client";
/* eslint react-hooks/set-state-in-effect: off */

import Image from "next/image";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import type { LucideIcon } from "lucide-react";
import {
  Activity, ArrowDownToLine, ArrowLeftRight, ArrowRight,
  Building2, CheckCircle2, ChevronDown, ChevronRight,
  Database, Gauge, Globe2,
  LoaderCircle, Mail, MapPin, Menu, Plus, RefreshCw,
  Search, ShieldCheck, Sparkles, Target, Users,
  X, XCircle, Zap, Phone, ExternalLink, BriefcaseBusiness, Copy,
  SlidersHorizontal, Network, CalendarDays, Layers3, LogOut,
  Moon, Sun, Trash2, Settings, Type, Palette, Pencil, Ban, Bot,
  Command, Kanban, House, Radar, Rocket, Send, Upload, Play, Tags, Wrench, RotateCcw,
} from "lucide-react";
import { RingoAuthGate, useRingoAuth, ringoApi, ringoDownload, AccessManagement } from "./ringo-auth";
import { AreaChart, MiniBars, ProgressRing, Sparkline } from "./ringo-charts";
import {
  AIDraftBanner, AIUsageMeter, AskAIBox, CommandPalette, OUTREACH_STAGES, PipelineBoard, WebsiteAudits, stageOf,
} from "./ringo-workspace";
import type { AIUsageItem, OutreachStage, PaletteAction } from "./ringo-workspace";
import { RingoAssistant } from "./ringo-assistant";
import { ApifyRunDialog, ApifyRunStatusLine } from "./ringo-apify-run";
import { RingoSignals } from "./ringo-signals";
import { RingoOutreach } from "./ringo-outreach";
import { RingoAutopilot } from "./ringo-autopilot";
import { ImportLeadsModal } from "./ringo-import";
import { CrmChip, CrmLeadPanel, CrmSendDialog, CrmSyncButton, useCrmLinks } from "./ringo-crm";
import type { CrmLink, CrmTarget } from "./ringo-crm";
import type { AssistantActionResult, AssistantClientAction, AssistantHandle } from "./ringo-assistant";

type View = "assistant" | "autopilot" | "signals" | "outreach" | "overview" | "campaigns" | "leads" | "pipeline" | "audits" | "activity" | "providers" | "actors" | "access" | "settings";

type Campaign = {
  id: number;
  name: string;
  industry: string;
  location: string;
  status: string;
  lead_count?: number;
  description?: string | null;
  targeting?: {
    country?: string | null;
    states?: string[];
    cities?: string[];
    zip_codes?: string[];
    industries?: string[];
    sub_industries?: string[];
    keywords?: string[];
    excluded_keywords?: string[];
    require_website?: boolean;
    company_sizes?: string[];
    decision_maker_departments?: string[];
    decision_maker_titles?: string[];
    max_decision_makers_per_company?: number;
  } | null;
};

type Person = {
  name?: string;
  title?: string;
  linkedin_url?: string | null;
  location?: string;
  source_name?: string;
  confidence?: number;
  email?: string | null;
  email_verification_status?: string | null;
  email_provenance?: string | null;
  email_note?: string | null;
  email_provider?: string | null;
  email_confidence?: number | null;
  email_source_urls?: string[];
};

function websiteDomainIdentitySummary(evidence: Record<string, unknown>): string | null {
  const rawVerification = evidence.official_domain_verification;
  const verification = rawVerification && typeof rawVerification === "object"
    ? rawVerification as Record<string, unknown>
    : null;
  const rawDiscovery = evidence.official_domain_discovery;
  const discovery = rawDiscovery && typeof rawDiscovery === "object"
    ? rawDiscovery as Record<string, unknown>
    : null;

  if (verification?.status === "verified") {
    const score = typeof verification.confidence === "number" ? ` · evidence score ${verification.confidence}/100` : "";
    return `Company domain verified${score}`;
  }

  if (discovery?.status === "verified") {
    const candidateUrl = typeof discovery.candidate_url === "string" ? discovery.candidate_url : "";
    let host = candidateUrl;
    try { host = candidateUrl ? new URL(candidateUrl).hostname.replace(/^www\./, "") : ""; } catch {}
    return host ? `Official domain discovered · ${host}` : "Official domain discovered and verified";
  }

  if (discovery?.status === "candidate_needs_review") {
    const candidateUrl = typeof discovery.candidate_url === "string" ? discovery.candidate_url : "";
    let host = candidateUrl;
    try { host = candidateUrl ? new URL(candidateUrl).hostname.replace(/^www\./, "") : ""; } catch {}
    return host ? `Possible official domain · ${host} (not verified)` : "Possible official domain found · not verified";
  }

  if (discovery?.status === "no_match") return "No exact match in public business listings";
  if (discovery?.status === "provider_unavailable") return "Official-domain lookup temporarily unavailable";
  if (verification || discovery) return "Company domain not yet verified";
  return null;
}

function websiteExternalVerificationSummary(evidence: Record<string, unknown>): string | null {
  const rawReport = evidence.external_verification;
  if (!rawReport || typeof rawReport !== "object") return null;
  const report = rawReport as Record<string, unknown>;
  const rawProviders = report.providers;
  if (!rawProviders || typeof rawProviders !== "object") return null;
  const providers = rawProviders as Record<string, unknown>;

  const describe = (key: "domainee" | "pagespeed", label: string) => {
    const raw = providers[key];
    if (!raw || typeof raw !== "object") return `${label}: no result`;
    const provider = raw as Record<string, unknown>;
    const status = String(provider.status || "unknown");
    if (status === "success") {
      if (key === "domainee") {
        const reachability = provider.up === true ? "reachable" : provider.up === false ? "down" : "responded";
        const code = typeof provider.http_status === "number" ? ` (HTTP ${provider.http_status})` : "";
        return `${label}: ${reachability}${code}`;
      }
      const rawScores = provider.scores;
      if (rawScores && typeof rawScores === "object") {
        const scores = Object.entries(rawScores as Record<string, unknown>)
          .filter(([, value]) => typeof value === "number")
          .map(([name, value]) => `${name.replaceAll("-", " ")} ${value}/100`);
        if (scores.length) return `${label}: ${scores.join(", ")}`;
      }
      return `${label}: no Lighthouse category scores`;
    }
    const reason = typeof provider.http_status === "number"
      ? `HTTP ${provider.http_status}`
      : String(provider.error || provider.reason || status);
    return `${label}: unavailable (${reason})`;
  };

  return [
    describe("domainee", "Domainee"),
    describe("pagespeed", "PageSpeed"),
  ].join(" · ");
}

type Lead = {
  id: number;
  campaign_id: number;
  company_name: string;
  website: string | null;
  website_status: string;
  website_status_reason: string | null;
  website_checked_at: string | null;
  website_evidence: Record<string, unknown>;
  industry: string | null;
  address: string | null;
  city: string | null;
  region: string | null;
  country: string | null;
  phones: string[];
  emails: string[];
  employee_count: number | null;
  employee_range: string | null;
  annual_revenue: string | null;
  founded_year: number | null;
  company_type: string | null;
  headquarters: string | null;
  firmographic_source: string | null;
  firmographic_confidence: number | null;
  public_data: Record<string, Record<string, unknown>>;
  score: number;
  status: string;
  source_names: string[];
  linkedin_url: string | null;
  decision_makers: Person[];
  ai_industry_match?: boolean | null;
  ai_confidence?: number | null;
  ai_summary?: string | null;
  ai_fit_reason?: string | null;
  ai_icebreaker?: string | null;
  ai_model?: string | null;
  ai_analyzed_at?: string | null;
  outreach_stage?: string | null;
  outreach_note?: string | null;
  outreach_updated_at?: string | null;
};

type CampaignInsights = {
  campaign_id: number;
  total: number;
  added_today: number;
  ai_analyzed: number;
  momentum: { days: string[]; current: number[]; previous: number[] };
  top_cities: { label: string; count: number }[];
  pipeline: Record<OutreachStage, number>;
  reply_rate: number | null;
  contacted: number;
  replied: number;
  website: Record<string, number>;
  website_issues: number;
};

type AIStatus = {
  enabled: boolean;
  available: boolean;
  usage_today?: AIUsageItem[];
  models?: { model: string; provider: string; configured: boolean; cooling_down: boolean }[];
};

type AICampaignDraft = {
  name: string;
  industry: string;
  location: string;
  description: string;
  website_focus: "none" | "no_website" | "weak_website";
  targeting: {
    country: string | null;
    states: string[];
    cities: string[];
    keywords: string[];
    excluded_keywords: string[];
    decision_maker_titles: string[];
    require_website: boolean;
  };
};

const INDUSTRY_OPTIONS = [
  "Information Technology", "Software", "IT Services", "Healthcare", "Financial Services", "FinTech",
  "Real Estate", "E-commerce", "Manufacturing", "Construction", "Logistics", "HVAC", "Plumbing",
  "Roofing", "Electrical", "Other",
];

const CAMPAIGN_DOT_COLORS = ["#f0c674", "#4fd1c5", "#a78bfa", "#f472b6", "#60a5fa", "#5ee0a8"];

type ProviderLog = {
  provider: string;
  status: string;
  found?: number;
  accepted?: number;
  attempted?: number;
  enriched?: number;
  companies_matched?: number;
  people_found?: number;
  errors?: number;
  skipped?: number;
  industry?: string;
  location?: string;
  missing_website?: number;
  keyword_mismatch?: number;
  excluded_keyword?: number;
  message?: string;
};

type Job = {
  id: number;
  campaign_id?: number;
  status: string;
  requested_limit?: number;
  discovered_count: number;
  inserted_count: number;
  updated_count: number;
  providers_used: string[];
  provider_logs: ProviderLog[];
  error_message: string | null;
  created_at: string;
};

type Summary = {
  campaigns: number;
  leads: number;
  qualified: number;
  needs_review: number;
  with_email: number;
  with_phone: number;
  recent_jobs: Job[];
};


type ApifyActor = {
  id: string;
  title: string;
  name: string;
  username: string;
  description: string;
  url: string;
  categories: string[];
  pricing_model: string;
  total_runs: number;
  total_users: number;
  modified_at: string;
  rating?: number | null;
  review_count: number;
};

type ApifyStoreResponse = {
  total: number;
  actors: ApifyActor[];
  actor_execution_enabled: false;
  notice: string;
};

type SavedApifyActor = {
  id: number;
  campaign_id: number;
  actor_id: string;
  title: string;
  username: string;
  actor_url: string;
  pricing_model: string;
  selected_by_email: string | null;
  input_config: Record<string, unknown>;
  input_schema_fetched_at: string | null;
  created_at: string;
};

type ApifyInputField = {
  title?: string;
  description?: string;
  type?: string;
  isSecret?: boolean;
  required?: boolean;
  editor?: string;
  enum?: unknown[];
  enumTitles?: string[];
  default?: unknown;
  properties?: Record<string, ApifyInputField>;
  items?: ApifyInputField;
};

type ApifyInputSchema = {
  title?: string;
  description?: string;
  required?: string[];
  additionalProperties?: boolean;
  properties: Record<string, ApifyInputField>;
};

type ApifyInputSchemaResponse = {
  actor_id: string;
  schema_available: boolean;
  input_schema: ApifyInputSchema | null;
  fetched_at: string;
  message: string;
};

type ApifyInputConfigResponse = {
  actor_id: string;
  input_config: Record<string, unknown>;
  updated_at: string;
};

type ApifyExecutionPolicy = {
  campaign_id: number;
  free_only: boolean;
  max_cost_usd: number;
  campaign_budget_usd: number;
  spent_to_date_usd: number;
  reserved_spend_usd: number;
  reserved_run_count: number;
  max_concurrent_runs: number;
  max_runtime_seconds: number;
  max_memory_mb: number;
  max_result_items: number;
  allowed_actor_ids: string[];
  allowed_pricing_models: string[];
  execution_enabled: boolean;
  requires_explicit_approval: boolean;
  updated_by_email: string | null;
  updated_at: string | null;
};

type ApifyExecutionStatus = {
  campaign_id: number;
  deployment_master_switch: boolean;
  apify_token_configured: boolean;
  campaign_execution_enabled: boolean;
  worker_online: boolean;
  worker_last_seen_at: string | null;
  worker_execution_enabled: boolean;
  worker_token_configured: boolean;
  worker_dispatch_ready: boolean;
  worker_dispatch_gates_open: boolean;
  worker_health_window_seconds: number;
  requires_owner_approval: boolean;
  run_requests: Record<string, number>;
  warning: string;
};

type ApifyRunRequest = {
  id: number;
  campaign_id: number;
  actor_id: string;
  actor_title: string;
  pricing_model: string;
  input_config: Record<string, unknown>;
  request_note: string | null;
  status: string;
  requested_cost_cap_usd: number;
  reserved_cost_usd: number;
  actual_cost_usd: number | null;
  budget_overrun: boolean;
  requested_by_email: string;
  approved_by_email: string | null;
  reviewed_by_email: string | null;
  approval_note: string | null;
  apify_run_id: string | null;
  created_at: string;
  approved_at: string | null;
  started_at: string | null;
  finished_at: string | null;
};

type ApifyLiveRunStatus = {
  request: ApifyRunRequest;
  apify_run: {
    run_id: string;
    actor_id: string | null;
    status: string;
    status_message: string | null;
    started_at: string | null;
    finished_at: string | null;
    usage_total_usd: number | null;
    run_time_seconds: number | null;
    dataset_id: string | null;
    max_items: number | null;
    max_total_charge_usd: number | null;
  };
  terminal: boolean;
  reconciliation_ready: boolean;
  reconciled?: boolean;
  note?: string;
};

type ApifySpendLedgerEntry = {
  id: number;
  campaign_id: number;
  run_request_id: number;
  actor_id: string;
  entry_type: "RESERVE" | "RELEASE" | "ACTUAL_CHARGE" | string;
  amount_usd: number;
  currency: string;
  idempotency_key: string;
  apify_run_id: string | null;
  note: string | null;
  created_by_email: string;
  created_at: string;
};

type ApifyAccountUsage = {
  usage_cycle: { start_at: string | null; end_at: string | null };
  limits: {
    monthly_usage_usd: number | null;
    monthly_actor_compute_units: number | null;
    concurrent_actor_jobs: number | null;
    actor_memory_gbytes: number | null;
  };
  current: {
    monthly_usage_usd: number | null;
    monthly_actor_compute_units: number | null;
    active_actor_job_count: number | null;
    actor_memory_gbytes: number | null;
  };
  remaining_monthly_usage_usd: number | null;
  monthly_usage_percent: number | null;
  currency: string;
  account_wide: boolean;
  actor_execution_enabled: false;
  notice: string;
};

type Provider = {
  name: string;
  category?: string;
  description?: string;
  configured: boolean;
  implemented?: boolean;
  status?: string;
  pricing?: string;
  credential_env?: string | null;
  capabilities?: string[];
  setup_url?: string | null;
  required?: boolean;
};

type ProviderActivityItem = {
  slug: string;
  name: string;
  configured: boolean;
  connection_status: string;
  lookups: number;
  api_calls: number;
  found: number;
  no_match: number;
  pending: number;
  errors: number;
  cache_hits: number;
  estimated_credits: number;
  estimated_credits_max: number;
  pending_credit_lookups: number;
  last_used_at: string | null;
};

type ProviderActivity = {
  period_days: number;
  since: string;
  totals: {
    lookups: number;
    api_calls: number;
    found: number;
    no_match: number;
    pending: number;
    errors: number;
    cache_hits: number;
    estimated_credits: number;
    estimated_credits_max: number;
    pending_credit_lookups: number;
  };
  providers: ProviderActivityItem[];
  recent: Array<{
    provider: string;
    provider_name: string;
    domain: string;
    outcome: string;
    cached: boolean;
    estimated_credits: number | null;
    estimated_credits_max: number | null;
    duration_ms: number;
    created_at: string | null;
  }>;
  note: string;
};

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  return ringoApi<T>(path, init);
}

function Badge({
  children,
  tone = "neutral",
}: {
  children: React.ReactNode;
  tone?: string;
}) {
  return <span className={`badge ${tone}`}>{children}</span>;
}

function initials(value: string) {
  return value.trim().split(/\s+/).slice(0, 2).map((part) => part[0]).join("").toUpperCase();
}

// Imported RINGO lead lists start their notes with the call tier (see the import "Tier" column).
const TIER_PREFIX: Record<string, string> = {
  "1": "Tier 1", "2": "Tier 2", "3n": "Tier 3 - First name", "3i": "Tier 3 - Owner inbox",
};

// Industry groups for the Prospects industry filter. Anything not listed falls under "Other".
const INDUSTRY_GROUPS: { label: string; industries: string[] }[] = [
  { label: "Home services", industries: ["Roofing", "HVAC", "Plumbing", "Electrical", "Landscaping", "Lawn Care", "Tree Service", "House Cleaning", "Cleaning", "Carpet Cleaning", "Painting", "Pool Service", "Pest Control", "Handyman", "Appliance Repair", "Fencing", "Concrete & Masonry", "Locksmith", "Water/Fire Damage Restoration", "Garage Door", "Gutters", "Junk Removal", "Water Heater"] },
  { label: "Health & dental", industries: ["Dental", "Pediatric Dental", "Cosmetic Dental", "Orthodontics", "Chiropractic", "Physical Therapy", "Acupuncture", "Med Spa", "Dermatology", "Optometry", "Podiatry", "Veterinary"] },
  { label: "Legal", industries: ["Law Firm", "Personal Injury Law", "Criminal Defense Law", "Immigration Law", "Bankruptcy Law"] },
  { label: "Auto", industries: ["Auto Repair", "Auto Body", "Tire & Auto Service", "Auto Glass", "Towing"] },
];
const INDUSTRY_GROUP_OF = new Map(INDUSTRY_GROUPS.flatMap((group) => group.industries.map((name) => [name.toLowerCase(), group.label] as const)));
type IndustryCount = { industry: string; count: number };

function groupIndustries(items: IndustryCount[]): { label: string; items: IndustryCount[] }[] {
  const byGroup = new Map<string, IndustryCount[]>();
  for (const item of items) {
    const label = INDUSTRY_GROUP_OF.get(item.industry.toLowerCase()) || "Other";
    byGroup.set(label, [...(byGroup.get(label) || []), item]);
  }
  return [...INDUSTRY_GROUPS.map((group) => group.label), "Other"]
    .filter((label) => byGroup.has(label))
    .map((label) => ({ label, items: byGroup.get(label)! }));
}

const COMPANY_SIZE_OPTIONS = ["1–10", "11–50", "51–100", "101–200", "201–500", "501–1,000"] as const;

const PERSONAL_EMAIL_DOMAINS = new Set([
  "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "yahoo.ca",
  "outlook.com", "hotmail.com", "hotmail.co.uk", "live.com", "msn.com",
  "icloud.com", "me.com", "mac.com", "aol.com", "proton.me",
  "protonmail.com", "gmx.com", "mail.com", "yandex.com", "fastmail.com",
]);

const EMAIL_FINDER_PROVIDER_SLUGS: Record<string, string> = {
  "Hunter.io": "hunter",
  "Prospeo": "prospeo",
  "Findymail": "findymail",
  "Dropcontact": "dropcontact",
  "Snov.io": "snov",
  "Apollo": "apollo",
};

function isPersonalEmail(value: string) {
  const domain = value.trim().toLowerCase().split("@").pop() || "";
  return PERSONAL_EMAIL_DOMAINS.has(domain);
}

function leadEmailStatus(lead: Lead, email: string): { label: string; tone: string } {
  if (isPersonalEmail(email)) {
    return { label: "PERSONAL · VERIFY", tone: "amber" };
  }
  const stored = lead.public_data?.["hunter_email_results"]?.[email];
  const metadata = stored && typeof stored === "object"
    ? stored as Record<string, unknown>
    : {};
  const status = typeof metadata.verification_status === "string"
    ? metadata.verification_status.toLowerCase()
    : "";
  if (status === "valid") return { label: "HUNTER · VALID", tone: "green" };
  if (status === "invalid") return { label: "HUNTER · INVALID", tone: "red" };
  if (status === "accept_all" || status === "accept-all") {
    return { label: "HUNTER · CATCH-ALL", tone: "amber" };
  }
  return { label: "DOMAIN · UNVERIFIED", tone: "neutral" };
}

function formatDate(value?: string) {
  if (!value) return "Recently";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Recently";
  return date.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function statusTone(status: string) {
  if (status === "completed" || status === "qualified" || status === "success") return "green";
  if (status === "failed" || status === "error") return "red";
  if (status === "running" || status === "queued" || status === "partial") return "blue";
  if (status === "needs_review") return "amber";
  return "neutral";
}

function DashboardWorkspace() {
  const { user, logout } = useRingoAuth();
  const [health, setHealth] = useState<"checking" | "online" | "offline">("checking");
  const [error, setError] = useState("");
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [activeId, setActiveId] = useState<number | null>(null);
  const [leads, setLeads] = useState<Lead[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [providers, setProviders] = useState<Provider[]>([]);
  const [providerActivity, setProviderActivity] = useState<ProviderActivity | null>(null);
  const [actors, setActors] = useState<ApifyActor[]>([]);
  const [actorSearch, setActorSearch] = useState("");
  const [actorSort, setActorSort] = useState("popularity");
  const [actorFreeOnly, setActorFreeOnly] = useState(false);
  const [actorLoading, setActorLoading] = useState(false);
  const [actorStoreLoaded, setActorStoreLoaded] = useState(false);
  const [actorError, setActorError] = useState("");
  const [actorTotal, setActorTotal] = useState(0);
  const [savedActors, setSavedActors] = useState<SavedApifyActor[]>([]);
  const [savingActorId, setSavingActorId] = useState<string | null>(null);
  const [selectedActorInputId, setSelectedActorInputId] = useState<string | null>(null);
  const [selectedActorSchema, setSelectedActorSchema] = useState<ApifyInputSchema | null>(null);
  const [actorSchemaLoadingId, setActorSchemaLoadingId] = useState<string | null>(null);
  const [actorSchemaMessage, setActorSchemaMessage] = useState("");
  const [actorConfigDraft, setActorConfigDraft] = useState("{}");
  const [actorConfigSaving, setActorConfigSaving] = useState(false);
  const [actorPolicy, setActorPolicy] = useState<ApifyExecutionPolicy | null>(null);
  const [actorPolicyLoading, setActorPolicyLoading] = useState(false);
  const [actorPolicySaving, setActorPolicySaving] = useState(false);
  const [actorPolicyMessage, setActorPolicyMessage] = useState("");
  const [actorExecutionStatus, setActorExecutionStatus] = useState<ApifyExecutionStatus | null>(null);
  const [actorExecutionStatusMessage, setActorExecutionStatusMessage] = useState("");
  const [actorExecutionToggleSaving, setActorExecutionToggleSaving] = useState(false);
  const [actorRunRequests, setActorRunRequests] = useState<ApifyRunRequest[]>([]);
  const [runDialogActor, setRunDialogActor] = useState<SavedApifyActor | null>(null);
  const [actorRunRequestsLoading, setActorRunRequestsLoading] = useState(false);
  const [actorRunRequestMessage, setActorRunRequestMessage] = useState("");
  const [actorRunRequestSavingId, setActorRunRequestSavingId] = useState<string | null>(null);
  const [actorRunActionId, setActorRunActionId] = useState<number | null>(null);
  const [actorSpendLedger, setActorSpendLedger] = useState<ApifySpendLedgerEntry[]>([]);
  const [actorSpendLedgerLoading, setActorSpendLedgerLoading] = useState(false);
  const [actorLiveRunStatuses, setActorLiveRunStatuses] = useState<Record<number, ApifyLiveRunStatus>>({});
  const [actorRunRefreshingId, setActorRunRefreshingId] = useState<number | null>(null);
  const [actorRunReconcilingId, setActorRunReconcilingId] = useState<number | null>(null);
  const [actorUsage, setActorUsage] = useState<ApifyAccountUsage | null>(null);
  const [actorUsageLoading, setActorUsageLoading] = useState(false);
  const [actorUsageMessage, setActorUsageMessage] = useState("");
  const [, setSummary] = useState<Summary>({
    campaigns: 0, leads: 0, qualified: 0, needs_review: 0,
    with_email: 0, with_phone: 0, recent_jobs: [],
  });

  const [activeView, setActiveView] = useState<View>("overview");
  const [theme, setTheme] = useState<"light" | "dark" | "night">("light");
  const [fontStyle, setFontStyle] = useState<"modern" | "clean" | "classic" | "editorial">("modern");
  const [density, setDensity] = useState<"comfortable" | "compact">("comfortable");
  const [selectedLeadIds, setSelectedLeadIds] = useState<number[]>([]);
  const [deletingLeads, setDeletingLeads] = useState(false);
  const [deleteMessage, setDeleteMessage] = useState("");
  const [validatingLeads, setValidatingLeads] = useState(false);
  const [validationMessage, setValidationMessage] = useState("");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("active");
  const [websiteFilter, setWebsiteFilter] = useState("all");
  const [crmFilter, setCrmFilter] = useState("all");
  const [tierFilter, setTierFilter] = useState("all");
  const [cityFilter, setCityFilter] = useState("all");
  const [campaignCities, setCampaignCities] = useState<{ city: string; region: string | null; count: number }[]>([]);
  const [industryFilter, setIndustryFilter] = useState("all");
  const [industryChipGroup, setIndustryChipGroup] = useState<string | null>(null);
  const [campaignIndustries, setCampaignIndustries] = useState<IndustryCount[]>([]);
  const [serverSearch, setServerSearch] = useState("");
  const [leadPages, setLeadPages] = useState(1);
  const [loadingMoreLeads, setLoadingMoreLeads] = useState(false);
  const leadQueryRef = useRef({ search: "", crm: "all", tier: "all", city: "all", industry: "all", pages: 1 });
  const [checkingWebsites, setCheckingWebsites] = useState(false);
  const [websiteCheckMessage, setWebsiteCheckMessage] = useState("");
  const [discoveringDomains, setDiscoveringDomains] = useState(false);
  const [domainDiscoveryMessage, setDomainDiscoveryMessage] = useState("");
  const [analyzingWebsiteQuality, setAnalyzingWebsiteQuality] = useState(false);
  const [websiteQualityMessage, setWebsiteQualityMessage] = useState("");
  const [selectedLead, setSelectedLead] = useState<number | null>(null);
  const [crmTarget, setCrmTarget] = useState<CrmTarget | null>(null);
  const [crmVersion, setCrmVersion] = useState(0);
  const [expandedDecisionMakersLead, setExpandedDecisionMakersLead] = useState<number | null>(null);
  const [copiedLeadValue, setCopiedLeadValue] = useState<string | null>(null);
  const [showCreate, setShowCreate] = useState(false);
  const [showImport, setShowImport] = useState(false);
  const [editingCampaignId, setEditingCampaignId] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [cancellingJobId, setCancellingJobId] = useState<number | null>(null);
  const [running, setRunning] = useState(false);
  const [enrichingDecisionMakers, setEnrichingDecisionMakers] = useState(false);
  const [decisionMakerMessage, setDecisionMakerMessage] = useState("");
  const [selectedDecisionMakerProvider, setSelectedDecisionMakerProvider] = useState<"getprospect" | "pdl">("getprospect");
  const [analyzingAI, setAnalyzingAI] = useState(false);
  const [aiMessage, setAiMessage] = useState("");
  const [insights, setInsights] = useState<CampaignInsights | null>(null);
  const [aiStatus, setAiStatus] = useState<AIStatus | null>(null);
  const assistantRef = useRef<AssistantHandle>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [askingAI, setAskingAI] = useState(false);
  const [aiDraft, setAiDraft] = useState<{ prompt: string; model: string } | null>(null);
  const [movingLeadId, setMovingLeadId] = useState<number | null>(null);
  const [campaignFilter, setCampaignFilter] = useState("");
  const [enrichingDecisionMakerLeadId, setEnrichingDecisionMakerLeadId] = useState<number | null>(null);
  const [decisionMakerLeadMessages, setDecisionMakerLeadMessages] = useState<Record<number, string>>({});
  const [freePeopleBusy, setFreePeopleBusy] = useState<"selection" | number | null>(null);
  const [enrichingDecisionMakerSelection, setEnrichingDecisionMakerSelection] = useState(false);
  const [forceRefreshingDecisionMakerSelection, setForceRefreshingDecisionMakerSelection] = useState(false);
  const [decisionMakerSelectionMessage, setDecisionMakerSelectionMessage] = useState("");
  const [enrichingFirmographics, setEnrichingFirmographics] = useState(false);
  const [firmographicsMessage, setFirmographicsMessage] = useState("");
  const [firmographicsFailures, setFirmographicsFailures] = useState<Array<{
    company_name: string;
    website: string;
    category: string;
    message: string;
    attempts?: number;
    http_status?: number | null;
    content_type?: string | null;
    error_type?: string | null;
    retries_exhausted?: boolean;
  }>>([]);
  const [firmographicsWebsiteChecks, setFirmographicsWebsiteChecks] = useState<Array<{
    company_name: string;
    website: string;
    employee_data_found: boolean;
    revenue_data_found: boolean;
    firmographic_data_detected: boolean;
  }>>([]);
  const [enrichingHunter, setEnrichingHunter] = useState(false);
  const [hunterMessage, setHunterMessage] = useState("");
  const [enrichingHunterLeadId, setEnrichingHunterLeadId] = useState<number | null>(null);
  const [hunterLeadMessages, setHunterLeadMessages] = useState<Record<number, string>>({});
  const [enrichingHunterSelection, setEnrichingHunterSelection] = useState(false);
  const [hunterSelectionMessage, setHunterSelectionMessage] = useState("");
  const [findingHunterPersonKey, setFindingHunterPersonKey] = useState<string | null>(null);
  const [hunterPersonMessages, setHunterPersonMessages] = useState<Record<string, string>>({});
  const [selectedEmailFinderProviders, setSelectedEmailFinderProviders] = useState<Record<string, string>>({});
  const [refreshing, setRefreshing] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [mobileMenu, setMobileMenu] = useState(false);
  const [searchLocations] = useState("");
  const [showDiscoverySetup, setShowDiscoverySetup] = useState(false);
  const [selectedDiscoveryProviders, setSelectedDiscoveryProviders] = useState<string[]>(["OpenStreetMap / Overpass"]);
  const [discoveryLimit, setDiscoveryLimit] = useState(50);
  const [customDiscoveryLimit, setCustomDiscoveryLimit] = useState(false);
  const [campaignForm, setCampaignForm] = useState({
    name: "",
    industry: "Information Technology",
    location: "United States",
    country: "United States",
    description: "",
    states: "",
    cities: "",
    zip_codes: "",
    industries: "",
    sub_industries: "",
    keywords: "",
    excluded_keywords: "",
    require_website: false,
    decision_maker_departments: "Executive\nTechnology",
    decision_maker_titles: "",
    max_decision_makers_per_company: "3",
    company_sizes: [] as string[],
  });

  function openCreateCampaign() {
    setEditingCampaignId(null);
    setCampaignForm({
      name: "",
      industry: "Information Technology",
      location: "United States",
      country: "United States",
      description: "",
      states: "",
      cities: "",
      zip_codes: "",
      industries: "",
      sub_industries: "",
      keywords: "",
      excluded_keywords: "",
      require_website: false,
      decision_maker_departments: "Executive\nTechnology",
      decision_maker_titles: "",
      max_decision_makers_per_company: "3",
      company_sizes: [],
    });
    setError("");
    setShowCreate(true);
  }

  function openEditCampaign(campaign: Campaign) {
    const targeting = campaign.targeting || {};
    const lines = (values?: string[] | null) => (values || []).join("\n");
    setEditingCampaignId(campaign.id);
    setCampaignForm({
      name: campaign.name,
      industry: campaign.industry,
      location: campaign.location,
      country: targeting.country || campaign.location,
      description: campaign.description || "",
      states: lines(targeting.states),
      cities: lines(targeting.cities),
      zip_codes: lines(targeting.zip_codes),
      industries: lines(targeting.industries),
      sub_industries: lines(targeting.sub_industries),
      keywords: lines(targeting.keywords),
      excluded_keywords: lines(targeting.excluded_keywords),
      require_website: targeting.require_website === true,
      decision_maker_departments: lines(targeting.decision_maker_departments),
      decision_maker_titles: lines(targeting.decision_maker_titles),
      max_decision_makers_per_company: String(targeting.max_decision_makers_per_company || 3),
      company_sizes: targeting.company_sizes || [],
    });
    setError("");
    setShowCreate(true);
  }

  function closeCampaignEditor() {
    setShowCreate(false);
    setEditingCampaignId(null);
    setAiDraft(null);
  }

  async function askRingoAI(prompt: string) {
    if (askingAI) return;
    setAskingAI(true);
    setError("");
    try {
      const result = await api<{ draft: AICampaignDraft; model: string }>("/ai/campaign-draft", {
        method: "POST",
        body: JSON.stringify({ prompt }),
      });
      const draft = result.draft;
      const lines = (values?: string[]) => (values || []).join("\n");
      const focusNote = draft.website_focus === "no_website"
        ? " Focus: businesses without a website."
        : draft.website_focus === "weak_website"
          ? " Focus: businesses with slow or broken websites."
          : "";
      setEditingCampaignId(null);
      setCampaignForm({
        name: draft.name,
        industry: draft.industry,
        location: draft.location,
        country: draft.targeting.country || draft.location,
        description: `${draft.description || ""}${focusNote}`.trim(),
        states: lines(draft.targeting.states),
        cities: lines(draft.targeting.cities),
        zip_codes: "",
        industries: "",
        sub_industries: "",
        keywords: lines(draft.targeting.keywords),
        excluded_keywords: lines(draft.targeting.excluded_keywords),
        require_website: draft.targeting.require_website,
        decision_maker_departments: "Executive",
        decision_maker_titles: lines(draft.targeting.decision_maker_titles),
        max_decision_makers_per_company: "3",
        company_sizes: [],
      });
      setAiDraft({ prompt, model: result.model });
      setShowCreate(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "RINGO AI couldn't draft that campaign.");
    } finally {
      setAskingAI(false);
    }
  }

  async function moveLeadStage(leadId: number, stage: OutreachStage) {
    if (activeId === null) return;
    const current = leads.find((lead) => lead.id === leadId);
    if (!current || stageOf(current) === stage) return;
    const previous = current.outreach_stage || "new";
    setMovingLeadId(leadId);
    setLeads((items) => items.map((lead) => (lead.id === leadId ? { ...lead, outreach_stage: stage } : lead)));
    try {
      await api<Lead>(`/campaigns/${activeId}/leads/${leadId}/outreach`, {
        method: "PATCH",
        body: JSON.stringify({ stage }),
      });
      api<CampaignInsights>(`/campaigns/${activeId}/insights`).then(setInsights).catch(() => undefined);
    } catch (err) {
      setLeads((items) => items.map((lead) => (lead.id === leadId ? { ...lead, outreach_stage: previous } : lead)));
      setError(err instanceof Error ? err.message : "Could not update the pipeline stage.");
    } finally {
      setMovingLeadId(null);
    }
  }

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((open) => !open);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    const savedTheme = window.localStorage.getItem("ringo-theme");
    const savedFontStyle = window.localStorage.getItem("ringo-font-style");
    const savedDensity = window.localStorage.getItem("ringo-density");
    const auroraSeen = window.localStorage.getItem("ringo-aurora-v1") === "1";
    if (!auroraSeen) window.localStorage.setItem("ringo-aurora-v1", "1");
    const nextTheme: "light" | "dark" | "night" = !auroraSeen
      ? "dark"
      : savedTheme === "light" || savedTheme === "night" ? savedTheme : "dark";
    const nextFontStyle = ["modern", "clean", "classic", "editorial"].includes(savedFontStyle || "")
      ? savedFontStyle as "modern" | "clean" | "classic" | "editorial"
      : "modern";
    const nextDensity = savedDensity === "compact" ? "compact" : "comfortable";
    setTheme(nextTheme);
    setFontStyle(nextFontStyle);
    setDensity(nextDensity);
    document.documentElement.dataset.theme = nextTheme;
    document.documentElement.dataset.fontStyle = nextFontStyle;
    document.documentElement.dataset.density = nextDensity;
    const urlView = new URLSearchParams(window.location.search).get("view");
    if (urlView === "outreach" || urlView === "signals" || urlView === "autopilot") setActiveView(urlView);
  }, []);

  function applyTheme(nextTheme: "light" | "dark" | "night") {
    setTheme(nextTheme);
    document.documentElement.dataset.theme = nextTheme;
    window.localStorage.setItem("ringo-theme", nextTheme);
  }

  function applyFontStyle(nextFontStyle: "modern" | "clean" | "classic" | "editorial") {
    setFontStyle(nextFontStyle);
    document.documentElement.dataset.fontStyle = nextFontStyle;
    window.localStorage.setItem("ringo-font-style", nextFontStyle);
  }

  function applyDensity(nextDensity: "comfortable" | "compact") {
    setDensity(nextDensity);
    document.documentElement.dataset.density = nextDensity;
    window.localStorage.setItem("ringo-density", nextDensity);
  }

  function resetAppearance() {
    applyTheme("dark");
    applyFontStyle("modern");
    applyDensity("comfortable");
  }

  function toggleTheme() {
    applyTheme(theme === "light" ? "dark" : theme === "dark" ? "night" : "light");
  }

  const refreshOverview = useCallback(async () => {
    try {
      const [healthData, campaignData, summaryData, providerData, providerActivityData] = await Promise.all([
        api<{ status: string }>("/health"),
        api<Campaign[]>("/campaigns"),
        api<Summary>("/dashboard/summary"),
        api<{ providers: Provider[] }>("/providers"),
        api<ProviderActivity>("/provider-activity?days=30"),
      ]);

      setHealth(healthData.status === "ok" ? "online" : "offline");
      setCampaigns(campaignData);
      setSummary(summaryData);
      setProviders(providerData.providers || []);
      setProviderActivity(providerActivityData);
      setError("");

      setActiveId((current) => current ?? campaignData[0]?.id ?? null);
      api<AIStatus>("/ai/status").then(setAiStatus).catch(() => setAiStatus(null));
    } catch (err) {
      setHealth("offline");
      setError(err instanceof Error ? err.message : "Could not connect to the API.");
    }
  }, []);

  async function cancelDiscoveryRun(job: Job) {
    if (!activeId || cancellingJobId !== null) return;
    const confirmed = window.confirm(
      `Cancel discovery run #${job.id}? Any leads already saved will remain in the campaign.`
    );
    if (!confirmed) return;
    setCancellingJobId(job.id);
    setError("");
    try {
      await api<Job>(`/campaigns/${activeId}/jobs/${job.id}/cancel`, {
        method: "POST",
      });
      await refreshCampaign(activeId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not cancel this discovery run.");
    } finally {
      setCancellingJobId(null);
    }
  }

  const refreshCampaign = useCallback(async (id: number) => {
    try {
      // Big imported campaigns: the server searches every lead, the page shows the best 500 matches.
      const query = { ...leadQueryRef.current };
      const params = new URLSearchParams({ limit: "500" });
      if (query.search) params.set("search", query.search);
      if (query.crm !== "all") params.set("in_crm", query.crm === "in_crm" ? "true" : "false");
      if (query.tier !== "all") params.set("tier", query.tier);
      if (query.city !== "all") params.set("city", query.city);
      if (query.industry !== "all") params.set("industry", query.industry);
      const pages = Array.from({ length: Math.max(1, query.pages || 1) }, (_, page) => {
        const pageParams = new URLSearchParams(params);
        if (page > 0) pageParams.set("offset", String(page * 500));
        return api<Lead[]>(`/campaigns/${id}/leads?${pageParams.toString()}`);
      });
      const [jobData, ...leadPagesData] = await Promise.all([api<Job[]>(`/campaigns/${id}/jobs`), ...pages]);
      const seenLeadIds = new Set<number>();
      const leadData = leadPagesData.flat().filter((lead) => (seenLeadIds.has(lead.id) ? false : (seenLeadIds.add(lead.id), true)));
      setLeads(leadData);
      setServerSearch(query.search);
      setJobs(jobData);
      api<CampaignInsights>(`/campaigns/${id}/insights`)
        .then((data) => setInsights(data.campaign_id === id ? data : null))
        .catch(() => setInsights(null));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load campaign data.");
    }
  }, []);

  const loadActors = useCallback(async (
    searchText = "",
    sortBy = "popularity",
    freeOnly = false,
  ) => {
    setActorLoading(true);
    setActorError("");
    try {
      const params = new URLSearchParams({
        limit: "25",
        sort_by: sortBy,
        free_only: String(freeOnly),
      });
      if (searchText.trim()) params.set("search", searchText.trim());
      const result = await api<ApifyStoreResponse>(`/integrations/apify/store?${params.toString()}`);
      setActors(result.actors || []);
      setActorTotal(result.total || 0);
      setActorStoreLoaded(true);
    } catch (err) {
      setActorError(err instanceof Error ? err.message : "Could not load the Apify Store.");
      setActors([]);
      setActorTotal(0);
    } finally {
      setActorLoading(false);
    }
  }, []);

  const loadSavedActors = useCallback(async (campaignId: number) => {
    try {
      const result = await api<SavedApifyActor[]>(`/campaigns/${campaignId}/apify-actors`);
      setSavedActors(result || []);
    } catch (err) {
      setActorError(err instanceof Error ? err.message : "Could not load this campaign's saved Actors.");
      setSavedActors([]);
    }
  }, []);

  const loadActorPolicy = useCallback(async (campaignId: number) => {
    setActorPolicyLoading(true);
    setActorPolicyMessage("");
    try {
      const result = await api<ApifyExecutionPolicy>(`/campaigns/${campaignId}/apify-execution-policy`);
      setActorPolicy(result);
    } catch (err) {
      setActorPolicy(null);
      setActorPolicyMessage(err instanceof Error ? err.message : "Could not load Actor safety limits.");
    } finally {
      setActorPolicyLoading(false);
    }
  }, []);

  const loadActorExecutionStatus = useCallback(async (campaignId: number) => {
    setActorExecutionStatusMessage("");
    try {
      const result = await api<ApifyExecutionStatus>(`/campaigns/${campaignId}/apify-execution`);
      setActorExecutionStatus(result);
    } catch (err) {
      setActorExecutionStatus(null);
      setActorExecutionStatusMessage(err instanceof Error ? err.message : "Could not load execution status.");
    }
  }, []);

  const loadActorRunRequests = useCallback(async (campaignId: number) => {
    setActorRunRequestsLoading(true);
    setActorRunRequestMessage("");
    try {
      const result = await api<ApifyRunRequest[]>(`/campaigns/${campaignId}/apify-run-requests`);
      setActorRunRequests(result || []);
    } catch (err) {
      setActorRunRequests([]);
      setActorRunRequestMessage(err instanceof Error ? err.message : "Could not load Actor approval requests.");
    } finally {
      setActorRunRequestsLoading(false);
    }
  }, []);

  const loadActorSpendLedger = useCallback(async (campaignId: number) => {
    if (user.role !== "owner") {
      setActorSpendLedger([]);
      return;
    }
    setActorSpendLedgerLoading(true);
    try {
      const result = await api<ApifySpendLedgerEntry[]>(`/campaigns/${campaignId}/apify-spend-ledger`);
      setActorSpendLedger(result || []);
    } catch {
      setActorSpendLedger([]);
    } finally {
      setActorSpendLedgerLoading(false);
    }
  }, [user.role]);

  async function requestActorApproval(actor: SavedApifyActor) {
    const campaignId = activeId;
    if (campaignId === null || !actorPolicy?.allowed_actor_ids.includes(actor.actor_id)) return;
    setActorRunRequestSavingId(actor.actor_id);
    setActorRunRequestMessage("");
    try {
      const request = await api<ApifyRunRequest>(
        `/campaigns/${campaignId}/apify-run-requests`,
        {
          method: "POST",
          body: JSON.stringify({
            actor_id: actor.actor_id,
            idempotency_key: crypto.randomUUID(),
            request_note: "Prepared from the saved campaign Actor input configuration.",
          }),
        }
      );
      setActorRunRequests((current) => [
        request,
        ...current.filter((item) => item.id !== request.id),
      ]);
      setActorRunRequestMessage("Approval requested. Approve it below to queue the run.");
    } catch (err) {
      setActorRunRequestMessage(err instanceof Error ? err.message : "Could not create the Actor approval request.");
    } finally {
      setActorRunRequestSavingId(null);
    }
  }

  async function reviewActorRequest(request: ApifyRunRequest, action: "approve" | "reject" | "cancel") {
    const campaignId = activeId;
    if (campaignId === null || user.role !== "owner") return;
    setActorRunActionId(request.id);
    setActorRunRequestMessage("");
    try {
      let updated: ApifyRunRequest;
      if (action === "approve") {
        updated = await api<ApifyRunRequest>(
          `/campaigns/${campaignId}/apify-run-requests/${request.id}/approve`,
          { method: "POST", body: JSON.stringify({ approval_note: "Owner approved in RINGO." }) }
        );
      } else if (action === "reject") {
        updated = await api<ApifyRunRequest>(
          `/campaigns/${campaignId}/apify-run-requests/${request.id}/reject`,
          { method: "POST", body: JSON.stringify({ reason: "Not approved by campaign owner." }) }
        );
      } else {
        updated = await api<ApifyRunRequest>(
          `/campaigns/${campaignId}/apify-run-requests/${request.id}/cancel`,
          { method: "POST" }
        );
      }
      setActorRunRequests((current) => current.map((item) => item.id === request.id ? updated : item));
      setActorRunRequestMessage(
        action === "approve"
          ? "Approved and queued. The run starts within a few seconds and results are added to leads when it finishes."
          : action === "reject"
            ? "Approval request rejected."
            : "Request cancelled and any reservation released."
      );
      await Promise.all([loadActorPolicy(campaignId), loadActorSpendLedger(campaignId)]);
    } catch (err) {
      setActorRunRequestMessage(err instanceof Error ? err.message : "Could not update the Actor approval request.");
    } finally {
      setActorRunActionId(null);
    }
  }

  async function toggleCampaignActorExecution(enabled: boolean) {
    const campaignId = activeId;
    if (campaignId === null || user.role !== "owner") return;
    const phrase = enabled ? "ENABLE RINGO APIFY EXECUTION" : "DISABLE RINGO APIFY EXECUTION";
    const entered = window.prompt(`To ${enabled ? "enable" : "disable"} this campaign's Apify execution, type exactly:\n\n${phrase}`);
    if (entered !== phrase) return;
    setActorExecutionToggleSaving(true);
    setActorPolicyMessage("");
    try {
      await api<ApifyExecutionStatus>(`/campaigns/${campaignId}/apify-execution`, {
        method: "POST",
        body: JSON.stringify({
          enabled,
          confirmation: entered,
          note: enabled
            ? "Owner explicitly enabled this campaign after reviewing its execution controls."
            : "Owner explicitly disabled this campaign and requested running Actors be aborted.",
        }),
      });
      setActorPolicyMessage(enabled
        ? "Campaign execution gate enabled. Only individually approved requests can be dispatched by the separately deployed worker."
        : "Campaign execution gate disabled. Abort requests were sent for any tracked running Actors.");
      await Promise.all([
        loadActorExecutionStatus(campaignId),
        loadActorPolicy(campaignId),
        loadActorRunRequests(campaignId),
        loadActorSpendLedger(campaignId),
      ]);
    } catch (err) {
      setActorPolicyMessage(err instanceof Error ? err.message : "Could not update campaign execution.");
      await loadActorExecutionStatus(campaignId);
    } finally {
      setActorExecutionToggleSaving(false);
    }
  }

  async function abortActorRun(request: ApifyRunRequest) {
    const campaignId = activeId;
    if (campaignId === null || user.role !== "owner" || !request.apify_run_id) return;
    if (!window.confirm(`Abort the tracked Apify run for "${request.actor_title}"? The worker will still reconcile any confirmed charge.`)) return;
    setActorRunActionId(request.id);
    try {
      const result = await api<{ apify_status: string }>(
        `/campaigns/${campaignId}/apify-run-requests/${request.id}/abort`,
        { method: "POST" }
      );
      setActorRunRequestMessage(`Abort requested. Apify reports ${result.apify_status}; final billing will be reconciled after completion.`);
      await loadActorRunRequests(campaignId);
    } catch (err) {
      setActorRunRequestMessage(err instanceof Error ? err.message : "Could not abort this Actor run.");
    } finally {
      setActorRunActionId(null);
    }
  }

  async function importActorDataset(request: ApifyRunRequest) {
    const campaignId = activeId;
    if (campaignId === null || user.role !== "owner") return;
    setActorRunActionId(request.id);
    try {
      const result = await api<{ result: { inserted: number; updated: number; skipped: number } }>(
        `/campaigns/${campaignId}/apify-run-requests/${request.id}/import-dataset`,
        { method: "POST" }
      );
      setActorRunRequestMessage(
        `Dataset imported: ${result.result.inserted} new, ${result.result.updated} merged, ${result.result.skipped} skipped. Imported companies remain unqualified for review.`
      );
      await refreshCampaign(campaignId);
    } catch (err) {
      setActorRunRequestMessage(err instanceof Error ? err.message : "Could not import the Apify dataset.");
    } finally {
      setActorRunActionId(null);
    }
  }

  async function refreshActorRunStatus(request: ApifyRunRequest) {
    const campaignId = activeId;
    if (campaignId === null || !request.apify_run_id || user.role !== "owner") return;
    setActorRunRefreshingId(request.id);
    try {
      const live = await api<ApifyLiveRunStatus>(
        `/campaigns/${campaignId}/apify-run-requests/${request.id}/status`
      );
      setActorLiveRunStatuses((current) => ({ ...current, [request.id]: live }));
      setActorRunRequestMessage(
        live.terminal
          ? live.reconciliation_ready
            ? `Apify reports ${live.apify_run.status}. Its cost figures are ready for owner reconciliation.`
            : "Apify reports completion, but its cost figures may still be settling."
          : `Apify reports ${live.apify_run.status}.`
      );
    } catch (err) {
      setActorRunRequestMessage(err instanceof Error ? err.message : "Could not refresh this Apify run.");
    } finally {
      setActorRunRefreshingId(null);
    }
  }

  async function reconcileActorRun(request: ApifyRunRequest) {
    const campaignId = activeId;
    if (campaignId === null || !request.apify_run_id || user.role !== "owner") return;
    setActorRunReconcilingId(request.id);
    try {
      const result = await api<ApifyLiveRunStatus>(
        `/campaigns/${campaignId}/apify-run-requests/${request.id}/reconcile`,
        { method: "POST" }
      );
      setActorRunRequests((current) => current.map((item) =>
        item.id === request.id ? result.request : item
      ));
      setActorLiveRunStatuses((current) => ({ ...current, [request.id]: result }));
      setActorRunRequestMessage(
        `Actual Apify charge reconciled: ${(result.request.actual_cost_usd ?? 0).toFixed(4)}. The spend ledger has been updated.`
      );
      await Promise.all([loadActorPolicy(campaignId), loadActorSpendLedger(campaignId)]);
    } catch (err) {
      setActorRunRequestMessage(err instanceof Error ? err.message : "Could not reconcile Apify run billing.");
    } finally {
      setActorRunReconcilingId(null);
    }
  }

  const loadActorUsage = useCallback(async () => {
    setActorUsageLoading(true);
    setActorUsageMessage("");
    try {
      const result = await api<ApifyAccountUsage>("/integrations/apify/usage");
      setActorUsage(result);
    } catch (err) {
      setActorUsage(null);
      setActorUsageMessage(err instanceof Error ? err.message : "Could not read Apify account usage.");
    } finally {
      setActorUsageLoading(false);
    }
  }, []);

  async function saveActorPolicy() {
    const campaignId = activeId;
    if (campaignId === null || !actorPolicy || user.role !== "owner") return;
    setActorPolicySaving(true);
    setActorPolicyMessage("");
    try {
      const payload = {
        free_only: actorPolicy.free_only,
        max_cost_usd: Number(actorPolicy.max_cost_usd),
        campaign_budget_usd: Number(actorPolicy.campaign_budget_usd),
        max_concurrent_runs: Number(actorPolicy.max_concurrent_runs),
        max_runtime_seconds: Number(actorPolicy.max_runtime_seconds),
        max_memory_mb: Number(actorPolicy.max_memory_mb),
        max_result_items: Number(actorPolicy.max_result_items),
        allowed_actor_ids: actorPolicy.allowed_actor_ids,
        allowed_pricing_models: actorPolicy.allowed_pricing_models,
      };
      const result = await api<ApifyExecutionPolicy>(
        `/campaigns/${campaignId}/apify-execution-policy`,
        { method: "PUT", body: JSON.stringify(payload) }
      );
      setActorPolicy(result);
      setActorPolicyMessage("Safety limits saved. For safety, changing campaign limits locks execution until the owner explicitly enables it again.");
      await Promise.all([
        loadActorExecutionStatus(campaignId),
        loadActorRunRequests(campaignId),
        loadActorSpendLedger(campaignId),
      ]);
    } catch (err) {
      setActorPolicyMessage(err instanceof Error ? err.message : "Could not save Actor safety limits.");
    } finally {
      setActorPolicySaving(false);
    }
  }

  useEffect(() => {
    if (activeView === "actors" && !actorStoreLoaded) {
      void loadActors("", "popularity", false);
    }
  }, [activeView, actorStoreLoaded, loadActors]);

  useEffect(() => {
    if (activeView === "actors" && activeId !== null) {
      void loadSavedActors(activeId);
    } else if (activeView === "actors") {
      setSavedActors([]);
    }
  }, [activeView, activeId, loadSavedActors]);

  useEffect(() => {
    if (activeView === "actors" && activeId !== null) {
      void loadActorExecutionStatus(activeId);
      void loadActorPolicy(activeId);
    } else {
      setActorPolicy(null);
      setActorExecutionStatus(null);
    }
  }, [activeView, activeId, loadActorExecutionStatus, loadActorPolicy]);

  // Live refresh while a Run now job is queued or running; refresh leads when one finishes.
  const activeRunKey = actorRunRequests
    .filter((item) => ["APPROVED_STAGED", "STARTING", "RUNNING"].includes(item.status))
    .map((item) => item.id)
    .join(",");
  useEffect(() => {
    if (activeView !== "actors" || activeId === null || !activeRunKey) return;
    const campaignId = activeId;
    const watching = new Set(activeRunKey.split(",").map(Number));
    const timer = window.setInterval(async () => {
      try {
        const fresh = await api<ApifyRunRequest[]>(`/campaigns/${campaignId}/apify-run-requests`);
        setActorRunRequests(fresh || []);
        const finished = (fresh || []).some((item) => watching.has(item.id) && !["APPROVED_STAGED", "STARTING", "RUNNING"].includes(item.status));
        if (finished) {
          void refreshCampaign(campaignId);
          void loadActorPolicy(campaignId);
          void loadActorSpendLedger(campaignId);
          void loadActorExecutionStatus(campaignId);
        }
      } catch {
        /* keep polling */
      }
    }, 5000);
    return () => window.clearInterval(timer);
  }, [activeView, activeId, activeRunKey, refreshCampaign, loadActorPolicy, loadActorSpendLedger, loadActorExecutionStatus]);

  useEffect(() => {
    if (activeView === "actors" && activeId !== null) {
      void loadActorRunRequests(activeId);
      void loadActorSpendLedger(activeId);
    } else {
      setActorRunRequests([]);
      setActorSpendLedger([]);
      setActorExecutionStatus(null);
    }
  }, [activeView, activeId, loadActorRunRequests, loadActorSpendLedger]);

  // Depend on the boolean, not the providers array: providers refreshes every few seconds.
  const apifyConfigured = providers.some((provider) => provider.name === "Apify Actors" && provider.configured);
  useEffect(() => {
    if (activeView !== "actors") return;
    if (apifyConfigured) {
      void loadActorUsage();
    } else {
      setActorUsage(null);
      setActorUsageMessage("Connect APIFY_API_TOKEN to view account-wide Apify usage.");
    }
  }, [activeView, apifyConfigured, loadActorUsage]);

  useEffect(() => {
    setSelectedActorInputId(null);
    setSelectedActorSchema(null);
    setActorSchemaMessage("");
    setActorConfigDraft("{}");
    setActorLiveRunStatuses({});
  }, [activeId]);

  async function toggleActorShortlist(actor: ApifyActor) {
    const campaignId = activeId;
    if (campaignId === null) {
      setActorError("Create a campaign or select one before saving Actors.");
      return;
    }
    const existing = savedActors.find((item) => item.actor_id === actor.id);
    setSavingActorId(actor.id);
    setActorError("");
    try {
      if (existing) {
        await api<void>(`/campaigns/${campaignId}/apify-actors/${encodeURIComponent(actor.id)}`, {
          method: "DELETE",
        });
      } else {
        await api<SavedApifyActor>(`/campaigns/${campaignId}/apify-actors`, {
          method: "POST",
          body: JSON.stringify({
            actor_id: actor.id,
            title: actor.title,
            name: actor.name,
            username: actor.username,
            actor_url: actor.url,
            description: actor.description,
            categories: actor.categories,
            pricing_model: actor.pricing_model,
            total_runs: actor.total_runs,
            total_users: actor.total_users,
            modified_at: actor.modified_at,
            rating: actor.rating ?? null,
            review_count: actor.review_count,
          }),
        });
      }
      await loadSavedActors(campaignId);
    } catch (err) {
      setActorError(err instanceof Error ? err.message : "Could not update the campaign Actor shortlist.");
    } finally {
      setSavingActorId(null);
    }
  }
  
  async function removeSavedActor(actorId: string) {
    const campaignId = activeId;
    if (campaignId === null) return;
    setSavingActorId(actorId);
    setActorError("");
    try {
      await api<void>(`/campaigns/${campaignId}/apify-actors/${encodeURIComponent(actorId)}`, {
        method: "DELETE",
      });
      await Promise.all([
        loadSavedActors(campaignId),
        loadActorPolicy(campaignId),
        loadActorRunRequests(campaignId),
        loadActorSpendLedger(campaignId),
      ]);
      if (selectedActorInputId === actorId) {
        setSelectedActorInputId(null);
        setSelectedActorSchema(null);
        setActorSchemaMessage("");
        setActorConfigDraft("{}");
      }
    } catch (err) {
      setActorError(err instanceof Error ? err.message : "Could not remove this Actor from the campaign.");
    } finally {
      setSavingActorId(null);
    }
  }

  async function inspectActorInput(actor: SavedApifyActor) {
    const campaignId = activeId;
    if (campaignId === null) return;
    setActorSchemaLoadingId(actor.actor_id);
    setActorError("");
    setActorSchemaMessage("");
    setSelectedActorInputId(actor.actor_id);
    setSelectedActorSchema(null);
    setActorConfigDraft(JSON.stringify(actor.input_config || {}, null, 2));
    try {
      const result = await api<ApifyInputSchemaResponse>(
        `/campaigns/${campaignId}/apify-actors/${encodeURIComponent(actor.actor_id)}/input-schema`
      );
      setSelectedActorSchema(result.input_schema);
      setActorSchemaMessage(result.message);
      const safeDefaults = Object.fromEntries(
        Object.entries(result.input_schema?.properties || {})
          .filter(([, field]) => !field.isSecret && field.default !== undefined)
          .map(([key, field]) => [key, field.default])
      );
      if (!Object.keys(actor.input_config || {}).length && Object.keys(safeDefaults).length) {
        setActorConfigDraft(JSON.stringify(safeDefaults, null, 2));
      }
      await loadSavedActors(campaignId);
    } catch (err) {
      setActorSchemaMessage(err instanceof Error ? err.message : "Could not inspect this Actor's input schema.");
    } finally {
      setActorSchemaLoadingId(null);
    }
  }

  async function saveActorInputConfig() {
    const campaignId = activeId;
    if (campaignId === null || selectedActorInputId === null || !selectedActorSchema) return;
    let parsed: Record<string, unknown>;
    try {
      const value = JSON.parse(actorConfigDraft);
      if (!value || Array.isArray(value) || typeof value !== "object") {
        throw new Error("The configuration must be a JSON object.");
      }
      parsed = value as Record<string, unknown>;
    } catch (err) {
      setActorError(err instanceof Error ? err.message : "Enter valid JSON.");
      return;
    }
    setActorConfigSaving(true);
    setActorError("");
    try {
      const result = await api<ApifyInputConfigResponse>(
        `/campaigns/${campaignId}/apify-actors/${encodeURIComponent(selectedActorInputId)}/input-config`,
        { method: "PUT", body: JSON.stringify({ input_config: parsed }) }
      );
      setSavedActors((current) => current.map((actor) =>
        actor.actor_id === selectedActorInputId
          ? { ...actor, input_config: result.input_config }
          : actor
      ));
      setActorSchemaMessage("Campaign input configuration saved. Actor execution remains disabled.");
    } catch (err) {
      setActorError(err instanceof Error ? err.message : "Could not save the Actor input configuration.");
    } finally {
      setActorConfigSaving(false);
    }
  }


  useEffect(() => {
    void refreshOverview();
  }, [refreshOverview]);

  useEffect(() => {
    if (activeId !== null) void refreshCampaign(activeId);
    else {
      setLeads([]);
      setJobs([]);
    }
  }, [activeId, refreshCampaign]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      void refreshOverview();
      if (activeId !== null) void refreshCampaign(activeId);
    }, 8000);

    return () => window.clearInterval(timer);
  }, [activeId, refreshOverview, refreshCampaign]);

  const activeCampaign = campaigns.find((item) => item.id === activeId) || null;
  const activeCampaignLeadCount = activeCampaign?.lead_count || 0;

  const activeJob = jobs.find(
    (job) => job.status === "running" || job.status === "queued" || job.status === "cancelling"
  ) || null;

  const geoapifySupportedIndustries = new Set([
    "electrician",
    "electrical",
    "electrical contractor",
    "electrical contractors",
    "service.electrician",
    "it services",
    "information technology",
  ]);
  const geoapifyUnsupportedIndustries = Array.from(new Set([
    activeCampaign?.industry,
    ...(activeCampaign?.targeting?.industries || []),
    ...(activeCampaign?.targeting?.sub_industries || []),
  ].filter((industry): industry is string => (
    !!industry && !["general", "other"].includes(industry.trim().toLowerCase())
  )))).filter((industry) => (
    !geoapifySupportedIndustries.has(industry.trim().toLowerCase())
  ));

  useEffect(() => {
    setSelectedLeadIds([]);
    setSelectedLead(null);
    setExpandedDecisionMakersLead(null);
    setDeleteMessage("");
  }, [activeId, search, statusFilter, websiteFilter, crmFilter, tierFilter, cityFilter, industryFilter]);

  useEffect(() => {
    setCityFilter("all");  // each campaign has its own cities and industries
    setCampaignCities([]);
    setIndustryFilter("all");
    setIndustryChipGroup(null);
    setCampaignIndustries([]);
    setLeadPages(1);
    leadQueryRef.current = { ...leadQueryRef.current, pages: 1 };
  }, [activeId]);

  async function loadMoreLeads() {
    if (activeId === null || leadPages >= 20) return;
    const pages = leadPages + 1;
    leadQueryRef.current = { ...leadQueryRef.current, pages };
    setLeadPages(pages);
    setLoadingMoreLeads(true);
    try {
      await refreshCampaign(activeId);
    } finally {
      setLoadingMoreLeads(false);
    }
  }

  useEffect(() => {
    // city list for the filter, biggest cities first (reloads when the campaign grows)
    if (activeId === null) return;
    let alive = true;
    const cityQuery = industryFilter !== "all" ? `?industry=${encodeURIComponent(industryFilter)}` : "";
    api<{ city: string; region: string | null; count: number }[]>(`/campaigns/${activeId}/cities${cityQuery}`)
      .then((rows) => { if (alive) setCampaignCities(rows || []); })
      .catch(() => { if (alive) setCampaignCities([]); });
    return () => { alive = false; };
  }, [activeId, activeCampaignLeadCount, industryFilter]);

  useEffect(() => {
    // industry list (Roofing, HVAC…) with counts for the chosen city
    if (activeId === null) return;
    let alive = true;
    const industryQuery = cityFilter !== "all" ? `?city=${encodeURIComponent(cityFilter)}` : "";
    api<IndustryCount[]>(`/campaigns/${activeId}/industries${industryQuery}`)
      .then((rows) => { if (alive) setCampaignIndustries(rows || []); })
      .catch(() => { if (alive) setCampaignIndustries([]); });
    return () => { alive = false; };
  }, [activeId, activeCampaignLeadCount, cityFilter]);

  useEffect(() => {
    const next = { search: search.trim(), crm: crmFilter, tier: tierFilter, city: cityFilter, industry: industryFilter, pages: 1 };
    const current = leadQueryRef.current;
    if (current.search === next.search && current.crm === next.crm && current.tier === next.tier && current.city === next.city && current.industry === next.industry) return;
    setLeadPages(1);
    const timer = window.setTimeout(() => {
      leadQueryRef.current = next;
      if (activeId !== null) void refreshCampaign(activeId);
    }, 350);
    return () => window.clearTimeout(timer);
  }, [search, crmFilter, tierFilter, cityFilter, industryFilter, activeId, refreshCampaign]);

  const crmLinks = useCrmLinks(activeId, crmVersion);

  const filteredLeads = useMemo(() => {
    return leads.filter((lead) => {
      const peopleText = (lead.decision_makers || [])
        .map((person) => `${person.name || ""} ${person.title || ""}`)
        .join(" ");

      const haystack = [
        lead.company_name, lead.city, lead.region, lead.country,
        lead.industry, peopleText,
      ].join(" ").toLowerCase();

      const term = search.trim();
      // once the server has answered for this search it is the authority (it also searches emails and import notes)
      const matchesSearch = !term || (serverSearch === term ? true : haystack.includes(term.toLowerCase()));
      const isInCrm = (crmLinks[lead.id] || []).some((link) => !link.deleted);
      const matchesCrm = crmFilter === "all" || (crmFilter === "in_crm" ? isInCrm : !isInCrm);
      const matchesTier = tierFilter === "all" || (lead.outreach_note || "").startsWith(TIER_PREFIX[tierFilter] || "");
      const matchesCity = cityFilter === "all" || (lead.city || "").trim().toLowerCase() === cityFilter.toLowerCase();
      const matchesIndustry = industryFilter === "all" || (lead.industry || "").trim().toLowerCase() === industryFilter.toLowerCase();
      const matchesStatus = statusFilter === "active"
        ? lead.status !== "company_only"
        : statusFilter === "all" || lead.status === statusFilter;
      const matchesWebsite = websiteFilter === "all"
        || lead.website_status === websiteFilter
        || (websiteFilter === "no_website_listed" && !lead.website);

      return matchesSearch && matchesStatus && matchesWebsite && matchesCrm && matchesTier && matchesCity && matchesIndustry;
    });
  }, [leads, search, serverSearch, statusFilter, websiteFilter, crmFilter, tierFilter, cityFilter, industryFilter, crmLinks]);

  const prospectFiltersActive = !!search.trim() || statusFilter !== "active" || websiteFilter !== "all" || crmFilter !== "all"
    || tierFilter !== "all" || cityFilter !== "all" || industryFilter !== "all";
  function clearProspectFilters() {
    setSearch(""); setStatusFilter("active"); setWebsiteFilter("all"); setCrmFilter("all");
    setTierFilter("all"); setCityFilter("all"); setIndustryFilter("all");
  }
  const cityOptions = cityFilter !== "all" && !campaignCities.some((item) => item.city.toLowerCase() === cityFilter.toLowerCase())
    ? [{ city: cityFilter, region: null, count: 0 }, ...campaignCities] : campaignCities;
  const industryOptions = industryFilter !== "all" && !campaignIndustries.some((item) => item.industry.toLowerCase() === industryFilter.toLowerCase())
    ? [{ industry: industryFilter, count: 0 }, ...campaignIndustries] : campaignIndustries;
  const industryTotal = campaignIndustries.reduce((sum, item) => sum + item.count, 0);
  const industryGroups = groupIndustries(industryOptions);
  const selectedIndustryGroup = industryFilter === "all" ? null : (INDUSTRY_GROUP_OF.get(industryFilter.toLowerCase()) || "Other");
  const activeIndustryGroup = industryGroups.find((group) => group.label === industryChipGroup)
    || industryGroups.find((group) => group.label === selectedIndustryGroup)
    || industryGroups[0] || null;

  const activeLead = selectedLead === null ? null : leads.find((lead) => lead.id === selectedLead) || null;
  const canSelectLeads = user.role === "owner" || user.role === "cofounder";

  async function copyLeadValue(value: string, label: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedLeadValue(label);
      window.setTimeout(() => setCopiedLeadValue((current) => current === label ? null : current), 1600);
    } catch {
      setError("Clipboard access was blocked by your browser. Please copy the value manually.");
    }
  }

  const allVisibleLeadsSelected = filteredLeads.length > 0
    && filteredLeads.every((lead) => selectedLeadIds.includes(lead.id));

  function toggleVisibleLeadSelection() {
    const visibleIds = filteredLeads.map((lead) => lead.id);
    if (visibleIds.every((id) => selectedLeadIds.includes(id))) {
      setSelectedLeadIds((current) => current.filter((id) => !visibleIds.includes(id)));
      return;
    }
    if (visibleIds.length > 100) {
      setError("Narrow the current filters to 100 prospects or fewer before using Select all.");
      return;
    }
    setSelectedLeadIds(visibleIds);
    setDeleteMessage("");
  }

  function toggleLeadSelection(leadId: number) {
    const alreadySelected = selectedLeadIds.includes(leadId);
    if (!alreadySelected && selectedLeadIds.length >= 100) {
      setError("You can select up to 100 prospects per bulk action. Clear some selections first.");
      return;
    }
    setSelectedLeadIds((current) => alreadySelected
      ? current.filter((id) => id !== leadId)
      : [...current, leadId]);
    setDeleteMessage("");
  }

  async function deleteSelectedLeads() {
    if (activeId === null || selectedLeadIds.length === 0 || user.role !== "owner") return;
    const count = selectedLeadIds.length;
    const confirmed = window.confirm(
      "Permanently delete " + count + " selected prospect" + (count === 1 ? "" : "s") +
      " from this campaign? This cannot be undone. Discovery history will remain intact."
    );
    if (!confirmed) return;

    setDeletingLeads(true);
    setDeleteMessage("");
    setError("");
    try {
      const result = await api<{ deleted_count: number }>(`/campaigns/${activeId}/leads`, {
        method: "DELETE",
        body: JSON.stringify({ ids: selectedLeadIds }),
      });
      setSelectedLeadIds([]);
      setDeleteMessage(result.deleted_count + " prospect" + (result.deleted_count === 1 ? "" : "s") + " deleted successfully.");
      await Promise.all([refreshCampaign(activeId), refreshOverview()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not delete the selected prospects.");
    } finally {
      setDeletingLeads(false);
    }
  }

  const peopleCount = leads.reduce(
    (total, lead) => total + (lead.decision_makers?.length || 0), 0
  );

  async function runWebsiteOpportunityCheck() {
    if (activeId === null || checkingWebsites) return;
    setCheckingWebsites(true);
    setWebsiteCheckMessage("");
    setError("");
    try {
      const result = await api<{ checked: number; counts: Record<string, number>; note: string }>(
        `/campaigns/${activeId}/website-opportunities/check`, { method: "POST" }
      );
      setWebsiteCheckMessage(
        `Checked ${result.checked} prospects: ${result.counts.has_website || 0} listed URLs responding, ${result.counts.listed_url_unavailable || 0} listed URLs unavailable (official domain unverified), ${result.counts.verification_pending || 0} pending. RINGO does not label a company website broken from a dead listing URL alone.`
      );
      await refreshCampaign(activeId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Website checks could not be completed.");
    } finally {
      setCheckingWebsites(false);
    }
  }

  async function runOfficialDomainDiscovery() {
    if (activeId === null || discoveringDomains) return;
    setDiscoveringDomains(true);
    setDomainDiscoveryMessage("");
    setError("");
    try {
      const result = await api<{
        checked: number;
        counts: Record<string, number>;
        note: string;
      }>(`/campaigns/${activeId}/website-opportunities/discover-domains`, { method: "POST" });
      const counts = result.counts || {};
      setDomainDiscoveryMessage(
        `Searched ${result.checked} prospects: ${counts.discovered || 0} official domains verified, ${counts.candidate_needs_review || 0} candidates need review, ${counts.candidate_unavailable || 0} candidates could not be verified, ${counts.no_match || 0} no public-listing match, ${counts.provider_unavailable || 0} lookups unavailable, ${counts.skipped_verified || 0} already verified.`
      );
      await refreshCampaign(activeId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Official-domain discovery could not be completed.");
    } finally {
      setDiscoveringDomains(false);
    }
  }

  async function runWebsiteQualityAnalysis() {
    if (activeId === null || analyzingWebsiteQuality) return;
    setAnalyzingWebsiteQuality(true);
    setWebsiteQualityMessage("");
    setError("");
    try {
      const result = await api<{ checked: number; counts: Record<string, number>; note: string }>(
        `/campaigns/${activeId}/website-opportunities/analyze`, { method: "POST" }
      );
      setWebsiteQualityMessage(
        `Analyzed ${result.checked} websites: ${result.counts.needs_improvement || 0} with measurable improvement signals, ${result.counts.no_major_issue_detected || 0} with no major Lighthouse signal, ${result.counts.pending || 0} pending.`
      );
      await refreshCampaign(activeId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Website quality analysis could not be completed.");
    } finally {
      setAnalyzingWebsiteQuality(false);
    }
  }

  async function refreshAll() {
    setRefreshing(true);
    await refreshOverview();
    if (activeId !== null) await refreshCampaign(activeId);
    setRefreshing(false);
  }

  async function saveCampaign(event: FormEvent) {
    event.preventDefault();
    const isEditing = editingCampaignId !== null;
    setSaving(true);
    setError("");

    try {
      const splitLines = (value: string) =>
        value.split(/\r?\n/).map((item) => item.trim()).filter(Boolean);

      const targeting = {
        country: campaignForm.country.trim() || null,
        states: splitLines(campaignForm.states),
        cities: splitLines(campaignForm.cities),
        zip_codes: splitLines(campaignForm.zip_codes),
        industries: splitLines(campaignForm.industries),
        sub_industries: splitLines(campaignForm.sub_industries),
        keywords: splitLines(campaignForm.keywords),
        excluded_keywords: splitLines(campaignForm.excluded_keywords),
        require_website: campaignForm.require_website,
        company_sizes: campaignForm.company_sizes,
        decision_maker_departments: splitLines(
          campaignForm.decision_maker_departments
        ),
        decision_maker_titles: splitLines(
          campaignForm.decision_maker_titles
        ),
        max_decision_makers_per_company: Math.max(
          1,
          Math.min(10, Number(campaignForm.max_decision_makers_per_company) || 3)
        ),
      };

      const payload = {
        name: campaignForm.name.trim(),
        industry: campaignForm.industry,
        location: campaignForm.country.trim() || campaignForm.location,
        description: campaignForm.description,
        targeting,
      };

      const saved = await api<Campaign>(
        isEditing ? `/campaigns/${editingCampaignId}` : "/campaigns",
        {
          method: isEditing ? "PUT" : "POST",
          body: JSON.stringify(payload),
        }
      );

      await refreshOverview();
      setActiveId(saved.id);
      if (!isEditing) setActiveView("leads");
      closeCampaignEditor();

      setCampaignForm({
        name: "",
        industry: "Information Technology",
        location: "United States",
        country: "United States",
        description: "",
        states: "",
        cities: "",
        zip_codes: "",
        industries: "",
        sub_industries: "",
        keywords: "",
        excluded_keywords: "",
        require_website: false,
        decision_maker_departments: "Executive\nTechnology",
        decision_maker_titles: "",
        max_decision_makers_per_company: "3",
        company_sizes: [],
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : (isEditing ? "Could not update campaign." : "Could not create campaign."));
    } finally {
      setSaving(false);
    }
  }

  async function runDiscovery() {
    if (!activeId) return;
    if (selectedDiscoveryProviders.length === 0) {
      setError("Choose at least one discovery platform before running.");
      return;
    }

    if (
      !Number.isInteger(discoveryLimit) ||
      discoveryLimit < 1 ||
      discoveryLimit > 1000
    ) {
      setError("Lead limit must be a whole number between 1 and 1,000.");
      return;
    }

    setRunning(true);
    setError("");

    try {
      const locations = searchLocations
        .split(/\r?\n/)
        .map((value) => value.trim())
        .filter(Boolean);

      if (locations.length > 10) {
        throw new Error("Maximum 10 locations per discovery run.");
      }

      await api<Job>(`/campaigns/${activeId}/runs`, {
        method: "POST",
        body: JSON.stringify({
          limit: discoveryLimit,
          locations,
          providers: selectedDiscoveryProviders,
        }),
      });

      setShowDiscoverySetup(false);
      setActiveView("activity");
      await refreshCampaign(activeId);
      await refreshOverview();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start discovery.");
    } finally {
      setRunning(false);
    }
  }

  async function findBusinessEmails() {
    const campaignId = activeId;
    if (!campaignId || !leads.length) return;
    if (
      findingHunterPersonKey !== null ||
      enrichingHunter ||
      enrichingHunterLeadId !== null ||
      enrichingHunterSelection ||
      enrichingDecisionMakers ||
      enrichingDecisionMakerLeadId !== null ||
      enrichingDecisionMakerSelection ||
      running ||
      activeJob
    ) return;
    const hunterReady = providers.some((p) => p.name === "Hunter.io" && p.implemented && p.configured);
    if (!hunterReady) {
      setHunterMessage("Hunter is not configured. Add HUNTER_API_KEY to the RINGO backend environment.");
      return;
    }
    const domains = new Set(leads.filter((lead) => lead.website).map((lead) =>
      lead.website!.replace(/^https?:\/\//i, "").replace(/^www\./i, "").split(/[/?#]/)[0].toLowerCase()
    ).filter(Boolean));
    const companyLimit = Math.min(25, domains.size);
    if (!companyLimit) {
      setHunterMessage("No company websites are available for email discovery.");
      return;
    }
    if (!window.confirm(`Search Hunter.io for business emails at up to ${companyLimit} company domains? Hunter may charge one search credit for each domain returning 1–10 emails. RINGO caches positive and empty results for 30 days. Continue?`)) return;
    setEnrichingHunter(true);
    setHunterMessage("");
    setError("");
    try {
      const result = await api<{domains_searched:number;cache_hits:number;emails_found:number;emails_added:number;estimated_credits:number;errors:number}>(
        `/campaigns/${campaignId}/hunter-domain-search?limit=${companyLimit}`, {method:"POST"}
      );
      await Promise.all([refreshCampaign(campaignId), refreshOverview()]);
      setHunterMessage(`Hunter checked ${result.domains_searched} new domains (${result.cache_hits} cached), found ${result.emails_found} emails and added ${result.emails_added}. Estimated search credits: ${result.estimated_credits}. ${result.errors} errors.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Hunter email discovery failed.");
    } finally {
      setEnrichingHunter(false);
    }
  }

  async function findHunterEmailsForLead(lead: Lead) {
    const campaignId = activeId;
    if (campaignId === null || !lead.id || !lead.website) return;
    if (findingHunterPersonKey !== null || enrichingHunter || enrichingHunterLeadId !== null || enrichingDecisionMakers || enrichingDecisionMakerLeadId !== null || enrichingDecisionMakerSelection || running || activeJob) return;
    if (!window.confirm(`Search Hunter.io for business emails at ${lead.company_name} only? This will not search other companies. Cached results are reused; an uncached domain returning 1–10 emails may use one Hunter credit.`)) return;
    setEnrichingHunterLeadId(lead.id);
    setHunterLeadMessages((current) => ({ ...current, [lead.id]: "" }));
    setError("");
    try {
      const result = await api<{domains_searched:number;cache_hits:number;emails_found:number;emails_added:number;estimated_credits:number;errors:number}>(
        `/campaigns/${campaignId}/hunter-domain-search?lead_id=${lead.id}`, { method: "POST" }
      );
      await Promise.all([refreshCampaign(campaignId), refreshOverview()]);
      setHunterLeadMessages((current) => ({ ...current, [lead.id]: `Hunter checked ${result.domains_searched} new domain(s), reused ${result.cache_hits} cached result(s), found ${result.emails_found} email(s), and added ${result.emails_added}. Estimated credits: ${result.estimated_credits}.${result.errors ? ` Errors: ${result.errors}.` : ""}` }));
    } catch (err) {
      setHunterLeadMessages((current) => ({ ...current, [lead.id]: err instanceof Error ? err.message : "Hunter email search failed." }));
    } finally {
      setEnrichingHunterLeadId(null);
    }
  }

  async function findHunterEmailForPerson(lead: Lead, person: Person, providerName: string) {
    const campaignId = activeId;
    const uiKey = `${lead.id}:${(person.linkedin_url || `${person.name || ""}|${person.title || ""}`).toLowerCase()}`;
    if (!campaignId || !person.name || !lead.website) return;
    if (
      findingHunterPersonKey !== null ||
      enrichingHunter ||
      enrichingHunterLeadId !== null ||
      enrichingHunterSelection ||
      enrichingDecisionMakers ||
      enrichingDecisionMakerLeadId !== null ||
      enrichingDecisionMakerSelection ||
      running ||
      activeJob
    ) return;

    const emailProviders = providers.filter(
      (provider) => provider.category === "Email discovery" && provider.implemented && provider.configured
    );
    const selectedProvider = emailProviders.find((provider) => provider.name === providerName);
    const selectedProviderSlug = EMAIL_FINDER_PROVIDER_SLUGS[providerName];
    if (!selectedProvider || !selectedProviderSlug) {
      setHunterPersonMessages((current) => ({
        ...current,
        [uiKey]: "Choose one configured email provider before searching.",
      }));
      return;
    }
    if (person.email) {
      setHunterPersonMessages((current) => ({ ...current, [uiKey]: "This decision-maker already has an email saved." }));
      return;
    }
    if (!window.confirm(
`Find a work email for ${person.name} at ${lead.company_name} using ${selectedProvider.name} only? RINGO will not call another provider automatically. If this provider does not find an email, choose a different provider and try again. No mobile lookup is requested. Apollo may use more than one credit for returned contact data. Continue?`
    )) return;

    setFindingHunterPersonKey(uiKey);
    setHunterPersonMessages((current) => ({ ...current, [uiKey]: "" }));
    try {
      const params = new URLSearchParams({
        lead_id: String(lead.id),
        person_name: person.name,
        person_title: person.title || "",
      });
      if (person.linkedin_url) params.set("linkedin_url", person.linkedin_url);
      params.set("provider", selectedProviderSlug);
      const result = await api<{
        email_found: boolean;
        email: string | null;
        verification_status?: string;
        provenance?: string | null;
        confidence?: number;
        provider?: string | null;
        provider_attempts?: Array<{provider: string; status: string; message?: string}>;
        status?: string;
        pending?: boolean;
        estimated_credits: number;
        estimated_credits_max?: number;
        cached?: boolean;
        rejection_reason?: string;
      }>(`/campaigns/${campaignId}/hunter-email-finder?${params.toString()}`, { method: "POST" });
      await Promise.all([refreshCampaign(campaignId), refreshOverview()]);
      if (result.email_found && result.email) {
        setHunterPersonMessages((current) => ({
          ...current,
          [uiKey]: `${result.provider || "An enabled provider"} found ${result.email} · ${(result.verification_status || "unknown").toUpperCase()} · ${result.provenance || "unknown"} result · estimated credits: ${result.estimated_credits}${result.estimated_credits_max && result.estimated_credits_max > result.estimated_credits ? `–${result.estimated_credits_max}` : ""}.`,
        }));
      } else {
        setHunterPersonMessages((current) => ({
          ...current,
          [uiKey]: result.pending
            ? `${result.provider || "An email provider"} is still processing this lookup. Click Find work email again later to resume it without starting a duplicate task.`
            : `No matching work email was returned. Attempts: ${(result.provider_attempts || []).map((attempt) => `${attempt.provider}: ${attempt.status}`).join(" · ") || "No provider results"}. Estimated credits used: ${result.estimated_credits}${result.estimated_credits_max && result.estimated_credits_max > result.estimated_credits ? `–${result.estimated_credits_max}` : ""}.${result.rejection_reason ? ` ${result.rejection_reason}` : ""}`,
        }));
      }
    } catch (err) {
      setHunterPersonMessages((current) => ({
        ...current,
        [uiKey]: err instanceof Error ? err.message : "Email finder failed.",
      }));
    } finally {
      setFindingHunterPersonKey(null);
    }
  }

  async function findHunterEmailsForSelectedLeads() {
    const campaignId = activeId;
    if (!canSelectLeads || campaignId === null || selectedLeadIds.length === 0 || enrichingHunterSelection) return;
    if (findingHunterPersonKey !== null || enrichingHunter || enrichingHunterLeadId !== null || enrichingDecisionMakers || enrichingDecisionMakerLeadId !== null || enrichingDecisionMakerSelection || running || activeJob) return;

    const hunterReady = providers.some(
      (provider) => provider.name === "Hunter.io" && provider.implemented && provider.configured
    );
    if (!hunterReady) {
      setHunterSelectionMessage("Hunter is not configured on the RINGO backend.");
      return;
    }

    const selectedLeads = selectedLeadIds
      .map((id) => leads.find((lead) => lead.id === id))
      .filter((lead): lead is Lead => Boolean(lead));
    if (selectedLeads.length !== selectedLeadIds.length) {
      setHunterSelectionMessage("Some selected prospects are no longer in this campaign. Clear the selection and try again.");
      return;
    }

    const withWebsite = selectedLeads.filter((lead) => Boolean(lead.website));
    const domains = new Set(withWebsite.map((lead) => {
      try {
        const raw = lead.website!.startsWith("http") ? lead.website! : `https://${lead.website}`;
        return new URL(raw).hostname.replace(/^www\./i, "").toLowerCase();
      } catch {
        return "";
      }
    }).filter(Boolean));
    if (domains.size === 0) {
      setHunterSelectionMessage("None of the selected companies has a usable website domain to search.");
      return;
    }

    const confirmed = window.confirm(
      `Search Hunter.io for ${selectedLeads.length} selected companies? ${withWebsite.length} have websites across ${domains.size} unique domains. Cached results are reused. Each uncached domain returning 1–10 emails may use one Hunter credit. Continue?`
    );
    if (!confirmed) return;

    setEnrichingHunterSelection(true);
    setHunterSelectionMessage("");
    setError("");
    try {
      const leadQuery = selectedLeadIds.map((id) => `lead_ids=${encodeURIComponent(id)}`).join("&");
      const result = await api<{
        companies_considered: number;
        domains_searched: number;
        cache_hits: number;
        emails_found: number;
        emails_added: number;
        estimated_credits: number;
        errors: number;
        skipped: number;
      }>(`/campaigns/${campaignId}/hunter-domain-search?${leadQuery}`, { method: "POST" });

      await Promise.all([refreshCampaign(campaignId), refreshOverview()]);
      setHunterSelectionMessage(
        `Hunter processed ${result.companies_considered} selected companies: ${result.domains_searched} new domains searched, ${result.cache_hits} cached results reused, ${result.emails_found} emails found and ${result.emails_added} added. Estimated credits: ${result.estimated_credits}. Skipped: ${result.skipped}. Errors: ${result.errors}.`
      );
    } catch (err) {
      setHunterSelectionMessage(err instanceof Error ? err.message : "Hunter could not search the selected companies.");
    } finally {
      setEnrichingHunterSelection(false);
    }
  }

  async function findDecisionMakersForSelectedLeads(forceRefresh = false) {
    const campaignId = activeId;
    if (!canSelectLeads || campaignId === null || selectedLeadIds.length === 0 || enrichingDecisionMakerSelection) return;
    if (findingHunterPersonKey !== null || enrichingDecisionMakers || enrichingDecisionMakerLeadId !== null || enrichingHunter || enrichingHunterLeadId !== null || enrichingHunterSelection || running || activeJob) return;

    const providerLabel = selectedDecisionMakerProvider === "pdl" ? "People Data Labs" : "GetProspect People Search";
    const providerReady = providers.some((provider) => provider.name === providerLabel && provider.implemented && provider.configured);
    if (!providerReady) {
      setDecisionMakerSelectionMessage(providerLabel + " is not configured on the RINGO API.");
      return;
    }

    const selectedLeads = selectedLeadIds
      .map((id) => leads.find((lead) => lead.id === id))
      .filter((lead): lead is Lead => Boolean(lead));
    if (selectedLeads.length !== selectedLeadIds.length) {
      setDecisionMakerSelectionMessage("Some selected prospects are no longer in this campaign. Clear the selection and try again.");
      return;
    }
    const withWebsite = selectedLeads.filter((lead) => Boolean(lead.website));
    if (withWebsite.length === 0) {
      setDecisionMakerSelectionMessage("None of the selected companies has a website to search with " + providerLabel + ".");
      return;
    }
    if (selectedDecisionMakerProvider === "pdl" && withWebsite.length > 8) {
      setDecisionMakerSelectionMessage("PDL allows up to 8 companies per search. Reduce your selection and try again.");
      return;
    }

    const confirmed = window.confirm(
      selectedDecisionMakerProvider === "pdl"
        ? (forceRefresh
          ? `Run a fresh People Data Labs search for ${withWebsite.length} companies? Up to 3 profile credits per company (maximum ${withWebsite.length * 3}) may be used. This bypasses cached results. No email or phone data is requested. Continue?`
          : `Search People Data Labs for ${withWebsite.length} selected companies? Up to 3 profile credits per company (maximum ${withWebsite.length * 3}) may be used. Cached results are reused. No email or phone data is requested. Continue?`)
        : (forceRefresh
          ? `Bypass the saved GetProspect cache and run a fresh People Search for ${withWebsite.length} selected companies? This may use credits depending on your GetProspect plan. Continue?`
          : `Search GetProspect for decision-makers at ${withWebsite.length} selected companies? Cached results are reused where available; usage depends on your plan. Continue?`)
    );
    if (!confirmed) return;

    setEnrichingDecisionMakerSelection(true);
    setForceRefreshingDecisionMakerSelection(forceRefresh);
    setDecisionMakerSelectionMessage("");
    setError("");
    try {
      const leadQuery = selectedLeads.filter((lead) => lead.website).map((lead) => `lead_ids=${encodeURIComponent(lead.id)}`).join("&");
      const result = await api<{
        provider: string;
        companies_considered: number;
        companies_with_websites: number;
        decision_makers_found: number;
        updated_leads: number;
        provider_report: {
          errors?: number;
          skipped?: number;
          cache_hits?: number;
          cache_misses?: number;
          api_requests?: number;
          api_people_returned?: number;
          people_accepted_from_api?: number;
          people_rejected_company_mismatch?: number;
          estimated_credits?: number;
        };
      }>(`/campaigns/${campaignId}/decision-makers?${leadQuery}&force_refresh=${forceRefresh}&provider=${selectedDecisionMakerProvider}`, { method: "POST" });

      await Promise.all([refreshCampaign(campaignId), refreshOverview()]);
      const report = result.provider_report || {};
      const usage = selectedDecisionMakerProvider === "pdl"
        ? ` Estimated PDL profile credits: ${report.estimated_credits ?? 0}.`
        : "";
      setDecisionMakerSelectionMessage(
        `${result.provider} processed ${result.companies_considered} selected companies (${result.companies_with_websites} with websites): found ${result.decision_makers_found} decision-maker(s) and updated ${result.updated_leads} lead record(s). Cached: ${report.cache_hits ?? 0}; API requests: ${report.api_requests ?? 0}; profiles returned: ${report.api_people_returned ?? 0}; accepted: ${report.people_accepted_from_api ?? 0}; company mismatches: ${report.people_rejected_company_mismatch ?? 0}; skipped: ${report.skipped ?? 0}; errors: ${report.errors ?? 0}.${usage}`
      );
    } catch (err) {
      setDecisionMakerSelectionMessage(err instanceof Error ? err.message : providerLabel + " could not search the selected companies.");
    } finally {
      setEnrichingDecisionMakerSelection(false);
      setForceRefreshingDecisionMakerSelection(false);
    }
  }

  async function findPeopleFree(leadIds: number[], single?: Lead) {
    const campaignId = activeId;
    if (!campaignId || !leadIds.length) return;
    setFreePeopleBusy(single ? single.id : "selection");
    setError("");
    if (single) setDecisionMakerLeadMessages((current) => ({ ...current, [single.id]: "" }));
    else setDecisionMakerMessage("");
    try {
      const result = await api<{
        companies: number; new_people: number; emails_found: number; emails_guessed: number;
        reoon_used: number; deep_checks: boolean; results: { company: string; error: string | null }[];
      }>(`/campaigns/${campaignId}/free-people`, { method: "POST", body: JSON.stringify({ lead_ids: leadIds }) });
      await Promise.all([refreshCampaign(campaignId), refreshOverview()]);
      const where = single ? ` at ${single.company_name}` : ` across ${result.companies} compan${result.companies === 1 ? "y" : "ies"}`;
      const parts = [
        `${result.new_people} new decision-maker${result.new_people === 1 ? "" : "s"}${where}`,
        `${result.emails_found} confirmed email${result.emails_found === 1 ? "" : "s"}`,
      ];
      if (result.emails_guessed) parts.push(`${result.emails_guessed} best guess${result.emails_guessed === 1 ? "" : "es"} (labelled GUESSED)`);
      let message = `Free search: ${parts.join(" · ")}.`;
      if (result.reoon_used) message += ` Used ${result.reoon_used} Reoon check${result.reoon_used === 1 ? "" : "s"}.`;
      if (!result.deep_checks) message += " Add a Reoon key in Railway to confirm guesses.";
      const failed = result.results.filter((row) => row.error);
      if (failed.length) message += ` ${failed.map((row) => `${row.company}: ${row.error}`).slice(0, 2).join("; ")}`;
      if (single) setDecisionMakerLeadMessages((current) => ({ ...current, [single.id]: message }));
      else setDecisionMakerMessage(message);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Free people search failed.";
      if (single) setDecisionMakerLeadMessages((current) => ({ ...current, [single.id]: message }));
      else setDecisionMakerMessage(message);
    } finally {
      setFreePeopleBusy(null);
    }
  }

  async function findDecisionMakersForLead(lead: Lead) {
    const campaignId = activeId;
    if (!campaignId || !lead.id || !lead.website) return;
    if (enrichingDecisionMakerSelection || enrichingHunterSelection) return;

    const providerLabel = selectedDecisionMakerProvider === "pdl" ? "People Data Labs" : "GetProspect People Search";
    const providerReady = providers.some((provider) => provider.name === providerLabel && provider.implemented && provider.configured);
    if (!providerReady) {
      setDecisionMakerLeadMessages((current) => ({ ...current, [lead.id]: providerLabel + " is not configured on the RINGO API." }));
      return;
    }

    const confirmed = window.confirm(
      selectedDecisionMakerProvider === "pdl"
        ? `Search People Data Labs for ${lead.company_name} only? Up to 3 profile credits may be used. Cached results are reused. No email or phone fields are requested. Continue?`
        : `Search GetProspect for decision-makers at ${lead.company_name} only? Other companies will not be searched. Cached results may be reused; usage depends on your plan.`
    );
    if (!confirmed) return;

    setEnrichingDecisionMakerLeadId(lead.id);
    setDecisionMakerLeadMessages((current) => ({ ...current, [lead.id]: "" }));
    setError("");

    try {
      const result = await api<{
        provider: string;
        companies_with_websites: number;
        decision_makers_found: number;
        updated_leads: number;
        provider_report: { errors?: number; cache_hits?: number; api_requests?: number; estimated_credits?: number };
      }>(`/campaigns/${campaignId}/decision-makers?lead_id=${lead.id}&limit=1&provider=${selectedDecisionMakerProvider}`, { method: "POST" });

      await Promise.all([refreshCampaign(campaignId), refreshOverview()]);
      const found = result.decision_makers_found;
      const updated = result.updated_leads;
      const cacheHits = result.provider_report?.cache_hits ?? 0;
      const providerErrors = result.provider_report?.errors ?? 0;
      let message = found > 0
        ? `${found} new decision-maker${found === 1 ? "" : "s"} found at ${lead.company_name}. ${updated ? "Lead record updated." : "No new record changes."}`
        : `No new decision-makers found at ${lead.company_name}.`;
      if (cacheHits > 0) message += " A cached search result was reused.";
      if (selectedDecisionMakerProvider === "pdl") message += ` Estimated PDL profile credits: ${result.provider_report?.estimated_credits ?? 0}.`;
      if (providerErrors > 0) message += ` ${providerErrors} provider request(s) reported errors.`;
      setDecisionMakerLeadMessages((current) => ({ ...current, [lead.id]: message }));
    } catch (err) {
      setDecisionMakerLeadMessages((current) => ({
        ...current,
        [lead.id]: err instanceof Error ? err.message : "Could not find decision-makers for this company.",
      }));
    } finally {
      setEnrichingDecisionMakerLeadId(null);
    }
  }

  async function findDecisionMakers() {
    const campaignId = activeId;
    if (!campaignId) return;

    const providerLabel = selectedDecisionMakerProvider === "pdl" ? "People Data Labs" : "GetProspect People Search";
    const providerReady = providers.some((provider) => provider.name === providerLabel && provider.implemented && provider.configured);
    if (!providerReady) {
      setDecisionMakerMessage(providerLabel + " is not configured on the RINGO API.");
      return;
    }
    if (selectedDecisionMakerProvider === "pdl" && !window.confirm(
      "Search People Data Labs for up to 8 top-ranked companies with websites? Each company is capped at 3 profiles (maximum 24 profile credits). Cached results are reused. RINGO does not request emails or phone numbers. Continue?"
    )) return;

    setEnrichingDecisionMakers(true);
    setDecisionMakerMessage("");
    setError("");
    try {
      const result = await api<{
        provider: string;
        companies_with_websites: number;
        decision_makers_found: number;
        updated_leads: number;
        provider_report: {
          errors?: number;
          estimated_credits?: number;
          error_reasons?: Record<string, number>;
          error_details?: Record<string, number>;
        };
      }>(`/campaigns/${campaignId}/decision-makers?limit=${selectedDecisionMakerProvider === "pdl" ? 8 : 500}&provider=${selectedDecisionMakerProvider}`, {
        method: "POST",
      });

      await Promise.all([refreshCampaign(campaignId), refreshOverview()]);
      const found = result.decision_makers_found;
      const companies = result.companies_with_websites;
      const updated = result.updated_leads;
      const providerErrors = result.provider_report?.errors ?? 0;
      const providerErrorReasons = Object.entries(result.provider_report?.error_reasons ?? {})
        .map(([reason, count]) => `${reason.replaceAll("_", " ")} ×${count}`)
        .join("; ");
      const providerErrorDetails = Object.entries(result.provider_report?.error_details ?? {})
        .map(([detail, count]) => `${detail} ×${count}`)
        .join("; ");
      const providerDiagnostics = [providerErrorReasons, providerErrorDetails].filter(Boolean).join(" — ");
      const usage = selectedDecisionMakerProvider === "pdl"
        ? ` Estimated PDL profile credits: ${result.provider_report?.estimated_credits ?? 0}; maximum 24 per action.`
        : "";
      const message =
        `${found} decision-maker${found === 1 ? "" : "s"} found across ` +
        `${companies} compan${companies === 1 ? "y" : "ies"}. ` +
        `${updated} existing prospect record${updated === 1 ? "" : "s"} updated.` + usage;
      setDecisionMakerMessage(
        providerErrors > 0
          ? `${message} ${providerErrors} provider request(s) reported errors${providerDiagnostics ? `: ${providerDiagnostics}` : ""}.`
          : message
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not find decision-makers.");
    } finally {
      setEnrichingDecisionMakers(false);
    }
  }

  async function enrichCompanyProfiles() {
    const campaignId = activeId;
    if (!campaignId) return;
    if (!window.confirm("Refresh up to 100 existing prospects using company websites (including published employee/revenue statements, not just Schema.org) and free public data sources (Wikidata, SEC EDGAR, GLEIF and USAspending)? No paid credits or subscriptions are used. Ambiguous matches and unpublished employee counts remain unknown.")) return;

    setEnrichingFirmographics(true);
    setFirmographicsMessage("");
    setFirmographicsFailures([]);
    setFirmographicsWebsiteChecks([]);
    setError("");
    try {
      const result = await api<{
        companies_considered: number;
        firmographics_updated: number;
        contacts_updated: number;
        website_data_report?: {
          employee_counts_found?: number;
          employee_ranges_found?: number;
          revenues_found?: number;
          founded_years_found?: number;
        };
        available_data_report?: {
          companies_with_employee_data?: number;
          companies_with_revenue?: number;
        };
        public_data_report?: {
          companies_with_public_data?: number;
          employee_counts_found?: number;
          revenues_found?: number;
          sources_matched?: Record<string, number>;
          provider_errors?: number;
        };
        provider_report: {
          errors?: number;
          network_attempted?: number;
          cache_saved?: number;
          failures?: Array<{
            company_name: string;
            website: string;
            category: string;
            message: string;
            attempts?: number;
            http_status?: number | null;
            content_type?: string | null;
            error_type?: string | null;
            retries_exhausted?: boolean;
          }>;
          website_checks?: Array<{
            company_name: string;
            website: string;
            employee_data_found: boolean;
            revenue_data_found: boolean;
            firmographic_data_detected: boolean;
          }>;
        };
      }>(`/campaigns/${campaignId}/firmographics?limit=100`, { method: "POST" });

      setFirmographicsFailures(result.provider_report?.failures || []);
      setFirmographicsWebsiteChecks(result.provider_report?.website_checks || []);
      await Promise.all([refreshCampaign(campaignId), refreshOverview()]);
      const errors = result.provider_report?.errors || 0;
      const publicData = result.public_data_report;
      const publicMatches = publicData?.companies_with_public_data || 0;
      const employeeCounts = publicData?.employee_counts_found || 0;
      const revenues = publicData?.revenues_found || 0;
      const websiteData = result.website_data_report;
      const websiteEmployeeCounts = websiteData?.employee_counts_found || 0;
      const websiteEmployeeRanges = websiteData?.employee_ranges_found || 0;
      const websiteRevenues = websiteData?.revenues_found || 0;
      const availableData = result.available_data_report;
      const companiesWithEmployeeData = availableData?.companies_with_employee_data || 0;
      const companiesWithRevenue = availableData?.companies_with_revenue || 0;
      const sourceSummary = Object.entries(publicData?.sources_matched || {})
        .map(([source, count]) => `${source}: ${count}`)
        .join(", ");
      setFirmographicsMessage(
        `Checked ${result.companies_considered} companies. Company-size data is available for ${companiesWithEmployeeData} prospect(s), and revenue is available for ${companiesWithRevenue}. Websites published ${websiteEmployeeCounts} exact employee count(s), ${websiteEmployeeRanges} employee range(s) and ${websiteRevenues} revenue figure(s) (counts and ranges can overlap). Public registries found ${employeeCounts} employee counts and ${revenues} revenue records across ${publicMatches} company matches${sourceSummary ? ` (${sourceSummary})` : ""}. Newly changed company records: ${result.firmographics_updated}. Refreshed contacts for ${result.contacts_updated}. ${errors} website request(s) failed.`
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not enrich company profiles.");
    } finally {
      setEnrichingFirmographics(false);
    }
  }

  async function validateLeadData() {
    if (activeId === null || user.role !== "owner") return;
    setValidatingLeads(true);
    setValidationMessage("");
    setError("");
    try {
      const result = await api<{
        companies_checked: number;
        records_rescored: number;
        invalid_emails_removed: number;
        duplicate_emails_removed: number;
        invalid_phones_removed: number;
        duplicate_phones_removed: number;
        personal_emails_flagged: number;
        industry_mismatches_found: number;
        qualified_after_review: number;
      }>(`/campaigns/${activeId}/validate`, { method: "POST" });

      await Promise.all([refreshCampaign(activeId), refreshOverview()]);
      setSelectedLeadIds([]);
      setValidationMessage(
        `Reviewed ${result.companies_checked} companies. Removed ${result.invalid_emails_removed} invalid email(s), flagged ${result.personal_emails_flagged} personal mailbox(es), and found ${result.industry_mismatches_found} industry mismatch(es). ${result.qualified_after_review} remain qualified.`
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not validate prospect data.");
    } finally {
      setValidatingLeads(false);
    }
  }

  async function runAIAnalysis() {
    const campaignId = activeId;
    if (!campaignId) return;

    setAnalyzingAI(true);
    setAiMessage("");
    setError("");

    try {
      const result = await api<{
        analyzed: number;
        matches: number;
        non_matches: number;
        skipped_unchanged: number;
        failed: number;
        models_used: string[];
        errors: string[];
      }>(`/campaigns/${campaignId}/ai-analyze?limit=100`, { method: "POST" });

      await Promise.all([refreshCampaign(campaignId), refreshOverview()]);

      const parts = [
        `AI analyzed ${result.analyzed} lead${result.analyzed === 1 ? "" : "s"}`,
        `${result.matches} match${result.matches === 1 ? "" : "es"}, ${result.non_matches} flagged`,
      ];
      if (result.skipped_unchanged) parts.push(`${result.skipped_unchanged} unchanged (skipped, no quota used)`);
      if (result.failed) parts.push(`${result.failed} not analyzed${result.errors?.[0] ? `: ${result.errors[0]}` : ""}`);
      if (result.models_used?.length) parts.push(`model: ${result.models_used.join(", ")}`);
      setAiMessage(parts.join(" · "));
    } catch (err) {
      setError(err instanceof Error ? err.message : "AI analysis failed.");
    } finally {
      setAnalyzingAI(false);
    }
  }

  async function exportLeads() {
    if (!activeId) return;
    setExporting(true);
    try {
      await ringoDownload(`/campaigns/${activeId}/export.csv`, `ringo-campaign-${activeId}.csv`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not export campaign CSV.");
    } finally {
      setExporting(false);
    }
  }

  function openAssistant(prompt?: string) {
    setActiveView("assistant");
    setMobileMenu(false);
    if (prompt?.trim()) assistantRef.current?.ask(prompt);
  }

  function handleAssistantClientAction(action: AssistantClientAction) {
    if (action.tool === "open_view" && action.view) {
      if (action.campaign_id) setActiveId(action.campaign_id);
      const allowed: View[] = ["overview", "campaigns", "leads", "pipeline", "audits", "activity", "providers", "settings", "signals", "outreach", "autopilot"];
      if (allowed.includes(action.view as View)) setActiveView(action.view as View);
    } else if (action.tool === "open_lead" && action.lead_id) {
      if (action.campaign_id) setActiveId(action.campaign_id);
      setActiveView("leads");
      setSelectedLead(action.lead_id);
    } else if (action.tool === "export_csv" && action.campaign_id) {
      const id = action.campaign_id;
      void ringoDownload(`/campaigns/${id}/export.csv`, `ringo-campaign-${id}.csv`).catch((err) =>
        setError(err instanceof Error ? err.message : "Could not export campaign CSV."));
    }
  }

  function handleAssistantChanged(results: AssistantActionResult[]) {
    void refreshOverview();
    const created = results.find((result) => result.ok && result.created_campaign_id);
    if (created?.created_campaign_id) setActiveId(created.created_campaign_id);
    else if (activeId !== null) void refreshCampaign(activeId);
  }

  const pageTitles: Record<View, { title: string; subtitle: string }> = {
    assistant: {
      title: "RINGO AI",
      subtitle: "Ask, search or give RINGO AI a task.",
    },
    autopilot: {
      title: "Autopilot",
      subtitle: "Your AI SDR: one goal in, booked meetings out. You approve every send.",
    },
    outreach: {
      title: "Outreach",
      subtitle: "AI-written emails from your own inboxes. You approve every batch.",
    },
    signals: {
      title: "Signals",
      subtitle: "Companies with a reason to buy now, for RINGO and each client.",
    },
    overview: {
      title: "Your intelligence at a glance",
      subtitle: "Discover companies, identify decision-makers and build a stronger pipeline.",
    },
    campaigns: {
      title: "Campaign workspace",
      subtitle: "Organize your ideal customer profiles and discovery targets.",
    },
    leads: {
      title: "Prospect database",
      subtitle: "Review discovered companies, contact details and decision-makers.",
    },
    activity: {
      title: "Discovery activity",
      subtitle: "Track discovery jobs, provider performance and enrichment results.",
    },
    actors: {
      title: "Apify Actor marketplace",
      subtitle: "Find Apify Actors, run them with a spend cap, and turn their results into leads.",
    },
    providers: {
      title: "Data infrastructure",
      subtitle: "Monitor the sources powering your prospect discovery workflow.",
    },
    access: {
      title: "Access management",
      subtitle: "Control who can enter the private RINGO Scraper workspace.",
    },
    settings: {
      title: "Workspace settings",
      subtitle: "Personalize the RINGO dashboard, typography and display preferences.",
    },
    pipeline: {
      title: "Outreach pipeline",
      subtitle: "Move leads from first contact to booked meetings.",
    },
    audits: {
      title: "Website audits",
      subtitle: "Businesses with broken, missing or slow websites: your easiest pitches.",
    },
  };

  const currentPage = pageTitles[activeView];

  const railItems: { id: View; label: string; icon: LucideIcon }[] = [
    { id: "overview", label: "Overview", icon: House },
    { id: "assistant", label: "RINGO AI", icon: Bot },
    { id: "autopilot", label: "Autopilot", icon: Rocket },
    { id: "signals", label: "Signals", icon: Radar },
    { id: "outreach", label: "Outreach", icon: Send },
    { id: "campaigns", label: "Campaigns", icon: Target },
    { id: "leads", label: "Prospects", icon: Users },
    { id: "pipeline", label: "Outreach pipeline", icon: Kanban },
    { id: "audits", label: "Website audits", icon: Globe2 },
    { id: "activity", label: "Discovery activity", icon: Activity },
    { id: "providers", label: "Data providers", icon: Database },
    { id: "actors", label: "Actor marketplace", icon: Layers3 },
  ];
  const campaignViews: View[] = ["overview", "leads", "pipeline", "audits", "activity"];
  const isCampaignView = campaignViews.includes(activeView);
  const auditStatuses = ["broken_website", "listed_url_unavailable", "no_website_listed", "needs_improvement", "verification_pending"];
  const auditLeads = leads.filter((lead) => auditStatuses.includes(lead.website_status));
  const pipelineActive = leads.filter((lead) => stageOf(lead) !== "new").length;
  const campaignTabs: { id: View; label: string; count?: number }[] = [
    { id: "overview", label: "Overview" },
    { id: "leads", label: "Prospects", count: Math.max(leads.length, activeCampaign?.lead_count || 0) },
    { id: "pipeline", label: "Pipeline", count: pipelineActive },
    { id: "audits", label: "Website audits", count: auditLeads.length },
    { id: "activity", label: "Activity" },
  ];
  const filteredCampaigns = campaigns.filter((campaign) => {
    const term = campaignFilter.trim().toLowerCase();
    return !term || `${campaign.name} ${campaign.industry} ${campaign.location}`.toLowerCase().includes(term);
  });

  const qualifiedInCampaign = leads.filter((lead) => lead.status === "qualified").length;
  const qualifiedPct = leads.length ? Math.round((qualifiedInCampaign / leads.length) * 100) : 0;
  const momentumCurrent = insights?.momentum.current || [];
  const momentumPrevious = insights?.momentum.previous || [];
  const momentumLabels = (() => {
    const days = insights?.momentum.days || [];
    if (days.length < 2) return [];
    const picks = [0, Math.floor(days.length / 4), Math.floor(days.length / 2), Math.floor((days.length * 3) / 4), days.length - 1];
    return picks.map((index) => new Date(`${days[index]}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" }));
  })();
  const jobProgress = activeJob
    ? Math.min(99, activeJob.requested_limit ? (activeJob.discovered_count / activeJob.requested_limit) * 100 : 35)
    : 0;
  const lastFinishedJob = jobs.find((job) => job.status !== "running" && job.status !== "queued" && job.status !== "cancelling") || null;
  const cityMax = Math.max(1, ...(insights?.top_cities || []).map((city) => city.count));

  const paletteActions: PaletteAction[] = [
    { id: "new-campaign", label: "Create a new campaign", group: "Actions", icon: Plus, keywords: "add campaign", run: openCreateCampaign },
    { id: "find-leads", label: "Find more leads", group: "Actions", icon: Zap, hint: activeCampaign?.name, keywords: "discovery run scrape", disabled: !activeId || !!activeJob || health !== "online", run: () => setShowDiscoverySetup(true) },
    { id: "ai-analyze", label: "Run AI Analyze on this campaign", group: "Actions", icon: Sparkles, keywords: "ai score icebreaker", disabled: !activeId || leads.length === 0 || analyzingAI, run: () => void runAIAnalysis() },
    { id: "export", label: "Export prospects to CSV", group: "Actions", icon: ArrowDownToLine, keywords: "download csv", disabled: !activeId || leads.length === 0, run: () => void exportLeads() },
    { id: "theme", label: `Switch theme (now ${theme})`, group: "Actions", icon: theme === "light" ? Moon : Sun, keywords: "dark light night", run: toggleTheme },
    { id: "refresh", label: "Refresh data", group: "Actions", icon: RefreshCw, run: () => void refreshAll() },
    ...railItems.map((item) => ({ id: `go-${item.id}`, label: `Go to ${item.label}`, group: "Navigate", icon: item.icon, run: () => setActiveView(item.id) })),
    { id: "go-settings", label: "Go to Settings", group: "Navigate", icon: Settings, run: () => setActiveView("settings") },
    ...campaigns.map((campaign) => ({
      id: `campaign-${campaign.id}`,
      label: campaign.name,
      group: "Switch campaign",
      icon: Target,
      hint: `${campaign.industry} · ${campaign.location}`,
      keywords: `${campaign.industry} ${campaign.location}`,
      run: () => { setActiveId(campaign.id); setActiveView("overview"); },
    })),
  ];

  return (
    <main className="app-shell aurora-shell">
      {mobileMenu && <button className="mobile-scrim" onClick={() => setMobileMenu(false)} aria-label="Close navigation" />}

      <div className={`aurora-nav ${mobileMenu ? "mobile-open" : ""}`}>
        <nav className="aurora-rail" aria-label="Main navigation">
          <button className="rail-logo" onClick={() => { setActiveView("overview"); setMobileMenu(false); }} aria-label="RINGO home">
            <Image src="/ringo-logo.png" alt="RINGO logo" width={44} height={44} priority />
          </button>
          {railItems.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              className={`rail-item ${activeView === id ? "active" : ""}`}
              onClick={() => { setActiveView(id); setMobileMenu(false); }}
              aria-label={label}
              aria-current={activeView === id ? "page" : undefined}
              data-tip={label}
            >
              <Icon size={20} strokeWidth={1.9} />
            </button>
          ))}
          <div className="rail-spacer" />
          <button className={`rail-item ${activeView === "settings" ? "active" : ""}`} onClick={() => { setActiveView("settings"); setMobileMenu(false); }} aria-label="Settings" data-tip="Settings">
            <Settings size={20} strokeWidth={1.9} />
          </button>
          {user.role === "owner" && (
            <button className={`rail-item ${activeView === "access" ? "active" : ""}`} onClick={() => { setActiveView("access"); setMobileMenu(false); }} aria-label="Access management" data-tip="Access management">
              <ShieldCheck size={20} strokeWidth={1.9} />
            </button>
          )}
          <button className="rail-avatar" onClick={() => void logout()} aria-label={`Signed in as ${user.display_name}. Sign out`} data-tip="Sign out">
            {initials(user.display_name)}
          </button>
        </nav>

        <aside className="aurora-panel" aria-label="Campaigns">
          <div className="panel-brand">
            <div>
              <div className="brand-name">RINGO<span>.</span></div>
              <div className="brand-product">SALES INTELLIGENCE</div>
            </div>
            <button className="mobile-close" onClick={() => setMobileMenu(false)} aria-label="Close menu"><X size={19} /></button>
          </div>

          <label className="panel-search">
            <Search size={15} />
            <input value={campaignFilter} onChange={(event) => setCampaignFilter(event.target.value)} placeholder="Find a campaign…" aria-label="Find a campaign" />
          </label>

          <div className="panel-label">
            <span>CAMPAIGNS</span>
            <button onClick={openCreateCampaign} aria-label="New campaign" title="New campaign"><Plus size={14} /></button>
          </div>

          <div className="panel-campaigns">
            {campaigns.length === 0 && <p className="panel-empty">No campaigns yet. Create one or ask RINGO AI.</p>}
            {filteredCampaigns.map((campaign) => {
              const index = campaigns.findIndex((item) => item.id === campaign.id);
              const color = CAMPAIGN_DOT_COLORS[index % CAMPAIGN_DOT_COLORS.length];
              const isActive = campaign.id === activeId;
              const isRunning = isActive && !!activeJob;
              return (
                <button
                  key={campaign.id}
                  className={`panel-campaign ${isActive ? "active" : ""}`}
                  onClick={() => {
                    setActiveId(campaign.id);
                    if (!campaignViews.includes(activeView)) setActiveView("overview");
                    setMobileMenu(false);
                  }}
                  aria-current={isActive ? "true" : undefined}
                >
                  <i className="panel-dot" style={{ background: color, boxShadow: `0 0 12px ${color}` }} />
                  <span className="panel-campaign-copy">
                    <b>{campaign.name}</b>
                    <small>{campaign.industry} · {campaign.location}</small>
                  </span>
                  <span className="panel-campaign-meta">
                    <em>{Math.max(isActive ? leads.length : 0, campaign.lead_count ?? 0).toLocaleString()}</em>
                    {isRunning ? <span className="panel-tag running">Running</span> : campaign.status !== "active" ? <span className="panel-tag">{campaign.status}</span> : null}
                  </span>
                </button>
              );
            })}
          </div>

          <AIUsageMeter usage={aiStatus?.usage_today || []} available={!!aiStatus?.available} />
        </aside>
      </div>

      <section className="main-area">
        <header className="topbar">
          <div className="topbar-left">
            <button className="mobile-menu-button" onClick={() => setMobileMenu(true)} aria-label="Open menu"><Menu size={20} /></button>
            <div className="breadcrumb">
              {isCampaignView && activeCampaign ? (
                <><span>Campaigns</span><ChevronRight size={14} /><strong>{activeCampaign.name}</strong></>
              ) : (
                <><span>Workspace</span><ChevronRight size={14} /><strong>{currentPage.title}</strong></>
              )}
            </div>
          </div>

          <div className="topbar-right">
            <button className="command-trigger" onClick={() => setPaletteOpen(true)} aria-label="Open quick actions">
              <Command size={15} /><span>Quick actions</span><kbd>⌘ K</kbd>
            </button>
            <div className={`connection-pill ${health}`} title={health === "online" ? "API connected" : health === "checking" ? "Connecting" : "API offline"}>
              <span className="connection-dot" />
              <span className="connection-label">{health === "online" ? "API connected" : health === "checking" ? "Connecting" : "API offline"}</span>
            </div>
            <button
              className="top-icon-button theme-toggle"
              onClick={toggleTheme}
              aria-label={`Current ${theme} theme. Cycle color theme`}
              aria-pressed={theme !== "light"}
              title={`Theme: ${theme}. Click to cycle themes`}
            >
              {theme === "light" ? <Moon size={18} /> : <Sun size={18} />}
            </button>
            <button className="top-icon-button" onClick={() => void refreshAll()} aria-label="Refresh data" title="Refresh data">
              <RefreshCw size={17} className={refreshing ? "spin" : ""} />
            </button>
          </div>
        </header>

        <div className="page-content">
          {error && (
            <div className="alert">
              <XCircle size={17} />
              <span>{error}</span>
              <button onClick={() => setError("")} aria-label="Dismiss error"><X size={16} /></button>
            </div>
          )}

          {health === "offline" && (
            <div className="offline-banner">
              <Database size={19} />
              <div><strong>Backend connection unavailable</strong><span>Start the RINGO API at 127.0.0.1:8000 and refresh the workspace.</span></div>
            </div>
          )}

          {isCampaignView && activeCampaign ? (
            <div className="campaign-hero">
              <div className="campaign-hero-row">
                <div className="campaign-hero-copy">
                  <span className={`live-chip ${activeJob ? "running" : ""}`}><i />{activeJob ? "Discovery running" : "Campaign active"}</span>
                  <h1>{activeCampaign.name}</h1>
                  <div className="campaign-hero-meta">
                    <span><BriefcaseBusiness size={14} /> {activeCampaign.industry}</span>
                    <span><MapPin size={14} /> {activeCampaign.location}{(activeCampaign.targeting?.cities?.length || 0) > 0 ? ` + ${activeCampaign.targeting?.cities?.length} ${activeCampaign.targeting?.cities?.length === 1 ? "city" : "cities"}` : ""}</span>
                    <span><Users size={14} /> {Math.max(leads.length, activeCampaign?.lead_count || 0).toLocaleString()} prospects</span>
                  </div>
                </div>
                <div className="campaign-hero-actions">
                  <button className="button button-ai" disabled={!activeId || leads.length === 0 || analyzingAI || !!activeJob} onClick={() => void runAIAnalysis()} title="Free AI check: verifies industry fit, summarises each company and writes a cold-email opening line.">
                    {analyzingAI ? <LoaderCircle size={16} className="spin" /> : <Sparkles size={16} />}
                    {analyzingAI ? "AI analyzing…" : "AI Analyze"}
                  </button>
                  <button className="button button-secondary" onClick={() => setShowImport(true)} title="Import companies and contacts from CSV, Excel, a pasted sheet or a Google Sheets link"><Upload size={16} /> Import</button>
                  <button className="button button-secondary" disabled={!activeId || leads.length === 0 || exporting} onClick={() => void exportLeads()}>
                    {exporting ? <LoaderCircle size={16} className="spin" /> : <ArrowDownToLine size={16} />} Export
                  </button>
                  <button className="button button-primary" disabled={!activeId || running || !!activeJob || health !== "online"} onClick={() => setShowDiscoverySetup(true)}>
                    {running || activeJob ? <LoaderCircle size={16} className="spin" /> : <Zap size={16} />}
                    {activeJob ? "Finding leads…" : "Find more leads"}
                  </button>
                </div>
              </div>
              <nav className="campaign-tabs" aria-label="Campaign sections">
                {campaignTabs.map((tab) => (
                  <button key={tab.id} className={activeView === tab.id ? "active" : ""} onClick={() => setActiveView(tab.id)} aria-current={activeView === tab.id ? "page" : undefined}>
                    {tab.label}{typeof tab.count === "number" && <em>{tab.count.toLocaleString()}</em>}
                  </button>
                ))}
              </nav>
            </div>
          ) : activeView === "assistant" || activeView === "signals" || activeView === "outreach" || activeView === "autopilot" ? null : (
            <div className="page-heading">
              <div>
                <div className="eyebrow"><span className="eyebrow-dot" /> RINGO WORKSPACE <span className="eyebrow-divider">/</span> {currentPage.title.toUpperCase()}</div>
                <h1>{currentPage.title}</h1>
                <p>{currentPage.subtitle}</p>
              </div>
              <div className="heading-actions">
                {activeView !== "access" && <button className="button button-primary" onClick={openCreateCampaign}><Plus size={17} /> New campaign</button>}
              </div>
            </div>
          )}

          {activeView === "overview" && (
            <>
              {!activeCampaign ? (
                <section className="aurora-welcome">
                  <div className="aurora-welcome-copy">
                    <span className="live-chip"><i />Prospecting workspace</span>
                    <h2>Better prospects.<br /><span>Better conversations.</span></h2>
                    <p>Describe the companies you want and RINGO AI drafts the campaign. Then discover them, find the decision-makers and track every conversation.</p>
                    <div className="welcome-actions">
                      <button className="button button-primary" onClick={openCreateCampaign}><Plus size={16} /> Create campaign</button>
                    </div>
                  </div>
                  <AskAIBox onAsk={(prompt) => void askRingoAI(prompt)} busy={askingAI} available={!!aiStatus?.available} />
                </section>
              ) : (
                <>
                  <section className="bento">
                    <article className={`tile tile-job ${activeJob ? "live" : ""}`}>
                      <div className="tile-head"><span>{activeJob ? "Live discovery job" : "Discovery"}</span><span className="tile-icon gold"><Zap size={16} /></span></div>
                      {activeJob ? (
                        <div className="tile-job-body">
                          <ProgressRing value={jobProgress} />
                          <ul className="job-steps">
                            <li className="done"><CheckCircle2 size={14} /> {activeJob.discovered_count.toLocaleString()} companies found</li>
                            <li className={activeJob.inserted_count > 0 ? "done" : "now"}><CheckCircle2 size={14} /> {activeJob.inserted_count.toLocaleString()} new saved</li>
                            <li className="now"><RefreshCw size={14} className="spin" /> {activeJob.status === "queued" ? "Waiting to start" : activeJob.status === "cancelling" ? "Stopping…" : "Searching providers"}</li>
                          </ul>
                        </div>
                      ) : (
                        <div className="tile-job-idle">
                          <strong>{lastFinishedJob ? `Last run found ${lastFinishedJob.discovered_count.toLocaleString()} companies` : "No discovery runs yet"}</strong>
                          <span>{lastFinishedJob ? `${formatDate(lastFinishedJob.created_at)} · ${lastFinishedJob.status}` : "Start a run to fill this campaign with companies."}</span>
                          <button className="button button-primary" disabled={running || health !== "online"} onClick={() => setShowDiscoverySetup(true)}><Zap size={15} /> Find more leads</button>
                        </div>
                      )}
                    </article>
                    <article className="tile">
                      <div className="tile-head"><span>Prospects</span><span className="tile-icon teal"><Users size={16} /></span></div>
                      <div className="tile-value">{Math.max(leads.length, activeCampaign?.lead_count || 0).toLocaleString()}</div>
                      <div className="tile-delta">{insights && insights.added_today > 0 ? <><b>+{insights.added_today}</b> today</> : `${peopleCount.toLocaleString()} decision-makers`}</div>
                      <Sparkline values={momentumCurrent.slice(-14)} color="var(--a-teal)" />
                    </article>
                    <article className="tile">
                      <div className="tile-head"><span>Qualified</span><span className="tile-icon green"><CheckCircle2 size={16} /></span></div>
                      <div className="tile-value">{qualifiedPct}%</div>
                      <div className="tile-delta"><b>{qualifiedInCampaign.toLocaleString()}</b> of {leads.length.toLocaleString()} leads{insights ? ` · ${insights.ai_analyzed} AI-checked` : ""}</div>
                      <div className="tile-meter"><i style={{ width: `${qualifiedPct}%` }} /></div>
                    </article>
                    <article className="tile">
                      <div className="tile-head"><span>Reply rate</span><span className="tile-icon violet"><Mail size={16} /></span></div>
                      <div className="tile-value">{insights?.reply_rate != null ? `${insights.reply_rate}%` : "—"}</div>
                      <div className="tile-delta">
                        {insights && insights.contacted > 0
                          ? <><b>{insights.replied}</b> replies from {insights.contacted} contacted</>
                          : <button className="tile-link" onClick={() => setActiveView("pipeline")}>Track outreach in the pipeline <ArrowRight size={13} /></button>}
                      </div>
                      <MiniBars values={OUTREACH_STAGES.slice(0, 5).map((stage) => insights?.pipeline[stage.id] || 0)} highlight={4} />
                    </article>
                  </section>

                  <section className="aurora-row">
                    <article className="tile tile-chart">
                      <div className="tile-title">
                        <div><h3>Discovery momentum</h3><p>New prospects added per day · last 30 days</p></div>
                        <div className="chart-legend"><span><i className="gold" />This month</span><span><i className="muted" />Previous</span></div>
                      </div>
                      {momentumCurrent.some((value) => value > 0) ? (
                        <AreaChart values={momentumCurrent} compare={momentumPrevious} labels={momentumLabels} height={170} ariaLabel="Prospects added per day over the last 30 days" />
                      ) : (
                        <div className="tile-empty"><Activity size={20} /><span>Run discovery to see your momentum chart.</span></div>
                      )}
                    </article>
                    <article className="tile">
                      <div className="tile-title"><div><h3>Top cities</h3><p>Where this campaign&apos;s leads are</p></div></div>
                      {(insights?.top_cities || []).length === 0 ? (
                        <div className="tile-empty"><MapPin size={20} /><span>No locations yet.</span></div>
                      ) : (
                        <div className="city-bars">
                          {(insights?.top_cities || []).map((city) => (
                            <div className="city-bar" key={city.label}>
                              <span title={city.label}>{city.label}</span>
                              <div><i style={{ width: `${(city.count / cityMax) * 100}%` }} /></div>
                              <b>{city.count}</b>
                            </div>
                          ))}
                        </div>
                      )}
                    </article>
                  </section>

                  <section className="tile tile-pipeline">
                    <div className="tile-title">
                      <div><h3>Outreach pipeline</h3><p>Drag leads as conversations progress. Open the Pipeline tab for every stage.</p></div>
                      <button className="button button-secondary" onClick={() => setActiveView("pipeline")}><Kanban size={15} /> Open pipeline</button>
                    </div>
                    <PipelineBoard
                      leads={leads}
                      stages={["new", "contacted", "replied", "meeting"]}
                      perColumn={3}
                      compact
                      movingId={movingLeadId}
                      onMove={(id, stage) => void moveLeadStage(id, stage)}
                      onOpen={(id) => setSelectedLead(id)}
                    />
                  </section>
                </>
              )}
            </>
          )}

          {activeView === "campaigns" && (
            <section className="view-section">
              <AskAIBox onAsk={(prompt) => void askRingoAI(prompt)} busy={askingAI} available={!!aiStatus?.available} />
              <div className="view-toolbar">
                <div><span className="result-caption">{campaigns.length} CAMPAIGNS IN WORKSPACE</span><h2>All campaigns</h2></div>
              </div>
              {campaigns.length === 0 ? (
                <div className="large-empty"><div className="empty-visual"><Target size={25} /></div><h3>Your pipeline starts here</h3><p>Create your first campaign to begin finding companies.</p><button className="button button-primary" onClick={openCreateCampaign}><Plus size={16} /> New campaign</button></div>
              ) : (
                <div className="campaign-card-grid">
                  {campaigns.map((campaign) => {
                    return (
                      <article className={`campaign-card ${activeId === campaign.id ? "current" : ""}`} key={campaign.id}>
                        <div className="campaign-card-top"><div className="campaign-card-icon"><Building2 size={21} /></div><Badge tone={campaign.status === "active" ? "green" : "neutral"}>{campaign.status}</Badge></div>
                        <h3>{campaign.name}</h3>
                        <p>{campaign.description || "Company discovery and prospect intelligence campaign."}</p>
                        <div className="campaign-card-meta"><span><BriefcaseBusiness size={14} /> {campaign.industry}</span><span><MapPin size={14} /> {campaign.location}</span></div>
                        <div className="campaign-card-bottom">
                          <span>{Math.max(campaign.id === activeId ? leads.length : 0, campaign.lead_count ?? 0).toLocaleString()} prospects</span>
                          <div className="campaign-card-actions">
                            <button
                              type="button"
                              className="campaign-card-edit"
                              aria-label={`Edit ${campaign.name}`}
                              onClick={() => openEditCampaign(campaign)}
                            >
                              <Pencil size={14} />
                              <span>Edit campaign</span>
                            </button>
                            <button
                              type="button"
                              className="campaign-card-open"
                              onClick={() => { setActiveId(campaign.id); setActiveView("leads"); }}
                            >
                              Open campaign <ArrowRight size={14} />
                            </button>
                          </div>
                        </div>
                      </article>
                    );
                  })}
                </div>
              )}
            </section>
          )}

          {activeView === "leads" && (
            <section className="surface-panel leads-surface">
              <div className="leads-titlebar">
                {!activeCampaign && <div><div className="section-kicker">COMPANY & CONTACT INTELLIGENCE</div><h2>Prospect directory</h2><p>Select a campaign to see prospects.</p></div>}
                <div className="leads-title-actions action-groups">
                  <div className="action-group">
                    <div className="action-group-title"><Zap size={13} />Get leads</div>
                    <div className="action-group-buttons">
                  <button className="button button-primary" disabled={!activeId || running || !!activeJob || health !== "online"} onClick={() => setShowDiscoverySetup(true)}>{running || activeJob ? <LoaderCircle size={16} className="spin" /> : <Zap size={16} />}{activeJob ? "Running" : "Configure & discover"}</button>
                  <button className="button button-secondary" onClick={() => setShowImport(true)} title="Import companies and contacts from CSV, Excel, a pasted sheet or a Google Sheets link"><Upload size={16} /> Import</button>
                  <button className="button button-secondary" disabled={!activeCampaign} onClick={() => activeCampaign && openEditCampaign(activeCampaign)}>
                    <Pencil size={16} /> Edit campaign
                  </button>
                    </div>
                  </div>
                  <div className="action-group action-group-wide">
                    <div className="action-group-title"><Sparkles size={13} />Enrich & check</div>
                    <div className="action-group-buttons">
                  <label className="decision-maker-provider-control">
                    <span>PEOPLE SOURCE</span>
                    <select
                      aria-label="Decision-maker data provider"
                      value={selectedDecisionMakerProvider}
                      onChange={(event) => setSelectedDecisionMakerProvider(event.target.value as "getprospect" | "pdl")}
                      disabled={enrichingDecisionMakers || enrichingDecisionMakerSelection || enrichingDecisionMakerLeadId !== null}
                    >
                      <option value="getprospect" disabled={!providers.some((provider) => provider.name === "GetProspect People Search" && provider.implemented && provider.configured)}>GetProspect</option>
                      <option value="pdl" disabled={!providers.some((provider) => provider.name === "People Data Labs" && provider.implemented && provider.configured)}>People Data Labs</option>
                    </select>
                  </label>
                  <button className="button button-secondary" disabled={!activeId || !leads.some((lead) => lead.website) || enrichingDecisionMakers || !!activeJob} onClick={() => void findDecisionMakers()}>
                    {enrichingDecisionMakers ? <LoaderCircle size={16} className="spin" /> : <Users size={16} />}
                    {enrichingDecisionMakers ? "Finding people…" : "Find decision-makers"}
                  </button>
                  <button className="button button-secondary" disabled={!activeId || !leads.some((lead) => lead.website) || enrichingHunter || !!activeJob} onClick={() => void findBusinessEmails()}>
                    {enrichingHunter ? <LoaderCircle size={16} className="spin" /> : <Mail size={16} />}
                    {enrichingHunter ? "Finding emails…" : "Find business emails"}
                  </button>
                  <button className="button button-secondary" disabled={!activeId || leads.length === 0 || enrichingFirmographics || !!activeJob} onClick={() => void enrichCompanyProfiles()}>
                    {enrichingFirmographics ? <LoaderCircle size={16} className="spin" /> : <Building2 size={16} />}
                    {enrichingFirmographics ? "Refreshing profiles…" : "Refresh company details"}
                  </button>
                  {user.role === "owner" && <button className="button button-secondary" disabled={!activeId || leads.length === 0 || validatingLeads || !!activeJob} onClick={() => void validateLeadData()}>{validatingLeads ? <LoaderCircle size={16} className="spin" /> : <ShieldCheck size={16} />}{validatingLeads ? "Reviewing" : "Validate data"}</button>}
                  <button className="button button-secondary" disabled={!activeId || leads.length === 0 || analyzingAI || !!activeJob} onClick={() => void runAIAnalysis()} title="Free AI check: verifies industry fit, summarises each company and writes a cold-email opening line.">
                    {analyzingAI ? <LoaderCircle size={16} className="spin" /> : <Bot size={16} />}
                    {analyzingAI ? "AI analyzing…" : "AI Analyze"}
                  </button>
                    </div>
                  </div>
                  <div className="action-group">
                    <div className="action-group-title"><Send size={13} />Send & export</div>
                    <div className="action-group-buttons">
                  <button className="button button-secondary" disabled={!activeId || leads.length === 0} onClick={() => activeId && setCrmTarget({ kind: "campaign", campaignId: activeId, label: `Campaign “${activeCampaign?.name || ""}”: next ${Math.min(2000, Math.max(leads.length, activeCampaign?.lead_count || 0)).toLocaleString()} companies not yet in the CRM (highest score first, max 2,000 per send)` })} title="Send this campaign's companies and decision-makers to RINGO CRM"><Send size={16} /> Send to CRM</button>
                  <CrmSyncButton compact onSynced={() => { setCrmVersion((v) => v + 1); if (activeId) void refreshCampaign(activeId); }} />
                  <button className="button button-secondary" disabled={!activeId || leads.length === 0 || exporting} onClick={() => void exportLeads()}>{exporting ? <LoaderCircle size={16} className="spin" /> : <ArrowDownToLine size={16} />} {exporting ? "Exporting" : "Export CSV"}</button>
                    </div>
                  </div>
                </div>
              </div>

              {showDiscoverySetup && (
                <div className="discovery-setup-card" role="dialog" aria-modal="true" aria-labelledby="discovery-setup-title">
                  <div className="discovery-setup-heading">
                    <div><span className="eyebrow">CONTROL YOUR DATA SOURCES</span><h3 id="discovery-setup-title">Choose platforms for this run</h3><p>Only the platforms you select below will be called. RINGO will not run every provider automatically.</p></div>
                    <button type="button" className="icon-button" aria-label="Close setup" onClick={() => setShowDiscoverySetup(false)}><X size={18} /></button>
                  </div>
                  <div className="discovery-fields" style={{ margin: "14px 0" }}>
                    <label className="discovery-field">
                      <span className="field-label">HOW MANY COMPANIES SHOULD RINGO FIND?</span>
                      <div className="input-with-icon">
                        <Layers3 size={16} />
                        <select
                          aria-label="Company discovery limit"
                          value={customDiscoveryLimit ? "custom" : String(discoveryLimit)}
                          disabled={running}
                          onChange={(event) => {
                            const selected = event.target.value;
                            if (selected === "custom") {
                              setCustomDiscoveryLimit(true);
                            } else {
                              setCustomDiscoveryLimit(false);
                              setDiscoveryLimit(Number(selected));
                            }
                          }}
                        >
                          <option value={4}>4 companies</option>
                          <option value={50}>50 companies</option>
                          <option value={100}>100 companies</option>
                          <option value={200}>200 companies</option>
                          <option value={300}>300 companies</option>
                          <option value={500}>500 companies</option>
                          <option value={1000}>1,000 companies</option>
                          <option value="custom">Custom amount</option>
                        </select>
                        <ChevronDown size={14} />
                      </div>
                      {customDiscoveryLimit && (
                        <div className="input-with-icon custom-limit-input">
                          <Layers3 size={16} />
                          <input
                            aria-label="Custom company limit"
                            type="number"
                            min={1}
                            max={1000}
                            step={1}
                            value={discoveryLimit}
                            disabled={running}
                            onChange={(event) => setDiscoveryLimit(Number(event.target.value))}
                            placeholder="Enter 1–1,000"
                          />
                        </div>
                      )}
                      <small className="builder-help">
                        This is the maximum number of unique companies RINGO will try to collect. Actual results depend on provider coverage, matching categories, locations and duplicate removal.
                      </small>
                    </label>
                  </div>
                  <div className="discovery-provider-options">
                    {([
                      {name:"Geoapify",detail:"Places and business discovery",requires:"Requires GEOAPIFY_API_KEY"},
                      {name:"Foursquare Places",detail:"Places and business discovery",requires:"Requires FOURSQUARE_API_KEY"},
                      {name:"OpenStreetMap / Overpass",detail:"Open map data discovery",requires:"No API key required"},
                      {name:"Overture Maps",detail:"Open global business map data",requires:"No API key required"},
                    ] as const).map((item) => {
                      const ready = providers.find((provider) => provider.name === item.name);
                      const configured = item.name.includes("OpenStreetMap") || item.name === "Overture Maps" || !!ready?.configured;
                      const implemented = item.name.includes("OpenStreetMap") || item.name === "Overture Maps" || !!ready?.implemented;
                      const checked = selectedDiscoveryProviders.includes(item.name);
                      return <label key={item.name} className={`discovery-provider-option ${checked ? "selected" : ""} ${!configured || !implemented ? "unavailable" : ""}`}>
                        <input type="checkbox" checked={checked} disabled={!configured || !implemented || running} onChange={(event) => setSelectedDiscoveryProviders((current) => event.target.checked ? [...current, item.name] : current.filter((name) => name !== item.name))} />
                        <span className="discovery-provider-copy"><strong>{item.name}</strong><small>{item.detail}</small><em>{configured && implemented ? "Available" : item.requires}</em></span>
                        <span className="discovery-provider-check">{checked ? "Selected" : "Select"}</span>
                      </label>;
                    })}
                  </div>
                  {selectedDiscoveryProviders.includes("Geoapify") && geoapifyUnsupportedIndustries.length > 0 && (
                    <div className="discovery-provider-warning" role="note">
                      <strong>Geoapify category coverage is limited.</strong>
                      <span>
                        It does not have dedicated Places categories for {geoapifyUnsupportedIndustries.slice(0, 4).join(", ")}
                        {geoapifyUnsupportedIndustries.length > 4 ? " and other selected trades" : ""}.
                        RINGO will skip those Geoapify searches instead of scanning unrelated services.
                        For these trades, select Overture Maps or configured Foursquare Places as well.
                      </span>
                    </div>
                  )}
                  {discoveryLimit > 200 && (
                    <div className="builder-help" style={{ marginTop: 12, padding: "10px 12px", border: "1px solid var(--border)", borderRadius: 10 }}>
                      {selectedDiscoveryProviders.includes("Overture Maps") || selectedDiscoveryProviders.includes("Geoapify")
                        ? "Large-run mode: a selected provider supports larger or paginated result batches. RINGO will request up to your chosen maximum, but it cannot guarantee that many unique matching businesses exist in the selected locations."
                        : "For 200–1,000 prospects, select Overture Maps (free) or configured Geoapify. Public OpenStreetMap searches are deliberately limited to 200 results per request and four searches per run, so OpenStreetMap alone may not reach your target."}
                    </div>
                  )}
                  <div className="discovery-setup-footer">
                    <span>{selectedDiscoveryProviders.length} platform{selectedDiscoveryProviders.length === 1 ? "" : "s"} selected</span>
                    <div><button type="button" className="button button-secondary" onClick={() => setShowDiscoverySetup(false)}>Cancel</button><button type="button" className="button button-primary" disabled={selectedDiscoveryProviders.length === 0 || running || !!activeJob} onClick={() => void runDiscovery()}><Zap size={15} /> Run selected platforms</button></div>
                  </div>
                </div>
              )}

              {decisionMakerMessage && <div className="inline-progress decision-maker-result" role="status"><CheckCircle2 size={15} />{decisionMakerMessage}</div>}
              {aiMessage && <div className="inline-progress decision-maker-result" role="status"><Bot size={15} />{aiMessage}</div>}
              {firmographicsMessage && <div className="inline-progress decision-maker-result" role="status"><CheckCircle2 size={15} />{firmographicsMessage}</div>}
              {firmographicsWebsiteChecks.some((check) => !check.firmographic_data_detected) && (
                <details className="website-check-details">
                  <summary>
                    {firmographicsWebsiteChecks.filter((check) => !check.firmographic_data_detected).length} website(s) checked — no employee or revenue figures detected
                  </summary>
                  <div className="website-failure-list">
                    {firmographicsWebsiteChecks.filter((check) => !check.firmographic_data_detected).map((check, index) => (
                      <div className="website-failure-item" key={`${check.website}-${index}`}>
                        <div className="website-failure-heading">
                          <strong>{check.company_name}</strong>
                          <a href={check.website} target="_blank" rel="noreferrer">{check.website}</a>
                        </div>
                        <p>Website fetched successfully. No explicit employee-count or revenue figure was detected in the pages RINGO checked.</p>
                      </div>
                    ))}
                  </div>
                </details>
              )}
              {firmographicsFailures.length > 0 && (
                <details className="website-failure-details">
                  <summary>{firmographicsFailures.length} website request failure(s) — view diagnostics</summary>
                  <div className="website-failure-list">
                    {firmographicsFailures.map((failure, index) => (
                      <div className="website-failure-item" key={`${failure.website}-${index}`}>
                        <div className="website-failure-heading">
                          <strong>{failure.company_name}</strong>
                          <a href={failure.website} target="_blank" rel="noreferrer">{failure.website}</a>
                        </div>
                        <div className="website-failure-meta">
                          <span>{failure.category.replaceAll("_", " ")}</span>
                          {failure.http_status != null && <span>HTTP {failure.http_status}</span>}
                          {failure.attempts != null && <span>{failure.attempts} request attempt(s)</span>}
                          {failure.content_type && <span>{failure.content_type}</span>}
                          {failure.error_type && <span>{failure.error_type}</span>}
                          {failure.retries_exhausted && <span>Retries exhausted</span>}
                        </div>
                        <p>{failure.message}</p>
                      </div>
                    ))}
                  </div>
                </details>
              )}
              {hunterMessage && <div className="inline-progress decision-maker-result" role="status"><CheckCircle2 size={15} />{hunterMessage}</div>}
              <div className="lead-summary-strip">
                <div><span>COMPANIES</span><strong>{Math.max(leads.length, activeCampaign?.lead_count || 0).toLocaleString()}</strong></div>
                <div><span>DECISION-MAKERS</span><strong>{peopleCount.toLocaleString()}{leads.length >= 500 ? <small> of top 500</small> : null}</strong></div>
                <div><span>QUALIFIED</span><strong>{leads.filter((lead) => lead.status === "qualified").length.toLocaleString()}{leads.length >= 500 ? <small> of top 500</small> : null}</strong></div>
                <div><span>WITH EMAIL</span><strong>{leads.filter((lead) => lead.emails?.length > 0 || (lead.decision_makers || []).some((person) => person.email)).length.toLocaleString()}{leads.length >= 500 ? <small> of top 500</small> : null}</strong></div>
              </div>

              {validationMessage && <div className="inline-progress decision-maker-result" role="status"><CheckCircle2 size={15} />{validationMessage}</div>}
              <div className="table-toolbar prospect-toolbar">
                <div className="prospect-toolbar-top">
                  <div className="search-box"><Search size={16} /><input placeholder="Search companies, people or job titles..." value={search} onChange={(event) => setSearch(event.target.value)} /></div>
                  <span className="result-count">{filteredLeads.length.toLocaleString()} results{leads.length >= 500 * leadPages && (activeCampaign?.lead_count || 0) > leads.length
                    ? (search.trim() || crmFilter !== "all" || tierFilter !== "all" || cityFilter !== "all" || industryFilter !== "all"
                      ? ` · first ${leads.length.toLocaleString()} matches. Use “Show more” below or narrow the filters`
                      : ` · best ${leads.length.toLocaleString()} of ${(activeCampaign?.lead_count || 0).toLocaleString()}. Pick an industry, city or tier to narrow`)
                    : ""}</span>
                  {prospectFiltersActive && <button className="button button-ghost button-compact" type="button" onClick={clearProspectFilters}><RotateCcw size={14} />Clear filters</button>}
                </div>
                <div className="prospect-filter-grid">
                  <label className="prospect-filter"><span>Industry</span><div className="filter-box"><Tags size={15} /><select aria-label="Industry filter" value={industryFilter} onChange={(event) => setIndustryFilter(event.target.value)}><option value="all">All industries{campaignIndustries.length ? ` (${campaignIndustries.length})` : ""}</option>{groupIndustries(industryOptions).map((group) => <optgroup key={group.label} label={group.label}>{group.items.map((item) => <option key={item.industry} value={item.industry}>{item.industry} · {item.count.toLocaleString()}</option>)}</optgroup>)}</select><ChevronDown size={14} /></div></label>
                  <label className="prospect-filter"><span>City</span><div className="filter-box"><MapPin size={15} /><select aria-label="City filter" value={cityFilter} onChange={(event) => setCityFilter(event.target.value)}><option value="all">All cities{campaignCities.length ? ` (${campaignCities.length.toLocaleString()})` : ""}</option>{cityOptions.map((item) => <option key={item.city} value={item.city}>{item.city} · {item.count.toLocaleString()}</option>)}</select><ChevronDown size={14} /></div></label>
                  <label className="prospect-filter"><span>Call tier</span><div className="filter-box"><Layers3 size={15} /><select aria-label="Call tier filter" value={tierFilter} onChange={(event) => setTierFilter(event.target.value)}><option value="all">All call tiers</option><option value="1">Tier 1 · Owner name matches business</option><option value="2">Tier 2 · Named contact</option><option value="3n">Tier 3 · First name only</option><option value="3i">Tier 3 · Owner inbox, name unknown</option></select><ChevronDown size={14} /></div></label>
                  <label className="prospect-filter"><span>RINGO CRM</span><div className="filter-box"><ArrowLeftRight size={15} /><select aria-label="RINGO CRM filter" value={crmFilter} onChange={(event) => setCrmFilter(event.target.value)}><option value="all">In CRM + not in CRM</option><option value="not_in_crm">Not in CRM yet</option><option value="in_crm">Already in CRM</option></select><ChevronDown size={14} /></div></label>
                  <label className="prospect-filter"><span>Status</span><div className="filter-box"><SlidersHorizontal size={15} /><select aria-label="Status filter" value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}><option value="active">Active prospects</option><option value="all">All statuses</option><option value="qualified">Qualified</option><option value="needs_review">Needs review</option><option value="company_only">Company only</option></select><ChevronDown size={14} /></div></label>
                  <label className="prospect-filter"><span>Website</span><div className="filter-box"><Globe2 size={15} /><select aria-label="Website development filter" value={websiteFilter} onChange={(event) => setWebsiteFilter(event.target.value)}><option value="all">All website statuses</option><option value="broken_website">Verified official website broken</option><option value="listed_url_unavailable">Listed URL unavailable (verify official domain)</option><option value="verification_pending">Verification pending</option><option value="no_website_listed">No website listed (verify)</option><option value="has_website">Working website</option><option value="needs_improvement">Needs improvement</option></select><ChevronDown size={14} /></div></label>
                </div>
                {industryOptions.length > 1 && activeIndustryGroup && (
                  <div className="industry-quick" aria-label="Quick industry filter">
                    <div className="industry-group-tabs" role="tablist" aria-label="Industry groups">
                      <button type="button" className={`industry-group-tab${industryFilter === "all" ? " is-filtered" : ""}`} onClick={() => setIndustryFilter("all")}>All industries<b>{industryTotal.toLocaleString()}</b></button>
                      {industryGroups.map((group) => {
                        const selected = group.label === activeIndustryGroup.label;
                        return <button key={group.label} type="button" role="tab" aria-selected={selected} className={`industry-group-tab${selected ? " is-open" : ""}${group.label === selectedIndustryGroup ? " is-filtered" : ""}`} onClick={() => setIndustryChipGroup(group.label)}>{group.label}<b>{group.items.reduce((sum, item) => sum + item.count, 0).toLocaleString()}</b></button>;
                      })}
                    </div>
                    <div className="industry-chips" role="group" aria-label={`${activeIndustryGroup.label} industries`}>
                      {activeIndustryGroup.items.map((item) => {
                        const active = industryFilter.toLowerCase() === item.industry.toLowerCase();
                        return <button key={item.industry} type="button" className={`industry-chip${active ? " is-active" : ""}`} aria-pressed={active} onClick={() => setIndustryFilter(active ? "all" : item.industry)}>{item.industry}<b>{item.count.toLocaleString()}</b></button>;
                      })}
                    </div>
                  </div>
                )}
                <div className="prospect-tools">
                  <span className="prospect-tools-label"><Wrench size={13} />Website tools</span>
                  <button className="button button-secondary button-compact" type="button" onClick={() => void runWebsiteOpportunityCheck()} disabled={checkingWebsites || discoveringDomains || !!activeJob}>{checkingWebsites ? <LoaderCircle size={14} className="spin" /> : <Globe2 size={14} />}{checkingWebsites ? "Checking…" : "Check websites"}</button>
                  <button className="button button-secondary button-compact" type="button" onClick={() => void runOfficialDomainDiscovery()} disabled={discoveringDomains || checkingWebsites || !!activeJob}>{discoveringDomains ? <LoaderCircle size={14} className="spin" /> : <Search size={14} />}{discoveringDomains ? "Finding domains…" : "Find official domains"}</button>
                  <button className="button button-secondary button-compact" type="button" onClick={() => void runWebsiteQualityAnalysis()} disabled={analyzingWebsiteQuality || discoveringDomains || !!activeJob}>{analyzingWebsiteQuality ? <LoaderCircle size={14} className="spin" /> : <Gauge size={14} />}{analyzingWebsiteQuality ? "Analyzing…" : "Analyze site quality"}</button>
                </div>
              </div>

              {websiteCheckMessage && <div className="inline-progress decision-maker-result" role="status"><CheckCircle2 size={15} />{websiteCheckMessage}</div>}
              {domainDiscoveryMessage && <div className="inline-progress decision-maker-result" role="status"><CheckCircle2 size={15} />{domainDiscoveryMessage}</div>}
              {websiteQualityMessage && <div className="inline-progress decision-maker-result" role="status"><CheckCircle2 size={15} />{websiteQualityMessage}</div>}
              <details className="info-disclosure">
                <summary><Globe2 size={15} /> How RINGO checks websites <ChevronDown size={15} className="info-disclosure-chevron" /></summary>
                <div className="info-disclosure-grid">
                  <div>
                    <strong>Website availability</strong>
                    <p style={{ margin: "6px 0" }}>RINGO checks the listed URL directly, follows safe redirects, and retries transient failures. A 403, bot challenge, or unverified dead listing URL is never treated as proof that the company&apos;s official website is broken.</p>
                  </div>
                  <div>
                    <strong>Official-domain discovery</strong>
                    <p style={{ margin: "6px 0" }}>Use Find official domains to compare exact company names and city-level locations against OpenStreetMap and Overture Maps business listings. RINGO only replaces a prospect&apos;s website after the live page independently matches the company.</p>
                  </div>
                  <div>
                    <strong>Independent status check</strong>
                    <p style={{ margin: "6px 0" }}>Domainee is called automatically during site-quality analysis. Its reachability result and HTTP status are shown on each prospect.</p>
                  </div>
                  <div>
                    <strong>Mobile website quality</strong>
                    <p style={{ margin: "6px 0" }}>Google PageSpeed Insights runs automatically alongside Domainee. RINGO shows mobile Lighthouse scores, key performance metrics, and improvement opportunities when the provider returns a complete report.</p>
                  </div>
                </div>
                <small style={{ display: "block", marginTop: 12, opacity: 0.78 }}>No manual external checks are required. Providers that cannot be integrated reliably through a supported public API are intentionally not listed here. Provider failures appear in each prospect&apos;s External checks report; they are not silently counted as successful audits.</small>
              </details>
              {canSelectLeads && (
                <div className="lead-selection-toolbar">
                  <span>{selectedLeadIds.length ? selectedLeadIds.length + " prospect(s) selected" : "Select prospects using the checkboxes."}</span>
                  <div>
                    <small>Up to 100 selected · Hunter / GetProspect: max 25</small>
                    {selectedLeadIds.length > 0 && (
                      <>
                        <button
                          className="button button-secondary"
                          type="button"
                          onClick={() => void findHunterEmailsForSelectedLeads()}
                          disabled={
                            findingHunterPersonKey !== null || enrichingHunterSelection || enrichingHunter || enrichingHunterLeadId !== null ||
                            enrichingDecisionMakers || enrichingDecisionMakerLeadId !== null || enrichingDecisionMakerSelection || running || !!activeJob ||
                            health !== "online" || selectedLeadIds.length > 25 ||
                            !providers.some((provider) => provider.name === "Hunter.io" && provider.implemented && provider.configured)
                          }
                          title="Search Hunter.io for only the selected companies. Cached domains are reused."
                        >
                          {enrichingHunterSelection ? <LoaderCircle size={15} className="spin" /> : <Mail size={15} />}
                          {enrichingHunterSelection ? "Searching selected…" : "Find emails for selected (" + selectedLeadIds.length + ")"}
                        </button>
                        <button
                          className="button button-primary"
                          type="button"
                          onClick={() => void findPeopleFree(selectedLeadIds)}
                          disabled={freePeopleBusy !== null || running || !!activeJob || health !== "online" || selectedLeadIds.length > 10}
                          title={selectedLeadIds.length > 10 ? "Pick up to 10 companies at a time (free search limits)." : "Free: public search results (LinkedIn profiles), likely email patterns, checked with Reoon. Never logs in to LinkedIn."}
                        >
                          {freePeopleBusy === "selection" ? <LoaderCircle size={15} className="spin" /> : <Sparkles size={15} />}
                          {freePeopleBusy === "selection" ? "Finding people…" : "Find people free (" + selectedLeadIds.length + ")"}
                        </button>
                        <button
                          className="button button-secondary"
                          type="button"
                          onClick={() => void findDecisionMakersForSelectedLeads()}
                          disabled={
                            enrichingDecisionMakerSelection || enrichingDecisionMakers || enrichingDecisionMakerLeadId !== null ||
                            findingHunterPersonKey !== null || enrichingHunterSelection || enrichingHunter || enrichingHunterLeadId !== null || running || !!activeJob ||
                            health !== "online" || selectedLeadIds.length > 25 ||
                            !providers.some((provider) => provider.name === "GetProspect People Search" && provider.implemented && provider.configured)
                          }
                          title="Search GetProspect for decision-makers at only the selected companies. Cached results are reused."
                        >
                          {enrichingDecisionMakerSelection ? <LoaderCircle size={15} className="spin" /> : <Users size={15} />}
                          {enrichingDecisionMakerSelection ? "Searching selected…" : "Find decision-makers (" + selectedLeadIds.length + ")"}
                        </button>
                        <button
                          className="button button-secondary"
                          type="button"
                          onClick={() => void findDecisionMakersForSelectedLeads(true)}
                          disabled={
                            enrichingDecisionMakerSelection || enrichingDecisionMakers || enrichingDecisionMakerLeadId !== null ||
                            enrichingHunterSelection || enrichingHunter || enrichingHunterLeadId !== null || running || !!activeJob ||
                            health !== "online" || selectedLeadIds.length > 25 ||
                            !providers.some((provider) => provider.name === "GetProspect People Search" && provider.implemented && provider.configured)
                          }
                          title="Bypass saved GetProspect results and run a fresh People Search. May use provider credits."
                        >
                          {forceRefreshingDecisionMakerSelection ? <LoaderCircle size={15} className="spin" /> : <Users size={15} />}
                          {forceRefreshingDecisionMakerSelection ? "Refreshing cache…" : "Force fresh search (" + selectedLeadIds.length + ")"}
                        </button>
                        <button className="button button-secondary" type="button" onClick={() => setCrmTarget({ kind: "leads", leadIds: selectedLeadIds, label: `${selectedLeadIds.length} selected compan${selectedLeadIds.length === 1 ? "y" : "ies"}` })}>
                          <Send size={15} /> {"Send to CRM (" + selectedLeadIds.length + ")"}
                        </button>
                        {user.role === "owner" && (
                          <button className="button button-danger" type="button" onClick={() => void deleteSelectedLeads()} disabled={deletingLeads || !!activeJob || enrichingHunterSelection}>
                          {deletingLeads ? <LoaderCircle size={15} className="spin" /> : <Trash2 size={15} />}
                          {deletingLeads ? "Deleting…" : "Delete selected (" + selectedLeadIds.length + ")"}
                          </button>
                        )}
                      </>
                    )}
                  </div>
                </div>
              )}
              {hunterSelectionMessage && <div className="inline-progress decision-maker-result" role="status" aria-live="polite"><Mail size={15} />{hunterSelectionMessage}</div>}
              {decisionMakerSelectionMessage && <div className="inline-progress decision-maker-result" role="status" aria-live="polite"><Users size={15} />{decisionMakerSelectionMessage}</div>}
              {deleteMessage && <div className="inline-progress decision-maker-result" role="status"><CheckCircle2 size={15} />{deleteMessage}</div>}
              <div className="table-wrap">
                <table className={`lead-table ${canSelectLeads ? "lead-table-selectable" : ""}`}>
                  <thead><tr>{canSelectLeads && <th className="lead-selection-column"><input type="checkbox" aria-label="Select all visible prospects" checked={allVisibleLeadsSelected} onChange={toggleVisibleLeadSelection} disabled={!filteredLeads.length || filteredLeads.length > 100 || deletingLeads || !!activeJob} /></th>}<th>COMPANY</th><th>LOCATION</th><th>COMPANY SIZE</th><th>DECISION-MAKERS</th><th>CONTACT INFO</th><th>SCORE</th><th>STATUS</th></tr></thead>
                  <tbody>
                    {filteredLeads.length === 0 ? (
                      <tr><td colSpan={canSelectLeads ? 8 : 7}><div className="large-empty table-empty"><div className="empty-visual"><Globe2 size={23} /></div><h3>No prospects found</h3><p>{activeCampaign ? "Run discovery to find companies matching this campaign." : "Select or create a campaign to begin."}</p></div></td></tr>
                    ) : filteredLeads.map((lead) => (
                      <FragmentLead
                        key={lead.id}
                        lead={lead}
                        selectable={canSelectLeads}
                        selected={selectedLeadIds.includes(lead.id)}
                        onSelect={() => toggleLeadSelection(lead.id)}
                        expanded={expandedDecisionMakersLead === lead.id}
                        onToggle={() => setExpandedDecisionMakersLead((current) => current === lead.id ? null : lead.id)}
                        onOpenLead={() => setSelectedLead(lead.id)}
                        crmLinks={crmLinks[lead.id]}
                        onFindDecisionMakers={() => void findDecisionMakersForLead(lead)}
                        onFindPeopleFree={() => void findPeopleFree([lead.id], lead)}
                        findingPeopleFree={freePeopleBusy === lead.id}
                        freePeopleDisabled={freePeopleBusy !== null || running || !!activeJob || health !== "online"}
                        findingDecisionMakers={enrichingDecisionMakerLeadId === lead.id}
                        onFindEmails={() => void findHunterEmailsForLead(lead)}
                        findingEmails={enrichingHunterLeadId === lead.id}
                        onFindPersonEmail={(person, providerName) => void findHunterEmailForPerson(lead, person, providerName)}
                        emailFinderProviders={providers.filter((provider) => provider.category === "Email discovery" && provider.implemented && provider.configured)}
                        selectedEmailFinderProviders={selectedEmailFinderProviders}
                        onSelectPersonEmailProvider={(person, providerName) => {
                          const personKey = `${lead.id}:${(person.linkedin_url || `${person.name || ""}|${person.title || ""}`).toLowerCase()}`;
                          setSelectedEmailFinderProviders((current) => ({ ...current, [personKey]: providerName }));
                        }}
                        findingHunterPersonKey={findingHunterPersonKey}
                        hunterPersonMessages={hunterPersonMessages}
                        emailActionDisabled={!providers.some((p) => p.name === "Hunter.io" && p.implemented && p.configured) || findingHunterPersonKey !== null || enrichingHunter || enrichingHunterLeadId !== null || enrichingHunterSelection || enrichingDecisionMakers || enrichingDecisionMakerLeadId !== null || enrichingDecisionMakerSelection || running || !!activeJob || health !== "online"}
                        personEmailActionDisabled={!providers.some((p) => p.category === "Email discovery" && p.implemented && p.configured) || findingHunterPersonKey !== null || enrichingHunter || enrichingHunterLeadId !== null || enrichingHunterSelection || enrichingDecisionMakers || enrichingDecisionMakerLeadId !== null || enrichingDecisionMakerSelection || running || !!activeJob || health !== "online"}
                        emailActionMessage={hunterLeadMessages[lead.id] || ""}
                        decisionMakerActionDisabled={
                          findingHunterPersonKey !== null ||
                          !providers.some((p) => p.name === "GetProspect People Search" && p.implemented && p.configured) ||
                          enrichingDecisionMakers ||
                          enrichingDecisionMakerLeadId !== null ||
                          enrichingDecisionMakerSelection ||
                          enrichingHunterSelection ||
                          enrichingHunter ||
                          running ||
                          !!activeJob ||
                          health !== "online"
                        }
                        decisionMakerActionMessage={decisionMakerLeadMessages[lead.id] || ""}
                      />
                    ))}
                  </tbody>
                </table>
              </div>
              {leads.length >= 500 * leadPages && leadPages < 20 && (activeCampaign?.lead_count || 0) > leads.length && (
                <div className="lead-load-more">
                  <button className="button button-secondary" type="button" onClick={() => void loadMoreLeads()} disabled={loadingMoreLeads}>
                    {loadingMoreLeads ? <LoaderCircle size={15} className="spin" /> : <ChevronDown size={15} />}
                    {loadingMoreLeads ? "Loading…" : `Show 500 more (showing ${leads.length.toLocaleString()})`}
                  </button>
                </div>
              )}
              <div className="table-footer"><span>Public contact details are syntax-checked; email deliverability is not confirmed. Personal mailbox domains are flagged for review.</span><span><ShieldCheck size={14} /> RINGO WORKSPACE</span></div>
            </section>
          )}


          {activeView === "leads" && activeLead && (
            <>
              <button className="lead-drawer-scrim" onClick={() => setSelectedLead(null)} aria-label="Close lead details" />
              <aside className="lead-detail-drawer" aria-label={activeLead.company_name + " lead details"}>
                <div className="lead-drawer-header">
                  <div><span className="section-kicker">PROSPECT DETAILS</span><h2>{activeLead.company_name}</h2><p>{activeLead.industry || "Industry not available"}</p></div>
                  <button className="lead-drawer-close" onClick={() => setSelectedLead(null)} aria-label="Close details"><X size={18} /></button>
                </div>
                <div className="lead-drawer-content">
                  <div className="lead-drawer-score"><span>LEAD SCORE</span><strong>{activeLead.score}/100</strong><Badge tone={statusTone(activeLead.status)}>{activeLead.status.replaceAll("_", " ")}</Badge></div>
                  <section className="lead-drawer-section drawer-stage">
                    <h3><Kanban size={15} /> Outreach stage</h3>
                    <div className="stage-pills" role="radiogroup" aria-label="Outreach stage">
                      {OUTREACH_STAGES.map((stage) => (
                        <button
                          key={stage.id}
                          role="radio"
                          aria-checked={stageOf(activeLead) === stage.id}
                          className={stageOf(activeLead) === stage.id ? "active" : ""}
                          style={{ ["--c" as string]: stage.color }}
                          disabled={movingLeadId === activeLead.id}
                          onClick={() => void moveLeadStage(activeLead.id, stage.id)}
                        >
                          <i />{stage.label}
                        </button>
                      ))}
                    </div>
                  </section>
                  <CrmLeadPanel links={crmLinks[activeLead.id]} onSend={() => setCrmTarget({ kind: "leads", leadIds: [activeLead.id], label: activeLead.company_name })} />
                  {activeLead.ai_analyzed_at && (
                    <section className="lead-drawer-section ai-insight">
                      <h3><Bot size={14} /> AI insight
                        <Badge tone={activeLead.ai_industry_match ? "green" : "neutral"}>
                          {activeLead.ai_industry_match ? "Industry fit" : "Not a fit"}{activeLead.ai_confidence != null ? ` · ${Math.round(activeLead.ai_confidence * 100)}%` : ""}
                        </Badge>
                      </h3>
                      {activeLead.ai_summary && <p className="ai-line"><strong>Summary</strong><span>{activeLead.ai_summary}</span></p>}
                      {activeLead.ai_fit_reason && <p className="ai-line"><strong>Why</strong><span>{activeLead.ai_fit_reason}</span></p>}
                      {activeLead.ai_icebreaker && (
                        <div className="ai-icebreaker">
                          <span>{activeLead.ai_icebreaker}</span>
                          <button onClick={() => void copyLeadValue(activeLead.ai_icebreaker || "", "ai-icebreaker")} aria-label="Copy opening line">
                            {copiedLeadValue === "ai-icebreaker" ? <CheckCircle2 size={14} /> : <Copy size={14} />}
                          </button>
                        </div>
                      )}
                      {activeLead.ai_model && <small className="ai-model">Generated by {activeLead.ai_model}. Review before sending.</small>}
                    </section>
                  )}
                  <section className="lead-drawer-section">
                    <h3>Company information</h3>
                    <div className="lead-copy-row"><span>Website</span>{activeLead.website ? <div><a href={activeLead.website.startsWith("http") ? activeLead.website : "https://" + activeLead.website} target="_blank" rel="noreferrer">{activeLead.website.replace(/^https?:\/\//, "")}</a><button onClick={() => void copyLeadValue(activeLead.website || "", "website")} aria-label="Copy website">{copiedLeadValue === "website" ? <CheckCircle2 size={15} /> : <Copy size={15} />}</button></div> : <strong>Not available</strong>}</div>
                    <div className="lead-copy-row"><span>Industry</span><strong>{activeLead.industry || "—"}</strong></div>
                    <div className="lead-copy-row"><span>Location</span><strong>{[activeLead.address, activeLead.city, activeLead.region, activeLead.country].filter(Boolean).join(", ") || "—"}</strong></div>
                  </section>
                  <section className="lead-drawer-section">
                    <h3>Company size & firmographics</h3>
                    <div className="lead-copy-row"><span>Employees</span><strong>{activeLead.employee_count !== null && activeLead.employee_count !== undefined ? activeLead.employee_count.toLocaleString() : "Not publicly available"}</strong></div>
                    <div className="lead-copy-row"><span>Employee range</span><strong>{activeLead.employee_range || "Not available"}</strong></div>
                    <div className="lead-copy-row"><span>Annual revenue</span><strong>{activeLead.annual_revenue || "Not publicly available"}</strong></div>
                    <div className="lead-copy-row"><span>Founded</span><strong>{activeLead.founded_year || "Not available"}</strong></div>
                    <div className="lead-copy-row"><span>Company type</span><strong>{activeLead.company_type || "Not available"}</strong></div>
                    <div className="lead-copy-row"><span>Published address</span><strong>{activeLead.headquarters || "Not available"}</strong></div>
                    {activeLead.firmographic_source && <small>{activeLead.firmographic_source}</small>}
                    {Object.entries(activeLead.public_data?.["website_firmographics"] || {}).length > 0 && (
                      <div className="lead-public-records">
                        <strong>Website metric evidence</strong>
                        {Object.entries(activeLead.public_data?.["website_firmographics"] || {}).map(([metric, raw]) => {
                          const evidence = raw && typeof raw === "object"
                            ? raw as Record<string, unknown>
                            : {};
                          const details = [
                            typeof evidence.claim === "string" ? evidence.claim : null,
                            typeof evidence.source_type === "string" ? evidence.source_type : null,
                            typeof evidence.heading === "string" ? evidence.heading : null,
                          ].filter(Boolean).join(" · ");
                          const sourceUrl = typeof evidence.source_url === "string" ? evidence.source_url : null;
                          return (
                            <div className="lead-copy-row" key={metric}>
                              <span>{metric.replaceAll("_", " ")}<small>{details || "Published website claim"}</small></span>
                              {sourceUrl && <a href={sourceUrl} target="_blank" rel="noreferrer">View page</a>}
                            </div>
                          );
                        })}
                      </div>
                    )}
                    {Object.entries(activeLead.public_data || {}).filter(([provider]) => (
                      provider !== "website_firmographics" && provider !== "hunter_email_results"
                    )).length > 0 && (
                      <div className="lead-public-records">
                        <strong>Free public records</strong>
                        {Object.entries(activeLead.public_data || {})
                          .filter(([provider]) => (
                            provider !== "website_firmographics" && provider !== "hunter_email_results"
                          ))
                          .map(([provider, facts]) => {
                            const url = typeof facts.url === "string" ? facts.url : null;
                            const details = Object.entries(facts)
                              .filter(([key, value]) => key !== "url" && value !== null && value !== "")
                              .map(([key, value]) => {
                                const rendered = typeof value === "object"
                                  ? JSON.stringify(value)
                                  : String(value);
                                return `${key.replaceAll("_", " ")}: ${rendered}`;
                              })
                              .join(" · ");
                            return (
                              <div className="lead-copy-row" key={provider}>
                                <span>{provider}<small>{details || "Public record matched"}</small></span>
                                {url && <a href={url} target="_blank" rel="noreferrer">View source</a>}
                              </div>
                            );
                          })}
                      </div>
                    )}
                  </section>
                  <section className="lead-drawer-section">
                    <h3>Email addresses <Badge>{activeLead.emails?.length || 0}</Badge></h3>
                    {activeLead.emails?.length ? activeLead.emails.map((email, index) => (
                      <div className="lead-copy-row" key={email + "-" + index}><span className="lead-copy-value">{email}<small>{leadEmailStatus(activeLead, email).label}</small></span><button onClick={() => void copyLeadValue(email, "email-" + index)} aria-label={"Copy " + email}>{copiedLeadValue === "email-" + index ? <CheckCircle2 size={15} /> : <Copy size={15} />}</button></div>
                    )) : <p className="lead-drawer-empty">No email addresses found.</p>}
                  </section>
                  <section className="lead-drawer-section">
                    <h3>Phone numbers <Badge>{activeLead.phones?.length || 0}</Badge></h3>
                    {activeLead.phones?.length ? activeLead.phones.map((phone, index) => (
                      <div className="lead-copy-row" key={phone + "-" + index}><a href={"tel:" + phone}>{phone}</a><button onClick={() => void copyLeadValue(phone, "phone-" + index)} aria-label={"Copy " + phone}>{copiedLeadValue === "phone-" + index ? <CheckCircle2 size={15} /> : <Copy size={15} />}</button></div>
                    )) : <p className="lead-drawer-empty">No phone numbers found.</p>}
                  </section>
                  <section className="lead-drawer-section">
                    <h3>Decision-makers <Badge>{activeLead.decision_makers?.length || 0}</Badge></h3>
                    {activeLead.decision_makers?.length ? activeLead.decision_makers.map((person, index) => (
                      <article className="lead-drawer-person" key={(person.name || "contact") + "-" + index}>
                        <div className="person-avatar">{initials(person.name || "Unknown")}</div>
                        <div className="lead-drawer-person-main"><strong>{person.name || "Unknown contact"}</strong><span>{person.title || "Title not available"}</span>{person.location && <small>{person.location}</small>}{person.linkedin_url && <a href={person.linkedin_url} target="_blank" rel="noreferrer">View LinkedIn <ExternalLink size={12} /></a>}</div>
                        {person.name && <button onClick={() => void copyLeadValue(person.name || "", "person-" + index)} aria-label={"Copy " + person.name}>{copiedLeadValue === "person-" + index ? <CheckCircle2 size={15} /> : <Copy size={15} />}</button>}
                      </article>
                    )) : <p className="lead-drawer-empty">No decision-makers identified yet.</p>}
                  </section>
                  <section className="lead-drawer-section"><h3>Discovery sources</h3><div className="lead-drawer-badges">{(activeLead.source_names || []).map((source) => <Badge key={source}>{source}</Badge>)}</div></section>
                  {activeLead.linkedin_url && <a className="button button-secondary lead-drawer-link" href={activeLead.linkedin_url} target="_blank" rel="noreferrer">Company LinkedIn <ExternalLink size={14} /></a>}
                </div>
              </aside>
            </>
          )}

          {activeView === "pipeline" && (
            <section className="view-section pipeline-view">
              {!activeCampaign ? (
                <div className="large-empty"><div className="empty-visual"><Kanban size={25} /></div><h3>Pick a campaign</h3><p>Choose a campaign on the left to see its outreach pipeline.</p></div>
              ) : leads.length === 0 ? (
                <div className="large-empty"><div className="empty-visual"><Kanban size={25} /></div><h3>No leads to work yet</h3><p>Find leads first, then move them from New to Contacted, Replied and Meeting booked.</p><button className="button button-primary" onClick={() => setShowDiscoverySetup(true)}><Zap size={16} /> Find more leads</button></div>
              ) : (
                <>
                  <div className="pipeline-summary">
                    {OUTREACH_STAGES.map((stage) => (
                      <div key={stage.id} className="pipeline-stat">
                        <i style={{ background: stage.color }} />
                        <span>{stage.label}</span>
                        <b>{(insights?.pipeline[stage.id] ?? leads.filter((lead) => stageOf(lead) === stage.id).length).toLocaleString()}</b>
                      </div>
                    ))}
                    <div className="pipeline-stat highlight"><Mail size={14} /><span>Reply rate</span><b>{insights?.reply_rate != null ? `${insights.reply_rate}%` : "—"}</b></div>
                  </div>
                  <p className="pipeline-help"><Kanban size={14} /> Drag a card to another column, or use its stage menu. Click a card to see the full lead with the AI icebreaker.</p>
                  <PipelineBoard
                    leads={leads}
                    movingId={movingLeadId}
                    onMove={(id, stage) => void moveLeadStage(id, stage)}
                    onOpen={(id) => setSelectedLead(id)}
                  />
                </>
              )}
            </section>
          )}

          {activeView === "audits" && (
            <section className="view-section audits-view">
              {!activeCampaign ? (
                <div className="large-empty"><div className="empty-visual"><Globe2 size={25} /></div><h3>Pick a campaign</h3><p>Choose a campaign on the left to audit its websites.</p></div>
              ) : (
                <>
                  <div className="audit-toolbar">
                    <div className="audit-stats">
                      <div><b>{(insights?.website.broken_website || 0) + (insights?.website.listed_url_unavailable || 0)}</b><span>Broken / unreachable</span></div>
                      <div><b>{insights?.website.no_website_listed || 0}</b><span>No website</span></div>
                      <div><b>{insights?.website.needs_improvement || 0}</b><span>Needs improvement</span></div>
                      <div><b>{insights?.website.has_website || 0}</b><span>Working sites</span></div>
                    </div>
                    <div className="audit-actions">
                      <button className="button button-secondary" disabled={!activeId || leads.length === 0 || checkingWebsites || !!activeJob} onClick={() => void runWebsiteOpportunityCheck()}>
                        {checkingWebsites ? <LoaderCircle size={16} className="spin" /> : <Globe2 size={16} />} {checkingWebsites ? "Checking…" : "Check websites"}
                      </button>
                      <button className="button button-secondary" disabled={!activeId || leads.length === 0 || discoveringDomains || !!activeJob} onClick={() => void runOfficialDomainDiscovery()}>
                        {discoveringDomains ? <LoaderCircle size={16} className="spin" /> : <Search size={16} />} {discoveringDomains ? "Searching…" : "Find official domains"}
                      </button>
                      <button className="button button-primary" disabled={!activeId || leads.length === 0 || analyzingWebsiteQuality || !!activeJob} onClick={() => void runWebsiteQualityAnalysis()}>
                        {analyzingWebsiteQuality ? <LoaderCircle size={16} className="spin" /> : <Gauge size={16} />} {analyzingWebsiteQuality ? "Analyzing…" : "Analyze site quality"}
                      </button>
                    </div>
                  </div>
                  {[websiteCheckMessage, domainDiscoveryMessage, websiteQualityMessage].filter(Boolean).map((message) => (
                    <div className="inline-progress decision-maker-result" role="status" key={message}><CheckCircle2 size={15} />{message}</div>
                  ))}
                  <WebsiteAudits leads={auditLeads} onOpen={(id) => setSelectedLead(id)} />
                </>
              )}
            </section>
          )}

          {activeView === "activity" && (
            <section className="surface-panel activity-page">
              {activeJob && (
                <div className={`discovery-live-banner ${activeJob.status === "cancelling" ? "is-cancelling" : ""}`} role="status" aria-live="polite">
                  <div className="discovery-live-art" aria-hidden="true">
                    <span className="discovery-live-solar-rays" />
                    <span className="discovery-live-orbit-plane discovery-live-orbit-plane--outer">
                      <span className="discovery-live-orbit-spinner discovery-live-orbit-spinner--outer">
                        <span className="discovery-live-orbit-star discovery-live-orbit-star--large"><svg viewBox="0 0 24 24"><path d="M12 1.2 14.8 8.4 22.5 9.1 16.6 14.1 18.4 21.7 12 17.5 5.6 21.7 7.4 14.1 1.5 9.1 9.2 8.4Z" /></svg></span>
                        <span className="discovery-live-orbit-star discovery-live-orbit-star--small discovery-live-orbit-star--outer-second"><svg viewBox="0 0 24 24"><path d="M12 1.2 14.8 8.4 22.5 9.1 16.6 14.1 18.4 21.7 12 17.5 5.6 21.7 7.4 14.1 1.5 9.1 9.2 8.4Z" /></svg></span>
                      </span>
                    </span>
                    <span className="discovery-live-orbit-plane discovery-live-orbit-plane--middle">
                      <span className="discovery-live-orbit-spinner discovery-live-orbit-spinner--middle">
                        <span className="discovery-live-orbit-star discovery-live-orbit-star--medium"><svg viewBox="0 0 24 24"><path d="M12 1.2 14.8 8.4 22.5 9.1 16.6 14.1 18.4 21.7 12 17.5 5.6 21.7 7.4 14.1 1.5 9.1 9.2 8.4Z" /></svg></span>
                        <span className="discovery-live-orbit-star discovery-live-orbit-star--tiny discovery-live-orbit-star--middle-second"><svg viewBox="0 0 24 24"><path d="M12 1.2 14.8 8.4 22.5 9.1 16.6 14.1 18.4 21.7 12 17.5 5.6 21.7 7.4 14.1 1.5 9.1 9.2 8.4Z" /></svg></span>
                      </span>
                    </span>
                    <span className="discovery-live-orbit-plane discovery-live-orbit-plane--inner">
                      <span className="discovery-live-orbit-spinner discovery-live-orbit-spinner--inner">
                        <span className="discovery-live-orbit-star discovery-live-orbit-star--small"><svg viewBox="0 0 24 24"><path d="M12 1.2 14.8 8.4 22.5 9.1 16.6 14.1 18.4 21.7 12 17.5 5.6 21.7 7.4 14.1 1.5 9.1 9.2 8.4Z" /></svg></span>
                      </span>
                    </span>
                    <span className="discovery-live-starfield" />
                    <span className="discovery-live-medallion">
                      <Image src="/ringo-logo.png" alt="" width={54} height={54} />
                    </span>
                    <span className="discovery-live-glint discovery-live-glint--one" />
                    <span className="discovery-live-glint discovery-live-glint--two" />
                  </div>
                  <div className="discovery-live-copy">
                    <span className="discovery-live-kicker">
                      <i className="discovery-live-dot" />
                      {activeJob.status === "cancelling" ? "STOPPING DISCOVERY" : activeJob.status === "queued" ? "PREPARING DISCOVERY" : "LIVE DISCOVERY"}
                    </span>
                    <h3>
                      {activeJob.status === "cancelling"
                        ? "RINGO is safely stopping this run"
                        : activeJob.status === "queued"
                          ? "RINGO is getting ready to find companies"
                          : "RINGO is finding your next customers"}
                    </h3>
                    <p>
                      {activeJob.status === "cancelling"
                        ? "The current provider request will finish safely. Companies already saved will remain in your campaign."
                        : activeJob.status === "queued"
                          ? "Your selected data sources are being prepared. Results will appear here automatically."
                          : "Searching your selected data sources for matching businesses. New results appear here automatically."}
                    </p>
                    {activeJob.providers_used?.length > 0 && (
                      <div className="discovery-live-sources">
                        {activeJob.providers_used.map((provider) => <span key={provider}>{provider}</span>)}
                      </div>
                    )}
                    <div className="discovery-live-track" aria-hidden="true"><span /></div>
                  </div>
                  <div className="discovery-live-count">
                    <strong>{activeJob.discovered_count.toLocaleString()}</strong>
                    <span>companies found</span>
                    <small>Target: {activeJob.requested_limit ?? "—"}</small>
                  </div>
                </div>
              )}
              <div className="view-toolbar">
                <div><span className="result-caption">JOB HISTORY</span><h2>Discovery runs</h2><p>Review provider results and enrichment details for your campaigns.</p></div>
                <Badge tone="blue">{jobs.length} runs in selected campaign</Badge>
              </div>
              {!activeCampaign ? (
                <div className="large-empty"><h3>Select a campaign</h3><p>Choose a campaign to view its discovery history.</p></div>
              ) : jobs.length === 0 ? (
                <div className="large-empty"><div className="empty-visual"><Activity size={23} /></div><h3>No runs yet</h3><p>Your campaign discovery activity will show up here.</p></div>
              ) : (
                <div className="job-history">
                  {jobs.map((job) => (
                    <article className="history-card" key={job.id}>
                      <div className="history-head">
                        <div className={`history-icon ${job.status}`}><Activity size={18} /></div>
                        <div className="history-title"><strong>Discovery run #{job.id}</strong><span><CalendarDays size={13} /> {formatDate(job.created_at)}</span></div>
                        <Badge tone={statusTone(job.status)}>{job.status}</Badge>
                        {(job.status === "running" || job.status === "queued") && (
                          <button
                            type="button"
                            className="button button-secondary"
                            onClick={() => void cancelDiscoveryRun(job)}
                            disabled={cancellingJobId !== null}
                            title="Stop this discovery run after its current provider request finishes"
                          >
                            {cancellingJobId === job.id
                              ? <LoaderCircle size={14} className="spin" />
                              : <Ban size={14} />}
                            {cancellingJobId === job.id ? "Cancelling…" : "Cancel run"}
                          </button>
                        )}
                        {job.status === "cancelling" && <Badge tone="warning">Cancelling…</Badge>}
                      </div>
                      <div className="history-stats">
                        <div><span>Discovered</span><strong>{job.discovered_count}</strong></div>
                        <div><span>New</span><strong>{job.inserted_count}</strong></div>
                        <div><span>Updated</span><strong>{job.updated_count}</strong></div>
                        <div><span>Requested</span><strong>{job.requested_limit ?? "—"}</strong></div>
                      </div>
                      {job.providers_used?.length > 0 && <div className="history-providers"><span>COMPANY SOURCES</span>{job.providers_used.map((provider) => <Badge key={provider}>{provider}</Badge>)}</div>}
                      {job.provider_logs?.length > 0 && (
                        <div className="provider-log-list">
                          {job.provider_logs.map((log, index) => (
                            <div className="provider-log" key={`${job.id}-${log.provider}-${index}`}>
                              <span className={`log-dot ${statusTone(log.status)}`} />
                              <strong>{log.provider}</strong>
                              <Badge tone={statusTone(log.status)}>{log.status}</Badge>
                              <span className="log-description">
                                {log.industry || log.location ? `${[log.industry, log.location].filter(Boolean).join(" · ")} — ` : ""}
                                {(log.status === "error" || log.status === "skipped" || log.status === "no_data") && log.message
                                  ? log.message
                                  : log.provider === "Campaign Target Filters"
                                    ? `Missing website: ${log.missing_website ?? 0} · Included phrase misses kept: ${log.keyword_mismatch ?? 0} · Excluded: ${log.excluded_keyword ?? 0}`
                                    : log.provider === "AI Lead Analysis" && log.enriched !== undefined
                                      ? `${log.enriched} lead${log.enriched === 1 ? "" : "s"} analyzed${log.skipped ? ` · ${log.skipped} unchanged (skipped)` : ""}${log.message ? ` · ${log.message}` : ""}`
                                    : log.people_found !== undefined
                                      ? `${log.people_found} people found`
                                      : log.found !== undefined
                                        ? `${log.found} returned · ${log.accepted ?? log.found} kept${log.message ? ` · ${log.message}` : ''}`
                                        : log.enriched !== undefined
                                          ? `${log.enriched} websites enriched`
                                          : log.message || "Provider completed"}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                      {job.error_message && <div className="job-error"><XCircle size={14} /> {job.error_message}</div>}
                    </article>
                  ))}
                </div>
              )}
            </section>
          )}


          {activeView === "actors" && (
            <section className="view-section actor-marketplace">
              {runDialogActor && activeId !== null && (
                <ApifyRunDialog
                  campaignId={activeId}
                  campaignName={activeCampaign?.name || "this campaign"}
                  actor={runDialogActor}
                  onClose={() => setRunDialogActor(null)}
                  onQueued={(queued) => {
                    setRunDialogActor(null);
                    setActorRunRequestMessage(`${queued.actor_title} is queued. It starts on Apify within a few seconds; this page updates by itself.`);
                    void loadActorRunRequests(activeId);
                    void loadActorPolicy(activeId);
                    void loadActorExecutionStatus(activeId);
                    void loadActorSpendLedger(activeId);
                    void loadSavedActors(activeId);
                  }}
                />
              )}
              <div className="actor-marketplace-banner">
                <div>
                  <div className="section-kicker">APIFY STORE DISCOVERY</div>
                  <h2>Extend RINGO with specialist Actors.</h2>
                  <p>Find an Actor in the Apify Store, save it to a campaign, then press <b>Run now</b>. Apify stops at your spend cap, and the results land in the campaign as leads.</p>
                </div>
                <div className="actor-marketplace-stats">
                  <div><strong>{actorTotal.toLocaleString()}</strong><span>Store results</span></div>
                  <div><strong>{savedActors.length}</strong><span>Saved to campaign</span></div>
                </div>
                <label className="actor-campaign-picker">
                  <span>Campaign shortlist</span>
                  <select value={activeId ?? ""} onChange={(event) => setActiveId(event.target.value ? Number(event.target.value) : null)}>
                    <option value="">Select a campaign</option>
                    {campaigns.map((campaign) => <option value={campaign.id} key={campaign.id}>{campaign.name}</option>)}
                  </select>
                </label>
              </div>

              <section className="actor-usage-panel">
                <div className="actor-usage-heading">
                  <div>
                    <div className="section-kicker">APIFY ACCOUNT USAGE</div>
                    <strong>Monthly usage & account limits</strong>
                    <span>Live account-wide figures from Apify.</span>
                  </div>
                  <button type="button" onClick={() => void loadActorUsage()} disabled={actorUsageLoading}>
                    {actorUsageLoading ? <LoaderCircle size={14} className="spin" /> : <RefreshCw size={14} />}
                    Refresh usage
                  </button>
                </div>
                {actorUsageLoading ? (
                  <div className="actor-usage-loading"><LoaderCircle size={17} className="spin" /> Reading Apify account limits…</div>
                ) : actorUsage ? (
                  <>
                    <div className="actor-usage-main">
                      <div className="actor-usage-amount">
                        <strong>{actorUsage.current.monthly_usage_usd === null ? "—" : `${actorUsage.current.monthly_usage_usd.toFixed(2)}`}</strong>
                        <span>used this billing cycle</span>
                      </div>
                      <div className="actor-usage-remaining">
                        <strong>{actorUsage.limits.monthly_usage_usd === null ? "No limit reported" : `${actorUsage.limits.monthly_usage_usd.toFixed(2)}`}</strong>
                        <span>account usage limit</span>
                      </div>
                      <div className="actor-usage-remaining">
                        <strong>{actorUsage.remaining_monthly_usage_usd === null ? "—" : `${actorUsage.remaining_monthly_usage_usd.toFixed(2)}`}</strong>
                        <span>remaining in reported limit</span>
                      </div>
                    </div>
                    {actorUsage.monthly_usage_percent !== null && (
                      <div className="actor-usage-meter" aria-label={`${actorUsage.monthly_usage_percent}% of monthly account usage limit used`}>
                        <div><span>Monthly usage</span><strong>{actorUsage.monthly_usage_percent.toFixed(1)}%</strong></div>
                        <div className="actor-usage-track"><span style={{ width: `${Math.min(100, actorUsage.monthly_usage_percent)}%` }} /></div>
                      </div>
                    )}
                    <div className="actor-usage-stats">
                      <span><strong>{actorUsage.current.active_actor_job_count ?? "—"}</strong> active Actor jobs <em>/ {actorUsage.limits.concurrent_actor_jobs ?? "—"} account limit</em></span>
                      <span><strong>{actorUsage.current.monthly_actor_compute_units?.toLocaleString() ?? "—"}</strong> compute units <em>/ {actorUsage.limits.monthly_actor_compute_units?.toLocaleString() ?? "—"} limit</em></span>
                      <span><strong>{actorUsage.current.actor_memory_gbytes ?? "—"} GB</strong> Actor memory <em>/ {actorUsage.limits.actor_memory_gbytes ?? "—"} GB limit</em></span>
                    </div>
                    <p className="actor-usage-note">This is the whole Apify account, including use outside RINGO. RINGO never changes your Apify billing settings. {actorUsage.usage_cycle.start_at ? `Cycle starts ${new Date(actorUsage.usage_cycle.start_at).toLocaleDateString()}.` : ""}</p>
                  </>
                ) : (
                  <div className="actor-usage-error">{actorUsageMessage || "Apify account usage is not available."}</div>
                )}
              </section>

              <form className="actor-search-panel" onSubmit={(event) => {
                event.preventDefault();
                void loadActors(actorSearch, actorSort, actorFreeOnly);
              }}>
                <label className="actor-search-field">
                  <Search size={17} />
                  <input
                    value={actorSearch}
                    onChange={(event) => setActorSearch(event.target.value)}
                    placeholder="Search Actors: Google Maps, business leads, website crawler..."
                    maxLength={120}
                  />
                </label>
                <label className="actor-sort-field">
                  <span>Sort by</span>
                  <select value={actorSort} onChange={(event) => setActorSort(event.target.value)}>
                    <option value="popularity">Popularity</option>
                    <option value="relevance">Relevance</option>
                    <option value="newest">Newest</option>
                    <option value="lastUpdate">Recently updated</option>
                  </select>
                </label>
                <label className="actor-free-filter">
                  <input type="checkbox" checked={actorFreeOnly} onChange={(event) => setActorFreeOnly(event.target.checked)} />
                  Free Actors only
                </label>
                <button className="button button-primary" type="submit" disabled={actorLoading}>
                  {actorLoading ? <LoaderCircle size={16} className="spin" /> : <Search size={16} />}
                  Search Store
                </button>
              </form>

              {actorError && <div className="actor-error"><XCircle size={16} />{actorError}</div>}
              <div className="actor-results-heading">
                <div><strong>{actorLoading ? "Searching Apify Store…" : `${actorTotal.toLocaleString()} Actors in this result page`}</strong><span>Public Store results · max 25 per request</span></div>
                <a href="https://apify.com/store" target="_blank" rel="noreferrer">Open Apify Store <ExternalLink size={13} /></a>
              </div>
              <section className="actor-saved-section">
                <div className="actor-saved-heading">
                  <div><strong>Campaign Actor shortlist</strong><span>{savedActors.length} saved Actor{savedActors.length === 1 ? "" : "s"} for {activeCampaign?.name || "this campaign"}</span></div>
                  <Badge tone={savedActors.length ? "green" : "neutral"}>{savedActors.length ? "Saved" : "No Actors yet"}</Badge>
                </div>
                {savedActors.length ? (
                  <div className="actor-saved-list">
                    {savedActors.map((actor) => (
                      <article className="actor-saved-row" key={actor.actor_id}>
                        <div className="actor-saved-identity">
                          <div className="actor-store-icon"><Layers3 size={18} /></div>
                          <div>
                            <strong>{actor.title}</strong>
                            <span>{actor.username || "Apify publisher"} · {actor.actor_id}</span>
                            {(() => {
                              const latest = actorRunRequests.find((item) => item.actor_id === actor.actor_id);
                              return latest ? <ApifyRunStatusLine status={latest.status} cost={latest.requested_cost_cap_usd} actual={latest.actual_cost_usd} note={latest.approval_note} /> : null;
                            })()}
                          </div>
                        </div>
                        <div className="actor-saved-actions">
                          {user.role === "owner" && (
                            <button
                              type="button"
                              className="run-now"
                              onClick={() => setRunDialogActor(actor)}
                              disabled={actorRunRequests.some((item) => item.actor_id === actor.actor_id && ["APPROVED_STAGED", "STARTING", "RUNNING"].includes(item.status))}
                            >
                              <Play size={14} />
                              Run now
                            </button>
                          )}
                          <button type="button" onClick={() => void inspectActorInput(actor)} disabled={actorSchemaLoadingId === actor.actor_id}>
                            {actorSchemaLoadingId === actor.actor_id ? <LoaderCircle size={14} className="spin" /> : <SlidersHorizontal size={14} />}
                            {actorSchemaLoadingId === actor.actor_id ? "Inspecting…" : "Inspect inputs"}
                          </button>
                          {(() => {
                            const existingRequest = actorRunRequests.find((item) =>
                              item.actor_id === actor.actor_id
                              && ["PENDING_APPROVAL", "APPROVED_STAGED", "STARTING", "RUNNING"].includes(item.status)
                            );
                            const isAllowlisted = actorPolicy?.allowed_actor_ids.includes(actor.actor_id) === true;
                            return (
                              <button
                                type="button"
                                className="request-approval"
                                onClick={() => void requestActorApproval(actor)}
                                disabled={!isAllowlisted || !actor.input_schema_fetched_at || !!existingRequest || actorRunRequestSavingId === actor.actor_id}
                                title={!isAllowlisted ? "Owner must add this Actor to the campaign allowlist first." : !actor.input_schema_fetched_at ? "Inspect Actor inputs before requesting approval." : undefined}
                              >
                                {actorRunRequestSavingId === actor.actor_id ? <LoaderCircle size={14} className="spin" /> : <ShieldCheck size={14} />}
                                {existingRequest ? (existingRequest.status === "APPROVED_STAGED" ? "Approved · staged" : existingRequest.status === "STARTING" ? "Starting…" : existingRequest.status === "RUNNING" ? "Running" : "Approval pending") : "Request approval"}
                              </button>
                            );
                          })()}
                          <button type="button" className="remove" onClick={() => void removeSavedActor(actor.actor_id)} disabled={savingActorId === actor.actor_id}>
                            {savingActorId === actor.actor_id ? <LoaderCircle size={14} className="spin" /> : <X size={14} />}
                            Remove
                          </button>
                        </div>
                      </article>
                    ))}
                  </div>
                ) : (
                  <div className="actor-saved-empty">Save an Actor from the Store results below, then press Run now.</div>
                )}
              </section>

              <section className="actor-saved-section actor-policy-section">
                <div className="actor-saved-heading">
                  <div>
                    <div className="section-kicker">EXECUTION GUARDRAILS</div>
                    <strong>Campaign budget & resource limits</strong>
                    <span>Set the rules RINGO must check before any Actor could run.</span>
                  </div>
                  <Badge tone={actorPolicy?.execution_enabled ? "green" : "amber"}>
                    {actorPolicy?.execution_enabled ? "Execution enabled" : "Execution locked"}
                  </Badge>
                </div>
                {actorPolicyLoading ? (
                  <div className="actor-saved-empty"><LoaderCircle size={15} className="spin" /> Loading campaign safety policy…</div>
                ) : actorPolicy ? (
                  <>
                    <div className="actor-policy-notice">
                      <ShieldCheck size={16} />
                      <span>Run now sets these for you. Every run is capped by its max spend and the campaign budget. FREE Actors can still incur Apify compute, proxy, transfer and storage charges, and the caps cover those too.</span>
                    </div>
                    <div className="actor-policy-grid">
                      <label className="actor-policy-toggle">
                        <input
                          type="checkbox"
                          checked={actorPolicy.free_only}
                          disabled={user.role !== "owner"}
                          onChange={(event) => setActorPolicy((current) => {
                            if (!current) return current;
                            const paidModels = current.allowed_pricing_models.filter((model) => model !== "FREE");
                            return {
                              ...current,
                              free_only: event.target.checked,
                              allowed_pricing_models: event.target.checked
                                ? ["FREE"]
                                : (paidModels.length ? paidModels : ["PAY_PER_EVENT"]),
                            };
                          })}
                        />
                        <span><strong>Free Actors only</strong><small>Block publisher pricing. Platform usage is still covered by the spend caps below.</small></span>
                      </label>
                      <label>
                        <span>Maximum total Apify cost per run (USD)</span>
                        <input type="number" min="0" max="250" step="0.01" value={actorPolicy.max_cost_usd}
                          disabled={user.role !== "owner"}
                          onChange={(event) => setActorPolicy((current) => current ? { ...current, max_cost_usd: Number(event.target.value) } : current)} />
                      </label>
                      <label>
                        <span>Total campaign spend budget (USD)</span>
                        <input type="number" min="0" max="10000" step="0.01" value={actorPolicy.campaign_budget_usd}
                          disabled={user.role !== "owner"}
                          onChange={(event) => setActorPolicy((current) => current ? { ...current, campaign_budget_usd: Number(event.target.value) } : current)} />
                      </label>
                      <label>
                        <span>Recorded Apify spend (USD)</span>
                        <input type="number" value={actorPolicy.spent_to_date_usd.toFixed(2)} readOnly />
                      </label>
                      <label>
                        <span>Currently reserved (USD)</span>
                        <input type="number" value={actorPolicy.reserved_spend_usd.toFixed(2)} readOnly />
                      </label>
                      <label>
                        <span>Reserved run slots</span>
                        <input type="number" value={actorPolicy.reserved_run_count} readOnly />
                      </label>
                      <label>
                        <span>Concurrent runs</span>
                        <select value={actorPolicy.max_concurrent_runs} disabled={user.role !== "owner"}
                          onChange={(event) => setActorPolicy((current) => current ? { ...current, max_concurrent_runs: Number(event.target.value) } : current)}>
                          {[1, 2, 3].map((n) => <option value={n} key={n}>{n}</option>)}
                        </select>
                      </label>
                      <label>
                        <span>Maximum runtime</span>
                        <select value={actorPolicy.max_runtime_seconds} disabled={user.role !== "owner"}
                          onChange={(event) => setActorPolicy((current) => current ? { ...current, max_runtime_seconds: Number(event.target.value) } : current)}>
                          {[60, 300, 600, 900, 1800, 3600].map((n) => <option value={n} key={n}>{`${n / 60} min`}</option>)}
                        </select>
                      </label>
                      <label>
                        <span>Memory limit</span>
                        <select value={actorPolicy.max_memory_mb} disabled={user.role !== "owner"}
                          onChange={(event) => setActorPolicy((current) => current ? { ...current, max_memory_mb: Number(event.target.value) } : current)}>
                          {[128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768].map((n) => <option value={n} key={n}>{n.toLocaleString()} MB</option>)}
                        </select>
                      </label>
                      <label>
                        <span>Max billable dataset items</span>
                        <input type="number" min="1" max="10000" step="1" value={actorPolicy.max_result_items} disabled={user.role !== "owner"}
                          onChange={(event) => setActorPolicy((current) => current ? { ...current, max_result_items: Number(event.target.value) } : current)} />
                        <small>For per-item priced Actors, Apify&apos;s maxItems option limits billable items; it does not guarantee that an Actor returns no more rows.</small>
                      </label>
                    </div>
                    {!actorPolicy.free_only && (
                      <div className="actor-policy-pricing">
                        <strong>Allowed pricing models</strong>
                        <div>
                          {[
                            ["PRICE_PER_DATASET_ITEM", "Per dataset item"],
                            ["PAY_PER_EVENT", "Pay per event"],
                          ].map(([value, label]) => (
                            <label key={value}>
                              <input type="checkbox" checked={actorPolicy.allowed_pricing_models.includes(value)} disabled={user.role !== "owner"}
                                onChange={(event) => setActorPolicy((current) => {
                                  if (!current) return current;
                                  const next = event.target.checked
                                    ? [...current.allowed_pricing_models.filter((item) => item !== "FREE"), value]
                                    : current.allowed_pricing_models.filter((item) => item !== value);
                                  return { ...current, allowed_pricing_models: next };
                                })} />
                              {label}
                            </label>
                          ))}
                        </div>
                        <small>Paid requests reserve the full per-run cap against this campaign budget. Actual charges are reconciled later; flat monthly pricing remains blocked.</small>
                      </div>
                    )}
                    <div className="actor-policy-actors">
                      <strong>Actors approved for this campaign</strong>
                      {savedActors.length ? savedActors.map((actor) => (
                        <label key={actor.actor_id}>
                          <input type="checkbox" checked={actorPolicy.allowed_actor_ids.includes(actor.actor_id)} disabled={user.role !== "owner"}
                            onChange={(event) => setActorPolicy((current) => current ? {
                              ...current,
                              allowed_actor_ids: event.target.checked
                                ? [...current.allowed_actor_ids, actor.actor_id]
                                : current.allowed_actor_ids.filter((id) => id !== actor.actor_id),
                            } : current)} />
                          <span>{actor.title}<small>{actor.actor_id} · {actor.pricing_model}</small></span>
                        </label>
                      )) : <small>Shortlist an Actor first. An empty allowlist means no Actor is eligible.</small>}
                    </div>
                    <div className="actor-policy-footer">
                      <span>{actorPolicy.updated_by_email ? `Last saved by ${actorPolicy.updated_by_email}` : "Using safe defaults · not yet saved"}</span>
                      {user.role === "owner" ? (
                        <button type="button" className="button button-primary" onClick={() => void saveActorPolicy()}
                          disabled={actorPolicySaving || actorPolicy.allowed_pricing_models.length === 0 || (!actorPolicy.free_only && (actorPolicy.max_cost_usd <= 0 || actorPolicy.campaign_budget_usd < actorPolicy.max_cost_usd || !actorPolicy.allowed_pricing_models.some((model) => model !== "FREE")))}>
                          {actorPolicySaving ? <LoaderCircle size={15} className="spin" /> : <ShieldCheck size={15} />}
                          {actorPolicySaving ? "Saving limits…" : "Save safety limits"}
                        </button>
                      ) : <Badge tone="neutral">Owner-managed settings</Badge>}
                    </div>
                    {user.role === "owner" && actorExecutionStatus && (
                      <div className="actor-policy-footer">
                        <span>
                          <Badge tone={actorExecutionStatus.deployment_master_switch ? "green" : "amber"}>
                            Deployment gate {actorExecutionStatus.deployment_master_switch ? "ON" : "OFF"}
                          </Badge>
                          {" "}
                          <Badge tone={actorExecutionStatus.campaign_execution_enabled ? "green" : "neutral"}>
                            Campaign {actorExecutionStatus.campaign_execution_enabled ? "enabled" : "locked"}
                          </Badge>
                          <Badge tone={actorExecutionStatus.worker_online ? "green" : "amber"}>
                            Worker {actorExecutionStatus.worker_online ? "online" : "not detected"}
                          </Badge>
                          {actorExecutionStatus.worker_online && (
                            <Badge tone={actorExecutionStatus.worker_execution_enabled && actorExecutionStatus.worker_token_configured ? "green" : "amber"}>
                              Worker gate {actorExecutionStatus.worker_execution_enabled && actorExecutionStatus.worker_token_configured ? "ready" : "locked"}
                            </Badge>
                          )}
                          <small>{actorExecutionStatus.warning}</small>
                          {!actorExecutionStatus.worker_online && (
                            <small>No worker heartbeat within {actorExecutionStatus.worker_health_window_seconds}s. Approved requests will remain staged until the dedicated worker is running.</small>
                          )}
                        </span>
                        <button
                          type="button"
                          className="button button-primary"
                          onClick={() => void toggleCampaignActorExecution(!actorExecutionStatus.campaign_execution_enabled)}
                          disabled={
                            actorExecutionToggleSaving ||
                            (!actorExecutionStatus.campaign_execution_enabled && (
                              !actorExecutionStatus.deployment_master_switch ||
                              !actorExecutionStatus.apify_token_configured ||
                              !actorExecutionStatus.worker_online ||
                              !actorExecutionStatus.worker_execution_enabled ||
                              !actorExecutionStatus.worker_token_configured ||
                              actorPolicy.max_cost_usd <= 0 ||
                              actorPolicy.campaign_budget_usd < actorPolicy.max_cost_usd ||
                              actorPolicy.allowed_actor_ids.length === 0
                            ))
                          }
                        >
                          {actorExecutionToggleSaving ? <LoaderCircle size={15} className="spin" /> : <ShieldCheck size={15} />}
                          {actorExecutionToggleSaving ? "Updating…" : actorExecutionStatus.campaign_execution_enabled ? "Disable campaign execution" : "Enable campaign execution"}
                        </button>
                      </div>
                    )}
                    {actorExecutionStatusMessage && <div className="actor-schema-message">{actorExecutionStatusMessage}</div>}
                    {actorPolicyMessage && <div className="actor-schema-message">{actorPolicyMessage}</div>}
                  </>
                ) : (
                  <div className="actor-saved-empty">{actorPolicyMessage || "Could not load campaign safety limits."}</div>
                )}
              </section>

              <section className="actor-saved-section actor-approval-section">
                <div className="actor-saved-heading">
                  <div>
                    <div className="section-kicker">RUN HISTORY</div>
                    <strong>Actor runs</strong>
                    <span>Review requests, reserve campaign capacity and monitor worker-dispatched runs.</span>
                  </div>
                  <Badge tone={actorRunRequests.some((item) => item.status === "PENDING_APPROVAL") ? "amber" : "neutral"}>
                    {actorRunRequests.filter((item) => item.status === "PENDING_APPROVAL").length} pending
                  </Badge>
                </div>
                <div className="actor-policy-notice">
                  <ShieldCheck size={16} />
                  <span>Every run is listed here. Run now jobs are approved by you when you press Run. Results are imported and the real cost is recorded automatically when Apify finishes. A start that may have reached Apify is never retried automatically.</span>
                </div>
                {actorRunRequestsLoading ? (
                  <div className="actor-saved-empty"><LoaderCircle size={15} className="spin" /> Loading approval requests…</div>
                ) : actorRunRequests.length ? (
                  <div className="actor-approval-list">
                    {actorRunRequests.map((request) => (
                      <article className="actor-approval-row" key={request.id}>
                        <div className="actor-approval-main">
                          <div className="actor-approval-title">
                            <strong>{request.actor_title}</strong>
                            <Badge tone={
                              request.status === "APPROVED_STAGED" || request.status === "SUCCEEDED" ? "green"
                                : request.status === "PENDING_APPROVAL" || request.status === "STARTING" ? "amber"
                                  : request.status === "RUNNING" ? "blue"
                                    : request.status === "FAILED" || request.status === "START_FAILED" ? "red" : "neutral"
                            }>{request.status.replaceAll("_", " ")}</Badge>
                          </div>
                          <span>{request.actor_id} · {request.pricing_model} · Requested by {request.requested_by_email}</span>
                          {request.request_note && <small>{request.request_note}</small>}
                          {(request.status === "START_FAILED" || request.status === "FAILED") && request.approval_note && (
                            <ApifyRunStatusLine status={request.status} cost={request.requested_cost_cap_usd} actual={null} note={request.approval_note} />
                          )}
                          <div className="actor-approval-costs">
                            <span>Run cap <strong>${request.requested_cost_cap_usd.toFixed(2)}</strong></span>
                            <span>Reserved <strong>${request.reserved_cost_usd.toFixed(2)}</strong></span>
                            {request.actual_cost_usd !== null && <span>Actual <strong>${request.actual_cost_usd.toFixed(2)}</strong></span>}
                            {request.budget_overrun && <Badge tone="red">Budget overrun</Badge>}
                          </div>
                          {request.apify_run_id && (
                            <div className="actor-live-run-tools">
                              <button type="button" onClick={() => void refreshActorRunStatus(request)} disabled={actorRunRefreshingId === request.id || actorRunReconcilingId === request.id}>
                                {actorRunRefreshingId === request.id ? <LoaderCircle size={12} className="spin" /> : <RefreshCw size={12} />}
                                Refresh Apify status
                              </button>
                              {actorLiveRunStatuses[request.id] && (
                                <span>
                                  Apify: <strong>{actorLiveRunStatuses[request.id].apify_run.status}</strong>
                                  {actorLiveRunStatuses[request.id].apify_run.usage_total_usd !== null
                                    ? ` · ${(actorLiveRunStatuses[request.id].apify_run.usage_total_usd ?? 0).toFixed(4)} reported`
                                    : " · cost not reported"}
                                </span>
                              )}
                              {user.role === "owner" && request.status === "RUNNING" && (
                                <button type="button" className="reject" onClick={() => void abortActorRun(request)} disabled={actorRunActionId === request.id}>
                                  {actorRunActionId === request.id ? <LoaderCircle size={12} className="spin" /> : <XCircle size={12} />}
                                  Abort Actor
                                </button>
                              )}
                              {user.role === "owner" && (request.status === "SUCCEEDED" || (request.status === "FAILED" && !!request.apify_run_id)) && (
                                <button type="button" className="reconcile" onClick={() => void importActorDataset(request)} disabled={actorRunActionId === request.id}>
                                  {actorRunActionId === request.id ? <LoaderCircle size={12} className="spin" /> : <Database size={12} />}
                                  Import dataset
                                </button>
                              )}
                              {actorLiveRunStatuses[request.id]?.reconciliation_ready && user.role === "owner" && (
                                <button type="button" className="reconcile" onClick={() => void reconcileActorRun(request)} disabled={actorRunReconcilingId === request.id}>
                                  {actorRunReconcilingId === request.id ? <LoaderCircle size={12} className="spin" /> : <ShieldCheck size={12} />}
                                  {actorRunReconcilingId === request.id ? "Reconciling…" : "Reconcile actual charge"}
                                </button>
                              )}
                            </div>
                          )}
                        </div>
                        <div className="actor-approval-actions">
                          {user.role === "owner" && request.status === "PENDING_APPROVAL" && (
                            <>
                              <button type="button" className="approve" onClick={() => void reviewActorRequest(request, "approve")} disabled={actorRunActionId === request.id}>
                                {actorRunActionId === request.id ? <LoaderCircle size={13} className="spin" /> : <CheckCircle2 size={13} />} Approve & reserve
                              </button>
                              <button type="button" className="reject" onClick={() => void reviewActorRequest(request, "reject")} disabled={actorRunActionId === request.id}>
                                <XCircle size={13} /> Reject
                              </button>
                            </>
                          )}
                          {user.role === "owner" && ["PENDING_APPROVAL", "APPROVED_STAGED"].includes(request.status) && (
                            <button type="button" className="cancel" onClick={() => void reviewActorRequest(request, "cancel")} disabled={actorRunActionId === request.id}>
                              Cancel{request.status === "APPROVED_STAGED" ? " & release reservation" : ""}
                            </button>
                          )}
                        </div>
                      </article>
                    ))}
                  </div>
                ) : (
                  <div className="actor-saved-empty">No runs yet. Press Run now on a saved Actor to start one.</div>
                )}
                {actorRunRequestMessage && <div className="actor-schema-message">{actorRunRequestMessage}</div>}
              </section>

              {user.role === "owner" && (
                <section className="actor-saved-section actor-ledger-section">
                  <div className="actor-saved-heading">
                    <div><strong>Apify spend ledger</strong><span>Append-only reservation and actual-charge events.</span></div>
                    <button type="button" className="actor-ledger-refresh" onClick={() => activeId !== null && void loadActorSpendLedger(activeId)} disabled={actorSpendLedgerLoading}>
                      {actorSpendLedgerLoading ? <LoaderCircle size={13} className="spin" /> : <RefreshCw size={13} />} Refresh
                    </button>
                  </div>
                  {actorSpendLedger.length ? (
                    <div className="actor-ledger-list">
                      {actorSpendLedger.slice(0, 12).map((entry) => (
                        <div className="actor-ledger-row" key={entry.id}>
                          <span className="actor-ledger-type">{entry.entry_type.replaceAll("_", " ")}</span>
                          <strong>${entry.amount_usd.toFixed(2)}</strong>
                          <small>Request #{entry.run_request_id} · {formatDate(entry.created_at)}</small>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div className="actor-saved-empty">{actorSpendLedgerLoading ? "Loading ledger…" : "No reservation or actual-charge ledger entries yet."}</div>
                  )}
                </section>
              )}

              {selectedActorInputId && (
                <section className="actor-input-inspector">
                  <div className="actor-input-inspector-heading">
                    <div><div className="section-kicker">ACTOR INPUT SCHEMA</div><h3>{savedActors.find((actor) => actor.actor_id === selectedActorInputId)?.title || selectedActorInputId}</h3></div>
                    <button type="button" onClick={() => { setSelectedActorInputId(null); setSelectedActorSchema(null); setActorSchemaMessage(""); }} aria-label="Close input inspector"><X size={17} /></button>
                  </div>
                  {actorSchemaMessage && <div className="actor-schema-message">{actorSchemaMessage}</div>}
                  {selectedActorSchema ? (
                    <>
                      <div className="actor-input-schema-meta">
                        <strong>{selectedActorSchema.title || "Actor input"}</strong>
                        {selectedActorSchema.description && <p>{selectedActorSchema.description}</p>}
                      </div>
                      <div className="actor-input-fields">
                        {Object.entries(selectedActorSchema.properties || {}).map(([key, field]) => {
                          const required = (selectedActorSchema.required || []).includes(key);
                          return (
                            <div className="actor-input-field" key={key}>
                              <div><strong>{field.title || key}</strong><code>{key}</code></div>
                              <div className="actor-input-field-meta">
                                <Badge tone={required ? "amber" : "neutral"}>{required ? "Required" : field.type || "Input"}</Badge>
                                {field.isSecret && <Badge tone="red">Secret · never stored</Badge>}
                                {field.enum && <span>{field.enum.length} allowed values</span>}
                              </div>
                              {field.description && <p>{field.description}</p>}
                            </div>
                          );
                        })}
                      </div>
                      <div className="actor-config-editor">
                        <div><strong>Campaign input configuration</strong><span>JSON · maximum 64 KB · secret fields excluded</span></div>
                        <textarea
                          value={actorConfigDraft}
                          onChange={(event) => setActorConfigDraft(event.target.value)}
                          spellCheck={false}
                          aria-label="Actor input configuration JSON"
                        />
                        <button type="button" className="button button-primary" onClick={() => void saveActorInputConfig()} disabled={actorConfigSaving}>
                          {actorConfigSaving ? <LoaderCircle size={15} className="spin" /> : <CheckCircle2 size={15} />}
                          {actorConfigSaving ? "Saving configuration…" : "Save campaign configuration"}
                        </button>
                      </div>
                    </>
                  ) : (
                    <div className="actor-empty-state compact"><LoaderCircle size={19} className={actorSchemaLoadingId ? "spin" : ""} /><strong>{actorSchemaLoadingId ? "Inspecting Actor inputs…" : "No structured schema available"}</strong><span>When an Actor publishes a schema, its fields will appear here.</span></div>
                  )}
                </section>
              )}


              {actorLoading ? (
                <div className="actor-empty-state"><LoaderCircle size={24} className="spin" /><strong>Loading Actor catalogue</strong><span>Fetching public Store metadata. No Actor is being executed.</span></div>
              ) : actors.length ? (
                <div className="actor-card-grid">
                  {actors.map((actor) => {
                    const shortlisted = savedActors.some((item) => item.actor_id === actor.id);
                    const free = actor.pricing_model === "FREE";
                    return (
                      <article className="actor-store-card" key={actor.id}>
                        <div className="actor-store-card-top">
                          <div className="actor-store-icon"><Layers3 size={21} /></div>
                          <Badge tone={free ? "green" : "amber"}>{free ? "Free pricing model" : actor.pricing_model.replaceAll("_", " ")}</Badge>
                        </div>
                        <h3>{actor.title}</h3>
                        <div className="actor-publisher">by {actor.username || "Apify publisher"}</div>
                        <p>{actor.description || "No description provided by the publisher."}</p>
                        <div className="actor-category-chips">
                          {(actor.categories || []).slice(0, 4).map((category) => <span key={category}>{category.replaceAll("_", " ")}</span>)}
                        </div>
                        <div className="actor-store-stats">
                          <span><Activity size={13} /> {actor.total_runs > 0 ? `${actor.total_runs.toLocaleString()} runs` : actor.total_users > 0 ? `${actor.total_users.toLocaleString()} users` : "Usage unavailable"}</span>
                          {actor.rating != null && <span><span className="actor-star">★</span> {actor.rating.toFixed(1)} ({actor.review_count})</span>}
                        </div>
                        <div className="actor-store-card-actions">
                          <a href={actor.url} target="_blank" rel="noreferrer">View details <ExternalLink size={13} /></a>
                          <button type="button" className={shortlisted ? "shortlisted" : ""} disabled={activeId === null || savingActorId === actor.id} onClick={() => void toggleActorShortlist(actor)}>
                            {savingActorId === actor.id ? <LoaderCircle size={15} className="spin" /> : shortlisted ? <CheckCircle2 size={15} /> : <Plus size={15} />}
                            {savingActorId === actor.id ? "Saving…" : shortlisted ? "Saved to campaign" : "Save to campaign"}
                          </button>
                        </div>
                      </article>
                    );
                  })}
                </div>
              ) : (
                <div className="actor-empty-state">
                  <Layers3 size={26} />
                  <strong>No Actors found</strong>
                  <span>Try a broader keyword or switch off the free-only filter.</span>
                </div>
              )}

              <div className="provider-notice actor-safety-notice">
                <ShieldCheck size={18} />
                <div>
                  <strong>Safe browsing mode — Actor execution is disabled</strong>
                  <p>Saved Actors are stored against the selected campaign and remain available after sign-out or refresh. RINGO does not start Actors, submit campaign data, or spend Apify credits from this screen. Execution stays disabled until approved Actor lists, input review, per-run spending caps, permission checks, job monitoring and dataset validation are implemented.</p>
                </div>
              </div>
            </section>
          )}

          {activeView === "providers" && (
            <section className="view-section">
              <div className="providers-intro"><div><div className="section-kicker">CONNECTED SERVICES</div><h2>Powering your prospect intelligence</h2><p>RINGO combines company discovery, public website enrichment and professional contact search.</p></div><div className="providers-counter"><Network size={20} /><strong>{providers.filter((provider) => provider.implemented).length}/{providers.length}</strong><span>Adapters implemented</span></div></div>
              <div className="provider-summary-strip">
                <div><strong>{providers.filter((provider) => provider.configured && provider.implemented).length}</strong><span>Ready now</span></div>
                <div><strong>{providers.filter((provider) => !provider.implemented).length}</strong><span>Available to evaluate</span></div>
                <div><strong>{providers.filter((provider) => provider.implemented && !provider.configured).length}</strong><span>Need credentials</span></div>
              </div>

              <section className="provider-activity-panel">
                <div className="provider-activity-heading">
                  <div>
                    <div className="section-kicker">EMAIL PROVIDER OPERATIONS</div>
                    <h3>Usage & lookup activity</h3>
                    <p>Observed during the last {providerActivity?.period_days || 30} days. RINGO does not make extra test calls or spend credits to populate this report.</p>
                  </div>
                  <button type="button" className="button button-secondary" onClick={() => void refreshOverview()} disabled={health === "offline"}>
                    <RefreshCw size={14} /> Refresh
                  </button>
                </div>
                <div className="provider-activity-metrics">
                  <div><span>Provider API calls</span><strong>{providerActivity?.totals.api_calls ?? "—"}</strong><small>{providerActivity?.totals.cache_hits ?? 0} cached lookups excluded</small></div>
                  <div><span>Work emails found</span><strong>{providerActivity?.totals.found ?? "—"}</strong><small>From user-selected providers</small></div>
                  <div><span>Estimated credits</span><strong>{providerActivity ? providerActivity.totals.estimated_credits + (providerActivity.totals.estimated_credits_max > providerActivity.totals.estimated_credits ? "–" + providerActivity.totals.estimated_credits_max : "") : "—"}</strong><small>{providerActivity ? providerActivity.totals.pending_credit_lookups + " pending · credit cost unknown, excluded" : "Provider estimates, not invoices"}</small></div>
                  <div><span>No match / rejected</span><strong>{providerActivity?.totals.no_match ?? "—"}</strong><small>Does not mean the person has no email</small></div>
                </div>
                <div className="provider-activity-provider-list">
                  {providerActivity?.providers.map((item) => (
                    <article className="provider-activity-provider" key={item.slug}>
                      <div className="provider-activity-provider-head">
                        <strong>{item.name}</strong>
                        <Badge tone={item.configured ? "blue" : "neutral"}>{item.configured ? "Credentials detected" : "Not configured"}</Badge>
                      </div>
                      <div className="provider-activity-provider-stats">
                        <span><b>{item.api_calls}</b> API calls</span>
                        <span><b>{item.found}</b> found</span>
                        <span><b>{item.no_match}</b> no match</span>
                        <span><b>{item.pending}</b> pending</span>
                        <span><b>{item.errors}</b> errors</span>
                      </div>
                      <div className="provider-activity-provider-foot">
                        <span>Estimated credits: {item.estimated_credits}{item.estimated_credits_max > item.estimated_credits ? "–" + item.estimated_credits_max : ""}{item.pending_credit_lookups > 0 ? " · " + item.pending_credit_lookups + " pending excluded" : ""}</span>
                        <span>Last used: {item.last_used_at ? formatDate(item.last_used_at) : "No recorded use"}</span>
                      </div>
                    </article>
                  )) || <div className="provider-activity-empty">Loading provider activity…</div>}
                </div>
                {providerActivity?.recent.length ? (
                  <div className="provider-activity-recent">
                    <div className="provider-activity-recent-heading"><strong>Recent lookups</strong><span>Latest 25 · domains only, no contact details</span></div>
                    <div className="provider-activity-table-wrap">
                      <table className="provider-activity-table">
                        <thead><tr><th>Provider</th><th>Company domain</th><th>Outcome</th><th>Est. credits</th><th>When</th></tr></thead>
                        <tbody>{providerActivity.recent.map((item, index) => (
                          <tr key={item.provider + "-" + item.created_at + "-" + index}>
                            <td>{item.provider_name}</td>
                            <td><code>{item.domain}</code></td>
                            <td><Badge tone={item.outcome === "found" ? "green" : item.outcome === "error" ? "red" : item.outcome === "pending" ? "blue" : "amber"}>{item.cached ? item.outcome + " · cached" : item.outcome.replaceAll("_", " ")}</Badge></td>
                            <td>{item.outcome === "pending" ? <span title="The provider has not returned a final result, so the credit cost is not yet known.">Unknown · pending</span> : item.cached ? "0 · cached" : (item.estimated_credits ?? 0) + ((item.estimated_credits_max ?? 0) > (item.estimated_credits ?? 0) ? "–" + item.estimated_credits_max : "")}</td>
                            <td>{item.created_at ? formatDate(item.created_at) : "—"}</td>
                          </tr>
                        ))}</tbody>
                      </table>
                    </div>
                  </div>
                ) : (
                  <div className="provider-activity-empty">No email-provider lookups recorded in this period yet.</div>
                )}
                <p className="provider-activity-note"><ShieldCheck size={14} /> {providerActivity?.note || "Activity tracking is being loaded."}</p>
              </section>
              {Array.from(new Set(providers.map((provider) => provider.category || "Other"))).map((category) => (
                <section className="provider-category" key={category}>
                  <div className="provider-category-heading"><h3>{category}</h3><span>{providers.filter((provider) => (provider.category || "Other") === category).length} integrations</span></div>
                  <div className="provider-card-grid">
                    {providers.filter((provider) => (provider.category || "Other") === category).map((provider, index) => {
                      const Icon = category.includes("Decision") ? Users : category.includes("Email") ? Mail : category.includes("Actor") ? Layers3 : category.includes("Website") ? Globe2 : category.includes("Company") ? Building2 : Database;
                      const isEmailProvider = category === "Email discovery";
                      const isCredentialUnverifiedProvider = isEmailProvider || provider.name === "People Data Labs";
                      const badgeTone = isCredentialUnverifiedProvider ? (provider.configured ? "blue" : "neutral") : provider.status === "ready" ? "green" : provider.status === "planned_review" ? "amber" : provider.status === "public_catalog_only" ? "blue" : "neutral";
                      const badgeLabel = isCredentialUnverifiedProvider ? (provider.configured ? "Credentials added · API unverified" : "Not configured") : provider.status === "ready" ? "Ready" : provider.status === "public_catalog_only" ? "Public catalog" : provider.status === "needs_credentials" ? "Needs API key" : provider.status === "dependency_missing" ? "Dependency missing" : provider.status === "disabled" ? "Disabled" : provider.status === "planned_review" ? "Review required" : "Planned";
                      return (
                        <article className={`provider-card ${provider.implemented ? "provider-live" : "provider-planned"}`} key={provider.name}>
                          <div className="provider-card-head"><div className={`provider-logo provider-${index}`}><Icon size={22} /></div><Badge tone={badgeTone}>{badgeLabel}</Badge></div>
                          <h3>{provider.name}</h3>
                          <p>{provider.description || "Integration for the RINGO intelligence workflow."}</p>
                          <div className="provider-capabilities">{(provider.capabilities || []).map((capability) => <span key={capability}>{capability}</span>)}</div>
                          <div className="provider-pricing">{provider.pricing}</div>
                          <div className="provider-card-bottom">
                            <span><span className={`provider-dot ${provider.configured && provider.implemented ? "on" : ""}`} />{provider.implemented ? (provider.configured ? (isCredentialUnverifiedProvider ? "Credentials detected · live API not yet verified" : "Available in discovery") : "Adapter installed") : "Not runnable yet"}</span>
                            {provider.setup_url && <a href={provider.setup_url} target="_blank" rel="noreferrer">Official site <ExternalLink size={12} /></a>}
                          </div>
                          {provider.credential_env && <div className="provider-env-hint">Server variable: <code>{provider.credential_env}</code></div>}
                        </article>
                      );
                    })}
                  </div>
                </section>
              ))}
              <div className="provider-notice"><ShieldCheck size={18} /><div><strong>Safe integration policy</strong><p>Only implemented adapters can run. Planned providers are shown for planning and cannot consume credits. API keys stay on the backend. Paid sources must be explicitly approved, budget-limited and checked against provider licensing before activation.</p></div></div>
            </section>
          )}

          {activeView === "settings" && (
            <section className="settings-view">
              <div className="settings-hero surface-panel">
                <div className="settings-hero-mark"><Settings size={25} /></div>
                <div className="settings-hero-copy">
                  <div className="section-kicker">PERSONAL WORKSPACE</div>
                  <h2>Make RINGO feel like yours.</h2>
                  <p>Adjust the look, typography and spacing of your dashboard. Your preferences are saved in this browser.</p>
                </div>
                <button className="button button-secondary settings-reset" type="button" onClick={resetAppearance}>
                  <RefreshCw size={15} /> Restore defaults
                </button>
              </div>

              <div className="settings-grid">
                <section className="surface-panel settings-card">
                  <div className="settings-card-heading">
                    <div className="settings-card-icon"><Palette size={19} /></div>
                    <div><h2>Appearance</h2><p>Choose the visual style that works best for you.</p></div>
                  </div>

                  <div className="settings-setting-row">
                    <div className="settings-setting-copy">
                      <strong>Color theme</strong>
                      <span>Choose a light, navy midnight, or pure-black night palette.</span>
                    </div>
                    <div className="settings-option-group">
                      <button type="button" className={`settings-option-button ${theme === "light" ? "selected" : ""}`} onClick={() => applyTheme("light")} aria-pressed={theme === "light"}>
                        <Sun size={16} /> Light
                      </button>
                      <button type="button" className={`settings-option-button ${theme === "dark" ? "selected" : ""}`} onClick={() => applyTheme("dark")} aria-pressed={theme === "dark"}>
                        <Moon size={16} /> Midnight
                      </button>
                      <button type="button" className={`settings-option-button ${theme === "night" ? "selected" : ""}`} onClick={() => applyTheme("night")} aria-pressed={theme === "night"}>
                        <Moon size={16} /> Night
                      </button>
                    </div>
                  </div>

                  <div className="settings-block">
                    <div className="settings-setting-copy">
                      <strong>Font style</strong>
                      <span>Pick a typeface pairing for headings, tables and controls.</span>
                    </div>
                    <div className="settings-font-grid">
                      <button type="button" className={`settings-font-option ${fontStyle === "modern" ? "selected" : ""}`} onClick={() => applyFontStyle("modern")} aria-pressed={fontStyle === "modern"}>
                        <span className="font-sample modern">Aa</span><strong>Modern</strong><small>DM Sans + Manrope</small>
                      </button>
                      <button type="button" className={`settings-font-option ${fontStyle === "clean" ? "selected" : ""}`} onClick={() => applyFontStyle("clean")} aria-pressed={fontStyle === "clean"}>
                        <span className="font-sample clean">Aa</span><strong>Clean</strong><small>System sans-serif</small>
                      </button>
                      <button type="button" className={`settings-font-option ${fontStyle === "classic" ? "selected" : ""}`} onClick={() => applyFontStyle("classic")} aria-pressed={fontStyle === "classic"}>
                        <span className="font-sample classic">Aa</span><strong>Classic</strong><small>Arial</small>
                      </button>
                      <button type="button" className={`settings-font-option ${fontStyle === "editorial" ? "selected" : ""}`} onClick={() => applyFontStyle("editorial")} aria-pressed={fontStyle === "editorial"}>
                        <span className="font-sample editorial">Aa</span><strong>Editorial</strong><small>Serif headings</small>
                      </button>
                    </div>
                  </div>

                  <div className="settings-setting-row settings-density-row">
                    <div className="settings-setting-copy">
                      <strong>Dashboard spacing</strong>
                      <span>Control how compact cards and tables appear.</span>
                    </div>
                    <div className="settings-option-group">
                      <button type="button" className={`settings-option-button ${density === "comfortable" ? "selected" : ""}`} onClick={() => applyDensity("comfortable")} aria-pressed={density === "comfortable"}>
                        Comfortable
                      </button>
                      <button type="button" className={`settings-option-button ${density === "compact" ? "selected" : ""}`} onClick={() => applyDensity("compact")} aria-pressed={density === "compact"}>
                        Compact
                      </button>
                    </div>
                  </div>
                </section>

                <section className="surface-panel settings-card">
                  <div className="settings-card-heading">
                    <div className="settings-card-icon"><Type size={19} /></div>
                    <div><h2>Account & workspace</h2><p>Your current private workspace session.</p></div>
                  </div>
                  <div className="settings-profile">
                    <div className="settings-profile-avatar">{initials(user.display_name)}</div>
                    <div className="settings-profile-copy"><strong>{user.display_name}</strong><span>{user.email}</span></div>
                    <Badge tone="green">Active</Badge>
                  </div>
                  <div className="settings-detail-list">
                    <div><span>Account role</span><strong>{user.role === "owner" ? "Founder / Owner" : user.role === "cofounder" ? "Co-founder" : "Member"}</strong></div>
                    <div><span>Workspace</span><strong>RINGO Private Workspace</strong></div>
                    <div><span>Access control</span><strong>Invitation-only</strong></div>
                  </div>
                  <div className="settings-account-actions">
                    {user.role === "owner" && (
                      <button type="button" className="button button-secondary" onClick={() => setActiveView("access")}>
                        <ShieldCheck size={15} /> Access management
                      </button>
                    )}
                    <button type="button" className="button button-secondary" onClick={() => void logout()}>
                      <LogOut size={15} /> Sign out
                    </button>
                  </div>
                </section>
              </div>

              <div className="settings-footnote">
                <ShieldCheck size={16} />
                <span>These are personal display preferences. They do not change campaign data, API settings or other users&apos; dashboards.</span>
              </div>
            </section>
          )}

          {activeView === "access" && user.role === "owner" && <AccessManagement />}

          {activeView === "signals" && (
            <RingoSignals
              campaigns={campaigns.map((campaign) => ({ id: campaign.id, name: campaign.name }))}
              activeCampaignId={activeId}
              aiAvailable={!!aiStatus?.available}
              onAskAI={openAssistant}
              onOpenCampaign={(id) => { setActiveId(id); setActiveView("leads"); }}
              onChanged={() => { void refreshOverview(); if (activeId !== null) void refreshCampaign(activeId); }}
            />
          )}

          {activeView === "autopilot" && (
            <RingoAutopilot onOpenLead={(leadId) => { setActiveView("leads"); setSelectedLead(leadId); }} />
          )}

          {activeView === "outreach" && (
            <RingoOutreach
              campaigns={campaigns.map((campaign) => ({ id: campaign.id, name: campaign.name }))}
              activeCampaignId={activeId}
              aiAvailable={!!aiStatus?.available}
              onAskAI={openAssistant}
              onImport={() => setShowImport(true)}
              onOpenLead={(leadId) => { setActiveView("leads"); setSelectedLead(leadId); }}
            />
          )}

          {crmTarget && (
            <CrmSendDialog
              target={crmTarget}
              onClose={() => setCrmTarget(null)}
              onDone={() => setCrmVersion((v) => v + 1)}
            />
          )}

          {showImport && (
            <ImportLeadsModal
              campaigns={campaigns.map((campaign) => ({ id: campaign.id, name: campaign.name }))}
              activeCampaignId={activeId}
              onClose={() => setShowImport(false)}
              onImported={(campaignId) => {
                setShowImport(false);
                setActiveId(campaignId);
                setActiveView("leads");
                void refreshOverview();
                void refreshCampaign(campaignId);
              }}
            />
          )}

          <RingoAssistant
            ref={assistantRef}
            hidden={activeView !== "assistant"}
            campaignId={activeId}
            campaignName={activeCampaign?.name}
            view={activeView}
            userName={user.display_name?.split(" ")[0]}
            aiAvailable={!!aiStatus?.available}
            onClientAction={handleAssistantClientAction}
            onChanged={handleAssistantChanged}
          />

          {activeView !== "assistant" && <footer className="page-footer"><span><strong>RINGO</strong> SCRAPER <i>v0.1.0</i></span><span>Prospecting workspace <b>·</b> Syncs with RINGO CRM only when you press Send / Sync</span></footer>}
        </div>
      </section>

      {showCreate && (
        <div
          className="modal-backdrop"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) closeCampaignEditor();
          }}
        >
          <form
            className="modal-card modal-card-wide"
            onSubmit={saveCampaign}
          >
            <div className="modal-heading">
              <div>
                <div className="section-kicker">ADVANCED PROSPECTING</div>
                <h2>{editingCampaignId ? "Edit campaign" : "Create a campaign"}</h2>
                <p>{editingCampaignId ? "Update the campaign details and targeting criteria." : "Define exactly which companies and decision-makers RINGO should find."}</p>
              </div>
              <button
                type="button"
                className="modal-close"
                onClick={closeCampaignEditor}
                aria-label="Close"
              >
                <X size={19} />
              </button>
            </div>

            {aiDraft && !editingCampaignId && (
              <AIDraftBanner prompt={aiDraft.prompt} model={aiDraft.model} onDismiss={() => setAiDraft(null)} />
            )}

            <div className="campaign-builder-grid">
              <section className="builder-section">
                <div className="builder-section-heading">
                  <span className="builder-step">01</span>
                  <div>
                    <h3>Campaign information</h3>
                    <p>Give your prospecting campaign a name and purpose.</p>
                  </div>
                </div>

                <label className="form-label">
                  Campaign name
                  <input
                    required
                    minLength={2}
                    placeholder="e.g. Texas Healthcare Prospects"
                    value={campaignForm.name}
                    onChange={(event) => setCampaignForm({
                      ...campaignForm,
                      name: event.target.value,
                    })}
                  />
                </label>

                <div className="builder-field-grid">
                  <label className="form-label">
                    Primary industry
                    <select
                      value={campaignForm.industry}
                      onChange={(event) => setCampaignForm({
                        ...campaignForm,
                        industry: event.target.value,
                      })}
                    >
                      {!INDUSTRY_OPTIONS.includes(campaignForm.industry) && campaignForm.industry && <option>{campaignForm.industry}</option>}
                      {INDUSTRY_OPTIONS.map((option) => <option key={option}>{option}</option>)}
                    </select>
                  </label>

                  <label className="form-label">
                    Country
                    <input
                      required
                      placeholder="United States"
                      value={campaignForm.country}
                      onChange={(event) => setCampaignForm({
                        ...campaignForm,
                        country: event.target.value,
                        location: event.target.value,
                      })}
                    />
                  </label>
                </div>

                <label className="form-label">
                  Campaign description
                  <span className="optional-label">OPTIONAL</span>
                  <textarea
                    rows={3}
                    placeholder="Describe your ideal customer profile, services or target market..."
                    value={campaignForm.description}
                    onChange={(event) => setCampaignForm({
                      ...campaignForm,
                      description: event.target.value,
                    })}
                  />
                </label>
              </section>

              <section className="builder-section">
                <div className="builder-section-heading">
                  <span className="builder-step">02</span>
                  <div>
                    <h3>Geographic targeting</h3>
                    <p>Search specific US states, cities and postal codes.</p>
                  </div>
                </div>

                <label className="form-label">
                  States
                  <textarea
                    rows={3}
                    placeholder={"Texas\nCalifornia\nFlorida"}
                    value={campaignForm.states}
                    onChange={(event) => setCampaignForm({
                      ...campaignForm,
                      states: event.target.value,
                    })}
                  />
                  <span className="builder-help">Enter one state per line. Multiple states are supported.</span>
                </label>

                <label className="form-label">
                  Cities
                  <textarea
                    rows={3}
                    placeholder={"Austin\nDallas\nHouston"}
                    value={campaignForm.cities}
                    onChange={(event) => setCampaignForm({
                      ...campaignForm,
                      cities: event.target.value,
                    })}
                  />
                  <span className="builder-help">
                    One city per line. With multiple states, include the state:
                    Austin, Texas.
                  </span>
                </label>

                <label className="form-label">
                  ZIP / postal codes
                  <textarea
                    rows={2}
                    placeholder={"78701\n75201\n77002"}
                    value={campaignForm.zip_codes}
                    onChange={(event) => setCampaignForm({
                      ...campaignForm,
                      zip_codes: event.target.value,
                    })}
                  />
                  <span className="builder-help">
                    When targeting multiple states, include the state beside each ZIP code.
                  </span>
                </label>
              </section>

              <section className="builder-section">
                <div className="builder-section-heading">
                  <span className="builder-step">03</span>
                  <div>
                    <h3>Industry and keyword targeting</h3>
                    <p>Expand your search beyond a single industry.</p>
                  </div>
                </div>

                <label className="form-label">
                  Target industries
                  <textarea
                    rows={3}
                    placeholder={"Healthcare\nFinTech\nReal Estate"}
                    value={campaignForm.industries}
                    onChange={(event) => setCampaignForm({
                      ...campaignForm,
                      industries: event.target.value,
                    })}
                  />
                  <span className="builder-help">
                    One industry per line. Leave blank to use the primary industry.
                  </span>
                </label>

                <label className="form-label">
                  Sub-industries
                  <textarea
                    rows={2}
                    placeholder={"Medical Software\nHealthcare Technology"}
                    value={campaignForm.sub_industries}
                    onChange={(event) => setCampaignForm({
                      ...campaignForm,
                      sub_industries: event.target.value,
                    })}
                  />
                </label>

                <label className="form-label">
                  Include prospect keywords (optional)
                  <textarea
                    rows={2}
                    placeholder={"SaaS\nCustom software\nAutomation"}
                    value={campaignForm.keywords}
                    onChange={(event) => setCampaignForm({
                      ...campaignForm,
                      keywords: event.target.value,
                    })}
                  />
                  <span className="builder-help">
                    Optional strict filter: at least one term must appear in the company&apos;s name, website, industry, or description. Use terms describing the prospect, not your product or offer. Leave blank when industry targeting is enough.
                  </span>
                </label>

                <label className="form-label">
                  Exclude prospect keywords (optional)
                  <textarea
                    rows={2}
                    placeholder={"Recruitment\nWeb hosting"}
                    value={campaignForm.excluded_keywords}
                    onChange={(event) => setCampaignForm({
                      ...campaignForm,
                      excluded_keywords: event.target.value,
                    })}
                  />
                  <span className="builder-help">
                    Any excluded term found in the company&apos;s name, website, industry, or description removes that company.
                  </span>
                </label>
              </section>

              <section className="builder-section">
                <div className="builder-section-heading">
                  <span className="builder-step">04</span>
                  <div>
                    <h3>Company qualification</h3>
                    <p>Control the minimum information required for a prospect.</p>
                  </div>
                </div>

                <label className="builder-checkbox">
                  <input
                    type="checkbox"
                    checked={campaignForm.require_website}
                    onChange={(event) => setCampaignForm({
                      ...campaignForm,
                      require_website: event.target.checked,
                    })}
                  />
                  <span>
                    <strong>Require a company website</strong>
                    <small>Exclude discovered companies without a website URL.</small>
                  </span>
                </label>

                <div className="builder-info">
                  This checks for a website URL. It does not yet independently verify
                  that the domain is the company&apos;s official website.
                </div>

                <div className="builder-field-grid company-size-targeting">
                  <div className="form-label">
                    Company size
                    <span className="builder-help">Choose the employee-count ranges you want to target.</span>
                    <div className="company-size-options">
                      {COMPANY_SIZE_OPTIONS.map((size) => (
                        <label className="company-size-option" key={size}>
                          <input type="checkbox" checked={campaignForm.company_sizes.includes(size)}
                            onChange={(event) => setCampaignForm({
                              ...campaignForm,
                              company_sizes: event.target.checked
                                ? [...campaignForm.company_sizes, size]
                                : campaignForm.company_sizes.filter((item) => item !== size),
                            })} />
                          <span>{size} employees</span>
                        </label>
                      ))}
                    </div>
                  </div>
                </div>
                <div className="builder-info builder-info-muted">
                  Discovery also checks free public records from Wikidata, SEC EDGAR, GLEIF and USAspending.
                  Employee counts and revenue are only saved when a reliable company match and a published fact
                  are available. Public API limits are respected and lookups are cached for 30 days; unknown values
                  are never guessed. No paid enrichment credits are consumed.
                </div>
              </section>

              <section className="builder-section builder-section-full">
                <div className="builder-section-heading">
                  <span className="builder-step">05</span>
                  <div>
                    <h3>Decision-maker targeting</h3>
                    <p>Choose which people RINGO should find inside each company.</p>
                  </div>
                </div>

                <div className="builder-field-grid">
                  <label className="form-label">
                    Departments
                    <textarea
                      rows={4}
                      placeholder={"Executive\nSales\nTechnology\nEngineering"}
                      value={campaignForm.decision_maker_departments}
                      onChange={(event) => setCampaignForm({
                        ...campaignForm,
                        decision_maker_departments: event.target.value,
                      })}
                    />
                    <span className="builder-help">
                      Supported: executive, sales, business development, technology,
                      engineering, marketing, operations, finance and product.
                    </span>
                  </label>

                  <label className="form-label">
                    Specific job titles
                    <textarea
                      rows={4}
                      placeholder={"CEO\nFounder\nCTO\nIT Director\nVP of Engineering"}
                      value={campaignForm.decision_maker_titles}
                      onChange={(event) => setCampaignForm({
                        ...campaignForm,
                        decision_maker_titles: event.target.value,
                      })}
                    />
                    <span className="builder-help">
                      One title per line. Custom titles are combined with selected departments.
                    </span>
                  </label>
                </div>

                <label className="form-label builder-contact-limit">
                  Maximum decision-makers per company
                  <select
                    value={campaignForm.max_decision_makers_per_company}
                    onChange={(event) => setCampaignForm({
                      ...campaignForm,
                      max_decision_makers_per_company: event.target.value,
                    })}
                  >
                    <option value="1">1 person</option>
                    <option value="2">2 people</option>
                    <option value="3">3 people</option>
                    <option value="5">5 people</option>
                    <option value="10">10 people</option>
                  </select>
                </label>

                <div className="builder-info">
                  Decision-maker searches use GetProspect People Search. Results
                  depend on available profiles and the provider&apos;s search coverage.
                  Paid email and phone enrichment are not enabled.
                </div>
              </section>
            </div>

            <div className="modal-note">
              <ShieldCheck size={16} />
              <span>
                RINGO saves these targeting settings with the campaign and uses
                supported filters during discovery. One search run supports up to
                100 location/industry combinations.
              </span>
            </div>

            <div className="modal-actions">
              <button
                type="button"
                className="button button-secondary"
                onClick={closeCampaignEditor}
              >
                Cancel
              </button>
              <button
                type="submit"
                className="button button-primary"
                disabled={saving || health !== "online"}
              >
                {saving
                  ? <LoaderCircle size={16} className="spin" />
                  : editingCampaignId ? <CheckCircle2 size={16} /> : <Plus size={16} />}
                {editingCampaignId ? "Save changes" : "Create campaign"}
              </button>
            </div>
          </form>
        </div>
      )}

      <CommandPalette
        open={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        actions={paletteActions}
        onAskAI={openAssistant}
        aiAvailable={!!aiStatus?.available}
      />
    </main>
  );
}

export default function DashboardPage() {
  return (
    <RingoAuthGate>
      <DashboardWorkspace />
    </RingoAuthGate>
  );
}

function CompanyLogo({ name, website }: { name: string; website: string | null }) {
  const [failed, setFailed] = useState(false);
  const domain = website
    ? (website.replace(/^https?:\/\//i, "").replace(/^www\./i, "").split(/[/?#]/)[0] || "")
    : "";
  const logoUrl = domain
    ? `https://www.google.com/s2/favicons?domain=${encodeURIComponent(domain)}&sz=128`
    : "";

  return (
    <div className="company-avatar company-logo" aria-label={`${name} logo`}>
      {logoUrl && !failed ? (
        <img
          src={logoUrl}
          alt=""
          width={36}
          height={36}
          loading="lazy"
          referrerPolicy="no-referrer"
          onError={() => setFailed(true)}
        />
      ) : (
        <span>{initials(name)}</span>
      )}
    </div>
  );
}

function FragmentLead({
  lead,
  selectable,
  selected,
  onSelect,
  expanded,
  onToggle,
  onOpenLead,
  crmLinks,
  onFindDecisionMakers,
  onFindPeopleFree,
  findingPeopleFree,
  freePeopleDisabled,
  findingDecisionMakers,
  onFindEmails,
  findingEmails,
  onFindPersonEmail,
  emailFinderProviders,
  selectedEmailFinderProviders,
  onSelectPersonEmailProvider,
  findingHunterPersonKey,
  hunterPersonMessages,
  emailActionDisabled,
  personEmailActionDisabled,
  emailActionMessage,
  decisionMakerActionDisabled,
  decisionMakerActionMessage,
}: {
  lead: Lead;
  selectable: boolean;
  selected: boolean;
  onSelect: () => void;
  expanded: boolean;
  onToggle: () => void;
  onOpenLead: () => void;
  crmLinks?: CrmLink[];
  onFindDecisionMakers: () => void;
  onFindPeopleFree: () => void;
  findingPeopleFree: boolean;
  freePeopleDisabled: boolean;
  findingDecisionMakers: boolean;
  onFindEmails: () => void;
  findingEmails: boolean;
  onFindPersonEmail: (person: Person, providerName: string) => void;
  emailFinderProviders: Provider[];
  selectedEmailFinderProviders: Record<string, string>;
  onSelectPersonEmailProvider: (person: Person, providerName: string) => void;
  findingHunterPersonKey: string | null;
  hunterPersonMessages: Record<string, string>;
  emailActionDisabled: boolean;
  personEmailActionDisabled: boolean;
  emailActionMessage: string;
  decisionMakerActionDisabled: boolean;
  decisionMakerActionMessage: string;
}) {
  const people = lead.decision_makers || [];
  const personEmail = people.find((person) => person.email) as { email?: string | null; name?: string | null } | undefined;
  const primaryEmailStatus = lead.emails?.[0]
    ? leadEmailStatus(lead, lead.emails[0])
    : null;
  const website = lead.website
    ? (lead.website.startsWith("http") ? lead.website : `https://${lead.website}`)
    : null;

  return (
    <>
      <tr className={`lead-row ${expanded ? "expanded" : ""}`}>
        {selectable && (
          <td className="lead-select-cell">
            <input
              type="checkbox"
              checked={selected}
              onChange={onSelect}
              aria-label={`Select ${lead.company_name}`}
            />
          </td>
        )}
        <td>
          <div className="company-cell">
            <CompanyLogo name={lead.company_name} website={lead.website} />
            <div className="company-copy">
              <button onClick={onOpenLead} className="company-name-button" aria-label={"Open details for " + lead.company_name}>{lead.company_name}<ChevronRight size={13} /></button>
              <CrmChip links={crmLinks} />
              {lead.ai_industry_match != null && (
                <span className={`ai-chip ${lead.ai_industry_match ? "ai-chip-yes" : "ai-chip-no"}`} title={lead.ai_fit_reason || undefined}>
                  <Bot size={10} />{lead.ai_industry_match ? "AI fit" : "AI: not a fit"}{lead.ai_confidence != null ? ` ${Math.round(lead.ai_confidence * 100)}%` : ""}
                </span>
              )}
              {website ? <a href={website} target="_blank" rel="noreferrer">{website.replace(/^https?:\/\//, "").replace(/^www\./, "")} <ExternalLink size={11} /></a> : <span>Website not listed</span>}
              {lead.website_status && lead.website_status !== "not_checked" && <small className={`website-opportunity-status ${lead.website_status}`}>{lead.website_status.replaceAll("_", " ")}</small>}
              {lead.website_status_reason && <small title={lead.website_status_reason}>{lead.website_status_reason}</small>}
              {websiteDomainIdentitySummary(lead.website_evidence) && <small title="A verified label requires company-identity evidence. Public-listing candidates remain unverified until the live site is checked.">{websiteDomainIdentitySummary(lead.website_evidence)}</small>}
              {websiteExternalVerificationSummary(lead.website_evidence) && <small title="Independent uptime and mobile quality provider results for this listed URL.">External checks: {websiteExternalVerificationSummary(lead.website_evidence)}</small>}
            </div>
          </div>
        </td>
        <td><div className="location-cell"><MapPin size={14} /><span>{[lead.city, lead.region, lead.country].filter(Boolean).join(", ") || lead.address || "—"}</span></div></td>
        <td><div className="company-size-cell"><strong>{lead.employee_range || "Unknown"}</strong><small>{lead.employee_count !== null && lead.employee_count !== undefined ? lead.employee_count.toLocaleString() + " employees" : "Employee count unavailable"}</small></div></td>
        <td><button className="people-count-button" onClick={onToggle} aria-expanded={expanded}><Users size={15} /><strong>{people.length}</strong><span className="people-preview"><b>{people[0]?.name || (people.length ? "Name unavailable" : "No contact yet")}</b><small>{people[0]?.title || (people.length ? "Title not available" : "Decision-maker needed")}</small></span><ChevronDown size={13} /></button></td>
        <td><div className="contact-cell">{lead.emails?.[0] ? <><span><Mail size={12} />{lead.emails[0]}</span><Badge tone={primaryEmailStatus?.tone || "neutral"}>{primaryEmailStatus?.label || "DOMAIN · UNVERIFIED"}</Badge></> : personEmail ? <span title={`Decision-maker email${personEmail.name ? " · " + personEmail.name : ""}`}><Mail size={12} />{personEmail.email}</span> : <span className="missing">No email</span>}{lead.phones?.[0] ? <span><Phone size={12} />{lead.phones[0]}</span> : <span className="missing">No phone</span>}</div></td>
        <td><div className="score-cell"><div className="score-track"><span style={{ width: `${Math.max(0, Math.min(100, lead.score))}%` }} /></div><strong>{lead.score}</strong></div></td>
        <td><Badge tone={statusTone(lead.status)}>{lead.status.replaceAll("_", " ")}</Badge></td>
      </tr>
      {expanded && (
        <tr className="decision-maker-dropdown-row"><td colSpan={selectable ? 8 : 7}>
          <div className="decision-maker-dropdown">
            <div className="decision-maker-dropdown-heading">
              <div className="decision-maker-dropdown-heading-copy">
                <strong>Decision-makers at {lead.company_name}</strong>
                <span>{people.length} contacts</span>
              </div>
              <div className="decision-maker-heading-actions">
              <button
                type="button"
                className="button button-primary decision-maker-single-button"
                onClick={onFindPeopleFree}
                disabled={freePeopleDisabled || !lead.website}
                title={!lead.website ? "Add a company website first." : "Free: public search results (LinkedIn profiles) + likely email patterns checked with Reoon. Never logs in to LinkedIn."}
              >
                {findingPeopleFree ? <LoaderCircle size={14} className="spin" /> : <Sparkles size={14} />}
                {findingPeopleFree ? "Searching free sources…" : "Find people free"}
              </button>
              <button
                type="button"
                className="button button-secondary decision-maker-single-button"
                onClick={onFindDecisionMakers}
                disabled={decisionMakerActionDisabled || !lead.website}
                title={
                  !lead.website
                    ? "Add a company website before searching for decision-makers."
                    : decisionMakerActionDisabled
                      ? "GetProspect must be configured and no other enrichment or discovery job can be running."
                      : "Search this company only. Other campaign leads will not be searched."
                }
              >
                {findingDecisionMakers ? <LoaderCircle size={14} className="spin" /> : <Sparkles size={14} />}
                {findingDecisionMakers ? "Searching this company..." : "GetProspect search"}
              </button>
              </div>
            </div>
            <button type="button" className="button button-secondary decision-maker-single-button" onClick={onFindEmails} disabled={emailActionDisabled || !lead.website} title={!lead.website ? "Add a company website before searching for emails." : emailActionDisabled ? "Hunter must be configured and no other enrichment or discovery job can be running." : "Search this company only. Other campaign leads will not be searched."}>
              {findingEmails ? <LoaderCircle size={14} className="spin" /> : <Mail size={14} />}
              {findingEmails ? "Finding emails…" : "Find emails for this company"}
            </button>
            {decisionMakerActionMessage && (
              <p className="decision-maker-single-message" role="status" aria-live="polite">
                {decisionMakerActionMessage}
              </p>
            )}
            {emailActionMessage && <p className="decision-maker-single-message" role="status" aria-live="polite">{emailActionMessage}</p>}
            {people.length ? people.map((person, index) => {
              const personKey = `${lead.id}:${(person.linkedin_url || `${person.name || ""}|${person.title || ""}`).toLowerCase()}`;
              const selectedProviderName = selectedEmailFinderProviders[personKey] || "";
              const verification = (person.email_verification_status || "unknown").toLowerCase();
              const badgeTone = verification === "valid" ? "green" : verification === "accept_all" || verification === "risky" ? "amber" : "neutral";
              const guessed = person.email_provenance === "pattern_guess";
              const emailLabel = guessed
                ? (verification === "valid" ? "CONFIRMED · REOON" : verification === "risky" ? "GUESSED · CATCH-ALL" : "GUESSED · NOT CHECKED")
                : `${verification.toUpperCase()} · ${(person.email_provenance || "unknown").toUpperCase()}`;
              return (
                <div className="decision-maker-dropdown-person" key={(person.name || "contact") + "-" + index}>
                  <div className="person-avatar">{initials(person.name || "Unknown")}</div>
                  <div className="decision-maker-dropdown-info">
                    <strong>{person.name || "Unknown contact"}</strong>
                    <span>{person.title || "Title not available"}</span>
                    {person.location && <small>{person.location}</small>}
                    {person.email && <small className="person-work-email"><Mail size={12} /> {person.email} <Badge tone={badgeTone}>{emailLabel}</Badge>{person.email_provider && <Badge>{person.email_provider}</Badge>}</small>}
                    {guessed && person.email_note && verification !== "valid" && <small className="person-email-note">{String(person.email_note)}</small>}
                    {hunterPersonMessages[personKey] && <small className="decision-maker-single-message" role="status">{hunterPersonMessages[personKey]}</small>}
                  </div>
                  <div className="decision-maker-person-actions">
                    {person.linkedin_url && <a href={person.linkedin_url} target="_blank" rel="noreferrer">LinkedIn <ExternalLink size={12} /></a>}
                    {!person.email && (
                      <>
                        <select
                          className="decision-maker-provider-select"
                          aria-label={`Choose email provider for ${person.name || "this person"}`}
                          value={selectedProviderName}
                          disabled={personEmailActionDisabled || emailFinderProviders.length === 0}
                          onChange={(event) => onSelectPersonEmailProvider(person, event.target.value)}
                        >
                          <option value="">Choose provider</option>
                          {emailFinderProviders.map((provider) => (
                            <option key={provider.name} value={provider.name}>{provider.name}</option>
                          ))}
                        </select>
                        <button
                          type="button"
                          className="button button-secondary decision-maker-single-button"
                          onClick={() => onFindPersonEmail(person, selectedProviderName)}
                          disabled={personEmailActionDisabled || !lead.website || !selectedProviderName}
                          title={
                            !lead.website
                              ? "Add a company domain before searching this person."
                              : !selectedProviderName
                                ? "Choose which email provider to use first."
                                : personEmailActionDisabled
                                  ? "Wait for other enrichment or discovery to finish."
                                  : `Use ${selectedProviderName} only. RINGO will not call another provider automatically.`
                          }
                        >
                          {findingHunterPersonKey === personKey ? <LoaderCircle size={13} className="spin" /> : <Mail size={13} />}
                          {findingHunterPersonKey === personKey ? "Searching…" : "Find work email"}
                        </button>
                      </>
                    )}
                  </div>
                </div>
              );
            }) : <p className="lead-drawer-empty">No decision-makers identified yet.</p>}
          </div>
        </td></tr>
      )}
    </>
  );
}
