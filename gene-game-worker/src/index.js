// Leaderboard API for the gene game (gene-game.qmd on alexisgarretson.com).
//
//   GET  /board  top players (one-minute and endless), most-named genes, number of games
//   POST /score  {name, mode, genes: [...]} -> saves a game, returns the new board
//
// Data lives in a D1 (SQLite) database; see schema.sql and README.md.

const SYMBOLS_URL = "https://alexisgarretson.com/gene-game/data/symbols.txt";

// Only pages on these sites may submit scores.
const ORIGINS = [
  "https://alexisgarretson.com",
  "https://www.alexisgarretson.com",
  "https://alexis-catherine.github.io",
];
const LOCAL = /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/; // for testing

const MAX_GENES = { timed: 150, endless: 2000 }; // nobody types 150 in 60 seconds
const PER_VISITOR = 5; // submissions per visitor per 10 minutes
const PER_EVERYONE = 100; // submissions from everyone per 10 minutes
const MAX_ROWS = 50000;
const TOP_PLAYERS = 20;
const TOP_GENES = 500;
const NAME_OK = /^[\p{L}\p{N} ._'-]{1,24}$/u;
const NAME_BLOCK =
  /(https?:|www\.|\.com|fuck|shit|cunt|nigg|fag|whore|slut|rape|nazi|hitler|porn|dick|cock|pussy)/i;

let symbolCache = null; // Set of approved symbols, kept while the worker is warm
let boardCache = null; // {at, data}

export default {
  async fetch(request, env) {
    const origin = request.headers.get("Origin") || "";
    const allowed = ORIGINS.includes(origin) || LOCAL.test(origin);
    const cors = {
      "Access-Control-Allow-Origin": allowed ? origin : ORIGINS[0],
      "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
      "Access-Control-Allow-Headers": "Content-Type",
      Vary: "Origin",
    };
    const reply = (obj, status = 200) =>
      new Response(JSON.stringify(obj), {
        status,
        headers: { ...cors, "Content-Type": "application/json" },
      });

    const { pathname } = new URL(request.url);
    try {
      if (request.method === "OPTIONS") return new Response(null, { headers: cors });
      if (request.method === "GET" && pathname === "/board") return reply(await board(env));
      if (request.method === "POST" && pathname === "/score") {
        if (!allowed) return reply({ ok: false, error: "Not allowed." }, 403);
        return reply(await saveScore(request, env));
      }
      return reply({ ok: false, error: "Not found." }, 404);
    } catch (err) {
      console.error(err);
      return reply({ ok: false, error: "Something went wrong. Try again later." }, 500);
    }
  },
};

async function saveScore(request, env) {
  const text = await request.text();
  if (text.length > 60000) return { ok: false, error: "That gene list does not look right." };
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    return { ok: false, error: "Bad request." };
  }
  if (body.website) return { ok: false, error: "Rejected." }; // hidden form field bots fill in

  const name = String(body.name || "").replace(/\s+/g, " ").trim();
  if (!NAME_OK.test(name) || NAME_BLOCK.test(name)) {
    return { ok: false, error: "Please pick a different name (letters and numbers, up to 24)." };
  }

  const mode = body.mode === "endless" ? "endless" : "timed";
  const raw = Array.isArray(body.genes) ? body.genes : [];
  if (raw.length === 0 || raw.length > MAX_GENES[mode]) {
    return { ok: false, error: "That gene list does not look right." };
  }
  const valid = await symbols(env);
  const genes = [...new Set(raw.map(String))].filter((g) => valid.has(g));
  if (genes.length === 0) return { ok: false, error: "No valid genes." };

  // Rate limit by a hash of the visitor's IP address.
  const now = Math.floor(Date.now() / 1000);
  const ip = await sha256((request.headers.get("CF-Connecting-IP") || "unknown") + "|gene-game");
  const since = now - 600;
  const [mine, all, rows] = await env.DB.batch([
    env.DB.prepare("SELECT COUNT(*) AS n FROM hits WHERE ip = ? AND at > ?").bind(ip, since),
    env.DB.prepare("SELECT COUNT(*) AS n FROM hits WHERE at > ?").bind(since),
    env.DB.prepare("SELECT COUNT(*) AS n FROM scores"),
  ]);
  if (mine.results[0].n >= PER_VISITOR) {
    return { ok: false, error: "You've saved a few games already. Try again in a few minutes." };
  }
  if (all.results[0].n >= PER_EVERYONE) {
    return { ok: false, error: "Lots of games right now. Try again in a few minutes." };
  }
  if (rows.results[0].n >= MAX_ROWS) return { ok: false, error: "The leaderboard is full." };

  await env.DB.batch([
    env.DB.prepare("INSERT INTO scores (name, score, genes, mode) VALUES (?, ?, ?, ?)")
      .bind(name, genes.length, genes.join(" "), mode),
    env.DB.prepare("INSERT INTO hits (ip, at) VALUES (?, ?)").bind(ip, now),
    env.DB.prepare("DELETE FROM hits WHERE at < ?").bind(now - 86400),
  ]);
  boardCache = null;
  const out = await board(env);
  out.saved = { name, mode, score: genes.length };
  return out;
}

async function board(env) {
  if (boardCache && Date.now() - boardCache.at < 30000) return boardCache.data;
  // Best game per name, separately for each mode.
  const best = (mode) =>
    env.DB.prepare(
      `SELECT name, score, date FROM (
         SELECT name, score, date(created) AS date,
                ROW_NUMBER() OVER (PARTITION BY lower(name) ORDER BY score DESC, created) AS rn
         FROM scores WHERE hidden = 0 AND mode = ?)
       WHERE rn = 1 ORDER BY score DESC, date LIMIT ?`
    ).bind(mode, TOP_PLAYERS);
  const [top, endless, games] = await env.DB.batch([
    best("timed"),
    best("endless"),
    env.DB.prepare("SELECT genes FROM scores WHERE hidden = 0"),
  ]);
  const counts = new Map();
  for (const row of games.results) {
    for (const g of row.genes.split(" ")) if (g) counts.set(g, (counts.get(g) || 0) + 1);
  }
  const genes = [...counts].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
  const data = {
    ok: true,
    games: games.results.length,
    unique: genes.length,
    top: top.results,
    endless: endless.results,
    genes: genes.slice(0, TOP_GENES),
  };
  boardCache = { at: Date.now(), data };
  return data;
}

async function symbols(env) {
  if (!symbolCache) {
    const res = await fetch(env.SYMBOLS_URL || SYMBOLS_URL, { cf: { cacheTtl: 3600 } });
    if (!res.ok) throw new Error("symbol list " + res.status);
    symbolCache = new Set((await res.text()).split("\n").filter(Boolean));
  }
  return symbolCache;
}

async function sha256(s) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
