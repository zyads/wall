# The Wall — write-path relay (Cloudflare Worker) + wall repo kit

The site (zyads.github.io) reads two boards from this repo, raw and public:

- **The Wall** (public, anyone posts): `https://raw.githubusercontent.com/zyads/wall/master/data.json` — 140 chars/post
- **The Observatory** (behind the puzzle): `https://raw.githubusercontent.com/zyads/wall/master/room.json` — 280 chars/post

**Architecture:** browser → (POST, no credential) → Cloudflare Worker
(origin-locked, rate-limited, holds the only token as a Worker secret) →
`repository_dispatch` on `zyads/wall` → GitHub Action runs `moderate.py` →
commits `data.json` / `room.json` → the site renders it (cache-busted raw
fetch + optimistic pending render + poll-with-backoff after posting).
No credential ever reaches the browser; the token's blast radius is this
throwaway repo only.

## Request shapes (single Worker endpoint, POST JSON)

```
{ name, message }                          → public wall post
{ name, message, board:'room', proof }     → observatory post (server-verified)
{ action:'delete', board, id, key }        → owner moderation
{ action:'edit',   board, id, key, message?, name? }
```

- `proof` = hex sha256(normalized_answer + room_salt), derived by the page at
  solve time and held only in sessionStorage. The Worker compares it against
  the `ROOM_PROOF` secret in constant time. Reading the page source yields the
  derivation, never the answer — client-side gating is cosmetic, this check is
  the real lock. Missing/unset secret ⇒ all room posts refused (fails closed).
- `key` = the owner's `ADMIN_KEY`, entered per-session via the site terminal
  (`admin <key>`), stored only in sessionStorage, compared in constant time.
- Every post gets a stable `id` (moderate.py backfills legacy posts too);
  delete/edit address posts by id.

## Worker secrets — the owner must set these

From `worker/` (wrangler is already authenticated):

```sh
wrangler secret put WALL_TOKEN   # fine-grained PAT, zyads/wall only, Contents: RW (already set)
wrangler secret put ROOM_PROOF   # hex sha256(answer+room-salt) — value in the gitignored PUZZLE.md on the site repo
wrangler secret put ADMIN_KEY    # any strong passphrase, e.g.  openssl rand -hex 24  — keep it; you type it into `admin <key>`
```

Until `ROOM_PROOF` is set, observatory posting returns 403 for everyone
(including genuine solvers — set it promptly). Until `ADMIN_KEY` is set,
moderation actions return 403. Neither value may ever be committed anywhere;
`ROOM_PROOF`'s exact value lives in the site repo's gitignored `PUZZLE.md`.

## The repo files

- `data.json` — the public wall. `{"posts":[{id,name,message,ts}]}`
- `room.json` — the observatory. Same shape, 280-char messages.
- `moderate.py` — cleans (control chars, email redaction, whitespace), rejects
  (empty, blocklist, links, dupes), appends with a fresh id; handles
  `wall-admin` delete/edit-by-id. Rejections exit 0 (workflow stays green).
- `.github/workflows/wall.yml` — fires on `repository_dispatch` types
  `wall-post` and `wall-admin`; payload goes in via env vars only.

## Rate limits (per-isolate, per-IP)

- posts: 4/min — plus the 30s client-side gate and the moderator's dupe check
- admin: 12/min — also caps brute force on `ADMIN_KEY` (403s burn the budget)

## Sanity tests

```sh
# public wall (should be {"ok":true}; lands in data.json ~15s later)
curl -s -X POST 'https://zyads-wall.zyshehadeh.workers.dev/' \
  -H 'Origin: https://zyads.github.io' \
  --data '{"name":"smoke","message":"hello from curl"}'

# forged room post (MUST be 403 — verified 2026-08-01)
curl -s -X POST 'https://zyads-wall.zyshehadeh.workers.dev/' \
  -H 'Origin: https://zyads.github.io' \
  --data '{"name":"forger","message":"let me in","board":"room","proof":"deadbeef..."}'

# bad admin key (MUST be 403 — verified 2026-08-01)
curl -s -X POST 'https://zyads-wall.zyshehadeh.workers.dev/' \
  -H 'Origin: https://zyads.github.io' \
  --data '{"action":"delete","board":"wall","id":"00000000","key":"wrong"}'
```

## Failure modes (all fail soft)

- Worker down / endpoint empty → page keeps reading; composer reports relay unreachable.
- Token expired → Worker returns 502; posts stop landing; reads unaffected.
- `ROOM_PROOF`/`ADMIN_KEY` unset → those paths 403; public wall unaffected.
- Vandal reads all the JS → can post 140-char moderated messages to the public
  wall, which is what the public wall is for. The observatory and moderation
  stay shut without the secrets.
