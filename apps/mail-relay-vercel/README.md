# RINGO mail relay (free Vercel function)

Railway's Hobby plan blocks outgoing mail ports, so RINGO can't log in to SMTP/IMAP mailboxes
(Hostinger, Titan, cPanel...) directly. This tiny Python function runs on Vercel's free plan and
passes mail on:

```
RINGO (Railway) --HTTPS--> Vercel function --SMTP 465/587--> mail server (send)
                                           --IMAP 993-----> mail server (replies / bounces)
```

Why not Cloudflare Workers? Workers can't open connections to Cloudflare IP ranges, and
Hostinger's mail servers (smtp/imap.hostinger.com) sit on Cloudflare's network.

* Standard library only (`smtplib`, `imaplib`), no dependencies.
* Mailbox passwords are **not** stored here. RINGO keeps them encrypted and sends them per
  request over HTTPS; every request must carry `Authorization: Bearer <RELAY_SECRET>`.
* Only public hosts, SMTP ports 465/587/2525 and IMAP 993 are allowed. Request bodies are never logged.

## Set up

1. Vercel → **Add New → Project** → import this repo → **Root Directory** `apps/mail-relay-vercel` → Deploy.
   (Or from this folder: `npx vercel deploy --prod`.)
2. Project → **Settings → Environment Variables** → `RELAY_SECRET` = a long random string → **Redeploy**.
3. Railway → `ringo-api` → **Variables**: `MAIL_RELAY_URL` = `https://<project>.vercel.app`,
   `MAIL_RELAY_SECRET` = the same secret.
4. RINGO → Outreach → **Hostinger** → add the mailbox → click it → **Test**.

Opening the URL shows `{"ok": true, "service": "ringo-mail-relay", "configured": true}`.

## Endpoints (POST, JSON)

| Path | Body | Does |
| --- | --- | --- |
| `/smtp/test` | host, port, security, username, password | SMTP login |
| `/smtp/send` | … + from, to[], raw (base64 MIME) | sends one message |
| `/imap/test` | host, port, username, password | IMAP login + open INBOX |
| `/imap/thread` | … + message_id | replies (In-Reply-To/References) and bounces |
