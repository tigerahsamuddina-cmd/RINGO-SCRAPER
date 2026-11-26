# RINGO mail relay (free Cloudflare Worker)

> **Use [`../mail-relay-vercel`](../mail-relay-vercel) for Hostinger.** Cloudflare Workers can't connect to
> Cloudflare IP ranges, and Hostinger's mail servers are on Cloudflare's network. This Worker
> still works for mail servers outside Cloudflare (Titan, Zoho paid, most cPanel hosts).

Railway's Hobby plan blocks outgoing mail ports (25/465/587/2525), so RINGO can't talk to
SMTP/IMAP mailboxes such as **Hostinger**, Titan or cPanel directly. This Worker runs on
Cloudflare's free plan and passes mail on:

```
RINGO (Railway) --HTTPS--> Worker --SMTP 465/587--> mail server (send)
                                  --IMAP 993-----> mail server (reply / bounce check)
```

Mailbox passwords are **not** stored in the Worker. RINGO keeps them encrypted and sends them
with each request over HTTPS; every request must carry the shared `RELAY_SECRET`.

## Set up (about 5 minutes, dashboard only)

1. Cloudflare → **Workers & Pages → Create → Start with Hello World** → name `ringo-mail-relay` → **Deploy**.
2. **Edit code** → replace everything with [`worker.js`](./worker.js) → **Deploy**.
3. Worker → **Settings → Variables and Secrets** → add a **Secret** `RELAY_SECRET` (a long random string;
   RINGO's "Connect a mailbox" window has a Generate button).
4. Railway → `ringo-api` → **Variables**:
   - `MAIL_RELAY_URL` = `https://ringo-mail-relay.<your-subdomain>.workers.dev`
   - `MAIL_RELAY_SECRET` = the same secret
5. In RINGO → Outreach → **Hostinger** → fill the mailbox → Save → click it → **Test**.

Opening the Worker URL in a browser shows `{"ok":true,"service":"ringo-mail-relay",...,"configured":true}`.

## Endpoints (POST, `Authorization: Bearer <RELAY_SECRET>`)

| Path | Body | Does |
| --- | --- | --- |
| `/smtp/test` | host, port, security, username, password | SMTP login only |
| `/smtp/send` | … + from, to[], raw (base64 MIME) | sends one message |
| `/imap/test` | host, port, username, password | IMAP login + EXAMINE INBOX |
| `/imap/thread` | … + message_id | finds replies (In-Reply-To/References) and bounces |

Only ports 465/587/2525 (SMTP) and 993 (IMAP) on public hostnames are allowed.

## Local test

`npx wrangler dev --var RELAY_SECRET:test --var RELAY_DEV:1` (RELAY_DEV allows plain-text
local fake servers; never set it in production).
