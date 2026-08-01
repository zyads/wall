/**
 * The Wall relay.
 *
 * browser (no credential) -> this Worker (origin-locked, rate-limited,
 * holds the only token) -> repository_dispatch on zyads/wall -> Action
 * runs moderate.py -> commits data.json -> the site renders it.
 *
 * Nothing sensitive ever reaches a visitor's browser.
 */
const ORIGIN = 'https://zyads.github.io';
const DISPATCH = 'https://api.github.com/repos/zyads/wall/dispatches';

// naive per-isolate limiter; the real defenses are the moderator and the
// 30s client-side gate. Enough to stop a bored person with a for-loop.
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
  Vary: 'Origin',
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
      body = JSON.parse(await req.text());
    } catch {
      return reply(400, { error: 'bad json' });
    }

    const name = String(body.name || '').slice(0, 24);
    const message = String(body.message || '').slice(0, 140).trim();
    if (!message) return reply(400, { error: 'empty message' });

    const gh = await fetch(DISPATCH, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${env.WALL_TOKEN}`,
        Accept: 'application/vnd.github+json',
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
