// Gene game: name as many human genes as you can in 60 seconds, then see
// GO biological process and disease enrichment for your list, and for
// everyone's genes. Data files are built by scripts/build_gene_game.py;
// the shared leaderboard is a Cloudflare Worker (gene-game-worker/).
(function () {
  "use strict";

  const SECONDS = 60;
  const ENDLESS_MAX = 2000; // matches the leaderboard worker's cap
  const EVERYONE_TOP = 300; // most-named genes used for the everyone enrichment
  const SHOW_TERMS = 10;

  const root = document.getElementById("gene-game");
  if (!root) return;
  const endpoint = (root.dataset.endpoint || "").trim().replace(/\/+$/, "");
  const base = root.dataset.base || "gene-game/data/";
  const $ = (id) => document.getElementById(id);

  const el = {
    start: $("gg-start"),
    endless: $("gg-endless"),
    stop: $("gg-stop"),
    unit: $("gg-unit"),
    status: $("gg-status"),
    play: $("gg-play"),
    input: $("gg-input"),
    timer: $("gg-timer"),
    bar: $("gg-bar"),
    count: $("gg-count"),
    feedback: $("gg-feedback"),
    chips: $("gg-chips"),
    results: $("gg-results"),
    summary: $("gg-summary"),
    youGo: $("gg-you-go"),
    youDis: $("gg-you-dis"),
    form: $("gg-form"),
    name: $("gg-name"),
    hp: $("gg-website"),
    submit: $("gg-submit"),
    submitMsg: $("gg-submit-msg"),
    board: $("gg-board"),
    boardEndless: $("gg-board-endless"),
    allGenes: $("gg-all-genes"),
    allGo: $("gg-all-go"),
    allDis: $("gg-all-dis"),
    allNote: $("gg-all-note"),
  };

  let symbols = null; // gene names, index = gene id (human genes, then mouse-only genes)
  let lookup = null; // UPPERCASE official symbol (human, or mouse-only) -> id
  let mouse = null; // UPPERCASE mouse symbol -> human id
  let aliases = null; // UPPERCASE alias/previous human symbol -> id
  let libs = null; // promise of {go, dis}
  let found = []; // ids in the order typed
  let foundSet = new Set();
  let endAt = 0;
  let tick = null;
  let mode = "timed"; // or "endless"
  let startedAt = 0;

  // ---------- data ----------
  const getJSON = (f) => fetch(base + f).then((r) => {
    if (!r.ok) throw new Error(f + " " + r.status);
    return r.json();
  });

  function prepLib(data) {
    const bg = new Set();
    const sets = data.sets.map(([id, name, genes]) => {
      genes.forEach((g) => bg.add(g));
      return { id, name, genes: new Set(genes), size: genes.length };
    });
    return { sets, bg, source: data.source };
  }

  function loadLibs() {
    if (!libs) {
      libs = Promise.all([getJSON("go_bp.json"), getJSON("diseases.json")])
        .then(([go, dis]) => ({ go: prepLib(go), dis: prepLib(dis) }));
    }
    return libs;
  }

  // ---------- statistics ----------
  // log-gamma (Lanczos), good to ~15 digits for x > 0
  const LG = [676.5203681218851, -1259.1392167224028, 771.32342877765313,
    -176.61502916214059, 12.507343278686905, -0.13857109526572012,
    9.9843695780195716e-6, 1.5056327351493116e-7];
  function lgamma(x) {
    if (x < 0.5) return Math.log(Math.PI / Math.sin(Math.PI * x)) - lgamma(1 - x);
    x -= 1;
    let a = 0.99999999999980993;
    const t = x + 7.5;
    for (let i = 0; i < 8; i++) a += LG[i] / (x + i + 1);
    return 0.5 * Math.log(2 * Math.PI) + (x + 0.5) * Math.log(t) - t + Math.log(a);
  }
  const lchoose = (n, k) => lgamma(n + 1) - lgamma(k + 1) - lgamma(n - k + 1);

  // P(X >= k), X ~ hypergeometric(population N, K successes, n draws)
  function hyperUpper(k, N, K, n) {
    const hi = Math.min(K, n);
    if (k > hi) return 0;
    const denom = lchoose(N, n);
    const logs = [];
    for (let i = k; i <= hi; i++) logs.push(lchoose(K, i) + lchoose(N - K, n - i) - denom);
    const m = Math.max(...logs);
    const s = logs.reduce((acc, l) => acc + Math.exp(l - m), 0);
    return Math.min(1, Math.exp(m) * s);
  }

  // Over-representation test of `ids` against every set in `lib`,
  // Benjamini-Hochberg across all sets.
  function enrich(ids, lib) {
    const query = ids.filter((g) => lib.bg.has(g));
    const n = query.length;
    const N = lib.bg.size;
    const m = lib.sets.length;
    const rows = [];
    if (n === 0) return { n, rows };
    for (const s of lib.sets) {
      const hits = query.filter((g) => s.genes.has(g));
      if (hits.length < 2) continue;
      rows.push({ set: s, hits, p: hyperUpper(hits.length, N, s.size, n) });
    }
    rows.sort((a, b) => a.p - b.p || b.hits.length - a.hits.length);
    // BH: sets with < 2 hits have p near 1 and sit below everything listed.
    let prev = 1;
    for (let i = rows.length - 1; i >= 0; i--) {
      prev = Math.min(prev, (rows[i].p * m) / (i + 1));
      rows[i].q = Math.min(1, prev);
    }
    return { n, rows };
  }

  // ---------- rendering ----------
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtP = (p) => (p < 0.001 ? p.toExponential(1) : p.toFixed(3));

  function linkFor(set) {
    if (set.id.startsWith("GO:")) return "https://amigo.geneontology.org/amigo/term/" + set.id;
    if (set.id.startsWith("ORPHA:")) return "https://www.orpha.net/en/disease/detail/" + set.id.slice(6);
    if (set.id.startsWith("OMIM:")) return "https://omim.org/entry/" + set.id.slice(5);
    return null;
  }

  function renderTable(target, res, minGenes) {
    if (res.n < minGenes) {
      target.innerHTML = `<p class="gg-muted">Not enough of these genes have annotations here to test (need ${minGenes}).</p>`;
      return;
    }
    const rows = res.rows.slice(0, SHOW_TERMS);
    if (!rows.length) {
      target.innerHTML = '<p class="gg-muted">Nothing shared by two or more of these genes.</p>';
      return;
    }
    const body = rows.map((r) => {
      const url = linkFor(r.set);
      const name = url ? `<a href="${url}" target="_blank" rel="noopener">${esc(r.set.name)}</a>` : esc(r.set.name);
      const genes = r.hits.map((g) => symbols[g]).sort().join(", ");
      return `<tr><td>${name}</td><td class="gg-genes">${esc(genes)}</td>` +
        `<td class="gg-num">${r.hits.length}/${r.set.size}</td><td class="gg-num">${fmtP(r.q)}</td></tr>`;
    }).join("");
    target.innerHTML = `<div class="table-responsive"><table class="table table-sm gg-table">
      <thead><tr><th>Term</th><th>Genes</th><th class="gg-num">Overlap</th><th class="gg-num">Adj. p</th></tr></thead>
      <tbody>${body}</tbody></table></div>
      <p class="gg-muted gg-small">${res.n} genes tested. Adj. p is Benjamini-Hochberg corrected.</p>`;
  }

  function boardTable(target, list) {
    if (!list || !list.length) {
      target.innerHTML = '<p class="gg-muted">No scores yet. Be the first.</p>';
      return;
    }
    const rows = list.map((r, i) =>
      `<tr><td class="gg-num">${i + 1}</td><td>${esc(r.name)}</td><td class="gg-num">${r.score}</td><td>${esc(r.date)}</td></tr>`).join("");
    target.innerHTML = `<div class="table-responsive"><table class="table table-sm gg-table gg-board">
      <thead><tr><th class="gg-num">#</th><th>Name</th><th class="gg-num">Genes</th><th>Date</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  }

  function renderBoard(data) {
    if (!data || !data.ok) {
      el.board.innerHTML = el.boardEndless.innerHTML =
        '<p class="gg-muted">The leaderboard is not available right now.</p>';
      return;
    }
    boardTable(el.board, data.top);
    boardTable(el.boardEndless, data.endless);
    renderEveryone(data);
  }

  function renderEveryone(data) {
    if (!data.genes || !data.genes.length) {
      el.allNote.textContent = "Nothing here until someone plays.";
      el.allGenes.innerHTML = el.allGo.innerHTML = el.allDis.innerHTML = "";
      return;
    }
    const top = data.genes.slice(0, 15);
    const max = top[0][1];
    el.allGenes.innerHTML = top.map(([g, c]) =>
      `<div class="gg-barrow"><span class="gg-barlabel">${esc(g)}</span>` +
      `<span class="gg-bartrack"><span class="gg-barfill" style="width:${(100 * c) / max}%"></span></span>` +
      `<span class="gg-num">${c}</span></div>`).join("");

    // Most-named genes, keeping ties at the cutoff.
    let pick = data.genes;
    if (pick.length > EVERYONE_TOP) {
      const cut = pick[EVERYONE_TOP - 1][1];
      pick = pick.filter(([, c]) => c >= cut);
    }
    const ids = pick.map(([g]) => lookup.get(g.toUpperCase())).filter((x) => x !== undefined);
    el.allNote.textContent = `${data.games} games, ${data.unique} different genes. ` +
      (pick.length < data.genes.length
        ? `Enrichment uses the ${pick.length} most-named genes.`
        : "Enrichment uses every gene anyone has named.");
    loadLibs().then((L) => {
      renderTable(el.allGo, enrich(ids, L.go), 3);
      renderTable(el.allDis, enrich(ids, L.dis), 3);
    });
  }

  function fetchBoard() {
    if (!endpoint) {
      el.board.innerHTML = el.boardEndless.innerHTML =
        '<p class="gg-muted">The shared leaderboard is coming soon.</p>';
      el.allNote.textContent = "Coming soon, once the shared leaderboard is switched on.";
      return;
    }
    fetch(endpoint + "/board").then((r) => r.json()).then(renderBoard).catch(() => renderBoard(null));
  }

  // ---------- game ----------
  function say(msg, kind) {
    el.feedback.textContent = msg;
    el.feedback.className = "gg-feedback " + (kind || "");
  }

  function addToken(raw) {
    const tok = raw.trim().replace(/^[^A-Za-z0-9]+|[^A-Za-z0-9@-]+$/g, "");
    if (!tok) return;
    const up = tok.toUpperCase();
    let id = lookup.get(up);
    let via = null;
    if (id === undefined && mouse.has(up)) {
      id = mouse.get(up);
      via = tok;
    }
    if (id === undefined && Object.prototype.hasOwnProperty.call(aliases, up)) {
      id = aliases[up];
      via = tok;
    }
    if (id === undefined) {
      say(`${tok}: not an HGNC or MGI symbol`, "bad");
      el.input.classList.remove("gg-shake");
      void el.input.offsetWidth;
      el.input.classList.add("gg-shake");
      return;
    }
    if (mode === "endless" && found.length >= ENDLESS_MAX) {
      say(`That's ${ENDLESS_MAX} genes, the most a game can hold. Press Stop.`, "dup");
      return;
    }
    if (foundSet.has(id)) {
      say(`${symbols[id]}: already have it`, "dup");
      return;
    }
    el.input.classList.remove("gg-shake");
    foundSet.add(id);
    found.push(id);
    say(via ? `${symbols[id]} (from ${via})` : symbols[id], "good");
    const chip = document.createElement("span");
    chip.className = "gg-chip";
    chip.textContent = symbols[id];
    el.chips.prepend(chip);
    el.count.textContent = found.length;
  }

  function onKey(e) {
    if (e.key === "Enter" || e.key === " " || e.key === "," || e.key === "Tab") {
      e.preventDefault();
      addToken(el.input.value);
      el.input.value = "";
    }
  }

  // Phone keyboards often don't report space/Enter keys, so also split on input.
  function onInput() {
    const parts = el.input.value.split(/[\s,;]+/);
    if (parts.length < 2) return;
    el.input.value = parts.pop();
    parts.forEach(addToken);
  }

  function startGame(newMode) {
    mode = newMode;
    found = [];
    foundSet = new Set();
    el.chips.innerHTML = "";
    el.count.textContent = "0";
    say("", "");
    el.results.hidden = true;
    el.submitMsg.textContent = "";
    el.submit.disabled = false;
    el.start.hidden = el.endless.hidden = true;
    el.stop.hidden = mode !== "endless";
    el.bar.parentElement.hidden = mode === "endless";
    el.unit.textContent = mode === "endless" ? "" : "s";
    el.play.hidden = false;
    el.input.disabled = false;
    el.input.value = "";
    el.input.focus();
    loadLibs(); // fetch gene sets while they play
    startedAt = performance.now();
    endAt = startedAt + SECONDS * 1000;
    tick = setInterval(updateTimer, 100);
    updateTimer();
  }

  function updateTimer() {
    if (mode === "endless") {
      const secs = Math.floor((performance.now() - startedAt) / 1000);
      el.timer.textContent = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
      return;
    }
    const left = Math.max(0, endAt - performance.now());
    el.timer.textContent = Math.ceil(left / 1000);
    el.bar.style.width = (100 * left) / (SECONDS * 1000) + "%";
    if (left <= 0) endGame();
  }

  function endGame() {
    clearInterval(tick);
    if (el.input.value.trim()) addToken(el.input.value);
    el.input.value = "";
    el.input.classList.remove("gg-shake");
    el.input.disabled = true;
    el.stop.hidden = true;
    el.start.textContent = "Play again (1 minute)";
    el.start.hidden = el.endless.hidden = false;
    el.results.hidden = false;

    const key = mode === "endless" ? "gg-best-endless" : "gg-best";
    const best = Math.max(found.length, Number(localStorage.getItem(key) || 0));
    localStorage.setItem(key, String(best));
    el.summary.innerHTML = `You named <strong>${found.length}</strong> gene${found.length === 1 ? "" : "s"}` +
      (mode === "endless" ? ` in ${el.timer.textContent} (endless mode).` : ".") +
      (best > found.length ? ` Your best is ${best}.` : "");

    el.youGo.innerHTML = el.youDis.innerHTML = '<p class="gg-muted">Running enrichment…</p>';
    loadLibs().then((L) => {
      renderTable(el.youGo, enrich(found, L.go), 3);
      renderTable(el.youDis, enrich(found, L.dis), 3);
    }).catch(() => {
      el.youGo.innerHTML = el.youDis.innerHTML = '<p class="gg-muted">Could not load the gene sets.</p>';
    });

    el.form.hidden = !endpoint || found.length === 0;
    el.name.value = localStorage.getItem("gg-name") || "";
    el.results.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function submitScore(e) {
    e.preventDefault();
    const name = el.name.value.replace(/\s+/g, " ").trim();
    if (!/^[\p{L}\p{N} ._'-]{1,24}$/u.test(name)) {
      el.submitMsg.textContent = "Use letters and numbers, up to 24 characters.";
      return;
    }
    localStorage.setItem("gg-name", name);
    el.submit.disabled = true;
    el.submitMsg.textContent = "Saving…";
    fetch(endpoint + "/score", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, mode, genes: found.map((g) => symbols[g]), website: el.hp.value }),
    }).then((r) => r.json()).then((data) => {
      if (!data.ok) throw new Error(data.error || "Could not save.");
      const list = (mode === "endless" ? data.endless : data.top) || [];
      const rank = list.findIndex((r) => r.name.toLowerCase() === name.toLowerCase());
      el.submitMsg.textContent = rank >= 0 ? `Saved. You're #${rank + 1}.` : "Saved.";
      renderBoard(data);
    }).catch((err) => {
      el.submitMsg.textContent = err.message || "Could not save.";
      el.submit.disabled = false;
    });
  }

  // ---------- start up ----------
  el.start.disabled = el.endless.disabled = true;
  el.status.textContent = "Loading gene list…";
  getJSON("genes.json").then((d) => {
    // Mouse genes without a single human ortholog get ids after the human
    // genes; they score but never appear in a gene set.
    symbols = d.symbols.concat(d.mouse_only);
    aliases = d.aliases;
    lookup = new Map(symbols.map((s, i) => [s.toUpperCase(), i]));
    mouse = new Map(Object.entries(d.mouse).map(([m, i]) => [m.toUpperCase(), i]));
    el.start.disabled = el.endless.disabled = false;
    el.status.textContent = "";
    fetchBoard();
  }).catch(() => {
    el.status.textContent = "Could not load the gene list. Try reloading the page.";
  });

  el.start.addEventListener("click", () => startGame("timed"));
  el.endless.addEventListener("click", () => startGame("endless"));
  el.stop.addEventListener("click", endGame);
  el.input.addEventListener("keydown", onKey);
  el.input.addEventListener("input", onInput);
  el.input.addEventListener("paste", (e) => { e.preventDefault(); say("No pasting!", "bad"); });
  el.input.addEventListener("drop", (e) => e.preventDefault());
  el.form.addEventListener("submit", submitScore);
})();
