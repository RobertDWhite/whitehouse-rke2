// Yoto Hub front end. Plain ES module, no build step.

const $ = (s, el = document) => el.querySelector(s);
const view = $("#view");
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmtDur = (s) => { s = +s || 0; const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60); return h ? `${h}h ${m}m` : `${m}m`; };
const fmtBytes = (b) => { b = +b || 0; const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0; while (b >= 1024 && i < 4) { b /= 1024; i++; } return `${b.toFixed(i > 1 ? 1 : 0)} ${u[i]}`; };
const fmtDate = (ts) => ts ? new Date(ts * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" }) : "—";
const fmtTime = (ts) => ts ? new Date(ts * 1000).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "never";

let STATUS = null;
const iconUrls = new Map(); // mediaId -> url

function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (err ? " err" : "");
  t.hidden = false;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.hidden = true), err ? 7000 : 3500);
}

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {} };
  if (opts.body instanceof FormData) init.body = opts.body;
  else if (opts.body !== undefined) { init.body = JSON.stringify(opts.body); init.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path, init);
  let data = null;
  try { data = await r.json(); } catch { /* empty */ }
  if (!r.ok) {
    const msg = (data && (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail))) || `${r.status} ${r.statusText}`;
    const e = new Error(msg); e.status = r.status; e.connect = data && data.connect; throw e;
  }
  return data;
}

async function busy(btn, fn) {
  const label = btn ? btn.innerHTML : "";
  if (btn) { btn.disabled = true; btn.innerHTML = `<span class="spinner"></span> ${label}`; }
  try { return await fn(); }
  catch (e) { toast(e.message, true); throw e; }
  finally { if (btn) { btn.disabled = false; btn.innerHTML = label; } }
}

function connectPrompt() {
  return `<div class="card empty"><h3>Connect your Yoto account</h3>
    <p>Sign in once with your Yoto account. Yoto Hub keeps the sign-in fresh after that.</p>
    <a class="btn primary" href="/auth/login">Sign in with Yoto</a></div>`;
}

function modal(html, onMount) {
  const d = $("#modal");
  $("#modal-body").innerHTML = html;
  d.showModal();
  if (onMount) onMount($("#modal-body"), () => d.close());
  return d;
}

// ------------------------------------------------------------------ routing

const routes = { players: renderPlayers, library: renderLibrary, podcasts: renderPodcasts, account: renderAccount };

async function route() {
  const [tab, arg] = (location.hash.slice(1) || "players").split("/");
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  view.innerHTML = `<div class="empty"><span class="spinner"></span></div>`;
  try {
    await (routes[tab] || renderPlayers)(arg ? decodeURIComponent(arg) : undefined);
  } catch (e) {
    view.innerHTML = e.connect ? connectPrompt() : `<div class="card empty">Something went wrong: ${esc(e.message)}</div>`;
  }
}
document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => (location.hash = b.dataset.tab)));
window.addEventListener("hashchange", route);

async function boot() {
  const params = new URLSearchParams(location.search);
  if (params.get("auth_error")) { toast(`Yoto sign-in: ${params.get("auth_error")}`, true); history.replaceState(null, "", "/" + location.hash); }
  STATUS = await api("/api/status");
  const banner = $("#banner");
  if (!STATUS.auth.connected) {
    banner.innerHTML = `Yoto account not connected. <a href="/auth/login">Sign in with Yoto</a>`;
    banner.hidden = false;
  }
  route();
}

// ------------------------------------------------------------------ players

const CONFIG_FIELDS = [
  ["maxVolumeLimit", "Day max volume", "range16"],
  ["nightMaxVolumeLimit", "Night max volume", "range16"],
  ["dayTime", "Day starts", "time"],
  ["nightTime", "Night starts", "time"],
  ["ambientColour", "Day nightlight colour", "color"],
  ["nightAmbientColour", "Night nightlight colour", "color"],
  ["dayDisplayBrightness", "Day screen brightness", "text"],
  ["nightDisplayBrightness", "Night screen brightness", "text"],
  ["displayDimTimeout", "Screen dim after (s)", "text"],
  ["shutdownTimeout", "Auto-off after (s)", "text"],
  ["clockFace", "Clock face", "text"],
  ["hourFormat", "Hour format", "text"],
  ["headphonesVolumeLimited", "Limit headphone volume", "bool"],
  ["bluetoothEnabled", "Bluetooth", "bool"],
  ["btHeadphonesEnabled", "Bluetooth headphones", "bool"],
  ["repeatAll", "Repeat all", "bool"],
  ["dayYotoDaily", "Day button: Yoto Daily", "text"],
  ["nightYotoDaily", "Night button: Yoto Daily", "text"],
  ["dayYotoRadio", "Day button: Yoto Radio", "text"],
  ["nightYotoRadio", "Night button: Yoto Radio", "text"],
];

async function renderPlayers(deviceId) {
  if (!STATUS.auth.connected) { view.innerHTML = connectPrompt(); return; }
  if (deviceId) return renderPlayer(deviceId);
  const devices = await api("/api/devices");
  view.innerHTML = `<h1>Players</h1>
    ${devices.length ? `<div class="grid">${devices.map((d) => `
      <div class="card click" data-id="${esc(d.deviceId)}">
        <div class="row spread"><h3>${esc(d.name || d.deviceId)}</h3>
          <span class="chip ${d.online ? "ok" : ""}">${d.online ? "online" : "offline"}</span></div>
        <div class="muted small">${esc(d.deviceFamily || d.deviceType || "")} ${esc(d.description || "")}</div>
      </div>`).join("")}</div>` : `<div class="card empty">No players on this account.</div>`}`;
  view.querySelectorAll("[data-id]").forEach((el) => el.addEventListener("click", () => (location.hash = `players/${encodeURIComponent(el.dataset.id)}`)));
}

function colourToHex(v) {
  if (!v) return "#ffffff";
  if (/^#[0-9a-f]{6}$/i.test(v)) return v;
  if (/^[0-9a-f]{6}$/i.test(v)) return "#" + v;
  return "#ffffff";
}

async function renderPlayer(id) {
  const data = await api(`/api/devices/${encodeURIComponent(id)}`);
  const dev = data.device || {};
  const cfg = dev.config || {};
  const live = data.live || {};
  const st = live.status || {};
  const ev = live.events || {};
  const name = dev.name || cfg.name || id;
  const known = new Set(CONFIG_FIELDS.map((f) => f[0]));
  const field = ([key, label, kind]) => {
    if (!(key in cfg)) return "";
    const v = cfg[key];
    if (kind === "bool") {
      const on = v === true || v === "true" || v === "1" || v === 1;
      return `<label class="field"><span>${label}</span><input type="checkbox" data-key="${key}" data-kind="bool" data-orig="${esc(typeof v)}" ${on ? "checked" : ""}></label>`;
    }
    if (kind === "range16") return `<label class="field"><span>${label}: <b data-out="${key}">${esc(v)}</b></span><input type="range" min="0" max="16" step="1" value="${esc(v)}" data-key="${key}" data-kind="num" data-orig="${esc(typeof v)}"></label>`;
    if (kind === "color") return `<label class="field"><span>${label}</span><input type="color" value="${colourToHex(v)}" data-key="${key}" data-kind="color" data-raw="${esc(v)}"></label>`;
    if (kind === "time") return `<label class="field"><span>${label}</span><input type="time" value="${esc(v)}" data-key="${key}" data-kind="text"></label>`;
    return `<label class="field"><span>${label}</span><input value="${esc(v)}" data-key="${key}" data-kind="text" data-orig="${esc(typeof v)}"></label>`;
  };
  const extra = Object.keys(cfg).filter((k) => !known.has(k) && typeof cfg[k] !== "object");

  view.innerHTML = `
    <p><a href="#players" class="muted small">← Players</a></p>
    <div class="player-head"><h1 style="margin:0">${esc(name)}</h1>
      <span class="chip ${dev.online ? "ok" : ""}">${dev.online ? "online" : "offline"}</span></div>
    <div class="grid" style="margin-top:14px">
      <div class="card">
        <h3>Right now</h3>
        ${live.error ? `<p class="muted small">Live status unavailable: ${esc(live.error)}</p>` : ""}
        <dl class="kv">
          <dt>Battery</dt><dd class="battery">${st.batteryLevel != null ? `${esc(st.batteryLevel)}%` : "—"} ${st.charging ? "⚡" : ""}</dd>
          <dt>Playing</dt><dd>${esc(ev.playbackStatus || st.playingStatus || "—")}</dd>
          <dt>Card</dt><dd>${esc(ev.cardId || st.activeCard || "—")}</dd>
          <dt>Chapter</dt><dd>${esc(ev.chapterTitle || "—")}</dd>
          <dt>Volume</dt><dd>${esc(ev.volume ?? st.volume ?? "—")}</dd>
          <dt>Firmware</dt><dd>${esc(st.fwVersion || dev.releaseChannelVersion || "—")}</dd>
          <dt>Free space</dt><dd>${st.freeDisk ? fmtBytes(st.freeDisk * 1024) : "—"}</dd>
        </dl>
        <div class="row" style="margin-top:10px">
          <button class="btn" data-cmd="card/pause">Pause</button>
          <button class="btn" data-cmd="card/resume">Resume</button>
          <button class="btn" data-cmd="card/stop">Stop</button>
          <button class="btn" id="refresh-live">Refresh</button>
        </div>
      </div>
      <div class="card">
        <h3>Quick controls</h3>
        <label class="field"><span>Volume <b id="vol-out">${esc(ev.volume ?? st.userVolume ?? 8)}</b></span>
          <input type="range" min="0" max="16" value="${esc(ev.volume ?? st.userVolume ?? 8)}" id="vol"></label>
        <label class="field" style="margin-top:10px"><span>Sleep timer</span>
          <select id="sleep"><option value="">Set sleep timer…</option><option value="0">Off</option>
            <option value="300">5 min</option><option value="900">15 min</option><option value="1800">30 min</option>
            <option value="2700">45 min</option><option value="3600">1 hour</option></select></label>
        <label class="field" style="margin-top:10px"><span>Nightlight colour now</span>
          <div class="row"><input type="color" id="amb" value="#ff8c32"><button class="btn" id="amb-set">Set</button></div></label>
        <label class="field" style="margin-top:10px"><span>Play a card</span>
          <div class="row"><input id="play-uri" placeholder="card ID, e.g. aBc12"><button class="btn" id="play">Play</button></div></label>
      </div>
    </div>
    <h2>Settings</h2>
    <div class="card">
      <label class="field" style="max-width:320px;margin-bottom:12px"><span>Player name</span><input id="pname" value="${esc(name)}"></label>
      <div class="form" id="cfg">${CONFIG_FIELDS.map(field).join("")}</div>
      ${extra.length ? `<details style="margin-top:14px"><summary class="muted">Other settings (${extra.length})</summary>
        <div class="form" style="margin-top:10px">${extra.map((k) => field([k, k, typeof cfg[k] === "boolean" ? "bool" : "text"])).join("")}</div></details>` : ""}
      <div class="row" style="margin-top:14px"><button class="btn primary" id="save-cfg">Save settings</button>
        <span class="muted small">Volume runs 0–16 on the player.</span></div>
    </div>`;

  const cmd = (command, payload, btn) => busy(btn, async () => {
    const res = await api(`/api/devices/${encodeURIComponent(id)}/command`, { method: "POST", body: { command, payload } });
    if (res.error) throw new Error(res.error);
    toast("Sent to player");
  });
  view.querySelectorAll("[data-cmd]").forEach((b) => b.addEventListener("click", () => cmd(b.dataset.cmd, {}, b)));
  $("#refresh-live").addEventListener("click", () => renderPlayer(id));
  const vol = $("#vol");
  vol.addEventListener("input", () => ($("#vol-out").textContent = vol.value));
  // the MQTT API takes 0-100; the player shows 0-16
  vol.addEventListener("change", () => cmd("volume/set", { volume: Math.round((vol.value / 16) * 100) }));
  $("#sleep").addEventListener("change", (e) => e.target.value !== "" && cmd("sleep-timer/set", { seconds: +e.target.value }));
  $("#amb-set").addEventListener("click", (e) => {
    const h = $("#amb").value;
    cmd("ambients/set", { r: parseInt(h.slice(1, 3), 16), g: parseInt(h.slice(3, 5), 16), b: parseInt(h.slice(5, 7), 16) }, e.target);
  });
  $("#play").addEventListener("click", (e) => {
    const v = $("#play-uri").value.trim();
    if (v) cmd("card/start", { uri: v.startsWith("https://") ? v : `https://yoto.io/${v}` }, e.target);
  });
  view.querySelectorAll('input[type=range][data-key]').forEach((r) => r.addEventListener("input", () => {
    const o = view.querySelector(`[data-out="${r.dataset.key}"]`); if (o) o.textContent = r.value;
  }));
  $("#save-cfg").addEventListener("click", (e) => busy(e.target, async () => {
    const changes = {};
    view.querySelectorAll("[data-key]").forEach((el) => {
      const k = el.dataset.key, orig = cfg[k];
      let v;
      if (el.dataset.kind === "bool") v = typeof orig === "boolean" ? el.checked : (typeof orig === "number" ? +el.checked : String(el.checked));
      else if (el.dataset.kind === "color") {
        const raw = el.dataset.raw || "";
        v = raw.startsWith("#") || raw === "" ? el.value : el.value.slice(1);
        if (colourToHex(raw).toLowerCase() === el.value.toLowerCase()) v = raw;
      } else v = typeof orig === "number" ? +el.value : el.value;
      if (String(v) !== String(orig)) changes[k] = v;
    });
    const newName = $("#pname").value.trim();
    if (!Object.keys(changes).length && newName === name) { toast("Nothing changed"); return; }
    await api(`/api/devices/${encodeURIComponent(id)}/config`, { method: "PATCH", body: { name: newName !== name ? newName : null, config: changes } });
    toast("Settings saved");
  }));
}

// ------------------------------------------------------------------ library

async function loadIcons() {
  if (iconUrls.size) return;
  const [pub, mine] = await Promise.all([api("/api/icons/public").catch(() => []), api("/api/icons/mine").catch(() => [])]);
  for (const i of [...pub, ...mine]) if (i.mediaId && typeof i.url === "string") iconUrls.set(i.mediaId, i.url);
}
const iconSrc = (ref) => { const id = (ref || "").replace("yoto:#", ""); return iconUrls.get(id) || ""; };

async function renderLibrary(cardId) {
  if (!STATUS.auth.connected) { view.innerHTML = connectPrompt(); return; }
  if (cardId) return renderCard(cardId);
  const [cards, groups] = await Promise.all([api("/api/cards"), api("/api/groups").catch(() => [])]);
  cards.sort((a, b) => (a.title || "").localeCompare(b.title || "", undefined, { numeric: true }));
  view.innerHTML = `
    <div class="row spread"><h1>Library</h1>
      <div class="row"><input id="lib-filter" placeholder="Filter cards"><button class="btn primary" id="new-card">New playlist</button></div></div>
    <div class="grid" id="lib-grid">${cards.map((c) => `
      <div class="card click" data-id="${esc(c.cardId)}" data-title="${esc((c.title || "").toLowerCase())}">
        ${c.metadata?.cover?.imageL ? `<img class="cover" loading="lazy" src="${esc(c.metadata.cover.imageL)}" alt="">` : `<div class="cover"></div>`}
        <h3>${esc(c.title || "Untitled")}</h3>
        <div class="row small muted">${c.metadata?.media?.duration ? fmtDur(c.metadata.media.duration) : ""}
          ${c.managed_by ? `<span class="chip accent">podcast</span>` : ""}
          ${c.metadata?.media?.hasStreams ? `<span class="chip">streaming</span>` : ""}</div>
      </div>`).join("") || `<div class="card empty">No Make Your Own cards yet.</div>`}</div>
    <h2>Library groups</h2>
    <div class="grid">${groups.map((g) => `
      <div class="card"><div class="row spread"><h3>${esc(g.name)}</h3>
        <button class="icon" data-delgroup="${esc(g.id)}" title="Delete group">✕</button></div>
        <div class="muted small">${(g.items || []).length} cards</div>
        <button class="btn" style="margin-top:8px" data-editgroup="${esc(g.id)}">Edit</button></div>`).join("")}
      <div class="card"><h3>New group</h3><p class="muted small">Groups organise cards in the Yoto app's library.</p>
        <button class="btn" data-editgroup="new">Create group</button></div>
    </div>`;
  view.querySelectorAll("[data-id]").forEach((el) => el.addEventListener("click", () => (location.hash = `library/${encodeURIComponent(el.dataset.id)}`)));
  $("#lib-filter").addEventListener("input", (e) => {
    const q = e.target.value.toLowerCase();
    view.querySelectorAll("#lib-grid [data-title]").forEach((el) => (el.style.display = el.dataset.title.includes(q) ? "" : "none"));
  });
  $("#new-card").addEventListener("click", () => (location.hash = "library/new"));
  view.querySelectorAll("[data-delgroup]").forEach((b) => b.addEventListener("click", () => {
    if (!confirmModal("Delete this group? The cards stay in your library.", async () => {
      await api(`/api/groups/${encodeURIComponent(b.dataset.delgroup)}`, { method: "DELETE" }); renderLibrary();
    })) return;
  }));
  view.querySelectorAll("[data-editgroup]").forEach((b) => b.addEventListener("click", () => {
    const g = groups.find((x) => x.id === b.dataset.editgroup) || { name: "", items: [] };
    const member = new Set((g.items || []).map((i) => i.contentId));
    modal(`<h3>${g.id ? "Edit group" : "New group"}</h3>
      <label class="field"><span>Name</span><input id="g-name" value="${esc(g.name)}" maxlength="100"></label>
      <div style="max-height:50vh;overflow:auto">${cards.map((c) => `<label class="row" style="padding:3px 0">
        <input type="checkbox" value="${esc(c.cardId)}" ${member.has(c.cardId) ? "checked" : ""}> ${esc(c.title)}</label>`).join("")}</div>
      <div class="row"><button class="btn primary" value="save" id="g-save">Save</button><button class="btn" value="cancel">Cancel</button></div>`,
    (root, close) => {
      $("#g-save", root).addEventListener("click", (e) => {
        e.preventDefault();
        busy(e.target, async () => {
          const ids = [...root.querySelectorAll("input[type=checkbox]:checked")].map((i) => i.value);
          await api(`/api/groups/${encodeURIComponent(g.id || "new")}`, { method: "PUT", body: { name: $("#g-name", root).value, card_ids: ids, image_id: g.imageId || "" } });
          close(); toast("Group saved"); renderLibrary();
        });
      });
    });
  }));
}

function confirmModal(text, action) {
  modal(`<h3>Are you sure?</h3><p>${esc(text)}</p>
    <div class="row"><button class="btn danger" id="c-yes">Yes</button><button class="btn" value="cancel">Cancel</button></div>`,
  (root, close) => $("#c-yes", root).addEventListener("click", (e) => { e.preventDefault(); busy(e.target, async () => { await action(); close(); }); }));
  return true;
}

async function renderCard(cardId) {
  await loadIcons().catch(() => {});
  const isNew = cardId === "new";
  const card = isNew ? { title: "New playlist", content: { chapters: [] }, metadata: {} } : await api(`/api/cards/${encodeURIComponent(cardId)}`);
  card.content = card.content || { chapters: [] };
  card.content.chapters = card.content.chapters || [];
  card.metadata = card.metadata || {};
  const managed = !isNew && (await api("/api/podcasts")).some((p) => p.volumes.some((v) => v.card_id === cardId));
  let chapters = card.content.chapters;

  const draw = () => {
    view.innerHTML = `
      <p><a href="#library" class="muted small">← Library</a></p>
      ${managed ? `<div class="card" style="margin-bottom:12px">This card is kept up to date from a podcast. Edits here are overwritten at the next sync; change the podcast instead.</div>` : ""}
      <div class="row spread"><input id="c-title" value="${esc(card.title)}" style="font-size:20px;font-weight:700;flex:1;min-width:200px" maxlength="140">
        <div class="row">${isNew ? "" : `<button class="btn danger" id="c-del">Delete card</button>`}<button class="btn primary" id="c-save">Save to Yoto</button></div></div>
      <div class="row muted small" style="margin:8px 0 14px">${chapters.length} chapters · ${fmtDur(chapters.reduce((s, c) => s + (+c.duration || (c.tracks || []).reduce((a, t) => a + (+t.duration || 0), 0)), 0))}
        ${isNew ? "" : `· card ID <code>${esc(cardId)}</code>`}</div>
      <label class="field" style="margin-bottom:14px"><span>Description</span><textarea id="c-desc" rows="2">${esc(card.metadata.description || "")}</textarea></label>
      <div class="chapters">${chapters.map((ch, i) => `
        <div class="chapter" data-i="${i}">
          <span class="muted small">${i + 1}</span>
          <button class="icon" data-icon="${i}" title="Change icon" style="padding:0">${iconSrc(ch.display?.icon16x16) ? `<img src="${esc(iconSrc(ch.display.icon16x16))}" alt="">` : `<span class="iconimg" style="display:inline-block"></span>`}</button>
          <input value="${esc(ch.title)}" data-title="${i}">
          <span class="actions row" style="gap:2px">
            <span class="muted small">${fmtDur(ch.duration || (ch.tracks || []).reduce((a, t) => a + (+t.duration || 0), 0))}</span>
            <button class="icon" data-up="${i}" title="Move up">↑</button><button class="icon" data-down="${i}" title="Move down">↓</button>
            <button class="icon" data-rm="${i}" title="Remove">✕</button></span>
        </div>`).join("") || `<div class="empty card">No chapters yet. Add audio below.</div>`}</div>
      <h2>Add audio</h2>
      <div class="grid">
        <div class="card"><h3>Upload a file</h3><p class="muted small">Yoto transcodes and hosts it. Up to 100 MB and 1 hour per track.</p>
          <input type="file" id="up-file" accept="audio/*" multiple><button class="btn" id="up-go" style="margin-top:8px">Upload</button></div>
        <div class="card"><h3>Stream from a URL</h3><p class="muted small">The player fetches it at play time. Works on players only, not in the Yoto app.</p>
          <input id="st-url" placeholder="https://…/audio.mp3" style="width:100%"><input id="st-title" placeholder="Title" style="width:100%;margin-top:6px">
          <button class="btn" id="st-go" style="margin-top:8px">Add stream</button></div>
      </div>`;
    bind();
  };

  const sync = () => view.querySelectorAll("[data-title]").forEach((el) => {
    const ch = chapters[+el.dataset.title]; ch.title = el.value; (ch.tracks || []).forEach((t) => (t.title = el.value));
  });
  const addChapter = (track) => {
    sync();
    const icon = chapters[chapters.length - 1]?.display?.icon16x16;
    const ch = { key: "", title: track.title, tracks: [{ key: "01", ...track }], duration: track.duration || 0, fileSize: track.fileSize || 0 };
    if (icon) { ch.display = { icon16x16: icon }; ch.tracks[0].display = { icon16x16: icon }; }
    chapters.push(ch);
  };
  const bind = () => {
    view.querySelectorAll("[data-up]").forEach((b) => b.addEventListener("click", () => { sync(); const i = +b.dataset.up; if (i > 0) [chapters[i - 1], chapters[i]] = [chapters[i], chapters[i - 1]]; draw(); }));
    view.querySelectorAll("[data-down]").forEach((b) => b.addEventListener("click", () => { sync(); const i = +b.dataset.down; if (i < chapters.length - 1) [chapters[i + 1], chapters[i]] = [chapters[i], chapters[i + 1]]; draw(); }));
    view.querySelectorAll("[data-rm]").forEach((b) => b.addEventListener("click", () => { sync(); chapters.splice(+b.dataset.rm, 1); draw(); }));
    view.querySelectorAll("[data-icon]").forEach((b) => b.addEventListener("click", () => pickIcon((ref) => {
      sync(); const ch = chapters[+b.dataset.icon];
      ch.display = { ...(ch.display || {}), icon16x16: ref };
      (ch.tracks || []).forEach((t) => (t.display = { ...(t.display || {}), icon16x16: ref }));
      draw();
    })));
    $("#up-go").addEventListener("click", (e) => busy(e.target, async () => {
      const files = [...$("#up-file").files];
      if (!files.length) throw new Error("Choose a file first");
      for (const f of files) {
        toast(`Uploading ${f.name}…`);
        const fd = new FormData(); fd.append("file", f);
        addChapter(await api("/api/upload/audio", { method: "POST", body: fd }));
      }
      draw(); toast("Uploaded. Save to Yoto to keep it.");
    }));
    $("#st-go").addEventListener("click", () => {
      const url = $("#st-url").value.trim();
      if (!/^https?:\/\//.test(url)) { toast("Enter a full URL", true); return; }
      const fmt = (url.split("?")[0].split(".").pop() || "mp3").toLowerCase();
      addChapter({ title: $("#st-title").value.trim() || url.split("/").pop(), trackUrl: url, type: "stream", format: fmt === "m4a" ? "aac" : fmt, duration: 0, fileSize: 0 });
      draw();
    });
    $("#c-save").addEventListener("click", (e) => busy(e.target, async () => {
      sync();
      chapters.forEach((ch, i) => {
        const key = String(i + 1).padStart(2, "0");
        ch.key = key; ch.overlayLabel = String(i + 1);
        (ch.tracks || []).forEach((t, j) => { t.key = String(j + 1).padStart(2, "0"); t.overlayLabel = String(i + 1); });
      });
      card.title = $("#c-title").value.trim() || "Untitled";
      card.metadata.description = $("#c-desc").value;
      card.content.chapters = chapters;
      const saved = await api(`/api/cards/${encodeURIComponent(isNew ? "new" : cardId)}`, { method: "PUT", body: card });
      toast("Saved to Yoto");
      if (isNew && saved.cardId) location.hash = `library/${encodeURIComponent(saved.cardId)}`;
    }));
    const del = $("#c-del");
    if (del) del.addEventListener("click", () => confirmModal(`Delete "${card.title}" from your Yoto library? Physical cards linked to it stop working.`, async () => {
      await api(`/api/cards/${encodeURIComponent(cardId)}`, { method: "DELETE" }); location.hash = "library";
    }));
  };
  draw();
}

function pickIcon(onPick) {
  modal(`<h3>Choose an icon</h3>
    <div class="row"><input id="ic-q" placeholder="Search Yoto icons (e.g. bird, moon)" style="flex:1"><label class="btn">Upload your own<input type="file" id="ic-up" accept="image/*" hidden></label></div>
    <div class="icons-grid" id="ic-grid"><span class="spinner"></span></div>
    <div class="row"><button class="btn" value="cancel">Close</button></div>`,
  (root, close) => {
    const load = async (q) => {
      const icons = q === "__mine" ? await api("/api/icons/mine") : await api(`/api/icons/public?q=${encodeURIComponent(q || "")}`);
      $("#ic-grid", root).innerHTML = icons.filter((i) => typeof i.url === "string").map((i) => {
        iconUrls.set(i.mediaId, i.url);
        return `<button type="button" data-ref="yoto:#${esc(i.mediaId)}" title="${esc(i.title || "")}"><img src="${esc(i.url)}" alt=""></button>`;
      }).join("") || `<span class="muted small">No icons found.</span>`;
      root.querySelectorAll("[data-ref]").forEach((b) => b.addEventListener("click", () => { onPick(b.dataset.ref); close(); }));
    };
    let t;
    $("#ic-q", root).addEventListener("input", (e) => { clearTimeout(t); t = setTimeout(() => load(e.target.value), 250); });
    $("#ic-up", root).addEventListener("change", async (e) => {
      const fd = new FormData(); fd.append("file", e.target.files[0]);
      try { const ic = await api("/api/icons", { method: "POST", body: fd }); if (typeof ic.url === "string") iconUrls.set(ic.mediaId, ic.url); onPick(`yoto:#${ic.mediaId}`); close(); }
      catch (err) { toast(err.message, true); }
    });
    load("");
  });
}

// ------------------------------------------------------------------ podcasts

async function renderPodcasts(pid) {
  if (pid) return renderPodcast(+pid);
  const pods = await api("/api/podcasts");
  view.innerHTML = `
    <div class="row spread"><h1>Podcasts</h1><button class="btn primary" id="add-pod">Add podcast</button></div>
    <p class="muted">Every episode the feed has ever listed, split into Yoto playlists oldest-first. New episodes are picked up every few hours.</p>
    <div class="grid">${pods.map((p) => `
      <div class="card click" data-id="${p.id}">
        ${p.image_url ? `<img class="cover" loading="lazy" src="${esc(p.image_url)}" alt="">` : `<div class="cover"></div>`}
        <h3>${esc(p.title || p.feed_url)}</h3>
        <div class="row small muted">${p.counts.visible || 0} episodes · ${p.volumes.length} cards
          ${p.mode === "cache" ? `<span class="chip">${p.counts.cached || 0}/${p.counts.visible || 0} saved</span>` : `<span class="chip">streaming</span>`}
          ${p.last_error ? `<span class="chip bad" title="${esc(p.last_error)}">error</span>` : ""}
          ${p.enabled ? "" : `<span class="chip warn">paused</span>`}</div>
      </div>`).join("") || `<div class="card empty">No podcasts yet.</div>`}</div>`;
  view.querySelectorAll("[data-id]").forEach((el) => el.addEventListener("click", () => (location.hash = `podcasts/${el.dataset.id}`)));
  $("#add-pod").addEventListener("click", addPodcastModal);
}

function addPodcastModal() {
  modal(`<h3>Add a podcast</h3>
    <div class="row"><input id="pq" placeholder="Search by name, or paste an RSS feed URL" style="flex:1"><button class="btn" id="pq-go">Find</button></div>
    <div id="presults"></div>
    <div class="row"><button class="btn" value="cancel">Close</button></div>`,
  (root, close) => {
    const go = (e) => {
      e?.preventDefault();
      const q = $("#pq", root).value.trim();
      if (!q) return;
      if (/^https?:\/\//.test(q)) return previewFeed(q);
      busy($("#pq-go", root), async () => {
        const res = await api(`/api/podcasts/search?q=${encodeURIComponent(q)}`);
        $("#presults", root).innerHTML = res.map((r, i) => `
          <div class="row" style="padding:6px 0;border-bottom:1px solid var(--line)">
            <img class="cover sm" src="${esc(r.image)}" alt="">
            <div style="flex:1;min-width:0"><b>${esc(r.title)}</b><div class="muted small">${esc(r.author)} · ${esc(r.genre || "")} · ${r.episodes ?? "?"} episodes</div></div>
            <button class="btn" data-pick="${i}">Choose</button></div>`).join("") || `<p class="muted">Nothing found.</p>`;
        root.querySelectorAll("[data-pick]").forEach((b) => b.addEventListener("click", (ev) => { ev.preventDefault(); previewFeed(res[+b.dataset.pick].feed_url); }));
      });
    };
    $("#pq-go", root).addEventListener("click", go);
    $("#pq", root).addEventListener("keydown", (e) => e.key === "Enter" && go(e));

    const previewFeed = (url) => busy(null, async () => {
      $("#presults", root).innerHTML = `<div class="empty"><span class="spinner"></span> Reading the feed…</div>`;
      const pv = await api("/api/podcasts/preview", { method: "POST", body: { feed_url: url } });
      $("#presults", root).innerHTML = `
        <div class="row" style="margin:8px 0"><img class="cover sm" src="${esc(pv.image_url)}" alt="">
          <div><b>${esc(pv.title)}</b><div class="muted small">${esc(pv.author)}</div>
          <div class="small">${pv.episodes} episodes · ${fmtDate(pv.first)} to ${fmtDate(pv.last)} · ${pv.hours} hours · about ${fmtBytes(pv.bytes)}</div></div></div>
        <div class="form">
          <label class="field"><span>Audio</span><select id="a-mode">
            <option value="cache">Save a copy (reliable, ${fmtBytes(pv.bytes)})</option><option value="stream">Stream from the publisher</option></select></label>
          <label class="field"><span>Split into cards</span><select id="a-split">
            ${pv.seasons.length ? `<option value="season" selected>One card per season (${pv.seasons.length})</option>` : ""}
            <option value="count">By number of episodes</option><option value="rules">Custom sections (title rules)</option></select></label>
          <label class="field" id="a-vol-wrap" ${pv.seasons.length ? "hidden" : ""}><span>Episodes per card</span><input id="a-vol" type="number" min="1" max="100" value="${pv.episodes <= 100 ? Math.max(pv.episodes, 1) : 50}"></label>
          <label class="field"><span>"Latest" card (newest first)</span><select id="a-latest">
            <option value="0">No</option><option value="10">Newest 10</option><option value="20">Newest 20</option></select></label>
          <label class="field"><span>Library group</span><select id="a-group"><option value="1">Group the cards</option><option value="0">No group</option></select></label>
        </div>
        ${pv.seasons.length ? `<div id="a-seasons" class="row" style="margin:6px 0">${pv.seasons.map((x) => `
          <div class="row small" style="gap:6px;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:4px 8px">
            ${x.art_url ? `<img class="cover sm" style="width:32px;height:32px" src="${esc(x.art_url)}" alt="">` : ""}<b>${esc(x.label)}</b><span class="muted">${x.episodes}</span></div>`).join("")}</div>` : ""}
        <label class="field" id="a-rules-wrap" hidden><span>Section rules</span>
          <textarea id="a-rules" rows="4" placeholder="^Jesse Tree => Jesse Tree {year}&#10;* => Main {school_year}"></textarea>
          <span class="muted small">One rule per line: <code>title pattern =&gt; card name</code>. The first match wins; <code>*</code> matches everything. Names can use <code>{year}</code> and <code>{school_year}</code> (Aug–Jul, e.g. 2025–26).</span> <span class="muted small">Tip: use "Add without sending", then preview the cards on the podcast page.</span></label>
        <p class="muted small">Each card becomes a playlist in your Yoto library. Link each one to a blank Make Your Own card in the Yoto app.</p>
        <div class="row"><button class="btn primary" id="a-add">Add and send to Yoto</button><button class="btn" id="a-add-only">Add without sending</button></div>`;
      const add = (push, btn) => busy(btn, async () => {
        const res = await api("/api/podcasts", { method: "POST", body: {
          feed_url: url, mode: $("#a-mode", root).value, volume_size: +$("#a-vol", root).value,
          latest_size: +$("#a-latest", root).value, use_group: $("#a-group", root).value === "1", push,
          split_mode: $("#a-split", root).value, split_rules: $("#a-rules", root).value,
        } });
        close(); toast(push ? `Added; ${res.sync?.volumes ?? 0} playlists sent to Yoto` : "Added");
        location.hash = `podcasts/${res.id}`;
      });
      $("#a-split", root).addEventListener("change", (e) => {
        $("#a-vol-wrap", root).hidden = e.target.value !== "count";
        $("#a-rules-wrap", root).hidden = e.target.value !== "rules";
        const ss = $("#a-seasons", root); if (ss) ss.hidden = e.target.value !== "season";
      });
      $("#a-add", root).addEventListener("click", (e) => { e.preventDefault(); if (!STATUS.auth.connected) { toast("Connect your Yoto account first", true); return; } add(true, e.target); });
      $("#a-add-only", root).addEventListener("click", (e) => { e.preventDefault(); add(false, e.target); });
    });
  });
}

async function renderPodcast(pid) {
  const p = await api(`/api/podcasts/${pid}`);
  const visible = p.episodes.filter((e) => !e.hidden);
  const bytes = p.counts.bytes || 0;
  view.innerHTML = `
    <p><a href="#podcasts" class="muted small">← Podcasts</a></p>
    <div class="row" style="align-items:flex-start;gap:16px">
      ${p.image_url ? `<img class="cover" src="${esc(p.image_url)}" alt="" style="width:120px;margin:0">` : ""}
      <div style="flex:1;min-width:240px">
        <h1 style="margin:0 0 4px">${esc(p.title)}</h1>
        <div class="muted small">${esc(p.author)} · <a href="${esc(p.feed_url)}" class="muted" target="_blank" rel="noopener">feed</a></div>
        <div class="row small" style="margin-top:8px">
          <span class="chip">${visible.length} episodes</span><span class="chip">${p.volumes.length} cards</span>
          ${p.mode === "cache" ? `<span class="chip">${p.counts.cached || 0} saved (${fmtBytes(bytes)})</span>` : `<span class="chip">streaming</span>`}
          ${p.counts.failed ? `<span class="chip bad">${p.counts.failed} downloads failed</span>` : ""}
          <span class="chip">feed checked ${fmtTime(p.last_fetched)}</span><span class="chip">sent ${fmtTime(p.last_synced)}</span></div>
        ${p.last_error ? `<p class="small" style="color:var(--bad)">${esc(p.last_error)}</p>` : ""}
        <div class="row" style="margin-top:10px">
          <button class="btn primary" id="p-sync">Send to Yoto</button>
          <button class="btn" id="p-refresh">Check feed now</button>
          <button class="btn" id="p-force">Rebuild all cards</button>
          <button class="btn danger" id="p-del">Remove</button></div>
      </div></div>
    <h2>Settings</h2>
    <div class="card"><div class="form">
      <label class="field"><span>Title on cards</span><input id="s-title" value="${esc(p.title)}"></label>
      <label class="field"><span>Audio</span><select id="s-mode"><option value="cache" ${p.mode === "cache" ? "selected" : ""}>Save a copy</option><option value="stream" ${p.mode === "stream" ? "selected" : ""}>Stream from publisher</option></select></label>
      <label class="field"><span>Split into cards</span><select id="s-split"><option value="count" ${p.split_mode === "season" ? "" : "selected"}>By number of episodes</option><option value="season" ${p.split_mode === "season" ? "selected" : ""}>One card per season</option><option value="rules" ${p.split_mode === "rules" ? "selected" : ""}>Custom sections (title rules)</option></select></label>
      <label class="field"><span>Episodes per card</span><input id="s-vol" type="number" min="1" max="100" value="${p.volume_size}"></label>
      <label class="field"><span>"Latest" card size (0 = off)</span><input id="s-latest" type="number" min="0" max="100" value="${p.latest_size}"></label>
      <label class="field"><span>Library group</span><select id="s-group"><option value="1" ${p.use_group ? "selected" : ""}>Yes</option><option value="0" ${p.use_group ? "" : "selected"}>No</option></select></label>
      <label class="field"><span>Auto-update</span><select id="s-enabled"><option value="1" ${p.enabled ? "selected" : ""}>On</option><option value="0" ${p.enabled ? "" : "selected"}>Paused</option></select></label>
    </div>
    <label class="field" id="s-rules-wrap" style="margin-top:12px" ${p.split_mode === "rules" ? "" : "hidden"}><span>Section rules</span>
      <textarea id="s-rules" rows="5" style="font-family:ui-monospace,Menlo,monospace">${esc(p.split_rules_text || "")}</textarea>
      <span class="muted small">One rule per line: <code>title pattern =&gt; card name</code>. The first match wins; <code>*</code> matches everything. Names can use <code>{year}</code> and <code>{school_year}</code> (Aug–Jul, e.g. 2025–26).</span></label>
    <div id="s-preview" style="margin-top:10px"></div>
    <div class="row" style="margin-top:12px"><button class="btn" id="s-save">Save settings</button><button class="btn" id="s-prev">Preview cards</button>
      <span class="muted small">Changing how cards are split re-cuts them, so linked physical cards may need relinking.</span></div></div>
    <h2>Cards</h2>
    <div class="grid">${p.volumes.map((v) => `
      <div class="card click" data-card="${esc(v.card_id)}"><h3>${esc(v.title)}</h3><div class="muted small">card ${esc(v.card_id)} · sent ${fmtTime(v.synced_at)}</div></div>`).join("") || `<div class="card empty">Not sent to Yoto yet.</div>`}</div>
    <h2>Episodes</h2>
    <div class="card table-wrap"><table>
      <thead><tr><th>#</th><th>Date</th><th>Title</th><th>Length</th><th>Audio</th><th></th></tr></thead>
      <tbody>${p.episodes.map((e) => `
        <tr class="${e.hidden ? "hidden-ep" : ""}">
          <td>${e.seq ?? ""}</td><td class="small" style="white-space:nowrap">${fmtDate(e.pub_date)}</td>
          <td>${esc(e.title)}</td><td class="small">${fmtDur(e.duration)}</td>
          <td class="small">${e.cache_state === "done" ? `<span class="chip ok">saved</span>` : e.cache_state === "error" ? `<span class="chip bad" title="${esc(e.cache_error)}">failed</span>` : p.mode === "cache" ? `<span class="chip">pending</span>` : `<span class="chip">stream</span>`}
            <a href="${esc(e.url)}" target="_blank" rel="noopener" class="muted" title="Play">▶</a></td>
          <td style="white-space:nowrap"><button class="icon" data-hide="${e.id}" data-h="${e.hidden ? 0 : 1}">${e.hidden ? "Show" : "Hide"}</button>
            ${e.cache_state === "error" ? `<button class="icon" data-recache="${e.id}">Retry</button>` : ""}</td>
        </tr>`).join("")}</tbody></table></div>`;

  const needAuth = () => { if (!STATUS.auth.connected) { toast("Connect your Yoto account first", true); return true; } return false; };
  $("#p-sync").addEventListener("click", (e) => !needAuth() && busy(e.target, async () => {
    const r = await api(`/api/podcasts/${pid}/sync`, { method: "POST" });
    toast(`${r.created} new, ${r.updated} updated, ${r.unchanged} unchanged`); renderPodcast(pid);
  }));
  $("#p-force").addEventListener("click", (e) => !needAuth() && busy(e.target, async () => {
    const r = await api(`/api/podcasts/${pid}/sync?force=true`, { method: "POST" });
    toast(`${r.volumes} cards rebuilt`); renderPodcast(pid);
  }));
  $("#p-refresh").addEventListener("click", (e) => busy(e.target, async () => {
    const r = await api(`/api/podcasts/${pid}/refresh`, { method: "POST" });
    toast(`${r.added} new episodes`); renderPodcast(pid);
  }));
  $("#p-del").addEventListener("click", () => modal(`<h3>Remove ${esc(p.title)}?</h3>
      <p>This stops updating the podcast and deletes the saved audio.</p>
      <label class="row"><input type="checkbox" id="d-cards"> Also delete its ${p.volumes.length} cards from the Yoto library</label>
      <div class="row"><button class="btn danger" id="d-go">Remove</button><button class="btn" value="cancel">Cancel</button></div>`,
  (root, close) => $("#d-go", root).addEventListener("click", (e) => { e.preventDefault(); busy(e.target, async () => {
    await api(`/api/podcasts/${pid}?delete_cards=${$("#d-cards", root).checked}`, { method: "DELETE" }); close(); location.hash = "podcasts";
  }); })));
  $("#s-save").addEventListener("click", (e) => busy(e.target, async () => {
    await api(`/api/podcasts/${pid}`, { method: "PATCH", body: {
      title: $("#s-title").value.trim(), mode: $("#s-mode").value, volume_size: +$("#s-vol").value,
      split_mode: $("#s-split").value, split_rules: $("#s-rules").value,
      latest_size: +$("#s-latest").value, use_group: +$("#s-group").value, enabled: +$("#s-enabled").value,
    } });
    toast("Saved. Send to Yoto to update the cards."); renderPodcast(pid);
  }));
  $("#s-split").addEventListener("change", (e) => ($("#s-rules-wrap").hidden = e.target.value !== "rules"));
  $("#s-prev").addEventListener("click", (e) => busy(e.target, async () => {
    const res = await api(`/api/podcasts/${pid}/split-preview`, { method: "POST", body: {
      split_mode: $("#s-split").value, split_rules: $("#s-rules").value, volume_size: +$("#s-vol").value } });
    $("#s-preview").innerHTML = `<div class="table-wrap"><table><thead><tr><th></th><th>Card</th><th>Episodes</th><th>First → last</th></tr></thead><tbody>${res.map((v) => `
      <tr><td>${v.art_url ? `<img class="cover sm" style="width:36px;height:36px" src="${esc(v.art_url)}" alt="">` : ""}</td>
        <td><b>${esc(v.title)}</b></td><td>${v.episodes}</td><td class="small muted">${esc(v.first)} → ${esc(v.last)}</td></tr>`).join("")}</tbody></table></div>
      <p class="muted small">Preview only. Save settings, then Send to Yoto to apply.</p>`;
  }));
  view.querySelectorAll("[data-card]").forEach((el) => el.addEventListener("click", () => (location.hash = `library/${encodeURIComponent(el.dataset.card)}`)));
  view.querySelectorAll("[data-hide]").forEach((b) => b.addEventListener("click", () => busy(b, async () => {
    await api(`/api/episodes/${b.dataset.hide}`, { method: "PATCH", body: { hidden: b.dataset.h === "1" } }); renderPodcast(pid);
  })));
  view.querySelectorAll("[data-recache]").forEach((b) => b.addEventListener("click", () => busy(b, async () => {
    await api(`/api/episodes/${b.dataset.recache}/recache`, { method: "POST" }); toast("Queued");
  })));
}

// ------------------------------------------------------------------ account

async function renderAccount() {
  STATUS = await api("/api/status");
  const a = STATUS.auth, c = STATUS.cache;
  const used = c.used_bytes, free = c.free_bytes;
  view.innerHTML = `
    <h1>Account</h1>
    <div class="grid">
      <div class="card"><h3>Yoto account</h3>
        ${a.connected ? `<p><span class="chip ok">connected</span></p>
          <p class="muted small">Token renews automatically (current one valid until ${fmtTime(a.expires_at)}).</p>
          <div class="row"><a class="btn" href="/auth/login">Sign in again</a><button class="btn danger" id="logout">Disconnect</button></div>`
        : `<p><span class="chip bad">not connected</span></p><a class="btn primary" href="/auth/login">Sign in with Yoto</a>`}
        ${STATUS.client_configured ? "" : `<p style="color:var(--bad)">YOTO_CLIENT_ID is not set on the server.</p>`}
      </div>
      <div class="card"><h3>Saved podcast audio</h3>
        <div class="stat">${fmtBytes(used)}</div><div class="muted small">${fmtBytes(free)} free on the volume</div>
        <div class="bar" style="margin-top:8px"><i style="width:${Math.min(100, (used / Math.max(1, used + free)) * 100).toFixed(1)}%"></i></div>
        <p class="small muted">${c.downloading.length ? `Downloading: ${c.downloading.map(esc).join(", ")}` : "Nothing downloading."}</p>
        ${c.last_error ? `<p class="small" style="color:var(--warn)">Last failure: ${esc(c.last_error)}</p>` : ""}
      </div>
      <div class="card"><h3>Player audio address</h3>
        <p class="small">Podcast cards point players at <code>${esc(STATUS.public_base)}/m/…</code>. Players must be able to reach that address on the network they're using.</p>
      </div>
    </div>
    <h2>Activity</h2>
    <div class="card log">${STATUS.events.map((e) => `<div class="${esc(e.level)}">${esc(fmtTime(e.ts))} · ${esc(e.msg)}</div>`).join("") || `<span class="muted">Nothing yet.</span>`}</div>`;
  const lo = $("#logout");
  if (lo) lo.addEventListener("click", (e) => busy(e.target, async () => { await api("/api/auth/logout", { method: "POST" }); location.reload(); }));
}

boot();
