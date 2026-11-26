// RINGO mail relay: a Cloudflare Worker (free plan) that lets RINGO use SMTP/IMAP
// mailboxes (Hostinger, cPanel, Titan...) even though Railway Hobby blocks mail ports.
//
// RINGO -> HTTPS -> this Worker -> SMTP (465/587) / IMAP (993) -> mail server.
//
// Setup: paste this file into a new Worker, add a secret named RELAY_SECRET
// (a long random string), deploy, and put the same values in Railway as
// MAIL_RELAY_URL / MAIL_RELAY_SECRET. Mailbox passwords are never stored here:
// RINGO keeps them encrypted and sends them per request over HTTPS.
import { connect } from "cloudflare:sockets";

const VERSION = "1.0";
const SMTP_PORTS = [465, 587, 2525];
const IMAP_PORTS = [993];
const enc = new TextEncoder();
const dec = new TextDecoder();

class RelayError extends Error {
  constructor(message, kind = "error", status = 502) {
    super(message);
    this.kind = kind; // auth | connect | protocol | error
    this.status = status;
  }
}

function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers: { "content-type": "application/json" } });
}

function safeEqual(a, b) {
  const x = enc.encode(String(a || ""));
  const y = enc.encode(String(b || ""));
  if (x.length !== y.length || x.length === 0) return false;
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0;
}

function validHost(host) {
  return typeof host === "string" && /^[a-z0-9.-]{3,253}$/i.test(host) && host.includes(".") &&
    !/^(localhost|127\.|10\.|192\.168\.|169\.254\.)/i.test(host);
}

function withTimeout(promise, ms, label) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(new RelayError(`${label} timed out`, "connect")), ms);
    }),
  ]).finally(() => clearTimeout(timer));
}

function concat(a, b) {
  const out = new Uint8Array(a.length + b.length);
  out.set(a, 0);
  out.set(b, a.length);
  return out;
}

function indexOfCRLF(buf, from = 0) {
  for (let i = from; i < buf.length - 1; i++) if (buf[i] === 13 && buf[i + 1] === 10) return i;
  return -1;
}

// Byte-level line reader over a Workers socket.
class Conn {
  constructor(socket, timeoutMs) {
    this.timeoutMs = timeoutMs;
    this.attach(socket);
  }
  attach(socket) {
    this.socket = socket;
    this.reader = socket.readable.getReader();
    this.writer = socket.writable.getWriter();
    this.buf = new Uint8Array(0);
  }
  detach() {
    this.reader.releaseLock();
    this.writer.releaseLock();
  }
  async fill() {
    const { value, done } = await withTimeout(this.reader.read(), this.timeoutMs, "Mail server");
    if (done) throw new RelayError("Mail server closed the connection", "connect");
    this.buf = concat(this.buf, value);
  }
  async line() {
    for (;;) {
      const at = indexOfCRLF(this.buf);
      if (at >= 0) {
        const text = dec.decode(this.buf.subarray(0, at));
        this.buf = this.buf.subarray(at + 2);
        return text;
      }
      if (this.buf.length > 1_000_000) throw new RelayError("Mail server sent an oversized line", "protocol");
      await this.fill();
    }
  }
  async bytes(n) {
    while (this.buf.length < n) await this.fill();
    const out = this.buf.subarray(0, n);
    this.buf = this.buf.subarray(n);
    return out;
  }
  async write(data) {
    await this.writer.write(typeof data === "string" ? enc.encode(data) : data);
  }
  async close() {
    try { await this.writer.close(); } catch (_) { /* ignore */ }
    try { await this.socket.close(); } catch (_) { /* ignore */ }
  }
}

async function open(host, port, secure, timeoutMs) {
  let socket;
  try {
    socket = connect({ hostname: host, port }, { secureTransport: secure, allowHalfOpen: false });
    await withTimeout(socket.opened, timeoutMs, "Connecting to the mail server");
  } catch (err) {
    if (err instanceof RelayError) throw err;
    throw new RelayError(`Couldn't connect to ${host}:${port} (${err.message || err})`, "connect");
  }
  return new Conn(socket, timeoutMs);
}

// ------------------------------------------------------------------ SMTP

async function smtpReply(conn) {
  const lines = [];
  for (;;) {
    const line = await conn.line();
    lines.push(line);
    if (!/^\d{3}-/.test(line)) break;
  }
  const code = parseInt(lines[lines.length - 1].slice(0, 3), 10);
  return { code, text: lines.map((l) => l.slice(4)).join("\n"), lines };
}

async function smtpCmd(conn, command, expect, label) {
  await conn.write(command + "\r\n");
  const reply = await smtpReply(conn);
  if (!expect.includes(reply.code)) {
    const kind = reply.code === 535 || reply.code === 534 || (label === "AUTH" && reply.code >= 500) ? "auth" : "protocol";
    throw new RelayError(`${label || command.split(" ")[0]} failed: ${reply.code} ${reply.text}`.slice(0, 400), kind);
  }
  return reply;
}

async function smtpSession(body, work, dev) {
  const host = String(body.host || "").trim().toLowerCase();
  const port = parseInt(body.port || 465, 10);
  const plain = dev && body.security === "none"; // local testing only (RELAY_DEV=1)
  if (!dev && !validHost(host)) throw new RelayError("Invalid SMTP host", "error", 400);
  if (!dev && !SMTP_PORTS.includes(port)) throw new RelayError("SMTP port must be 465, 587 or 2525", "error", 400);
  const ssl = !plain && (port === 465 || body.security === "ssl");
  const conn = await open(host, port, plain ? "off" : ssl ? "on" : "starttls", 20000);
  try {
    let reply = await smtpReply(conn);
    if (reply.code !== 220) throw new RelayError(`Server greeting: ${reply.code} ${reply.text}`, "protocol");
    reply = await smtpCmd(conn, "EHLO ringo-relay", [250]);
    if (!ssl && !plain) {
      await smtpCmd(conn, "STARTTLS", [220]);
      conn.detach();
      conn.attach(conn.socket.startTls());
      reply = await smtpCmd(conn, "EHLO ringo-relay", [250]);
    }
    const authLine = reply.lines.find((l) => /^250[ -]AUTH[ =]/i.test(l)) || "";
    const user = String(body.username || "");
    const pass = String(body.password || "");
    if (!user || !pass) throw new RelayError("Username and password are required", "auth", 400);
    if (/PLAIN/i.test(authLine) || !authLine) {
      const token = btoa(String.fromCharCode(...enc.encode(`\u0000${user}\u0000${pass}`)));
      await smtpCmd(conn, `AUTH PLAIN ${token}`, [235], "AUTH");
    } else {
      await smtpCmd(conn, "AUTH LOGIN", [334], "AUTH");
      await smtpCmd(conn, btoa(String.fromCharCode(...enc.encode(user))), [334], "AUTH");
      await smtpCmd(conn, btoa(String.fromCharCode(...enc.encode(pass))), [235], "AUTH");
    }
    const result = await work(conn);
    try { await smtpCmd(conn, "QUIT", [221]); } catch (_) { /* ignore */ }
    return result;
  } finally {
    await conn.close();
  }
}

function base64ToBytes(b64) {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

// Normalise line endings to CRLF and dot-stuff lines starting with ".".
function smtpData(raw) {
  const out = [];
  let lineStart = true;
  for (let i = 0; i < raw.length; i++) {
    const b = raw[i];
    if (lineStart && b === 46) out.push(46);
    if (b === 10 && (i === 0 || raw[i - 1] !== 13)) out.push(13);
    out.push(b);
    lineStart = b === 10;
  }
  if (!lineStart) out.push(13, 10);
  out.push(46, 13, 10);
  return new Uint8Array(out);
}

function cleanAddress(addr) {
  const value = String(addr || "").trim();
  if (!/^[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+$/.test(value)) throw new RelayError(`Invalid address: ${value}`, "error", 400);
  return value;
}

async function smtpSend(body, dev) {
  const from = cleanAddress(body.from);
  const to = (Array.isArray(body.to) ? body.to : [body.to]).map(cleanAddress);
  if (!to.length || to.length > 50) throw new RelayError("1-50 recipients allowed", "error", 400);
  if (!body.raw) throw new RelayError("Missing message", "error", 400);
  const raw = base64ToBytes(String(body.raw));
  if (raw.length > 20_000_000) throw new RelayError("Message too large", "error", 400);
  return smtpSession(body, async (conn) => {
    await smtpCmd(conn, `MAIL FROM:<${from}>`, [250]);
    for (const rcpt of to) await smtpCmd(conn, `RCPT TO:<${rcpt}>`, [250, 251]);
    await smtpCmd(conn, "DATA", [354]);
    await conn.write(smtpData(raw));
    const reply = await smtpReply(conn);
    if (reply.code !== 250) throw new RelayError(`Message rejected: ${reply.code} ${reply.text}`.slice(0, 400), "protocol");
    return { ok: true, response: reply.text.slice(0, 300) };
  }, dev);
}

async function smtpTest(body, dev) {
  return smtpSession(body, async () => ({ ok: true, message: "SMTP login works (via relay)." }), dev);
}

// ------------------------------------------------------------------ IMAP

function imapQuote(value) {
  return '"' + String(value).replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"';
}

class Imap {
  constructor(conn) {
    this.conn = conn;
    this.n = 0;
  }
  // Returns { status, text, untagged: [{ line, literals: [string] }] }
  async cmd(command) {
    const tag = `R${++this.n}`;
    await this.conn.write(`${tag} ${command}\r\n`);
    const untagged = [];
    for (;;) {
      let line = await this.conn.line();
      const literals = [];
      let m;
      while ((m = line.match(/\{(\d+)\+?\}$/))) {
        const data = await this.conn.bytes(parseInt(m[1], 10));
        literals.push(dec.decode(data));
        line = line + "\u0000" + (await this.conn.line());
      }
      if (line.startsWith(tag + " ")) {
        const rest = line.slice(tag.length + 1);
        const status = rest.split(" ")[0].toUpperCase();
        return { status, text: rest.slice(status.length + 1), untagged };
      }
      untagged.push({ line, literals });
    }
  }
  async ok(command, label) {
    const res = await this.cmd(command);
    if (res.status !== "OK") {
      const kind = label === "LOGIN" ? "auth" : "protocol";
      throw new RelayError(`${label || command.split(" ")[0]} failed: ${res.text}`.slice(0, 300), kind);
    }
    return res;
  }
  async search(criteria) {
    const res = await this.ok(`UID SEARCH ${criteria}`, "SEARCH");
    const ids = [];
    for (const u of res.untagged) {
      const m = u.line.match(/^\* SEARCH(.*)$/i);
      if (m) ids.push(...m[1].trim().split(/\s+/).filter(Boolean));
    }
    return ids;
  }
}

async function imapSession(body, work, dev) {
  const host = String(body.host || "").trim().toLowerCase();
  const port = parseInt(body.port || 993, 10);
  const plain = dev && body.security === "none"; // local testing only (RELAY_DEV=1)
  if (!dev && !validHost(host)) throw new RelayError("Invalid IMAP host", "error", 400);
  if (!dev && !IMAP_PORTS.includes(port)) throw new RelayError("IMAP port must be 993", "error", 400);
  const user = String(body.username || "");
  const pass = String(body.password || "");
  if (!user || !pass) throw new RelayError("Username and password are required", "auth", 400);
  const conn = await open(host, port, plain ? "off" : "on", 20000);
  const imap = new Imap(conn);
  try {
    const greeting = await conn.line();
    if (!/^\* (OK|PREAUTH)/i.test(greeting)) throw new RelayError(`IMAP greeting: ${greeting}`, "protocol");
    await imap.ok(`LOGIN ${imapQuote(user)} ${imapQuote(pass)}`, "LOGIN");
    const result = await work(imap);
    try { await imap.cmd("LOGOUT"); } catch (_) { /* ignore */ }
    return result;
  } finally {
    await conn.close();
  }
}

async function imapThread(body, dev) {
  const mid = String(body.message_id || "").replace(/["\\\r\n]/g, "").trim();
  if (!mid) throw new RelayError("Missing message_id", "error", 400);
  return imapSession(body, async (imap) => {
    await imap.ok("EXAMINE INBOX", "EXAMINE");
    const q = imapQuote(mid);
    const replies = await imap.search(`OR HEADER In-Reply-To ${q} HEADER References ${q}`);
    const bounces = await imap.search(`FROM "mailer-daemon" BODY ${q}`);
    const uids = [...new Set([...replies, ...bounces])].slice(0, 10);
    const messages = [];
    if (uids.length) {
      const res = await imap.ok(`UID FETCH ${uids.join(",")} (UID BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])`, "FETCH");
      for (const u of res.untagged) {
        const m = u.line.match(/UID (\d+)/i);
        if (!m) continue;
        messages.push({ uid: m[1], headers: (u.literals[0] || "").slice(0, 4000), bounce: bounces.includes(m[1]) });
      }
    }
    return { ok: true, messages };
  }, dev);
}

async function imapTest(body, dev) {
  return imapSession(body, async (imap) => {
    await imap.ok("EXAMINE INBOX", "EXAMINE");
    return { ok: true, message: "IMAP login works (via relay)." };
  }, dev);
}

// ------------------------------------------------------------------ HTTP

const ROUTES = {
  "/smtp/send": smtpSend,
  "/smtp/test": smtpTest,
  "/imap/thread": imapThread,
  "/imap/test": imapTest,
};

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/") {
      return json({ ok: true, service: "ringo-mail-relay", version: VERSION, configured: Boolean(env.RELAY_SECRET) });
    }
    const handler = ROUTES[url.pathname];
    if (!handler || request.method !== "POST") return json({ ok: false, error: "Not found" }, 404);
    if (!env.RELAY_SECRET) return json({ ok: false, kind: "config", error: "RELAY_SECRET is not set on the Worker" }, 500);
    const auth = request.headers.get("authorization") || "";
    if (!safeEqual(auth.replace(/^Bearer\s+/i, ""), env.RELAY_SECRET)) {
      return json({ ok: false, kind: "unauthorized", error: "Wrong relay secret" }, 401);
    }
    let body;
    try {
      body = await request.json();
    } catch (_) {
      return json({ ok: false, kind: "error", error: "Body must be JSON" }, 400);
    }
    try {
      return json(await handler(body, env.RELAY_DEV === "1"));
    } catch (err) {
      const e = err instanceof RelayError ? err : new RelayError(String(err && err.message || err));
      return json({ ok: false, kind: e.kind, error: e.message }, e.status);
    }
  },
};
