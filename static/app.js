/* Momir Vig Printer web app — no frameworks, works offline on the hotspot. */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const MOMIR_DELAY_MS = 2000;      // undo window after tapping a mana value
  const COPY_CHOICES = [1, 2, 3, 5];

  const state = {
    status: null,
    maxCopies: 20,
    mode: "cards",                   // print tab: "cards" | "tokens"
    colors: new Set(),
    connecting: null,                // ssid we asked the printer to join
    pending: null,                   // {mv, timer, button}
    quickLoaded: false,
    wifiOpened: false,
  };

  // ------------------------------------------------------------------
  // helpers
  // ------------------------------------------------------------------
  async function api(path, opts = {}) {
    const init = { headers: {}, ...opts };
    delete init.json;
    if (opts.json !== undefined) {
      init.method = init.method || "POST";
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.json);
    }
    const res = await fetch(path, init);
    let data = {};
    try { data = await res.json(); } catch (_) { /* empty */ }
    if (!res.ok || data.ok === false) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  }

  let toastTimer;
  function toast(msg, bad = false) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.toggle("bad", bad);
    el.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.hidden = true; }, bad ? 5000 : 2800);
  }

  function buzz(pattern = 30) {
    try { if (navigator.vibrate) navigator.vibrate(pattern); } catch (_) { /* ignore */ }
  }

  function debounce(fn, ms) {
    let t;
    return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
  }

  // Typing fires several searches; on a Pi an older, broader one can finish
  // after the newest and overwrite it. latestOnly() cancels the previous
  // request and drops any response that isn't for the newest search.
  function latestOnly() {
    let seq = 0;
    let controller = null;
    return {
      start() {
        seq += 1;
        if (controller) controller.abort();
        controller = new AbortController();
        return { id: seq, signal: controller.signal };
      },
      cancel() { seq += 1; if (controller) controller.abort(); controller = null; },
      isCurrent(id) { return id === seq; },
    };
  }
  const isAbort = (e) => e && e.name === "AbortError";

  const imgUrl = (id, fetchIt = true) => `/api/image/${encodeURIComponent(id)}${fetchIt ? "?fetch=1" : ""}`;

  function fmtBytes(n) {
    if (!n) return "0 MB";
    const mb = n / (1024 * 1024);
    return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb.toFixed(0)} MB`;
  }

  function fmtDate(value) {
    if (!value) return "—";
    const d = typeof value === "number" ? new Date(value * 1000) : new Date(value);
    if (Number.isNaN(d.getTime())) return String(value);
    return d.toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
  }

  function fmtTime(seconds) {
    return new Date(seconds * 1000).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  }

  function manaHtml(mv, small = false) {
    return `<span class="mana${small ? " small" : ""}" aria-label="Mana value ${esc(mv)}">${esc(mv)}</span>`;
  }

  // Copy-count picker: quick buttons instead of a stepper.
  function copiesHtml() {
    return `<div class="copies" role="group" aria-label="Copies">${COPY_CHOICES
      .filter((n) => n <= state.maxCopies)
      .map((n, i) => `<button type="button" data-copies="${n}" class="${i === 0 ? "on" : ""}">×${n}</button>`)
      .join("")}</div>`;
  }

  function wireCopies(root) {
    let value = 1;
    $$(".copies button", root).forEach((b) => b.addEventListener("click", (e) => {
      e.stopPropagation();
      value = Number(b.dataset.copies);
      $$(".copies button", root).forEach((x) => x.classList.toggle("on", x === b));
    }));
    return () => value;
  }

  // ------------------------------------------------------------------
  // themes
  // ------------------------------------------------------------------
  const THEMES = [
    { id: "simic", name: "Simic", note: "Default", sw: "linear-gradient(135deg,#3ddc97,#39b6e6)", meta: "#0b1916" },
    { id: "azorius", name: "Azorius", note: "Light, for bright rooms", sw: "linear-gradient(135deg,#f5f1e4,#1f6fd1)", meta: "#eef3f8" },
    { id: "oled", name: "Black", note: "Saves battery on OLED", sw: "linear-gradient(135deg,#000,#3ddc97)", meta: "#000000" },
    { id: "izzet", name: "Izzet", note: "Red and blue", sw: "linear-gradient(135deg,#ff5a3c,#3aa0ff)", meta: "#170d12" },
    { id: "golgari", name: "Golgari", note: "Green and black", sw: "linear-gradient(135deg,#9bc53d,#2a2133)", meta: "#0f120c" },
  ];

  function currentTheme() {
    return document.documentElement.getAttribute("data-theme") || "simic";
  }

  function applyTheme(id) {
    const theme = THEMES.find((t) => t.id === id) || THEMES[0];
    document.documentElement.setAttribute("data-theme", theme.id);
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", theme.meta);
    try { localStorage.setItem("momirTheme", theme.id); } catch (_) { /* ignore */ }
    renderThemes();
  }

  function renderThemes() {
    const cur = currentTheme();
    $("#themeList").innerHTML = THEMES.map((t) => `
      <button type="button" class="theme-btn${t.id === cur ? " on" : ""}" data-theme-id="${t.id}">
        <span class="sw" style="background:${t.sw}"></span>
        <span><strong>${esc(t.name)}</strong><span>${esc(t.note)}</span></span>
      </button>`).join("");
    $$(".theme-btn").forEach((b) => b.addEventListener("click", () => applyTheme(b.dataset.themeId)));
    const t = THEMES.find((x) => x.id === cur);
    $("#themeHint").textContent = t ? t.name : "";
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta && t) meta.setAttribute("content", t.meta);
  }

  function renderInstallTip() {
    const standalone = (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) || navigator.standalone;
    const ios = /iphone|ipad|ipod/i.test(navigator.userAgent);
    $("#installTip").textContent = standalone
      ? "Running as a home-screen app."
      : ios
        ? "Tip: in Safari tap Share → “Add to Home Screen” to open this like an app, full screen."
        : "Tip: in your browser menu choose “Add to Home screen” to open this like an app.";
  }

  // ------------------------------------------------------------------
  // tabs
  // ------------------------------------------------------------------
  function showTab(name) {
    if (name === "cards" || name === "tokens") { setMode(name); name = "print"; }
    if (!["momir", "print", "printer"].includes(name)) name = "momir";
    $$(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    $$("[data-panel]").forEach((p) => { p.hidden = p.dataset.panel !== name; });
    if (name === "printer") { refreshWifi(); refreshJobs(); }
    if (name === "momir") loadHistory();
    if (name === "print" && state.mode === "tokens" && !state.quickLoaded) loadQuickTokens();
    if (location.hash !== `#${name}`) history.replaceState(null, "", `#${name}`);
  }
  $$("[data-tab]").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

  // ------------------------------------------------------------------
  // status polling
  // ------------------------------------------------------------------
  async function refreshStatus() {
    try {
      const s = await api("/api/status");
      state.status = s;
      state.maxCopies = s.max_copies || 20;
      renderStatus(s);
      if (state.connecting) connectionResultCheck(s);
    } catch (_) {
      // Lost contact (e.g. the printer just left the hotspot). Handled by overlay.
    }
  }

  function renderStatus(s) {
    const pill = $("#statusPill");
    const wifi = s.wifi || {};
    const syncing = ["downloading_bulk", "indexing", "checking"].includes(s.sync.state);
    let label = "Ready";
    let cls = "ok";
    if (wifi.state === "hotspot") { label = "Setup mode"; cls = "warn"; }
    else if (wifi.state === "connecting") { label = "Connecting…"; cls = "warn"; }
    else if (!s.printer.online) { label = s.printer.paper === "out" ? "Out of paper" : "Printer problem"; cls = "warn"; }
    else if (!s.database.ready) { label = "Preparing cards"; cls = "warn"; }
    else if (syncing) { label = "Updating cards"; }
    else if (wifi.state === "searching") { label = "Offline"; cls = "warn"; }
    pill.textContent = label;
    pill.className = `status-pill ${cls}`;

    // banner: only for things that stop you printing
    const banner = $("#banner");
    let html = "";
    if (wifi.state === "hotspot") {
      html = `<strong>Not connected to the internet.</strong> You can still print cards that are already saved.
              <br><button type="button" class="secondary" data-goto="secWifi">Set up Wi‑Fi</button>`;
    } else if (!s.printer.online && s.printer.message) {
      html = `<strong>🖨️ ${esc(s.printer.message)}</strong>`;
    }
    if (!s.database.ready) {
      const d = describeSync(s);
      html += `${html ? "<br><br>" : ""}<strong>${esc(d.title)}.</strong> ${esc(d.detail)}
        ${d.percent !== null ? ` <strong>${d.percent}%</strong>` : ""}
        <br>Printing works once the card database is ready.
        <br><button type="button" class="secondary" data-goto="secDb">See progress</button>`;
    }
    if (banner.dataset.html !== html) {
      banner.dataset.html = html;
      banner.innerHTML = html;
      $$("[data-goto]", banner).forEach((b) => b.addEventListener("click", () => {
        showTab("printer");
        $(`#${b.dataset.goto}`).open = true;
      }));
    }
    banner.hidden = !html;

    $("#setupIntro").hidden = wifi.state !== "hotspot";
    if (wifi.state === "hotspot" && !state.wifiOpened) { $("#secWifi").open = true; state.wifiOpened = true; }

    renderSummaryLine(s);
    renderDatabase(s);
    renderPrinter(s);
    renderWifiSummary(wifi);
  }

  function renderSummaryLine(s) {
    const w = s.wifi || {};
    const okAll = s.printer.online && s.database.ready && w.state !== "hotspot";
    const parts = [];
    parts.push(s.printer.online ? (s.printer.paper === "low" ? "Paper low" : "Printer ready") : (s.printer.message || "Printer problem"));
    if (w.state === "connected") parts.push(w.connection_type === "ethernet" ? "Ethernet" : `Wi‑Fi: ${w.ssid || "connected"}`);
    else if (w.state === "hotspot") parts.push("Setup network on");
    else if (w.state === "searching") parts.push("No network");
    parts.push(s.database.ready ? `${Number(s.cache.cards).toLocaleString()} cards` : "Cards not ready");
    $("#printerSummaryLine").innerHTML = `<span class="dot${okAll ? "" : " warn"}"></span><span>${parts.map(esc).join(" · ")}</span>`;
  }

  // ------------------------------------------------------------------
  // card database status
  // ------------------------------------------------------------------
  function describeSync(s) {
    const sync = s.sync;
    const pct = sync.total > 0 ? Math.min(100, Math.floor((100 * sync.done) / sync.total)) : null;
    const ready = s.database.ready;
    switch (sync.state) {
      case "downloading_bulk":
        return { icon: "⬇️", title: "Downloading card data from Scryfall", percent: pct,
          detail: sync.total ? `${fmtBytes(sync.done)} of ${fmtBytes(sync.total)}` : fmtBytes(sync.done),
          note: ready ? "You can keep printing with the current data while this runs." : "About 80 MB; after this only small daily updates." };
      case "indexing":
        return { icon: "⚙️", title: ready ? "Updating the card search index" : "Building the card search index", percent: pct,
          detail: "Sorting every card so searches and Momir are instant.",
          note: "Takes a few minutes on a Raspberry Pi." };
      case "downloading_images":
        return { icon: "✅", title: "Ready to print", percent: pct,
          detail: `Saving card images for offline use: ${Number(sync.done).toLocaleString()} of ${Number(sync.total).toLocaleString()}`,
          note: "Cards not saved yet download when you print them." };
      case "checking":
        return { icon: "🔄", title: "Checking Scryfall for new cards", percent: null, detail: "", note: "" };
      case "ready":
        return { icon: "✅", title: "Ready to print", percent: null, detail: "Card data is up to date.", note: "" };
      case "offline":
        return { icon: "📴", title: "Ready to print (offline)", percent: null,
          detail: "Using the saved card data. It updates automatically when the printer is online.", note: "" };
      case "waiting_for_internet":
        return { icon: "📶", title: "Waiting for internet", percent: null,
          detail: "Connect the printer to Wi‑Fi and the card data downloads automatically.", note: "" };
      case "error":
        return { icon: "⚠️", title: ready ? "Ready to print, but the last update failed" : "Card data download failed", percent: null,
          detail: sync.error || "", note: "It retries automatically every 5 minutes, or tap “Check for card updates”." };
      default:
        return { icon: "⏳", title: ready ? "Ready to print" : "Starting up", percent: null, detail: sync.message || "", note: "" };
    }
  }

  function renderDatabase(s) {
    const d = describeSync(s);
    $("#dbHint").textContent = d.percent !== null && d.percent < 100 ? `${d.percent}%` : d.title;
    $("#dbHeadline").innerHTML = `
      <span class="icon">${d.icon}</span>
      <div><strong>${esc(d.title)}</strong>${d.detail ? `<span class="detail">${esc(d.detail)}</span>` : ""}</div>`;

    const prog = $("#syncProgress");
    const progText = $("#syncProgressText");
    if (d.percent !== null) {
      prog.hidden = false;
      prog.firstElementChild.style.width = `${d.percent}%`;
      progText.hidden = false;
      progText.textContent = `${d.percent}%${d.note ? ` · ${d.note}` : ""}`;
    } else {
      prog.hidden = true;
      progText.hidden = !d.note;
      progText.textContent = d.note || "";
    }

    const db = s.database;
    $("#syncSummary").innerHTML = `
      <span class="k">Cards</span><span class="v">${db.ready ? Number(s.cache.cards).toLocaleString() : "—"}</span>
      <span class="k">Images saved</span><span class="v">${Number(s.cache.images).toLocaleString()} (${esc(s.cache.size)})</span>
      <span class="k">Card data from</span><span class="v">${esc(fmtDate(db.data_version))}</span>
      <span class="k">Last updated</span><span class="v">${esc(fmtDate(s.sync.last_sync))}</span>
      <span class="k">Last check</span><span class="v">${esc(fmtDate(s.sync.last_attempt))}</span>
      <span class="k">Image mode</span><span class="v">${esc({ full: "Save every card", momir: "Creatures + tokens", ondemand: "Download when printed" }[s.cache.mode] || s.cache.mode)}</span>`;

    const btn = $("#syncNow");
    const busy = ["downloading_bulk", "indexing", "checking"].includes(s.sync.state);
    btn.disabled = busy;
    btn.textContent = busy ? "Updating…" : "Check for card updates";
  }

  function renderPrinter(s) {
    const p = s.printer;
    const paper = { ok: "OK", low: "Running low", out: "Out of paper" }[p.paper] || "Unknown";
    $("#printerHint").textContent = p.online ? (p.pending ? `${p.pending} waiting` : "Ready") : "Needs attention";
    $("#printerSummary").innerHTML = `
      <span class="k">Status</span><span class="v ${p.online ? "" : "error-text"}">${esc(p.message || (p.online ? "Ready" : "Offline"))}</span>
      <span class="k">Paper</span><span class="v ${p.paper === "out" ? "error-text" : ""}">${esc(paper)}</span>
      <span class="k">Waiting</span><span class="v">${p.pending}</span>`;
  }

  // ------------------------------------------------------------------
  // Momir: one tap with an undo window
  // ------------------------------------------------------------------
  function buildManaGrid() {
    const grid = $("#manaGrid");
    const max = (state.status && state.status.max_mv) || 16;
    grid.innerHTML = "";
    for (let i = 0; i <= max; i += 1) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "mana";
      b.textContent = i;
      b.setAttribute("aria-label", `Random creature with mana value ${i}`);
      b.addEventListener("click", () => startMomir(i, b));
      grid.appendChild(b);
    }
  }

  function startMomir(mv, button) {
    cancelMomir(false);
    buzz(20);
    button.classList.add("is-pending");
    const box = $("#momirPending");
    $(".pending-text", box).textContent = `Summoning a random ${mv}-drop…`;
    const bar = $(".pending-bar div", box);
    bar.classList.remove("run");
    void bar.offsetWidth;
    bar.style.setProperty("--pending-ms", `${MOMIR_DELAY_MS}ms`);
    bar.classList.add("run");
    box.hidden = false;
    const timer = setTimeout(() => {
      state.pending = null;
      box.hidden = true;
      button.classList.remove("is-pending");
      summon(mv);
    }, MOMIR_DELAY_MS);
    state.pending = { mv, timer, button };
  }

  function cancelMomir(announce = true) {
    const p = state.pending;
    if (!p) return;
    clearTimeout(p.timer);
    p.button.classList.remove("is-pending");
    $("#momirPending").hidden = true;
    state.pending = null;
    if (announce) toast("Cancelled — nothing printed");
  }
  $("#momirPending .pending-undo").addEventListener("click", () => cancelMomir(true));

  async function summon(mv) {
    try {
      const { card, job } = await api("/api/momir", { json: { mv } });
      buzz([30, 40, 60]);
      const res = $("#momirResult");
      res.hidden = false;
      res.classList.remove("reveal");
      void res.offsetWidth; // restart the animation for every summon
      res.innerHTML = `
        <img class="preview" src="${imgUrl(card.id, false)}" alt="">
        <div class="name">${esc(card.name)}</div>
        <div class="type">${esc(card.type_line)}</div>`;
      res.classList.add("reveal");
      if (window.innerWidth < 820) res.scrollIntoView({ behavior: "smooth", block: "nearest" });
      watchJob(job.id);
      loadHistory();
    } catch (e) {
      toast(e.message, true);
    }
  }

  async function loadHistory() {
    try {
      const { summons } = await api("/api/momir/history");
      $("#historyTitle").textContent = summons.length ? `This game · ${summons.length} summoned` : "This game";
      $("#newGame").hidden = !summons.length;
      const list = $("#historyList");
      if (!summons.length) {
        list.innerHTML = `<li class="history-empty">Creatures you summon appear here. Tap one to reprint it.</li>`;
        return;
      }
      list.innerHTML = summons.slice(0, 50).map((h) => `
        <li data-id="${esc(h.id)}" data-name="${esc(h.name)}">
          ${manaHtml(h.mv, true)}
          <div class="h-text"><div class="h-name">${esc(h.name)}</div>
            <div class="h-meta">${esc(h.type_line)} · ${esc(fmtTime(h.time))}</div></div>
        </li>`).join("");
      $$("li[data-id]", list).forEach((li) => li.addEventListener("click", () => toggleReprint(li)));
    } catch (_) { /* ignore */ }
  }

  function toggleReprint(li) {
    const existing = $(".reprint", li);
    $$("#historyList .reprint").forEach((b) => b.remove());
    if (existing) return;
    const b = document.createElement("button");
    b.type = "button";
    b.className = "primary reprint";
    b.textContent = "Reprint";
    b.addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        const { job } = await api("/api/cards/print", { json: { id: li.dataset.id, copies: 1 } });
        toast(`Reprinting ${li.dataset.name}`);
        watchJob(job.id);
        b.remove();
      } catch (err) { toast(err.message, true); }
    });
    li.appendChild(b);
  }

  $("#newGame").addEventListener("click", async () => {
    if (!confirm("Start a new game? This clears the list of summoned creatures.")) return;
    try {
      await api("/api/momir/new-game", { json: {} });
      $("#momirResult").hidden = true;
      loadHistory();
      toast("New game started");
    } catch (e) { toast(e.message, true); }
  });

  // ------------------------------------------------------------------
  // Print tab: cards + tokens
  // ------------------------------------------------------------------
  const cardSearch = latestOnly();
  const tokenSearch = latestOnly();

  function setMode(mode) {
    state.mode = mode;
    $$(".segmented button").forEach((b) => b.classList.toggle("on", b.dataset.mode === mode));
    $("#printQuery").placeholder = mode === "cards"
      ? "Card name — Sol Ring, Counterspell…"
      : "Token name — rat, treasure, soldier…";
    $("#tokenFilters").hidden = mode !== "tokens";
    cardSearch.cancel();
    tokenSearch.cancel();
    $("#printResults").innerHTML = "";
    if (mode === "tokens" && !state.quickLoaded) loadQuickTokens();
    runSearch();
  }
  $$(".segmented button").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));

  function updateQuickVisibility() {
    $("#quickTokens").hidden = !(state.mode === "tokens" && !$("#printQuery").value.trim());
  }

  function runSearch() {
    updateQuickVisibility();
    if (state.mode === "cards") searchCards(); else searchTokens();
  }
  $("#printQuery").addEventListener("input", runSearch);
  $("#tokenPt").addEventListener("input", runSearch);

  $$("#colorChips .chip").forEach((chip) => chip.addEventListener("click", () => {
    const c = chip.dataset.color;
    if (state.colors.has(c)) state.colors.delete(c); else state.colors.add(c);
    if (c === "C" && state.colors.has("C")) state.colors = new Set(["C"]);
    else if (c !== "C") state.colors.delete("C");
    $$("#colorChips .chip").forEach((x) => x.classList.toggle("on", state.colors.has(x.dataset.color)));
    runSearch();
  }));

  function closeItem(el) {
    el.classList.remove("open");
    const body = $(".item-body", el);
    if (body) body.remove();
  }

  // ---- tokens
  function tokenItemHtml(t) {
    return `
      <div class="item" data-id="${esc(t.id)}" data-name="${esc(t.name)}">
        <div class="item-head">
          <span class="item-title">${esc(t.name)}${t.pt ? ` <span class="badge">${esc(t.pt)}</span>` : ""}</span>
          <span class="badge">${esc(t.colors)}</span>
        </div>
        <div class="item-meta">${esc(t.abilities)}${t.sets && t.sets.length ? ` · ${esc(t.sets.slice(0, 4).join(", "))}${t.sets.length > 4 ? "…" : ""}` : ""}</div>
      </div>`;
  }

  function showTokens(results, autoOpen) {
    const list = $("#printResults");
    if (!results.length) { list.innerHTML = `<div class="empty">No tokens found.</div>`; return; }
    list.innerHTML = results.map(tokenItemHtml).join("");
    $$(".item", list).forEach((el) => el.addEventListener("click", () => openToken(el)));
    if (autoOpen || results.length === 1) openToken($(".item", list));
  }

  const searchTokens = debounce(async () => {
    const q = $("#printQuery").value.trim();
    const list = $("#printResults");
    if (!q) { tokenSearch.cancel(); list.innerHTML = ""; return; }
    const req = tokenSearch.start();
    const colors = state.colors.has("C") ? "colorless" : [...state.colors].join("");
    const params = new URLSearchParams({ q, pt: $("#tokenPt").value.trim(), colors });
    try {
      const { results } = await api(`/api/tokens/search?${params}`, { signal: req.signal });
      if (!tokenSearch.isCurrent(req.id)) return;
      showTokens(results, false);
    } catch (e) {
      if (!isAbort(e) && tokenSearch.isCurrent(req.id)) list.innerHTML = `<div class="empty error-text">${esc(e.message)}</div>`;
    }
  }, 250);

  function openToken(el) {
    if (el.classList.contains("open")) return;
    $$("#printResults .item.open").forEach(closeItem);
    el.classList.add("open");
    const body = document.createElement("div");
    body.className = "item-body";
    body.innerHTML = `
      <img class="preview" src="${imgUrl(el.dataset.id)}" alt="Token preview" loading="lazy">
      <div class="print-row">${copiesHtml()}<button class="primary" type="button">Print token</button></div>`;
    el.appendChild(body);
    const getCopies = wireCopies(body);
    $(".primary", body).addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        const { job } = await api("/api/tokens/print", { json: { id: el.dataset.id, copies: getCopies() } });
        buzz();
        toast(`Printing ${job.copies} × ${el.dataset.name}`);
        watchJob(job.id);
        state.quickLoaded = false; // refresh "recently printed" next time
      } catch (err) { toast(err.message, true); }
    });
  }

  async function loadQuickTokens() {
    try {
      const { presets, recent } = await api("/api/tokens/quick");
      state.quickLoaded = true;
      const COLOR_NAMES = { W: "White", U: "Blue", B: "Black", R: "Red", G: "Green", C: "Colorless" };
      const sub = (t, label) => {
        const colors = t.colors.length > 1 && t.colors !== "C" ? "Multicolor" : (COLOR_NAMES[t.colors] || t.colors);
        const pt = !label && t.pt ? `${t.pt} · ` : "";
        const abil = t.abilities && t.abilities !== "No abilities" && !/[{}]/.test(t.abilities) ? ` · ${t.abilities}` : "";
        return `${pt}${colors}${abil}`;
      };
      const btn = (t, label) => `
        <button type="button" class="quick-btn" data-id="${esc(t.id)}">
          <strong>${esc(label || t.name)}</strong><span>${esc(sub(t, label))}</span>
        </button>`;
      $("#presetList").innerHTML = presets.map((t) => btn(t, t.label)).join("")
        || `<div class="list-note">Token list not downloaded yet.</div>`;
      $("#recentWrap").hidden = !recent.length;
      $("#recentList").innerHTML = recent.map((t) => btn(t)).join("");
      const all = [...presets, ...recent];
      $$("#quickTokens .quick-btn").forEach((b) => b.addEventListener("click", () => {
        const t = all.find((x) => x.id === b.dataset.id);
        $("#quickTokens").hidden = true;
        showTokens([t], true);
        $("#printResults").scrollIntoView({ behavior: "smooth", block: "start" });
      }));
    } catch (_) { /* ignore */ }
  }

  // ---- cards
  const searchCards = debounce(async () => {
    const q = $("#printQuery").value.trim();
    const list = $("#printResults");
    if (q.length < 2) { cardSearch.cancel(); list.innerHTML = ""; return; }
    const req = cardSearch.start();
    try {
      const { results } = await api(`/api/cards/search?${new URLSearchParams({ q })}`, { signal: req.signal });
      if (!cardSearch.isCurrent(req.id)) return;
      if (!results.length) { list.innerHTML = `<div class="empty">No cards found.</div>`; return; }
      const typo = results[0].match === "typo";
      list.innerHTML = (typo ? `<div class="list-note">No card named “${esc(q)}”. Did you mean:</div>` : "") + results.map((c) => `
        <div class="item" data-id="${esc(c.id)}" data-name="${esc(c.name)}">
          <div class="item-head">
            <span class="item-title">${esc(c.name)}</span>
            <span class="badge">MV ${esc(c.cmc)}</span>
          </div>
          <div class="item-meta">${esc(c.type_line)}${c.cached ? "" : " · downloads when printed"}</div>
        </div>`).join("");
      $$(".item", list).forEach((el) => el.addEventListener("click", () => openCard(el)));
      if (results.length === 1 && !typo) openCard($(".item", list));
    } catch (e) {
      if (!isAbort(e) && cardSearch.isCurrent(req.id)) list.innerHTML = `<div class="empty error-text">${esc(e.message)}</div>`;
    }
  }, 300);

  async function openCard(el) {
    if (el.classList.contains("open")) return;
    $$("#printResults .item.open").forEach(closeItem);
    el.classList.add("open");
    const body = document.createElement("div");
    body.className = "item-body";
    body.innerHTML = `
      <img class="preview" src="${imgUrl(el.dataset.id)}" alt="Card preview" loading="lazy">
      <select aria-label="Printing"><option value="${esc(el.dataset.id)}">Default printing</option></select>
      <div class="print-row">${copiesHtml()}<button class="primary" type="button">Print card</button></div>`;
    el.appendChild(body);
    const getCopies = wireCopies(body);
    const select = $("select", body);
    const img = $("img", body);
    select.addEventListener("click", (e) => e.stopPropagation());
    select.addEventListener("change", () => { img.src = imgUrl(select.value); });

    $(".primary", body).addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        const { job, card } = await api("/api/cards/print", { json: { id: select.value, copies: getCopies() } });
        buzz();
        toast(`Printing ${job.copies} × ${card.name}`);
        watchJob(job.id);
      } catch (err) { toast(err.message, true); }
    });

    try {
      const { results } = await api(`/api/cards/printings?${new URLSearchParams({ name: el.dataset.name })}`);
      if (results.length > 1) {
        select.innerHTML = results.map((p, i) => `
          <option value="${esc(p.id)}">${i === 0 ? "★ " : ""}${esc(p.set_name)} (${esc(p.set_code)})${p.released_at ? ` · ${esc(p.released_at.slice(0, 4))}` : ""}</option>`).join("");
      } else {
        select.hidden = true;
      }
    } catch (_) { select.hidden = true; }
  }

  // ------------------------------------------------------------------
  // Print jobs
  // ------------------------------------------------------------------
  async function watchJob(id) {
    for (let i = 0; i < 90; i += 1) {
      await new Promise((r) => setTimeout(r, 1000));
      try {
        const { jobs } = await api("/api/jobs");
        const job = jobs.find((j) => j.id === id);
        if (!job) return;
        if (job.status === "done") { toast(`Printed: ${job.label}`); return; }
        if (job.status === "failed") { toast(`Print failed: ${job.error}`, true); refreshStatus(); return; }
      } catch (_) { return; }
    }
  }

  async function refreshJobs() {
    try {
      const { jobs } = await api("/api/jobs");
      $("#jobList").innerHTML = jobs.length
        ? jobs.slice(0, 10).map((j) => `
            <li><span>${esc(j.label)}${j.copies > 1 ? ` ×${j.copies}` : ""}</span>
            <span class="st-${esc(j.status)}">${esc(j.status)}</span></li>`).join("")
        : `<li><span class="item-meta">Nothing printed yet.</span></li>`;
    } catch (_) { /* ignore */ }
  }

  // ------------------------------------------------------------------
  // Wi-Fi
  // ------------------------------------------------------------------
  function bars(signal) {
    const n = signal >= 75 ? 4 : signal >= 50 ? 3 : signal >= 25 ? 2 : 1;
    return "▂▄▆█".slice(0, n).padEnd(4, "·");
  }

  function renderWifiSummary(w) {
    if (!w) return;
    const stateText = {
      connected: w.connection_type === "ethernet" ? "Connected (Ethernet)" : `Connected to ${w.ssid || "Wi‑Fi"}`,
      hotspot: "Setup network running",
      connecting: `Connecting to ${w.target_ssid || "…"}`,
      searching: "Looking for a saved network…",
      starting: "Starting…",
      disabled: "Wi‑Fi setup unavailable",
      error: "Error",
    }[w.state] || w.state;
    $("#wifiHint").textContent = stateText;
    let rows = `<span class="k">Status</span><span class="v">${esc(stateText)}</span>`;
    if (w.state === "hotspot") {
      rows += `<span class="k">Setup network</span><span class="v">${esc(w.hotspot_ssid)}</span>`;
    } else if (w.addresses && w.addresses.length) {
      const links = [w.hostname, ...w.addresses].filter(Boolean)
        .map((a) => `<a href="http://${esc(a)}/">${esc(a)}</a>`).join("<br>");
      rows += `<span class="k">Open at</span><span class="v">${links}</span>`;
    }
    if (w.error) rows += `<span class="k">Problem</span><span class="v error-text">${esc(w.error)}</span>`;
    $("#wifiSummary").innerHTML = rows;
  }

  async function refreshWifi() {
    try {
      const { saved } = await api("/api/wifi");
      const box = $("#savedNetworks");
      box.innerHTML = saved.length
        ? `<div class="saved"><span class="item-meta">Saved networks</span><ul>${saved.map((n) => `
            <li><span>${esc(n)}</span><button type="button" class="link" data-forget="${esc(n)}">Forget</button></li>`).join("")}</ul></div>`
        : "";
      $$("[data-forget]", box).forEach((b) => b.addEventListener("click", async () => {
        if (!confirm(`Forget “${b.dataset.forget}”? The printer won't rejoin it automatically.`)) return;
        try { await api("/api/wifi/forget", { json: { name: b.dataset.forget } }); refreshWifi(); }
        catch (e) { toast(e.message, true); }
      }));
    } catch (_) { /* ignore */ }
  }

  async function scanWifi(rescan = true) {
    const list = $("#wifiNetworks");
    list.innerHTML = `<div class="empty">Scanning…</div>`;
    try {
      const { networks, in_hotspot } = await api(`/api/wifi/scan?rescan=${rescan ? 1 : 0}`);
      if (!networks.length) {
        list.innerHTML = `<div class="empty">No networks found.${in_hotspot ? " The printer can't scan while it runs the setup network; use “Hidden network” to type the name." : ""}</div>`;
        return;
      }
      list.innerHTML = networks.map((n) => `
        <div class="item" data-ssid="${esc(n.ssid)}" data-secure="${n.secure ? 1 : 0}">
          <div class="net">
            <span class="item-title">${esc(n.ssid)}${n.in_use ? ' <span class="badge">connected</span>' : ""}</span>
            <span><span class="bars">${bars(n.signal)}</span> ${n.secure ? "🔒" : ""}</span>
          </div>
        </div>`).join("");
      $$(".item", list).forEach((el) => el.addEventListener("click", () => openNetwork(el)));
    } catch (e) { list.innerHTML = `<div class="empty error-text">${esc(e.message)}</div>`; }
  }

  function openNetwork(el) {
    if (el.classList.contains("open")) return;
    $$("#wifiNetworks .item.open").forEach(closeItem);
    el.classList.add("open");
    const secure = el.dataset.secure === "1";
    const body = document.createElement("form");
    body.className = "item-body password-row";
    body.innerHTML = `
      ${secure ? `<input type="password" name="password" placeholder="Wi‑Fi password" autocomplete="current-password" required minlength="8" maxlength="63">
      <label class="show-pw"><input type="checkbox"> Show password</label>` : `<span class="item-meta">Open network (no password)</span>`}
      <button class="primary" type="submit">Connect</button>`;
    el.appendChild(body);
    body.addEventListener("click", (e) => e.stopPropagation());
    const pw = $("input[name=password]", body);
    if (pw) {
      pw.focus();
      $(".show-pw input", body).addEventListener("change", (e) => { pw.type = e.target.checked ? "text" : "password"; });
    }
    body.addEventListener("submit", (e) => {
      e.preventDefault();
      connectTo(el.dataset.ssid, pw ? pw.value : "", false);
    });
  }

  $("#hiddenForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const f = e.target;
    connectTo(f.ssid.value.trim(), f.password.value, true);
  });

  async function connectTo(ssid, password, hidden) {
    const wasHotspot = state.status && state.status.wifi && state.status.wifi.state === "hotspot";
    try {
      await api("/api/wifi/connect", { json: { ssid, password, hidden } });
    } catch (e) { toast(e.message, true); return; }
    state.connecting = { ssid, since: Date.now(), wasHotspot };
    showConnectingOverlay(ssid, wasHotspot);
  }

  function showConnectingOverlay(ssid, wasHotspot) {
    const host = (state.status && state.status.wifi && state.status.wifi.hostname) || "momir.local";
    const ov = $("#overlay");
    ov.innerHTML = `
      <div class="box">
        <div class="spinner"></div>
        <h2>Joining “${esc(ssid)}”…</h2>
        ${wasHotspot ? `
          <p>Your phone will drop off the <strong>${esc(state.status.wifi.hotspot_ssid)}</strong> network in a moment.</p>
          <p>If it works, the printer prints a slip with its new address. Reconnect your phone to <strong>${esc(ssid)}</strong> and scan that QR code, or open <code>http://${esc(host)}</code>.</p>
          <p class="item-meta">If the password was wrong, the setup network comes back within a minute. Rejoin it and this page shows what went wrong.</p>`
        : `<p>This can take up to a minute. If the printer moves to a different network, its address may change; it will print the new one.</p>`}
        <button type="button" class="secondary" id="overlayClose">Close</button>
      </div>`;
    ov.hidden = false;
    $("#overlayClose").addEventListener("click", () => { ov.hidden = true; state.connecting = null; });
  }

  function connectionResultCheck(s) {
    const w = s.wifi || {};
    const c = state.connecting;
    if (!c || w.state === "connecting") return;
    if (Date.now() - c.since < 4000) return;
    const ov = $("#overlay");
    if (w.state === "connected") {
      ov.innerHTML = `<div class="box"><h2>✅ Connected</h2>
        <p>The printer is on <strong>${esc(w.ssid || c.ssid)}</strong>.</p>
        <p>${(w.addresses || []).map((a) => `<a href="http://${esc(a)}/">http://${esc(a)}</a>`).join("<br>")}</p>
        <button type="button" class="primary" id="overlayClose">Done</button></div>`;
    } else if (w.error) {
      ov.innerHTML = `<div class="box"><h2>Couldn't connect</h2>
        <p class="error-text">${esc(w.error)}</p>
        <button type="button" class="primary" id="overlayClose">Try again</button></div>`;
    } else {
      return;
    }
    state.connecting = null;
    ov.hidden = false;
    $("#overlayClose").addEventListener("click", () => { ov.hidden = true; showTab("printer"); $("#secWifi").open = true; scanWifi(false); });
  }

  $("#wifiScan").addEventListener("click", () => scanWifi(true));
  $("#printAddress").addEventListener("click", async () => {
    try { await api("/api/wifi/print-address", { json: {} }); toast("Printing…"); }
    catch (e) { toast(e.message, true); }
  });
  $("#syncNow").addEventListener("click", async () => {
    try {
      await api("/api/sync", { json: {} });
      toast("Checking Scryfall for updates…");
      const btn = $("#syncNow");
      btn.disabled = true;
      btn.textContent = "Checking…";
      setTimeout(refreshStatus, 1500);
    } catch (e) { toast(e.message, true); }
  });

  // ------------------------------------------------------------------
  // splash
  // ------------------------------------------------------------------
  const QUOTES = [
    "Consult the Simic Combine…", "Evolving the battlefield…", "Sequencing creature genomes…",
    "Mutating battlefield organisms…", "Stabilizing mana matrix…", "Summoning creature prototype…",
    "Breeding new evolutionary forms…", "Initializing biomantic protocols…", "The experiment begins…",
  ];

  function runSplash() {
    const el = $("#splash");
    if (!el) return;
    if (document.documentElement.classList.contains("no-splash")) { el.remove(); return; }
    $("#splashQuote").textContent = QUOTES[Math.floor(Math.random() * QUOTES.length)];
    try { sessionStorage.setItem("momirSplash", "1"); } catch (_) { /* ignore */ }
    const reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const close = () => {
      if (el.classList.contains("hide")) return;
      el.classList.add("hide");
      setTimeout(() => el.remove(), 500);
    };
    el.addEventListener("click", close);
    setTimeout(close, reduce ? 900 : 2400);
  }

  // ------------------------------------------------------------------
  // boot
  // ------------------------------------------------------------------
  runSplash();
  buildManaGrid();
  renderThemes();
  renderInstallTip();
  setMode("cards");
  const initial = location.pathname === "/setup" ? "printer" : (location.hash || "#momir").slice(1);
  showTab(initial);

  refreshStatus().then(() => {
    const w = state.status && state.status.wifi;
    if (w && w.state === "hotspot") {
      showTab("printer");
      scanWifi(false);
    }
  });
  setInterval(refreshStatus, 3000);
  setInterval(() => { if (!$("[data-panel=printer]").hidden) refreshJobs(); }, 4000);
})();
