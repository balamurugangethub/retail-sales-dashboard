# Security review, penetration test and load test (November 2026)

A whole-codebase review of StarTill (not just a diff), an ethical penetration test against a local copy,
and a load test with an honest look at what the hosted setup can handle. Everything was tested on a local
copy; no attack or load was sent to the live Vercel site or to any third party.

## Summary

| # | Finding | Severity | Status |
|---|---------|----------|--------|
| 1 | An old login cookie could open a **different person's account** when an account number was reused | High | Fixed |
| 2 | A server could hand a deleted account's cached data to a new account with the same number | High | Fixed |
| 3 | A 1 MB Excel "zip bomb" unpacked to 387 MB and used ~800 MB of memory | Medium | Fixed |
| 4 | No browser security headers (no CSP, page could be framed for clickjacking) | Medium | Fixed |
| 5 | Sign-in page could redirect to another site after login (`?next=/\evil.com`) | Low | Fixed |
| 6 | Sign-in page built a link from the address bar with `innerHTML` | Low | Fixed |
| 7 | Chart.js loaded from a CDN with no integrity check (supply-chain risk) | Low | Fixed (self-hosted copy) |
| 8 | Online storage saves whole files, last save wins: two sign-ups at the same moment can lose one | Medium | Documented, needs a storage change (see Scale) |
| 9 | Password-guess lockout and demo limits live in one server's memory, so many servers multiply them | Medium | Use Vercel Firewall rate limits (see below) |
| 10 | `RSD_STORE_TOKEN` was visible in old screenshots | High until rotated | **You need to rotate it** |

### 1. Account number reuse let an old cookie into someone else's account

The login cookie only held the account number. SQLite gives a new row `MAX(id) + 1`, so when the newest
account was deleted (or a demo account expired after 24 hours), the next sign-up got the **same number**.
Anyone still holding the old cookie (another device, a shared computer, a stolen cookie) was signed straight
into the new person's account and could see their data. Reproduced locally: Alice's old cookie opened Bob's
account and showed Bob's private store names.

Fix: account numbers are now random 53-bit numbers, so they are never reused and two servers signing people
up at once do not pick the same one; and the cookie also carries a key derived from the account's salted
password hash, which is checked on every request. A cookie from a deleted account, or from before a password
change, no longer works. Existing sign-ins are asked to sign in once after this update.

### 2. Stale cached copy after an account was deleted on another server

On Vercel several servers run at once, each with its own temporary copy of the files. When an account was
deleted on server A, server B kept its local copy, and a new account with the same number on server B would
have opened it. `Sync.ensure` now deletes a local copy whose online copy has gone.

### 3. Excel zip bomb

`.xlsx` files are zip files. A 1 MB file declaring 387 MB of text made the upload use about 800 MB of memory,
enough for a few uploads to crash a Vercel function. Uploads now check the sizes the zip declares before
unpacking and refuse anything above 60 MB unpacked.

### 4-7. Browser hardening

Every response now sends `Content-Security-Policy` (only the site's own scripts can run, no framing),
`X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy` and `Permissions-Policy`.
The two inline scripts moved into files, Chart.js loads from `/static/vendor/`, the sign-in page only
follows `next=` paths on this site, and its links are built with DOM calls instead of `innerHTML`.

## What held up under attack (41 attacks, 38 blocked before the fixes, 41 after)

* **Sign-in bypass**: API calls without consent or sign-in get 401; a forged session cookie is rejected.
* **Accounts seeing each other's data (IDOR)**: each account has its own database file, so dataset and
  dashboard numbers from another account simply do not exist there.
* **SQL workbench**: `ATTACH`, `PRAGMA`, `DELETE`, `INSERT`, `CREATE`, `VACUUM INTO`, `load_extension`,
  `writefile`, reading `sqlite_master` or the internal tables, two statements in one, an endless recursive
  query and a 100 MB `randomblob` are all refused or stopped (authorizer + query-only mode + 5 s and size limits).
* **SQL injection** in filters, sorting, grain, builder fields and search: all values are bound parameters or
  checked against fixed lists; nothing reached SQL.
* **SSRF through linked sources**: `127.0.0.1`, `localhost`, `169.254.169.254` (cloud metadata), decimal and
  hex IPs (`2130706433`, `0x7f000001`), `[::1]`, `[::ffff:127.0.0.1]`, private ranges, `0.0.0.0`, `127.1`,
  `file://`, `gopher://`, user:password links and non-standard ports are all refused. The connection is pinned
  to the checked address, so DNS rebinding does not work, and each redirect is checked again.
* **Secrets**: no keys or tokens in the code or the git history (all 99 commits searched). The Supabase store
  functions refuse calls without the secret token, and the tables are not reachable through the public API.
* **CSRF**: cookies are `SameSite=Lax` and `HttpOnly`, and the JSON endpoints ignore form posts, so another
  site cannot make a signed-in visitor change data.

The attacks are kept as tests in `tests/test_security.py`.

## Load test

Run locally with `loadtest/load.py` against the app under gunicorn (3 workers x 4 threads) on a 4-CPU machine,
with the load generator on the same machine. Each simulated person loops over the six calls the Overview page makes.

| People at once | Requests/s | Median | p95 | p99 | Errors |
|---:|---:|---:|---:|---:|---|
| 50 | 258 | 58 ms | 568 ms | 687 ms | none |
| 200 | 300 | 623 ms | 1.4 s | 1.9 s | none |
| 1,000 | 422 | 2.6 s | 9.9 s | 10.9 s | 1 connection error |

The app stays correct under load (no crashes, no wrong data); it just slows down. One machine tops out at
about 300-400 requests a second, which is roughly 50-70 people clicking around at once with a fast page, or a
few hundred with a slow one. Each request spends about 8-20 ms of CPU, mostly on the SQL aggregation.

## Could it handle 30,000 people at once?

Honestly, **not on the current setup**, and not because of a single bug:

1. **Free plan allowances.** 30,000 people each loading a page every 30 seconds is about 6,000 requests a
   second. Vercel's free Hobby plan has a monthly allowance of function calls and CPU time that this would use
   up within minutes, after which Vercel pauses the project until the next month.
2. **Every request talks to Supabase twice.** Before each request the server asks Supabase whether the
   account list and the shop file changed, and after each change it uploads the whole file again. That adds
   latency to every click and a lot of traffic.
3. **One shared account file, last save wins.** All accounts live in one `accounts.db` that is copied whole.
   If two people sign up on two servers at the same moment, the second save overwrites the first and one
   account disappears (finding 8). At 30,000 users this happens constantly.
4. **AI assistant**: the free Gemini key allows only a handful of requests a minute; the built-in rules take over
   when it refuses, so the app keeps working, but most people would get the simpler answers.

### What would need to change for 30,000

In order of value, still using free tiers where possible:

1. **Move accounts and data into Postgres** (Supabase already gives you one): a `users` table and per-account
   rows with Row Level Security, reached through Supabase's connection pooler (port 6543). This removes the
   whole-file copying and the lost-sign-up problem, and lets many servers share one database safely.
2. **Cache the Overview numbers.** They only change when data is uploaded, so store the results per account
   and per filter and send them with an ETag; most requests then cost almost nothing.
3. **Rate limits at the edge.** In the Vercel dashboard, Firewall: a rule such as 10 requests a minute per IP on
   `/api/auth/login`, `/api/auth/register` and `/api/auth/demo`, and turn on Attack Challenge Mode during an
   attack. This also fixes finding 9, because the limit is shared by all servers.
4. **Paid capacity.** Real 30,000-at-once traffic needs a paid Vercel and Supabase plan (or a small always-on
   server) whatever the code looks like. For a portfolio project, being able to explain this trade-off is the point.

## Testing the live site safely

The cloud workspace used for this review cannot reach `*.vercel.app`, and a large test against the free site
would spend its monthly allowance. If you want a live number, run a **small** test from your own computer:

```powershell
pip install aiohttp
```

```powershell
python loadtest/load.py https://retail-sales-dashboard-sigma.vercel.app 20 20
```

That is 20 people for 20 seconds, about a thousand requests. Do not run thousands of people against the free
site, and only ever point the script at your own deployment.

## Things only you can do

* **Rotate `RSD_STORE_TOKEN`** (it appeared in screenshots): make a new random token, put its SHA-256 in
  `rsd.config` in Supabase (see `docs/HOSTING.md`), then update the Vercel environment variable and redeploy.
* Add the Vercel Firewall rate-limit rule from step 3 above.

## Follow-up fixes (January 2027)

From the December 2026 hiring-readiness review:

* **Rate limits** (`ratelimit.py`, `RATE_LIMITS` in `app.py`): sign-up 5 an hour and demo accounts 5 an hour per
  address, sign-in 20 per 10 minutes per address (on top of the per-email lockout), AI assistant 20 a minute
  and link downloads/refreshes 10 a minute per account, password changes 5 per 10 minutes. The counts live in
  each server's memory, so on Vercel a Firewall rule is still the way to get one shared limit.
* **CSV export formula injection**: a store, category or product name starting with `=`, `+`, `-`, `@`, tab or
  return is written with a leading apostrophe, so Excel and Google Sheets show it as text instead of running it.
* **Change password** on the Account page (`POST /api/account/password`). It needs the current password and
  signs out every other device, because the login cookie is tied to the password.
* **sqlparse**: dbt-core 1.10 pinned sqlparse below 0.5.5, which has known advisories. The warehouse now uses
  dbt-core 1.12.8 and dbt-duckdb 1.12.0, which bring sqlparse 0.6.x. The dbt build and its 30 tests pass.
* In Supabase, another app's 18 empty tables in the same project had row-level security off and admin
  functions anyone could call. They are now locked (RLS on, no public grants, functions not callable).
