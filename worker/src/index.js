/**
 * The Wall relay.
 *
 * browser (no credential) -> this Worker (origin-locked, rate-limited,
 * holds the only token) -> repository_dispatch on zyads/wall -> Action
 * runs moderate.py -> commits data.json / room.json -> the site renders it.
 *
 * Request shapes (all POST, JSON body, no custom headers = no preflight):
 *   { name, message }                          public wall post (140 chars)
 *   { name, message, board:'room', proof }     observatory post (280 chars)
 *   { action:'delete', board, id, key }        owner moderation
 *   { action:'edit',   board, id, key, message?, name? }
 *
 * Secrets (wrangler secret put ...):
 *   WALL_TOKEN  fine-grained PAT, zyads/wall only, Contents: read-write
 *   ROOM_PROOF  hex sha256 of the (normalized puzzle answer + room salt);
 *               the page derives the same value client-side at solve time.
 *               Reading the page source yields only derivation, never the answer.
 *   ADMIN_KEY   owner's moderation passphrase (any strong random string)
 *
 * All secret comparisons are constant-time (hash both sides, timingSafeEqual).
 * Missing secrets fail closed: room posts and admin actions are refused.
 */
// The site moved to its own domain; the github.io host still resolves and
// redirects, so both are accepted. Anything else is refused.
const ORIGINS = ['https://zyadshehadeh.dev', 'https://www.zyadshehadeh.dev', 'https://zyads.github.io'];
const ORIGIN = ORIGINS[0];
const DISPATCH = 'https://api.github.com/repos/zyads/wall/dispatches';
const HEX64 = /^[0-9a-f]{64}$/;
const ID_RE = /^[0-9a-f]{4,16}$/;

// naive per-isolate limiter; the real defenses are the moderator and the
// client-side gate. Enough to stop a bored person with a for-loop.
const seen = new Map();
function limited(key, max) {
  const now = Date.now();
  const times = (seen.get(key) || []).filter((t) => now - t < 60000);
  if (times.length >= max) return true;
  times.push(now);
  seen.set(key, times);
  if (seen.size > 5000) seen.clear();
  return false;
}

/* Access-Control-Allow-Origin takes exactly one value, so echo whichever
   allowed origin asked. Vary: Origin keeps caches from crossing the wires. */
const corsFor = (origin) => ({
  'Access-Control-Allow-Origin': ORIGINS.includes(origin) ? origin : ORIGIN,
  'Access-Control-Allow-Methods': 'POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type',
  Vary: 'Origin',
});

const reply = (status, obj, origin) =>
  new Response(JSON.stringify(obj), {
    status,
    headers: { ...corsFor(origin), 'Content-Type': 'application/json' },
  });

/** Constant-time secret check. False when the expected secret is unset. */
async function sameSecret(given, expected) {
  if (typeof given !== 'string' || typeof expected !== 'string' || !expected) return false;
  const enc = new TextEncoder();
  const [a, b] = await Promise.all([
    crypto.subtle.digest('SHA-256', enc.encode(given)),
    crypto.subtle.digest('SHA-256', enc.encode(expected)),
  ]);
  if (crypto.subtle.timingSafeEqual) return crypto.subtle.timingSafeEqual(a, b);
  const x = new Uint8Array(a), y = new Uint8Array(b);
  let d = 0;
  for (let i = 0; i < x.length; i++) d |= x[i] ^ y[i];
  return d === 0;
}

async function dispatch(env, eventType, payload) {
  const gh = await fetch(DISPATCH, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${env.WALL_TOKEN}`,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
      'User-Agent': 'zyads-wall-relay',
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ event_type: eventType, client_payload: payload }),
  });
  return gh.status;
}

export default {
  async fetch(req, env) {
    const origin = req.headers.get('Origin');
    if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: corsFor(origin) });
    if (req.method !== 'POST') return reply(405, { error: 'POST only' }, origin);
    if (!ORIGINS.includes(origin)) return reply(403, { error: 'wrong origin' }, origin);

    const ip = req.headers.get('CF-Connecting-IP') || 'unknown';

    let body;
    try {
      body = JSON.parse(await req.text());
    } catch {
      return reply(400, { error: 'bad json' }, origin);
    }
    if (!body || typeof body !== 'object') return reply(400, { error: 'bad json' }, origin);

    /* ---------- owner moderation ---------- */
    if (body.action === 'delete' || body.action === 'edit') {
      if (limited('a:' + ip, 12)) return reply(429, { error: 'slow down' }, origin);
      if (!(await sameSecret(String(body.key || ''), env.ADMIN_KEY || ''))) {
        return reply(403, { error: 'bad admin key' }, origin);
      }
      const board = body.board === 'room' ? 'room' : 'wall';
      const id = String(body.id || '').toLowerCase();
      if (!ID_RE.test(id)) return reply(400, { error: 'bad id' }, origin);
      const payload = { action: body.action, board, id };
      if (body.action === 'edit') {
        const message = String(body.message || '').slice(0, 280).trim();
        const name = String(body.name || '').slice(0, 24).trim();
        if (!message && !name) return reply(400, { error: 'nothing to edit' }, origin);
        if (message) payload.message = message;
        if (name) payload.name = name;
      }
      const st = await dispatch(env, 'wall-admin', payload);
      return st === 204 ? reply(200, { ok: true }, origin) : reply(502, { error: `github said ${st}` }, origin);
    }

    /* ---------- posts ---------- */
    if (limited(ip, 4)) return reply(429, { error: 'slow down' }, origin);

    const board = body.board === 'room' ? 'room' : 'wall';
    const name = String(body.name || '').slice(0, 24);
    const message = String(body.message || '').slice(0, board === 'room' ? 280 : 140).trim();
    if (!message) return reply(400, { error: 'empty message' }, origin);

    if (board === 'room') {
      // Server-side gate: the browser must present the solve-proof, and it
      // must match the ROOM_PROOF secret. UI state alone opens nothing.
      const proof = String(body.proof || '').toLowerCase();
      if (!HEX64.test(proof) || !(await sameSecret(proof, env.ROOM_PROOF || ''))) {
        return reply(403, { error: 'the observatory opens only from inside the puzzle' }, origin);
      }
    }

    const st = await dispatch(env, 'wall-post', { name, message, board });
    return st === 204 ? reply(200, { ok: true }, origin) : reply(502, { error: `github said ${st}` }, origin);
  },
};
