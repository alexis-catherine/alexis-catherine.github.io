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
  const SPECIES = ["zebrafish", "fly", "yeast"]; // lookup order for non-human, non-mouse symbols
  const OTHER = "__other";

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
    lab: $("gg-lab"),
    labOther: $("gg-lab-other"),
    filter: $("gg-filter"),
    boardEndless: $("gg-board-endless"),
    allGenes: $("gg-all-genes"),
    allGo: $("gg-all-go"),
    allDis: $("gg-all-dis"),
    allNote: $("gg-all-note"),
    allSpecies: $("gg-all-species"),
  };

  let symbols = null; // saved gene names, index = gene id (human genes, then
  //                     mouse-only genes, then "fly:dpp"-style species-only genes)
  let lookup = null; // UPPERCASE saved name -> id
  let mouse = null; // UPPERCASE mouse symbol -> human id
  let speciesExact = null; // [{name, map: symbol -> id}] exact case first (fly has Dl and dl)
  let speciesUpper = null; // same, keyed by UPPERCASE symbol
  let noHyphen = null; // UPPERCASE symbol with hyphens removed -> {id, name}, only when unambiguous
  let aliases = null; // UPPERCASE alias/previous human symbol -> id
  let libs = null; // promise of {go, dis}
  let found = []; // ids in the order typed
  let kinds = []; // for each found gene: which species' symbol was typed, or "shared"
  let nHuman = 0; // ids below this are human genes
  let mouseOnly = null; // [first id, end id) of mouse-only genes
  let sameAsHuman = null; // {mouse|zebrafish|fly|yeast: Set of human ids with the same symbol}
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
  // "fly:dpp" -> "dpp (fly)"
  const pretty = (name) => {
    const i = name.indexOf(":");
    return i > 0 ? `${name.slice(i + 1)} (${name.slice(0, i)})` : name;
  };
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
      `<tr><td class="gg-num">${i + 1}</td><td>${esc(r.name)}</td><td class="gg-lab">${esc(r.lab || "")}</td>` +
      `<td class="gg-num">${r.score}</td><td>${esc(r.date)}</td></tr>`).join("");
    target.innerHTML = `<div class="table-responsive"><table class="table table-sm gg-table gg-board">
      <thead><tr><th class="gg-num">#</th><th>Name</th><th>Lab</th><th class="gg-num">Genes</th><th>Date</th></tr></thead>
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
    renderFilter(data.labs || []);
    if (!el.filter.value) renderEveryone(data);
    else fetchEveryone(el.filter.value);
  }

  // "Everyone's genes" can be narrowed to one lab.
  const UTAH = "__utah"; // the worker reads this as "any Utah Human Genetics lab"
  function renderFilter(labs) {
    const current = el.filter.value;
    const utahLabs = new Set([...el.lab.querySelectorAll("optgroup option")].map((o) => o.value));
    const utahGames = labs.filter(([lab]) => utahLabs.has(lab)).reduce((a, [, n]) => a + n, 0);
    const opts = [["", "Everyone"]];
    if (utahGames) opts.push([UTAH, `All Utah Human Genetics labs (${utahGames} game${utahGames === 1 ? "" : "s"})`]);
    for (const [lab, n] of labs) opts.push([lab, `${lab} (${n} game${n === 1 ? "" : "s"})`]);
    el.filter.innerHTML = opts.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
    el.filter.value = opts.some(([v]) => v === current) ? current : "";
    el.filter.parentElement.hidden = labs.length === 0;
  }

  function fetchEveryone(lab) {
    el.allNote.textContent = "Loading…";
    fetch(endpoint + "/board?lab=" + encodeURIComponent(lab)).then((r) => r.json())
      .then((data) => { if (el.filter.value === lab) renderEveryone(data); })
      .catch(() => { el.allNote.textContent = "Could not load that lab's genes."; });
  }

  // Share of named genes by which organism's symbol was typed. One bar split
  // into parts, plus a list that doubles as the table view.
  const KINDS = [
    ["shared", "Name shared by more than one species"],
    ["human", "Human only"],
    ["mouse", "Mouse only"],
    ["zebrafish", "Zebrafish only"],
    ["fly", "Fly only"],
    ["yeast", "Yeast only"],
  ];
  function renderSpecies(counts) {
    const total = KINDS.reduce((a, [k]) => a + ((counts && counts[k]) || 0), 0);
    if (!total) {
      el.allSpecies.innerHTML = '<p class="gg-muted">No games with species information yet.</p>';
      return;
    }
    const pct = (n) => (100 * n) / total;
    const label = (n) => (pct(n) >= 1 || n === 0 ? Math.round(pct(n)) : "<1") + "%";
    const parts = KINDS.filter(([k]) => counts[k]).map(([k, name]) =>
      `<span class="gg-seg gg-k-${k}" style="flex-grow:${counts[k]}" title="${name}: ${counts[k]} (${label(counts[k])})"></span>`).join("");
    const rows = KINDS.map(([k, name]) => {
      const n = counts[k] || 0;
      return `<li><span class="gg-swatch gg-k-${k}"></span><span>${name}</span>` +
        `<span class="gg-num">${label(n)}</span><span class="gg-num gg-muted">${n}</span></li>`;
    }).join("");
    el.allSpecies.innerHTML = `<div class="gg-stack" role="img" aria-label="Share of named genes by species; values listed below">${parts}</div>
      <ul class="gg-legend">${rows}</ul>
      <p class="gg-muted gg-small">${total} genes named in games saved since species tracking started. A name counts as shared when more than one species has a gene by that name (ignoring capitals), like BRCA1 and Brca1.</p>`;
  }

  function renderEveryone(data) {
    renderSpecies(data.kinds);
    if (!data.genes || !data.genes.length) {
      el.allNote.textContent = data.lab ? "No games from this lab yet." : "Nothing here until someone plays.";
      el.allGenes.innerHTML = el.allGo.innerHTML = el.allDis.innerHTML = "";
      return;
    }
    const top = data.genes.slice(0, 15);
    const max = top[0][1];
    el.allGenes.innerHTML = top.map(([g, c]) =>
      `<div class="gg-barrow"><span class="gg-barlabel">${esc(pretty(g))}</span>` +
      `<span class="gg-bartrack"><span class="gg-barfill" style="width:${(100 * c) / max}%"></span></span>` +
      `<span class="gg-num">${c}</span></div>`).join("");

    // Most-named genes, keeping ties at the cutoff.
    let pick = data.genes;
    if (pick.length > EVERYONE_TOP) {
      const cut = pick[EVERYONE_TOP - 1][1];
      pick = pick.filter(([, c]) => c >= cut);
    }
    const ids = pick.map(([g]) => lookup.get(g.toUpperCase())).filter((x) => x !== undefined);
    el.allNote.textContent = (data.lab === UTAH ? "Utah Human Genetics labs: " : data.lab ? `${data.lab}: ` : "") +
      `${data.games} game${data.games === 1 ? "" : "s"}, ${data.unique} different genes. ` +
      (pick.length < data.genes.length
        ? `Enrichment uses the ${pick.length} most-named genes.`
        : data.lab ? "Enrichment uses every gene named in these games." : "Enrichment uses every gene anyone has named.");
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

  // Every hyphenated name the game accepts, keyed without its hyphens. A key
  // that two different genes share, or that is already a name as typed, is left out.
  function buildNoHyphen(d) {
    const seen = new Map();
    const add = (name, id) => {
      if (!name.includes("-")) return;
      const key = name.replace(/-/g, "").toUpperCase();
      const prev = seen.get(key);
      if (prev === undefined) seen.set(key, { id, name });
      else if (prev && prev.id !== id) seen.set(key, null);
    };
    symbols.forEach((s, i) => add(s.slice(s.indexOf(":") + 1), i));
    for (const [a, i] of Object.entries(d.aliases)) add(a, i);
    for (const [m, i] of Object.entries(d.mouse)) add(m, i);
    for (const { map } of speciesExact) for (const [g, i] of map) add(g, i);
    noHyphen = new Map();
    for (const [key, hit] of seen) {
      const taken = lookup.has(key) || mouse.has(key) || Object.prototype.hasOwnProperty.call(d.aliases, key) ||
        speciesUpper.some(({ map }) => map.has(key));
      if (hit && !taken) noHyphen.set(key, hit);
    }
  }

  // Which organisms have this symbol? One -> that organism; several -> "shared".
  function speciesOf(tok, up) {
    const hit = new Set();
    const direct = lookup.get(up);
    const human = direct !== undefined && direct < nHuman ? direct : undefined;
    if (human !== undefined || Object.prototype.hasOwnProperty.call(aliases, up)) hit.add("human");
    if (mouse.has(up) || (direct >= mouseOnly[0] && direct < mouseOnly[1]) ||
        (human !== undefined && sameAsHuman.mouse.has(human))) hit.add("mouse");
    SPECIES.forEach((name, k) => {
      if (speciesExact[k].map.has(tok) || speciesUpper[k].map.has(up) ||
          (human !== undefined && sameAsHuman[name].has(human))) hit.add(name);
    });
    return hit.size > 1 ? "shared" : [...hit][0];
  }

  function addToken(raw) {
    // Trim stray punctuation but keep fly-style brackets, e.g. Su(H).
    const tok = raw.trim().replace(/^[^A-Za-z0-9]+|[^A-Za-z0-9@)\]-]+$/g, "");
    if (!tok) return;
    const up = tok.toUpperCase();
    let kind = speciesOf(tok, up);
    let id = lookup.get(up);
    let via = null;
    if (id === undefined && mouse.has(up)) {
      id = mouse.get(up);
      via = tok;
    }
    for (const { name, map } of id === undefined ? speciesExact : []) {
      if (map.has(tok)) { id = map.get(tok); via = `${tok}, ${name}`; break; }
    }
    for (const { name, map } of id === undefined ? speciesUpper : []) {
      if (map.has(up)) { id = map.get(up); via = `${tok}, ${name}`; break; }
    }
    if (id === undefined && Object.prototype.hasOwnProperty.call(aliases, up)) {
      id = aliases[up];
      via = tok;
    }
    // Hyphens are optional: HLAA counts as HLA-A when only one gene fits.
    const bare = up.replace(/-/g, "");
    if (id === undefined && noHyphen.has(bare)) {
      const hit = noHyphen.get(bare);
      id = hit.id;
      via = tok;
      kind = speciesOf(hit.name, hit.name.toUpperCase());
    }
    if (id === undefined) {
      say(`${tok}: not a gene symbol we know`, "bad");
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
      say(`${pretty(symbols[id])}: already have it`, "dup");
      return;
    }
    el.input.classList.remove("gg-shake");
    foundSet.add(id);
    found.push(id);
    kinds.push(kind);
    const shown = pretty(symbols[id]);
    say(via && !symbols[id].includes(":") ? `${shown} (from ${via})` : shown, "good");
    const chip = document.createElement("span");
    chip.className = "gg-chip";
    chip.textContent = shown;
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
    kinds = [];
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
    const savedLab = localStorage.getItem("gg-lab") || "";
    el.lab.value = [...el.lab.options].some((o) => o.value === savedLab) ? savedLab : "";
    el.labOther.value = localStorage.getItem("gg-lab-other") || "";
    el.labOther.hidden = el.lab.value !== OTHER;
    el.results.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function submitScore(e) {
    e.preventDefault();
    const name = el.name.value.replace(/\s+/g, " ").trim();
    if (!/^[\p{L}\p{N} ._'-]{1,24}$/u.test(name)) {
      el.submitMsg.textContent = "Use letters and numbers, up to 24 characters.";
      return;
    }
    const lab = el.lab.value === OTHER ? el.labOther.value.replace(/\s+/g, " ").trim() : el.lab.value;
    if (el.lab.value === OTHER && !/^[\p{L}\p{N} ._'&(),-]{1,40}$/u.test(lab)) {
      el.submitMsg.textContent = "Type your lab or group (up to 40 characters), or pick one from the list.";
      return;
    }
    localStorage.setItem("gg-name", name);
    localStorage.setItem("gg-lab", el.lab.value);
    localStorage.setItem("gg-lab-other", el.lab.value === OTHER ? lab : "");
    el.submit.disabled = true;
    el.submitMsg.textContent = "Saving…";
    fetch(endpoint + "/score", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, mode, lab, genes: found.map((g) => symbols[g]), kinds, website: el.hp.value }),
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
    nHuman = d.symbols.length;
    symbols = d.symbols.concat(d.mouse_only);
    mouseOnly = [nHuman, symbols.length];
    sameAsHuman = { mouse: new Set(d.mouse_same) };
    for (const name of SPECIES) sameAsHuman[name] = new Set(d.species[name].same);
    speciesExact = [];
    speciesUpper = [];
    for (const name of SPECIES) {
      const sp = d.species[name];
      const exact = new Map(Object.entries(sp.mapped));
      for (const g of sp.only) {
        exact.set(g, symbols.length);
        symbols.push(`${name}:${g}`);
      }
      const upper = new Map();
      for (const [g, i] of exact) if (!upper.has(g.toUpperCase())) upper.set(g.toUpperCase(), i);
      speciesExact.push({ name, map: exact });
      speciesUpper.push({ name, map: upper });
    }
    aliases = d.aliases;
    lookup = new Map(symbols.map((s, i) => [s.toUpperCase(), i]));
    mouse = new Map(Object.entries(d.mouse).map(([m, i]) => [m.toUpperCase(), i]));
    buildNoHyphen(d);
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
  el.lab.addEventListener("change", () => {
    el.labOther.hidden = el.lab.value !== OTHER;
    if (!el.labOther.hidden) el.labOther.focus();
  });
  el.filter.addEventListener("change", () => fetchEveryone(el.filter.value));
})();
