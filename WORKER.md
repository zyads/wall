# The Wall — write-path relay (Cloudflare Worker) + wall repo kit

The site (zyads.github.io) reads the wall from
`https://raw.githubusercontent.com/zyads/wall/master/data.json` — that works with
no setup beyond the repo existing. This document is everything needed to make
**writing** work. Total setup: ~10 minutes.

**Architecture:** browser → (POST, no credential) → Cloudflare Worker
(origin-locked, rate-limited, holds the only token as a Worker secret) →
`repository_dispatch` on `zyads/wall` → GitHub Action runs `moderate.py` →
commits `data.json` → the wall shows it on refresh. No credential ever reaches
the browser; the token's blast radius is the throwaway `zyads/wall` repo only.

---

## Step 1 — create the `zyads/wall` repo (public)

Three files, default branch `master` (the page fetches `/master/data.json`).

### `data.json` (seed)

```json
{
  "posts": []
}
```

### `moderate.py`

```python
#!/usr/bin/env python3
"""Moderate one wall post from repository_dispatch, append to data.json."""
import json
import os
import re
import sys
import time

MAX_POSTS = 500
NAME_MAX = 24
MSG_MAX = 140

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
URL = re.compile(r"https?://\S+|www\.\S+", re.I)
CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# keep this list short and obvious; the wall is 140 chars, not a forum
BLOCKLIST = re.compile(
    r"\b(nigg|fagg|kike|spic|chink|tranny|rape|hitler|nazi)\w*\b", re.I
)


def clean(s: str, limit: int) -> str:
    s = CTRL.sub("", str(s))
    s = EMAIL.sub("[redacted]", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit]


def main() -> int:
    name = clean(os.environ.get("WALL_NAME", ""), NAME_MAX) or "anonymous"
    message = clean(os.environ.get("WALL_MESSAGE", ""), MSG_MAX)

    if not message:
        print("reject: empty message")
        return 0  # exit 0 so the workflow stays green; post is just dropped
    if BLOCKLIST.search(message) or BLOCKLIST.search(name):
        print("reject: blocklist")
        return 0
    if URL.search(message) or URL.search(name):
        print("reject: no links on the wall")
        return 0

    try:
        with open("data.json", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        data = {"posts": []}
    posts = data.get("posts")
    if not isinstance(posts, list):
        posts = []

    now = int(time.time() * 1000)
    # drop exact duplicates of the last few posts (double-submits)
    for p in posts[-5:]:
        if isinstance(p, dict) and p.get("message") == message and p.get("name") == name:
            print("reject: duplicate")
            return 0

    posts.append({"name": name, "message": message, "ts": now})
    data = {"posts": posts[-MAX_POSTS:]}

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(f"accepted: {name!r}: {message!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

### `.github/workflows/wall.yml`

```yaml
name: wall
on:
  repository_dispatch:
    types: [wall-post]

concurrency:
  group: wall
  cancel-in-progress: false

permissions:
  contents: write

jobs:
  moderate:
    runs-on: ubuntu-latest
    timeout-minutes: 3
    steps:
      - uses: actions/checkout@v4
      - name: Moderate and append
        env:
          WALL_NAME: ${{ github.event.client_payload.name }}
          WALL_MESSAGE: ${{ github.event.client_payload.message }}
        run: python3 moderate.py
      - name: Commit
        run: |
          git config user.name "wall-bot"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          if ! git diff --quiet data.json; then
            git add data.json
            git commit -m "wall: new post"
            git pull --rebase origin master
            git push
          fi
```

---

## Step 2 — mint the token (blast radius: this repo only)

GitHub → Settings → Developer settings → **Fine-grained personal access tokens**:

- Resource owner: `zyads`
- Repository access: **Only select repositories → `zyads/wall`**
- Permissions: **Contents: Read and write** (this is what `repository_dispatch`
  requires). Nothing else. No other repo is reachable with this token.
- Expiration: your call (set a calendar reminder; the wall fails soft when it
  expires — posts just stop landing).

Copy the token for step 3. It goes into a Worker secret, never into any repo.

## Step 3 — deploy the Worker

Cloudflare dash → Workers & Pages → Create Worker (name it e.g. `zyads-wall`),
paste this, deploy:

```js
const ORIGIN = 'https://zyads.github.io';
const DISPATCH = 'https://api.github.com/repos/zyads/wall/dispatches';

// naive per-isolate rate limit; real defense is the moderator + 30s client gate
const seen = new Map();
function limited(ip) {
  const now = Date.now();
  const times = (seen.get(ip) || []).filter((t) => now - t < 60000);
  if (times.length >= 4) return true;
  times.push(now);
  seen.set(ip, times);
  if (seen.size > 5000) seen.clear();
  return false;
}

const cors = {
  'Access-Control-Allow-Origin': ORIGIN,
  'Access-Control-Allow-Methods': 'POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type',
  'Vary': 'Origin',
};
const reply = (status, obj) =>
  new Response(JSON.stringify(obj), {
    status,
    headers: { ...cors, 'Content-Type': 'application/json' },
  });

export default {
  async fetch(req, env) {
    if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: cors });
    if (req.method !== 'POST') return reply(405, { error: 'POST only' });
    if (req.headers.get('Origin') !== ORIGIN) return reply(403, { error: 'wrong origin' });

    const ip = req.headers.get('CF-Connecting-IP') || 'unknown';
    if (limited(ip)) return reply(429, { error: 'slow down' });

    let body;
    try {
      body = JSON.parse(await req.text()); // page sends no Content-Type header (avoids preflight)
    } catch {
      return reply(400, { error: 'bad json' });
    }
    const name = String(body.name || '').slice(0, 24);
    const message = String(body.message || '').slice(0, 140).trim();
    if (!message) return reply(400, { error: 'empty message' });

    const gh = await fetch(DISPATCH, {
      method: 'POST',
      headers: {
        'Authorization': `Bearer ${env.WALL_TOKEN}`,
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'zyads-wall-relay',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ event_type: 'wall-post', client_payload: { name, message } }),
    });
    if (gh.status !== 204) return reply(502, { error: `github said ${gh.status}` });
    return reply(200, { ok: true });
  },
};
```

Then: Worker → **Settings → Variables and Secrets → Add → Secret**, name
**`WALL_TOKEN`**, value = the fine-grained PAT from step 2. Redeploy.

## Step 4 — point the page at the Worker

In `index.html`, one line (search for `WALL_ENDPOINT`):

```js
var WALL_ENDPOINT = ''; /* write relay (Cloudflare Worker) — empty until deployed */
```

→ set it to your Worker URL, e.g.
`var WALL_ENDPOINT = 'https://zyads-wall.zyads.workers.dev/';`
Commit and push. Until then the page shows a graceful "relay warming up" state
after unlock — nothing looks broken.

## Sanity test

```sh
curl -s -X POST 'https://<your-worker>.workers.dev/' \
  -H 'Origin: https://zyads.github.io' \
  --data '{"name":"smoke test","message":"hello from curl"}'
# → {"ok":true}; a minute later data.json in zyads/wall has the post
```

## Failure modes (all fail soft)

- Worker not deployed / `WALL_ENDPOINT` empty → page says "relay warming up".
- Token expired → Worker returns 502, page says "relay refused, try later".
- Repo missing / no data.json → wall shows "freshly painted" read state.
- Vandal solves the puzzle → still can only POST 140-char messages through the
  moderator; the token never leaves Cloudflare.
