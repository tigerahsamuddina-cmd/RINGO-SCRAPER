"use client";

import { createContext, useCallback, useContext, useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import Image from "next/image";
import { ArrowRight, CheckCircle2, Copy, LockKeyhole, LogIn, ShieldCheck, Trash2, UserPlus, Users, XCircle } from "lucide-react";

// Production browser requests stay same-origin and are forwarded by the Next.js API proxy.
// Local development can still call a separately running FastAPI server.
export const RINGO_API = process.env.NODE_ENV === "production"
  ? ""
  : (process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

export type RingoUser = {
  id: number;
  email: string;
  display_name: string;
  role: string;
  is_active: boolean;
  created_at: string;
  last_login_at: string | null;
};

type AuthContextValue = {
  user: RingoUser;
  logout: () => Promise<void>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

function csrfCookie(): string {
  if (typeof document === "undefined") return "";
  const prefix = "ringo_csrf=";
  const item = document.cookie.split(";").map((part) => part.trim()).find((part) => part.startsWith(prefix));
  if (!item) return "";
  try {
    return decodeURIComponent(item.slice(prefix.length));
  } catch {
    return item.slice(prefix.length);
  }
}

type ApiErrorBody = { detail?: unknown } | null;

/** Turn API errors into plain-language messages people can act on. */
export function friendlyApiError(status: number, body: ApiErrorBody): string {
  const detail = body?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;

  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] as { loc?: unknown[]; msg?: string };
    const field = Array.isArray(first?.loc) ? String(first.loc[first.loc.length - 1] ?? "") : "";
    const label = field && field !== "body" ? field.replaceAll("_", " ") : "";
    const message = String(first?.msg || "is not valid").replace(/^value error,\s*/i, "");
    return label ? `Please check the ${label}: ${message}.` : `Please check your input: ${message}.`;
  }

  if (status === 401) return "Your session has ended. Please sign in again.";
  if (status === 403) return "Your account doesn't have permission to do that.";
  if (status === 404) return "We couldn't find that item. It may have been removed.";
  if (status === 409) return "That change conflicts with existing data. Refresh and try again.";
  if (status === 422) return "Some of the information entered isn't valid. Please review it and try again.";
  if (status === 429) return "Too many requests. Please wait a moment and try again.";
  if (status === 503) return "This feature isn't available right now. Check the provider setup and try again.";
  if (status >= 500) return "RINGO's server ran into a problem. Please try again in a moment.";
  return `Something went wrong (error ${status}). Please try again.`;
}

export async function ringoApi<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers || {});
  if (!headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const method = (init?.method || "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const csrf = csrfCookie();
    if (csrf) headers.set("X-CSRF-Token", csrf);
  }

  let response: Response;
  try {
    response = await fetch(`${RINGO_API}/api${path}`, {
      ...init,
      method,
      headers,
      credentials: "include",
      cache: "no-store",
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new Error("Can't reach the RINGO server. Check your internet connection and try again.");
  }

  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (response.status === 401 && typeof window !== "undefined") {
      window.dispatchEvent(new Event("ringo:unauthorized"));
    }
    throw new Error(friendlyApiError(response.status, body));
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export async function ringoDownload(path: string, fallbackFilename: string): Promise<void> {
  const response = await fetch(`${RINGO_API}/api${path}`, {
    method: "GET",
    credentials: "include",
    cache: "no-store",
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (response.status === 401 && typeof window !== "undefined") {
      window.dispatchEvent(new Event("ringo:unauthorized"));
    }
    throw new Error(friendlyApiError(response.status, body));
  }

  const disposition = response.headers.get("content-disposition") || "";
  const match = disposition.match(/filename\*?=(?:UTF-8''|\")?([^\";]+)/i);
  const filename = match?.[1] ? decodeURIComponent(match[1].replace(/\"/g, "")) : fallbackFilename;
  const blobUrl = URL.createObjectURL(await response.blob());
  const anchor = document.createElement("a");
  anchor.href = blobUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
}

function AuthBrand() {
  return (
    <div className="ringo-auth-brand">
      <div className="ringo-auth-logo"><Image src="/ringo-logo.png" alt="RINGO logo" width={76} height={76} priority /></div>
      <div><strong>RINGO</strong><small>PRIVATE SCRAPER WORKSPACE</small></div>
    </div>
  );
}

function AuthFrame({ children }: { children: ReactNode }) {
  return (
    <main className="ringo-auth-screen">
      <div className="ringo-auth-orb ringo-auth-orb-one" />
      <div className="ringo-auth-orb ringo-auth-orb-two" />
      <section className="ringo-auth-card">
        <AuthBrand />
        {children}
        <div className="ringo-auth-footnote"><ShieldCheck size={14} /> Invitation-only access · Independent RINGO workspace</div>
      </section>
    </main>
  );
}

function LoginPanel({
  initialMessage,
  onLogin,
}: {
  initialMessage: string;
  onLogin: (email: string, password: string) => Promise<void>;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(initialMessage);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      await onLogin(email.trim(), password);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthFrame>
      <div className="ringo-auth-heading"><span className="ringo-auth-kicker">SECURE SIGN IN</span><h1>Welcome back.</h1><p>Sign in with an authorized RINGO account to continue.</p></div>
      {error && <div className="ringo-auth-alert"><XCircle size={16} /><span>{error}</span></div>}
      <form className="ringo-auth-form" onSubmit={submit}>
        <label>Email address<input type="email" autoComplete="username" required value={email} onChange={(event) => setEmail(event.target.value)} placeholder="name@company.com" /></label>
        <label>Password<input type="password" autoComplete="current-password" required value={password} onChange={(event) => setPassword(event.target.value)} placeholder="Enter your password" /></label>
        <button className="ringo-auth-submit" type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"}{!busy && <LogIn size={17} />}</button>
      </form>
      <div className="ringo-auth-private"><LockKeyhole size={15} /><span>Access is restricted to accounts explicitly authorized by the founder.</span></div>
    </AuthFrame>
  );
}

function InvitationPanel({
  token,
  onAccept,
}: {
  token: string;
  onAccept: (displayName: string, password: string) => Promise<void>;
}) {
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    if (password !== confirmPassword) {
      setError("The passwords do not match.");
      return;
    }
    if (password.length < 12) {
      setError("Use a password with at least 12 characters.");
      return;
    }
    setBusy(true);
    try {
      await onAccept(displayName.trim(), password);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not accept this invitation.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthFrame>
      <div className="ringo-auth-heading"><span className="ringo-auth-kicker">ACCOUNT INVITATION</span><h1>Join RINGO.</h1><p>Complete your account setup. This invitation can only be used once.</p></div>
      {error && <div className="ringo-auth-alert"><XCircle size={16} /><span>{error}</span></div>}
      <form className="ringo-auth-form" onSubmit={submit}>
        <label>Display name<input required minLength={2} maxLength={100} autoComplete="name" value={displayName} onChange={(event) => setDisplayName(event.target.value)} placeholder="Your name" /></label>
        <label>Create password<input type="password" required minLength={12} maxLength={128} autoComplete="new-password" value={password} onChange={(event) => setPassword(event.target.value)} placeholder="At least 12 characters" /></label>
        <label>Confirm password<input type="password" required minLength={12} maxLength={128} autoComplete="new-password" value={confirmPassword} onChange={(event) => setConfirmPassword(event.target.value)} placeholder="Enter it again" /></label>
        <button className="ringo-auth-submit" type="submit" disabled={busy || !token}>{busy ? "Creating account…" : "Accept invitation"}{!busy && <ArrowRight size={17} />}</button>
      </form>
      <div className="ringo-auth-private"><LockKeyhole size={15} /><span>Invitation links expire after 48 hours and cannot be reused.</span></div>
    </AuthFrame>
  );
}

export function RingoAuthGate({ children }: { children: ReactNode }) {
  const [status, setStatus] = useState<"checking" | "signed-out" | "signed-in">("checking");
  const [user, setUser] = useState<RingoUser | null>(null);
  const [inviteToken, setInviteToken] = useState("");
  const [bootstrapMessage, setBootstrapMessage] = useState("");

  useEffect(() => {
    let mounted = true;
    const handleUnauthorized = () => {
      if (!mounted) return;
      setUser(null);
      setStatus("signed-out");
    };
    window.addEventListener("ringo:unauthorized", handleUnauthorized);

    const url = new URL(window.location.href);
    const token = url.searchParams.get("invite");
    if (token) {
      Promise.resolve().then(() => {
        if (!mounted) return;
        setInviteToken(token);
        setStatus("signed-out");
      });
    } else {
      ringoApi<RingoUser>("/auth/me")
        .then((current) => {
          if (!mounted) return;
          setUser(current);
          setStatus("signed-in");
        })
        .catch((err: unknown) => {
          if (!mounted) return;
          setUser(null);
          setStatus("signed-out");
          if (err instanceof TypeError) setBootstrapMessage("RINGO couldn't reach its API. This preview's API URL or allowed frontend origin needs configuration.");
        });
    }

    return () => {
      mounted = false;
      window.removeEventListener("ringo:unauthorized", handleUnauthorized);
    };
  }, []);

  async function login(email: string, password: string) {
    const current = await ringoApi<RingoUser>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    });
    setUser(current);
    setBootstrapMessage("");
    setStatus("signed-in");
  }

  async function acceptInvitation(displayName: string, password: string) {
    const current = await ringoApi<RingoUser>("/auth/invitations/accept", {
      method: "POST",
      body: JSON.stringify({ token: inviteToken, display_name: displayName, password }),
    });
    setUser(current);
    setInviteToken("");
    const url = new URL(window.location.href);
    url.searchParams.delete("invite");
    window.history.replaceState({}, "", `${url.pathname}${url.search}${url.hash}`);
    setStatus("signed-in");
  }

  async function logout() {
    try {
      await ringoApi<void>("/auth/logout", { method: "POST" });
    } catch {
      // Clear the local workspace even when the API cannot complete sign-out.
    } finally {
      setUser(null);
      setStatus("signed-out");
    }
  }

  if (status === "checking") {
    return <AuthFrame><div className="ringo-auth-heading"><span className="ringo-auth-kicker">PRIVATE WORKSPACE</span><h1>Checking access…</h1><p>Verifying your RINGO session.</p></div><div className="ringo-auth-loading"><span /></div></AuthFrame>;
  }
  if (inviteToken) return <InvitationPanel token={inviteToken} onAccept={acceptInvitation} />;
  if (!user || status !== "signed-in") return <LoginPanel initialMessage={bootstrapMessage} onLogin={login} />;

  return <AuthContext.Provider value={{ user, logout }}>{children}</AuthContext.Provider>;
}

export function useRingoAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useRingoAuth must be used inside RingoAuthGate.");
  return context;
}

type InvitationCreated = {
  email: string;
  role: string;
  token: string;
  expires_at: string;
};

type PendingInvitation = {
  id: number;
  email: string;
  role: string;
  expires_at: string;
  created_at: string;
};

function readableDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
}

export function AccessManagement() {
  const [users, setUsers] = useState<RingoUser[]>([]);
  const [invitations, setInvitations] = useState<PendingInvitation[]>([]);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<"cofounder" | "member">("member");
  const [latestInvite, setLatestInvite] = useState<{ email: string; role: string; url: string; expires_at: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const refresh = useCallback(async () => {
    const [userRows, invitationRows] = await Promise.all([
      ringoApi<RingoUser[]>("/auth/users"),
      ringoApi<PendingInvitation[]>("/auth/invitations"),
    ]);
    setUsers(userRows);
    setInvitations(invitationRows);
  }, []);

  useEffect(() => {
    let cancelled = false;

    async function loadAccessRecords() {
      try {
        const [userRows, invitationRows] = await Promise.all([
          ringoApi<RingoUser[]>("/auth/users"),
          ringoApi<PendingInvitation[]>("/auth/invitations"),
        ]);
        if (cancelled) return;
        setUsers(userRows);
        setInvitations(invitationRows);
      } catch (err: unknown) {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "Could not load access records.");
      }
    }

    void loadAccessRecords();
    return () => {
      cancelled = true;
    };
  }, []);

  async function createInvite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    setLatestInvite(null);
    setCopied(false);
    try {
      const created = await ringoApi<InvitationCreated>("/auth/invitations", {
        method: "POST",
        body: JSON.stringify({ email: email.trim(), role }),
      });
      const url = new URL(window.location.href);
      url.search = "";
      url.hash = "";
      url.searchParams.set("invite", created.token);
      setLatestInvite({ email: created.email, role: created.role, url: url.toString(), expires_at: created.expires_at });
      setEmail("");
      setNotice("Invitation created. Copy the private link and share it directly with the invitee.");
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not create invitation.");
    } finally {
      setBusy(false);
    }
  }

  async function copyInvite() {
    if (!latestInvite) return;
    try {
      await navigator.clipboard.writeText(latestInvite.url);
      setCopied(true);
    } catch {
      setError("Clipboard access was blocked. Select and copy the invitation link manually.");
    }
  }

  async function revokeInvitation(invitation: PendingInvitation) {
    if (!window.confirm(`Revoke the pending invitation for ${invitation.email}?`)) return;
    setError("");
    try {
      await ringoApi<void>(`/auth/invitations/${invitation.id}`, { method: "DELETE" });
      if (latestInvite?.email === invitation.email) setLatestInvite(null);
      setNotice(`Invitation for ${invitation.email} revoked.`);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not revoke invitation.");
    }
  }

  async function revokeUser(target: RingoUser) {
    if (!window.confirm(`Revoke ${target.display_name} (${target.email})? Their active sessions will be terminated.`)) return;
    setError("");
    try {
      await ringoApi<void>(`/auth/users/${target.id}`, { method: "DELETE" });
      setNotice(`Access revoked for ${target.email}.`);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not revoke this account.");
    }
  }

  return (
    <section className="ringo-access-page">
      <div className="ringo-access-intro"><div><span className="ringo-auth-kicker">FOUNDER CONTROLS</span><h2>Workspace access</h2><p>Only the founder can authorize or revoke accounts. Co-founders can operate RINGO but cannot manage access.</p></div><div className="ringo-access-count"><Users size={19} /><strong>{users.filter((item) => item.is_active).length}</strong><span>Active accounts</span></div></div>
      {error && <div className="ringo-access-alert error"><XCircle size={16} /><span>{error}</span></div>}
      {notice && <div className="ringo-access-alert success"><CheckCircle2 size={16} /><span>{notice}</span></div>}

      <div className="ringo-access-grid">
        <section className="ringo-access-panel">
          <div className="ringo-access-panel-heading"><div className="ringo-access-icon"><UserPlus size={19} /></div><div><h3>Invite a user</h3><p>Invitation links are valid for 48 hours and can only be accepted once.</p></div></div>
          <form className="ringo-access-form" onSubmit={createInvite}>
            <label>Email address<input type="email" required value={email} onChange={(event) => setEmail(event.target.value)} placeholder="person@company.com" /></label>
            <label>Access role<select value={role} onChange={(event) => setRole(event.target.value as "cofounder" | "member")}><option value="member">Member</option><option value="cofounder">Co-founder</option></select></label>
            <button className="ringo-access-primary" type="submit" disabled={busy || !email.trim()}>{busy ? "Creating invitation…" : "Create invitation"}<ArrowRight size={16} /></button>
          </form>
          {latestInvite && <div className="ringo-invite-created"><strong>Private invitation link</strong><span>{latestInvite.email} · {latestInvite.role} · expires {readableDate(latestInvite.expires_at)}</span><div className="ringo-invite-link"><input readOnly value={latestInvite.url} onFocus={(event) => event.currentTarget.select()} /><button type="button" onClick={() => void copyInvite()}><Copy size={15} />{copied ? "Copied" : "Copy"}</button></div><small>Share this link privately. The token is shown only once.</small></div>}
        </section>

        <section className="ringo-access-panel">
          <div className="ringo-access-panel-heading"><div className="ringo-access-icon"><ShieldCheck size={19} /></div><div><h3>Access rules</h3><p>Authorization is enforced by the API, not just by this screen.</p></div></div>
          <div className="ringo-access-rule"><strong>Founder</strong><span>Can invite users, revoke accounts, and manage access.</span></div>
          <div className="ringo-access-rule"><strong>Co-founder</strong><span>Full operational workspace access. Cannot invite or revoke users.</span></div>
          <div className="ringo-access-rule"><strong>Member</strong><span>Workspace access granted by the founder. No access-management privileges.</span></div>
        </section>
      </div>

      <section className="ringo-access-panel ringo-access-table-panel">
        <div className="ringo-access-list-heading"><div><h3>Authorized accounts</h3><p>Revoking a user deactivates the account and terminates its active sessions.</p></div><button type="button" onClick={() => void refresh()} className="ringo-access-refresh">Refresh</button></div>
        {users.length === 0 ? <div className="ringo-access-empty">No user accounts found.</div> : <div className="ringo-access-rows">{users.map((item) => <article className="ringo-access-row" key={item.id}><div className="ringo-access-user-avatar">{item.display_name.trim().split(/\s+/).slice(0, 2).map((part) => part[0] || "").join("").toUpperCase()}</div><div className="ringo-access-user"><strong>{item.display_name}</strong><span>{item.email}</span></div><span className={`ringo-access-role ${item.role}`}>{item.role.replaceAll("_", " ")}</span><span className={`ringo-access-status ${item.is_active ? "active" : "inactive"}`}>{item.is_active ? "Active" : "Revoked"}</span><div className="ringo-access-last-login">{item.last_login_at ? `Last sign-in ${readableDate(item.last_login_at)}` : "Never signed in"}</div>{item.role !== "owner" && item.is_active ? <button type="button" className="ringo-access-danger" onClick={() => void revokeUser(item)}><Trash2 size={14} /> Revoke</button> : <span className="ringo-access-protected">{item.role === "owner" ? "Protected owner" : "Inactive"}</span>}</article>)}</div>}
      </section>

      <section className="ringo-access-panel ringo-access-table-panel">
        <div className="ringo-access-list-heading"><div><h3>Pending invitations</h3><p>Unused invitations that have not expired.</p></div><span className="ringo-access-pending-count">{invitations.length} pending</span></div>
        {invitations.length === 0 ? <div className="ringo-access-empty">No pending invitations.</div> : <div className="ringo-access-rows">{invitations.map((item) => <article className="ringo-access-row" key={item.id}><div className="ringo-access-user-avatar invite"><UserPlus size={17} /></div><div className="ringo-access-user"><strong>{item.email}</strong><span>Created {readableDate(item.created_at)}</span></div><span className={`ringo-access-role ${item.role}`}>{item.role.replaceAll("_", " ")}</span><span className="ringo-access-status pending">Pending</span><div className="ringo-access-last-login">Expires {readableDate(item.expires_at)}</div><button type="button" className="ringo-access-danger" onClick={() => void revokeInvitation(item)}><Trash2 size={14} /> Revoke</button></article>)}</div>}
      </section>
    </section>
  );
}
