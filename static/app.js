/* Momir Vig Printer web app — no frameworks, works offline on the hotspot. */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const state = {
    status: null,
    mv: null,
    maxCopies: 20,
    colors: new Set(),
    connecting: null,   // ssid we asked the printer to join
  };

  // ------------------------------------------------------------------
  // helpers
  // ------------------------------------------------------------------
  async function api(path, opts = {}) {
    const init = { headers: {}, ...opts };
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

  function copiesControl() {
    return `
      <div class="copies">
        <button type="button" data-step="-1" aria-label="Fewer">−</button>
        <input type="number" min="1" max="${state.maxCopies}" value="1" inputmode="numeric" aria-label="Copies">
        <button type="button" data-step="1" aria-label="More">+</button>
      </div>`;
  }

  function wireCopies(root) {
    const input = $(".copies input", root);
    $$(".copies button", root).forEach((b) => b.addEventListener("click", (e) => {
      e.stopPropagation();
      const v = Math.min(state.maxCopies, Math.max(1, (parseInt(input.value, 10) || 1) + Number(b.dataset.step)));
      input.value = v;
    }));
    return () => Math.min(state.maxCopies, Math.max(1, parseInt(input.value, 10) || 1));
  }

  // ------------------------------------------------------------------
  // tabs
  // ------------------------------------------------------------------
  function showTab(name) {
    $$(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
    $$("[data-panel]").forEach((p) => { p.hidden = p.dataset.panel !== name; });
    if (name === "printer") { refreshWifi(); refreshJobs(); }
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
    let label = "Online";
    let cls = "ok";
    if (wifi.state === "hotspot") { label = "Setup mode"; cls = "warn"; }
    else if (wifi.state === "connecting") { label = "Connecting…"; cls = "warn"; }
    else if (wifi.state === "searching") { label = "No network"; cls = "warn"; }
    else if (!s.printer.online) { label = "Printer offline"; cls = "warn"; }
    else if (syncing) { label = "Syncing cards"; cls = "ok"; }
    pill.textContent = label;
    pill.className = `status-pill ${cls}`;

    // banner
    const banner = $("#banner");
    let html = "";
    if (wifi.state === "hotspot") {
      html = `<strong>Not connected to the internet.</strong> You can still print cards that are already cached.
              <br><button type="button" class="secondary" data-goto="printer">Set up Wi‑Fi</button>`;
    }
    if (!s.database.ready) {
      const d = describeSync(s);
      html += `${html ? "<br><br>" : ""}<strong>${esc(d.title)}.</strong> ${esc(d.detail)}
        ${d.percent !== null ? ` <strong>${d.percent}%</strong>` : ""}
        <br>Printing works once the card database is ready.
        <br><button type="button" class="secondary" data-goto="printer">See progress</button>`;
    } else if (!s.printer.online && s.printer.last_error) {
      html = `<strong>Printer problem:</strong> ${esc(s.printer.last_error)}. Check the USB cable, paper and power.`;
    }
    banner.innerHTML = html;
    banner.hidden = !html;
    $$("[data-goto]", banner).forEach((b) => b.addEventListener("click", () => showTab(b.dataset.goto)));

    $("#setupIntro").hidden = wifi.state !== "hotspot";

    renderDatabase(s);

    $("#printerSummary").innerHTML = `
      <span class="k">Printer</span><span class="v">${s.printer.online ? "Ready" : `<span class="error-text">${esc(s.printer.last_error || "Offline")}</span>`}</span>
      <span class="k">Waiting</span><span class="v">${s.printer.pending}</span>`;

    renderWifiSummary(wifi);
  }


  // ------------------------------------------------------------------
  // card database status
  // ------------------------------------------------------------------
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

  function describeSync(s) {
    const sync = s.sync;
    const pct = sync.total > 0 ? Math.min(100, Math.floor((100 * sync.done) / sync.total)) : null;
    const ready = s.database.ready;
    switch (sync.state) {
      case "downloading_bulk":
        return { icon: "⬇️", title: "Downloading card data from Scryfall", percent: pct,
          detail: sync.total ? `${fmtBytes(sync.done)} of ${fmtBytes(sync.total)}` : fmtBytes(sync.done),
          note: ready ? "You can keep printing with the current data while this runs." : "This is about 500 MB and only happens once (plus small daily updates)." };
      case "indexing":
        return { icon: "⚙️", title: ready ? "Updating the card search index" : "Building the card search index", percent: pct,
          detail: "Sorting every card so searches and Momir are instant.",
          note: "Takes a few minutes on a Raspberry Pi." };
      case "downloading_images":
        return { icon: "✅", title: "Ready to print", percent: pct,
          detail: `Saving card images for offline use: ${Number(sync.done).toLocaleString()} of ${Number(sync.total).toLocaleString()}`,
          note: "Cards not saved yet are downloaded when you print them." };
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
      <span class="k">Image mode</span><span class="v">${esc({ full: "Save every card", momir: "Creatures + tokens", ondemand: "Download when printed" }[s.cache.mode] || s.cache.mode)}</span>
      ${s.sync.error && s.sync.state !== "error" ? `<span class="k">Note</span><span class="v error-text">${esc(s.sync.error)}</span>` : ""}`;

    const btn = $("#syncNow");
    const busy = ["downloading_bulk", "indexing", "checking"].includes(s.sync.state);
    btn.disabled = busy;
    btn.textContent = busy ? "Updating…" : "Check for card updates";
  }

  // ------------------------------------------------------------------
  // Momir
  // ------------------------------------------------------------------
  function buildMvGrid() {
    const grid = $("#mvGrid");
    const max = 16;
    grid.innerHTML = "";
    for (let i = 0; i <= max; i += 1) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = i;
      b.addEventListener("click", () => {
        state.mv = i;
        $$("button", grid).forEach((x) => x.classList.toggle("selected", x === b));
        const go = $("#momirGo");
        go.disabled = false;
        go.textContent = `Create a random ${i}-drop`;
      });
      grid.appendChild(b);
    }
  }

  $("#momirGo").addEventListener("click", async () => {
    if (state.mv === null) return;
    const go = $("#momirGo");
    go.disabled = true;
    const original = go.textContent;
    go.textContent = "Summoning…";
    try {
      const { card, job } = await api("/api/momir", { json: { mv: state.mv } });
      const res = $("#momirResult");
      res.hidden = false;
      res.classList.remove("reveal");
      void res.offsetWidth; // restart the animation for every summon
      res.innerHTML = `
        <img class="preview" src="${imgUrl(card.id, false)}" alt="">
        <div class="name">${esc(card.name)}</div>
        <div class="type">${esc(card.type_line)}</div>`;
      res.classList.add("reveal");
      toast(job.status === "queued" ? "Printing…" : "Sent to printer");
      watchJob(job.id);
    } catch (e) {
      toast(e.message, true);
    } finally {
      go.disabled = false;
      go.textContent = original;
    }
  });

  // ------------------------------------------------------------------
  // Tokens
  // ------------------------------------------------------------------
  $$("#colorChips .chip").forEach((chip) => chip.addEventListener("click", () => {
    const c = chip.dataset.color;
    if (state.colors.has(c)) state.colors.delete(c); else state.colors.add(c);
    if (c === "C" && state.colors.has("C")) { state.colors = new Set(["C"]); }
    else if (c !== "C") state.colors.delete("C");
    $$("#colorChips .chip").forEach((x) => x.classList.toggle("on", state.colors.has(x.dataset.color)));
    searchTokens();
  }));

  const tokenSearch = latestOnly();
  const searchTokens = debounce(async () => {
    const q = $("#tokenQuery").value.trim();
    const list = $("#tokenResults");
    if (!q) { tokenSearch.cancel(); list.innerHTML = ""; return; }
    const req = tokenSearch.start();
    const colors = state.colors.has("C") ? "colorless" : [...state.colors].join("");
    const params = new URLSearchParams({ q, pt: $("#tokenPt").value.trim(), colors });
    try {
      const { results } = await api(`/api/tokens/search?${params}`, { signal: req.signal });
      if (!tokenSearch.isCurrent(req.id)) return;
      if (!results.length) { list.innerHTML = `<div class="empty">No tokens found.</div>`; return; }
      list.innerHTML = results.map((t) => `
        <div class="item" data-id="${esc(t.id)}">
          <div class="item-head">
            <span class="item-title">${esc(t.name)}${t.pt ? ` <span class="badge">${esc(t.pt)}</span>` : ""}</span>
            <span class="badge">${esc(t.colors)}</span>
          </div>
          <div class="item-meta">${esc(t.abilities)} · ${esc(t.sets.slice(0, 4).join(", "))}${t.sets.length > 4 ? "…" : ""}</div>
        </div>`).join("");
      $$(".item", list).forEach((el) => el.addEventListener("click", () => openToken(el)));
      if (results.length === 1) openToken($(".item", list));
    } catch (e) {
      if (!isAbort(e) && tokenSearch.isCurrent(req.id)) list.innerHTML = `<div class="empty error-text">${esc(e.message)}</div>`;
    }
  }, 250);

  $("#tokenQuery").addEventListener("input", searchTokens);
  $("#tokenPt").addEventListener("input", searchTokens);

  function openToken(el) {
    if (el.classList.contains("open")) return;
    $$("#tokenResults .item.open").forEach(closeItem);
    el.classList.add("open");
    const body = document.createElement("div");
    body.className = "item-body";
    body.innerHTML = `
      <img class="preview" src="${imgUrl(el.dataset.id)}" alt="Token preview" loading="lazy">
      <div class="print-row">${copiesControl()}<button class="primary" type="button">Print token</button></div>`;
    el.appendChild(body);
    const getCopies = wireCopies(body);
    $(".primary", body).addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        const { job } = await api("/api/tokens/print", { json: { id: el.dataset.id, copies: getCopies() } });
        toast(`Printing ${job.copies} × ${el.querySelector(".item-title").firstChild.textContent.trim()}`);
        watchJob(job.id);
      } catch (err) { toast(err.message, true); }
    });
  }

  function closeItem(el) {
    el.classList.remove("open");
    const body = $(".item-body", el);
    if (body) body.remove();
  }

  // ------------------------------------------------------------------
  // Cards
  // ------------------------------------------------------------------
  const cardSearch = latestOnly();
  const searchCards = debounce(async () => {
    const q = $("#cardQuery").value.trim();
    const list = $("#cardResults");
    if (q.length < 2) { cardSearch.cancel(); list.innerHTML = ""; return; }
    const req = cardSearch.start();
    try {
      const { results } = await api(`/api/cards/search?${new URLSearchParams({ q })}`, { signal: req.signal });
      if (!cardSearch.isCurrent(req.id)) return;
      if (!results.length) { list.innerHTML = `<div class="empty">No cards found.</div>`; return; }
      const typo = results[0].match === "typo";
      list.innerHTML = (typo ? `<div class="item-meta">No card named “${esc(q)}”. Did you mean:</div>` : "") + results.map((c) => `
        <div class="item" data-id="${esc(c.id)}" data-name="${esc(c.name)}">
          <div class="item-head">
            <span class="item-title">${esc(c.name)}</span>
            <span class="badge">MV ${esc(c.cmc)}</span>
          </div>
          <div class="item-meta">${esc(c.type_line)}${c.cached ? "" : " · not cached"}</div>
        </div>`).join("");
      $$(".item", list).forEach((el) => el.addEventListener("click", () => openCard(el)));
    } catch (e) {
      if (!isAbort(e) && cardSearch.isCurrent(req.id)) list.innerHTML = `<div class="empty error-text">${esc(e.message)}</div>`;
    }
  }, 300);
  $("#cardQuery").addEventListener("input", searchCards);

  async function openCard(el) {
    if (el.classList.contains("open")) return;
    $$("#cardResults .item.open").forEach(closeItem);
    el.classList.add("open");
    const body = document.createElement("div");
    body.className = "item-body";
    body.innerHTML = `
      <img class="preview" src="${imgUrl(el.dataset.id)}" alt="Card preview" loading="lazy">
      <select aria-label="Printing"><option value="${esc(el.dataset.id)}">Default printing</option></select>
      <div class="print-row">${copiesControl()}<button class="primary" type="button">Print card</button></div>`;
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
        toast(`Printing ${job.copies} × ${card.name}`);
        watchJob(job.id);
      } catch (err) { toast(err.message, true); }
    });

    try {
      const { results } = await api(`/api/cards/printings?${new URLSearchParams({ name: el.dataset.name })}`);
      if (results.length > 1) {
        select.innerHTML = results.map((p, i) => `
          <option value="${esc(p.id)}">${i === 0 ? "★ " : ""}${esc(p.set_name)} (${esc(p.set_code)})${p.released_at ? ` · ${esc(p.released_at.slice(0, 4))}` : ""}${p.cached ? "" : " · download"}</option>`).join("");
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
        if (job.status === "failed") { toast(`Print failed: ${job.error}`, true); return; }
      } catch (_) { return; }
    }
  }

  async function refreshJobs() {
    try {
      const { jobs } = await api("/api/jobs");
      $("#jobList").innerHTML = jobs.length
        ? jobs.slice(0, 10).map((j) => `
            <li><span>${esc(j.label)}${j.copies > 1 ? ` ×${j.copies}` : ""}</span>
            <span class="st-${esc(j.status)}">${esc(j.status === "failed" ? "failed" : j.status)}</span></li>`).join("")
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
    let rows = "";
    const stateText = {
      connected: w.connection_type === "ethernet" ? "Connected (Ethernet)" : `Connected to ${w.ssid || "Wi‑Fi"}`,
      hotspot: "Setup hotspot running",
      connecting: `Connecting to ${w.target_ssid || "…"}`,
      searching: "Looking for a saved network…",
      starting: "Starting…",
      disabled: "Wi‑Fi setup unavailable",
      error: "Error",
    }[w.state] || w.state;
    rows += `<span class="k">Status</span><span class="v">${esc(stateText)}</span>`;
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
    $("#overlayClose").addEventListener("click", () => { ov.hidden = true; showTab("printer"); scanWifi(false); });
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
    }
    catch (e) { toast(e.message, true); }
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
  buildMvGrid();
  const initial = location.pathname === "/setup" ? "printer" : (location.hash || "#momir").slice(1);
  showTab(["momir", "tokens", "cards", "printer"].includes(initial) ? initial : "momir");

  refreshStatus().then(() => {
    const w = state.status && state.status.wifi;
    if (w && w.state === "hotspot") {
      showTab("printer");
      scanWifi(false);
    }
  });
  setInterval(refreshStatus, 3000);
  setInterval(() => { if (!$("#tab-printer").hidden) refreshJobs(); }, 4000);
})();
