"use strict";

// ---------------------------------------------------------------------------------------------
// Hilfsfunktionen
// ---------------------------------------------------------------------------------------------
const $app = document.getElementById("app");
const $title = document.getElementById("page-title");
const $actions = document.getElementById("top-actions");
const $back = document.getElementById("back");
const $toast = document.getElementById("toast");

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const ICONS = {
  plus: '<path d="M12 5v14M5 12h14" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/>',
  gear: '<circle cx="12" cy="12" r="3.2" fill="none" stroke="currentColor" stroke-width="2"/><path d="M12 2.8v2.4M12 18.8v2.4M4.2 7.5l2.1 1.2M17.7 15.3l2.1 1.2M4.2 16.5l2.1-1.2M17.7 8.7l2.1-1.2" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16v4z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/>',
  star: '<path d="M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1 5.8L12 16.8 6.8 19.6l1-5.8-4.3-4.1 5.9-.8z" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linejoin="round"/>',
  starFull: '<path d="M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1 5.8L12 16.8 6.8 19.6l1-5.8-4.3-4.1 5.9-.8z" fill="#e0a526" stroke="#e0a526" stroke-width="1.9" stroke-linejoin="round"/>',
  tags: '<path d="M3 12V4h8l9 9-8 8-9-9z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/><circle cx="7.5" cy="8" r="1.5" fill="currentColor"/>',
};
const icon = (name) => `<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">${ICONS[name]}</svg>`;

function toast(msg, ms = 2600) {
  $toast.textContent = msg;
  $toast.hidden = false;
  clearTimeout(toast.t);
  toast.t = setTimeout(() => ($toast.hidden = true), ms);
}

class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
    credentials: "same-origin",
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && path !== "/api/login") {
    sessionStorage.setItem("afterLogin", location.hash || "#/");
    location.hash = "#/login";
    throw new ApiError(401, data.detail || "Bitte anmelden.");
  }
  if (!res.ok) throw new ApiError(res.status, data.detail || `Fehler ${res.status}`);
  return data;
}

function setHeader(title, { back = false, actions = "" } = {}) {
  $title.textContent = title;
  document.title = title === "Rezepte" ? "Rezepte" : `${title} · Rezepte`;
  $back.hidden = !back;
  $actions.innerHTML = actions;
}
$back.addEventListener("click", () => (history.length > 1 ? history.back() : (location.hash = "#/")));

let pollTimer = null;
function poll(fn, ms = 3000) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(fn, ms);
}

function lines(text) {
  return text.split("\n").map((l) => l.trim()).filter(Boolean);
}

function categoryChecks(categories, selected) {
  if (!categories.length) return '<p class="muted">Noch keine Kategorien. <a href="#/kategorien">Kategorien anlegen</a></p>';
  return `<div class="checks">${categories.map((c) => `
    <label><input type="checkbox" name="cat" value="${c.id}" ${selected.has(c.id) ? "checked" : ""}><span>${esc(c.name)}</span></label>`).join("")}
  </div>`;
}
const checkedCategoryIds = (root) => [...root.querySelectorAll('input[name=cat]:checked')].map((i) => Number(i.value));

// ---------------------------------------------------------------------------------------------
// Ansichten
// ---------------------------------------------------------------------------------------------
const state = { q: "", category: "all" };

async function viewList() {
  setHeader("Rezepte", {
    actions: `<a class="icon-btn" href="#/kategorien" aria-label="Kategorien">${icon("tags")}</a>
              <a class="icon-btn" href="#/einstellungen" aria-label="Einstellungen">${icon("gear")}</a>
              <a class="icon-btn primary" href="#/neu" aria-label="Rezept hinzufügen">${icon("plus")}</a>`,
  });
  $app.innerHTML = `
    <div class="search"><input type="search" id="q" placeholder="Rezept oder Zutat suchen" value="${esc(state.q)}" autocomplete="off"></div>
    <div class="chips" id="chips" role="toolbar" aria-label="Kategorien"></div>
    <div id="results"><p class="muted center"><span class="spinner"></span></p></div>`;

  const categories = await api("/api/categories");
  const chip = (key, label, count) =>
    `<button class="chip" data-key="${key}" aria-pressed="${state.category === key}">${esc(label)}${count != null ? `<span class="count">${count}</span>` : ""}</button>`;
  const renderChips = () => {
    document.getElementById("chips").innerHTML =
      chip("all", "Alle") + chip("fav", "★ Favoriten") + categories.map((c) => chip(String(c.id), c.name, c.count)).join("");
  };
  renderChips();
  document.getElementById("chips").addEventListener("click", (e) => {
    const b = e.target.closest(".chip");
    if (!b) return;
    state.category = b.dataset.key;
    renderChips();
    load();
  });
  let debounce;
  document.getElementById("q").addEventListener("input", (e) => {
    state.q = e.target.value;
    clearTimeout(debounce);
    debounce = setTimeout(load, 250);
  });

  async function load() {
    const params = new URLSearchParams();
    if (state.q.trim()) params.set("q", state.q.trim());
    if (state.category === "fav") params.set("favorites", "true");
    else if (state.category !== "all") params.set("category", state.category);
    const recipes = await api(`/api/recipes?${params}`);
    const $r = document.getElementById("results");
    if (!$r) return;
    if (!recipes.length) {
      const filtered = state.q || state.category !== "all";
      $r.innerHTML = filtered
        ? `<div class="empty"><h2>Nichts gefunden</h2><p>Probier einen anderen Suchbegriff oder eine andere Kategorie.</p></div>`
        : `<div class="empty"><h2>Noch keine Rezepte</h2><p>Füge einen Instagram-Link oder eine Rezept-Webseite hinzu.</p>
             <p><a class="btn primary" href="#/neu">Erstes Rezept hinzufügen</a></p></div>`;
      return;
    }
    $r.innerHTML = `<div class="grid">${recipes.map(tile).join("")}</div>`;
    if (recipes.some((r) => r.status === "pending")) poll(() => location.hash.startsWith("#/") && route.current === "list" && load());
  }
  await load();
}

function tile(r) {
  const img = r.has_image
    ? `<img src="/api/recipes/${r.id}/image?v=${r.updated}" alt="" loading="lazy">`
    : `<div class="placeholder">${esc((r.title || "?").trim().charAt(0).toUpperCase() || "?")}</div>`;
  const badge = r.status === "pending" ? `<span class="badge"><span class="spinner"></span> wird gelesen</span>`
    : r.status === "error" ? `<span class="badge error">Bitte prüfen</span>` : "";
  const meta = [r.total_time, r.source_name].filter(Boolean).join(" · ");
  return `<a class="tile" href="#/rezept/${r.id}">
    <div class="thumb">${img}${badge}${r.favorite ? '<span class="fav-mark">⭐</span>' : ""}</div>
    <div class="body"><h3>${esc(r.title || "Wird ausgelesen …")}</h3>${meta ? `<div class="meta">${esc(meta)}</div>` : ""}</div>
  </a>`;
}

async function viewRecipe(id) {
  setHeader("", { back: true });
  const r = await api(`/api/recipes/${id}`);
  setHeader(r.title || "Rezept", {
    back: true,
    actions: `<button class="icon-btn" id="fav" aria-label="${r.favorite ? "Aus Favoriten entfernen" : "Zu Favoriten"}">${icon(r.favorite ? "starFull" : "star")}</button>
              <a class="icon-btn" href="#/rezept/${r.id}/bearbeiten" aria-label="Bearbeiten">${icon("edit")}</a>`,
  });
  document.getElementById("fav").addEventListener("click", async () => {
    await api(`/api/recipes/${r.id}`, { method: "PUT", body: { favorite: !r.favorite } });
    viewRecipe(id);
  });

  if (r.status === "pending") {
    $app.innerHTML = `${r.has_image ? `<div class="hero"><img src="/api/recipes/${r.id}/image?v=${r.updated}" alt=""></div>` : ""}
      <div class="card center"><p><span class="spinner"></span></p><p><b>Das Rezept wird ausgelesen …</b></p>
      <p class="muted">Das dauert meist 10 bis 30 Sekunden. Du kannst die App solange schliessen.</p>
      ${r.source_url ? `<p><a href="${esc(r.source_url)}" target="_blank" rel="noopener">Original öffnen</a></p>` : ""}</div>`;
    poll(() => route.current === "recipe" && route.id === String(id) && viewRecipe(id), 2500);
    return;
  }

  const ingredients = r.ingredients.map((line, i) =>
    line.startsWith("# ")
      ? `<li class="group">${esc(line.slice(2))}</li>`
      : `<li class="item"><label><input type="checkbox" data-i="${i}"><span>${esc(line)}</span></label></li>`).join("");
  const steps = r.steps.map((s) => `<li>${esc(s)}</li>`).join("");
  const facts = [
    r.servings && `<span class="fact">🍽 <b>${esc(r.servings)}</b></span>`,
    r.total_time && `<span class="fact">⏱ <b>${esc(r.total_time)}</b></span>`,
  ].filter(Boolean).join("");
  const source = r.source_url
    ? `<a href="${esc(r.source_url)}" target="_blank" rel="noopener">${esc(r.source_name || "Original")}</a>`
    : esc(r.source_name);

  $app.innerHTML = `
    ${r.has_image ? `<div class="hero"><img src="/api/recipes/${r.id}/image?v=${r.updated}" alt=""></div>` : ""}
    <h2 class="recipe-title">${esc(r.title)}</h2>
    ${source ? `<div class="source">von ${source}</div>` : ""}
    ${r.categories.length ? `<div class="facts">${r.categories.map((c) => `<span class="tag">${esc(c.name)}</span>`).join("")}</div>` : ""}
    ${r.status === "error" ? `
      <div class="banner error">
        <p style="margin-top:0"><b>Das hat nicht ganz geklappt.</b> ${esc(r.error || "")}</p>
        <label class="field"><span>Bildunterschrift oder Rezepttext einfügen</span>
          <textarea id="paste" placeholder="Auf Instagram den Beitrag öffnen, Text der Bildunterschrift kopieren und hier einfügen"></textarea></label>
        <div class="btn-row" style="margin-bottom:0">
          <button class="btn primary" id="retry-text">Text auslesen</button>
          ${r.source_url ? `<button class="btn" id="retry">Link nochmals versuchen</button>` : ""}
        </div>
      </div>` : ""}
    ${r.description ? `<p>${esc(r.description)}</p>` : ""}
    ${facts ? `<div class="facts">${facts}</div>` : ""}
    ${r.ingredients.length ? `<h3 class="section-title">Zutaten</h3><ul class="ingredients">${ingredients}</ul>` : ""}
    ${r.steps.length ? `<h3 class="section-title">Zubereitung</h3>
      <label class="toggle" id="wake-wrap" hidden><input type="checkbox" id="wake"> Bildschirm beim Kochen anlassen</label>
      <ol class="steps">${steps}</ol>` : ""}
    ${r.notes ? `<h3 class="section-title">Notizen</h3><p class="notes">${esc(r.notes)}</p>` : ""}
    ${r.raw_text ? `<details><summary>Originaltext</summary><pre>${esc(r.raw_text)}</pre></details>` : ""}
    <div class="btn-row">
      ${r.source_url || r.raw_text ? `<button class="btn" id="reimport">Erneut auslesen</button>` : ""}
      <button class="btn danger" id="delete">Löschen</button>
    </div>`;

  // Abgehakte Zutaten und Schritte merken (pro Rezept, nur auf diesem Gerät)
  const key = `progress-${r.id}`;
  const saved = JSON.parse(localStorage.getItem(key) || '{"i":[],"s":[]}');
  $app.querySelectorAll(".ingredients input").forEach((cb) => {
    cb.checked = saved.i.includes(Number(cb.dataset.i));
    cb.addEventListener("change", () => {
      saved.i = [...$app.querySelectorAll(".ingredients input:checked")].map((x) => Number(x.dataset.i));
      localStorage.setItem(key, JSON.stringify(saved));
    });
  });
  $app.querySelectorAll(".steps li").forEach((li, idx) => {
    li.classList.toggle("done", saved.s.includes(idx));
    li.addEventListener("click", () => {
      li.classList.toggle("done");
      saved.s = [...$app.querySelectorAll(".steps li")].flatMap((x, j) => (x.classList.contains("done") ? [j] : []));
      localStorage.setItem(key, JSON.stringify(saved));
    });
  });

  // Bildschirm anlassen (Wake Lock, iOS ab 16.4)
  if ("wakeLock" in navigator && document.getElementById("wake")) {
    document.getElementById("wake-wrap").hidden = false;
    document.getElementById("wake").addEventListener("change", async (e) => {
      try {
        if (e.target.checked) window.wakeLockSentinel = await navigator.wakeLock.request("screen");
        else await window.wakeLockSentinel?.release();
      } catch { e.target.checked = false; toast("Bildschirm anlassen ist hier nicht möglich."); }
    });
  }

  const reimport = async (text = "") => {
    await api(`/api/recipes/${r.id}/reimport`, { method: "POST", body: { text } });
    localStorage.removeItem(key);
    viewRecipe(id);
  };
  document.getElementById("reimport")?.addEventListener("click", () => {
    if (confirm("Rezept neu auslesen? Deine Änderungen an Zutaten und Schritten werden dabei überschrieben.")) reimport();
  });
  document.getElementById("retry")?.addEventListener("click", () => reimport());
  document.getElementById("retry-text")?.addEventListener("click", () => {
    const text = document.getElementById("paste").value.trim();
    if (!text) return toast("Bitte zuerst Text einfügen.");
    reimport(text);
  });
  document.getElementById("delete").addEventListener("click", async () => {
    if (!confirm(`«${r.title}» wirklich löschen?`)) return;
    await api(`/api/recipes/${r.id}`, { method: "DELETE" });
    toast("Rezept gelöscht");
    location.hash = "#/";
  });
}

async function viewNew() {
  setHeader("Rezept hinzufügen", { back: true });
  const categories = await api("/api/categories");
  $app.innerHTML = `
    <div class="segmented" role="tablist">
      <button role="tab" aria-selected="true" data-tab="link">Link</button>
      <button role="tab" aria-selected="false" data-tab="text">Text einfügen</button>
    </div>
    <form id="form" class="card">
      <div data-pane="link">
        <label class="field"><span>Link zum Instagram-Beitrag oder zur Rezeptseite</span>
          <input type="url" name="url" placeholder="https://www.instagram.com/p/…" inputmode="url" autocomplete="off"></label>
        <button type="button" class="btn small" id="paste-btn" hidden>Aus Zwischenablage einfügen</button>
      </div>
      <div data-pane="text" hidden>
        <label class="field"><span>Rezepttext (z. B. kopierte Bildunterschrift)</span>
          <textarea name="text" rows="8" placeholder="Zutaten und Zubereitung hier einfügen"></textarea></label>
        <label class="field"><span>Link zum Original (optional)</span>
          <input type="url" name="url2" placeholder="https://…" inputmode="url" autocomplete="off"></label>
      </div>
      <div class="field" style="margin-top:14px"><span>Kategorien (optional, sonst schlägt Claude welche vor)</span>
        ${categoryChecks(categories, new Set())}</div>
      <div class="btn-row" style="margin-bottom:0"><button class="btn primary" type="submit">Rezept speichern</button></div>
    </form>
    <p class="muted center" style="margin-top:20px">Oder ohne Auslesen: <a href="#/rezept/neu/bearbeiten">Rezept von Hand erfassen</a></p>`;

  let tab = "link";
  $app.querySelector(".segmented").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    tab = b.dataset.tab;
    $app.querySelectorAll("[role=tab]").forEach((t) => t.setAttribute("aria-selected", t === b));
    $app.querySelectorAll("[data-pane]").forEach((p) => (p.hidden = p.dataset.pane !== tab));
  });
  if (navigator.clipboard?.readText) {
    const pb = document.getElementById("paste-btn");
    pb.hidden = false;
    pb.addEventListener("click", async () => {
      try { $app.querySelector("[name=url]").value = (await navigator.clipboard.readText()).trim(); }
      catch { toast("Kein Zugriff auf die Zwischenablage."); }
    });
  }
  document.getElementById("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    const body = tab === "link"
      ? { url: f.url.value.trim() }
      : { text: f.text.value.trim(), url: f.url2.value.trim() };
    body.category_ids = checkedCategoryIds(f);
    if (!body.url && !body.text) return toast(tab === "link" ? "Bitte einen Link einfügen." : "Bitte Text einfügen.");
    const btn = f.querySelector("[type=submit]");
    btn.disabled = true;
    try {
      const res = await api("/api/import", { method: "POST", body });
      location.replace(`#/rezept/${res.id}`);
    } catch (err) {
      toast(err.message);
      btn.disabled = false;
    }
  });
}

async function viewEdit(id) {
  const isNew = id === "neu";
  setHeader(isNew ? "Neues Rezept" : "Bearbeiten", { back: true });
  const [r, categories] = await Promise.all([
    isNew ? Promise.resolve({ title: "", description: "", servings: "", total_time: "", ingredients: [], steps: [], notes: "", source_url: "", categories: [] })
          : api(`/api/recipes/${id}`),
    api("/api/categories"),
  ]);
  $app.innerHTML = `
    <form id="form">
      <label class="field"><span>Titel</span><input type="text" name="title" value="${esc(r.title)}" required></label>
      <label class="field"><span>Beschreibung</span><textarea name="description" rows="2" style="min-height:64px">${esc(r.description)}</textarea></label>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
        <label class="field"><span>Portionen</span><input type="text" name="servings" value="${esc(r.servings)}" placeholder="4 Portionen"></label>
        <label class="field"><span>Zeit</span><input type="text" name="total_time" value="${esc(r.total_time)}" placeholder="30 Min."></label>
      </div>
      <label class="field"><span>Zutaten</span><textarea name="ingredients" rows="8">${esc(r.ingredients.join("\n"))}</textarea>
        <small>Eine Zutat pro Zeile. Zwischentitel mit «# » beginnen, z. B. «# Für die Sauce».</small></label>
      <label class="field"><span>Zubereitung</span><textarea name="steps" rows="10">${esc(r.steps.join("\n"))}</textarea>
        <small>Ein Schritt pro Zeile.</small></label>
      <label class="field"><span>Notizen</span><textarea name="notes" rows="3" style="min-height:80px">${esc(r.notes)}</textarea></label>
      <label class="field"><span>Link zum Original</span><input type="url" name="source_url" value="${esc(r.source_url)}" inputmode="url"></label>
      <div class="field"><span>Kategorien</span>${categoryChecks(categories, new Set(r.categories.map((c) => c.id)))}</div>
      <div class="btn-row"><button class="btn primary" type="submit">Speichern</button>
        <button class="btn" type="button" id="cancel">Abbrechen</button></div>
    </form>`;
  document.getElementById("cancel").addEventListener("click", () => history.back());
  document.getElementById("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    const body = {
      title: f.title.value.trim(),
      description: f.description.value.trim(),
      servings: f.servings.value.trim(),
      total_time: f.total_time.value.trim(),
      ingredients: lines(f.ingredients.value),
      steps: lines(f.steps.value),
      notes: f.notes.value.trim(),
      source_url: f.source_url.value.trim(),
      category_ids: checkedCategoryIds(f),
    };
    const saved = isNew
      ? await api("/api/recipes", { method: "POST", body })
      : await api(`/api/recipes/${id}`, { method: "PUT", body });
    toast("Gespeichert");
    location.replace(`#/rezept/${saved.id}`);
  });
}

async function viewCategories() {
  setHeader("Kategorien", { back: true });
  const categories = await api("/api/categories");
  $app.innerHTML = `
    <form id="add" class="copy-row" style="margin-top:4px">
      <input type="text" name="name" placeholder="Neue Kategorie, z. B. Pasta" maxlength="80" required>
      <button class="btn primary" type="submit">Hinzufügen</button>
    </form>
    <ul class="list">${categories.map((c) => `
      <li data-id="${c.id}"><span class="name">${esc(c.name)} <span class="muted">(${c.count})</span></span>
        <button class="btn small" data-act="rename">Umbenennen</button>
        <button class="btn small danger" data-act="delete">Löschen</button></li>`).join("")}
    </ul>
    <p class="muted">Ein Rezept kann in mehreren Kategorien sein. Beim Löschen einer Kategorie bleiben die Rezepte erhalten.</p>`;
  document.getElementById("add").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/categories", { method: "POST", body: { name: e.target.name.value.trim() } });
      viewCategories();
    } catch (err) { toast(err.message); }
  });
  $app.querySelector(".list").addEventListener("click", async (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    const li = b.closest("li");
    const cat = categories.find((c) => c.id === Number(li.dataset.id));
    try {
      if (b.dataset.act === "rename") {
        const name = prompt("Neuer Name", cat.name);
        if (!name || name.trim() === cat.name) return;
        await api(`/api/categories/${cat.id}`, { method: "PUT", body: { name: name.trim() } });
      } else {
        if (!confirm(`Kategorie «${cat.name}» löschen?`)) return;
        await api(`/api/categories/${cat.id}`, { method: "DELETE" });
      }
      viewCategories();
    } catch (err) { toast(err.message); }
  });
}

async function viewSettings() {
  setHeader("Einstellungen", { back: true });
  const [s, me] = await Promise.all([api("/api/settings"), api("/api/me")]);
  const copyRow = (value, label) => `<div class="copy-row"><code>${esc(value)}</code>
    <button class="btn small" data-copy="${esc(value)}" aria-label="${esc(label)} kopieren">Kopieren</button></div>`;
  $app.innerHTML = `
    ${s.claude_configured ? "" : `<div class="banner error"><b>Claude ist nicht eingerichtet.</b> Ohne <code>ANTHROPIC_API_KEY</code> können nur Webseiten mit eingebauten Rezeptdaten gelesen werden.</div>`}
    <section class="card howto">
      <h2 style="margin-top:0;font-size:1.15rem">Vom iPhone aus Instagram teilen</h2>
      <p>Mit einem Kurzbefehl erscheint «Rezept speichern» im Teilen-Menü von Instagram, Safari und anderen Apps.</p>
      <ol>
        <li>Öffne die App <b>Kurzbefehle</b> und tippe auf <b>+</b>.</li>
        <li>Tippe oben auf den Namen, nenne ihn <b>Rezept speichern</b>. Unter dem Info-Symbol (ⓘ) <b>Im Share-Sheet anzeigen</b> einschalten.</li>
        <li>Oben bei «Empfängt» <b>nur URLs und Text</b> auswählen. Bei «Wenn keine Eingabe» <b>Zwischenablage abrufen</b> wählen.</li>
        <li>Aktion <b>Inhalte von URL abrufen</b> hinzufügen. Als URL eintragen:${copyRow(s.import_url, "Adresse")}</li>
        <li>Auf den Pfeil der Aktion tippen: Methode <b>POST</b>.
          ${s.token ? `Unter <b>Header</b> einen Eintrag hinzufügen: Schlüssel <b>Authorization</b>, Wert:${copyRow("Bearer " + s.token, "Schlüssel")}` : ""}
          Unter <b>Haupttext anfordern</b> «JSON» wählen, ein Feld vom Typ <b>Text</b> mit dem Schlüssel <b>text</b> hinzufügen und als Wert die Variable <b>Kurzbefehleingabe</b> einsetzen.</li>
        <li>Aktion <b>Mitteilung anzeigen</b> mit dem Text «Rezept wird gespeichert» hinzufügen. Fertig.</li>
      </ol>
      <p class="muted">In Instagram: beim Beitrag auf <b>Teilen</b> (Papierflieger), dann <b>Teilen über …</b> und <b>Rezept speichern</b> wählen. Das Rezept erscheint nach etwa 20 Sekunden in der App.</p>
    </section>
    <section class="card" style="margin-top:14px">
      <h2 style="margin-top:0;font-size:1.15rem">Als App auf dem Home-Bildschirm</h2>
      <p style="margin-bottom:0">Öffne diese Seite in Safari, tippe auf <b>Teilen</b> und dann <b>Zum Home-Bildschirm</b>. Die App öffnet sich dann ohne Browserleiste.</p>
    </section>
    <p class="muted">Rezepte werden auf ${esc(s.language)} gespeichert.</p>
    ${me.auth_required ? `<div class="btn-row"><button class="btn" id="logout">Abmelden</button></div>` : ""}`;
  $app.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(b.dataset.copy); toast("Kopiert"); }
    catch { toast("Kopieren nicht möglich. Bitte von Hand markieren."); }
  }));
  document.getElementById("logout")?.addEventListener("click", async () => {
    await api("/api/logout", { method: "POST" });
    location.hash = "#/login";
  });
}

async function viewLogin() {
  setHeader("Anmelden");
  $app.innerHTML = `
    <form id="login" class="card" style="max-width:420px;margin:40px auto 0">
      <p style="margin-top:0">Willkommen in deiner Rezeptsammlung.</p>
      <label class="field"><span>Passwort</span><input type="password" name="password" autocomplete="current-password" required autofocus></label>
      <button class="btn primary" type="submit" style="width:100%">Anmelden</button>
    </form>`;
  document.getElementById("login").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/login", { method: "POST", body: { password: e.target.password.value } });
      const next = sessionStorage.getItem("afterLogin") || "#/";
      sessionStorage.removeItem("afterLogin");
      location.hash = next === "#/login" ? "#/" : next;
    } catch (err) { toast(err.message); }
  });
}

// Geteilte Inhalte (Android-Teilen-Menü oder Link …/teilen?url=…)
async function handleShare() {
  const p = new URLSearchParams(location.search);
  const url = p.get("url") || "";
  const text = [p.get("title"), p.get("text")].filter(Boolean).join("\n");
  history.replaceState(null, "", "/");
  setHeader("Rezept speichern");
  $app.innerHTML = `<p class="muted center"><span class="spinner"></span> Rezept wird übernommen …</p>`;
  try {
    const res = await api("/api/import", { method: "POST", body: { url, text } });
    location.hash = `#/rezept/${res.id}`;
  } catch (err) {
    if (err.status === 401) {
      sessionStorage.setItem("pendingShare", JSON.stringify({ url, text }));
      return;
    }
    toast(err.message);
    location.hash = "#/neu";
  }
}

// ---------------------------------------------------------------------------------------------
// Navigation
// ---------------------------------------------------------------------------------------------
const route = { current: "", id: null };

async function router() {
  clearTimeout(pollTimer);
  const hash = location.hash || "#/";
  const parts = hash.slice(2).split("/").filter(Boolean);
  window.scrollTo(0, 0);
  try {
    if (parts[0] === "login") { route.current = "login"; return await viewLogin(); }
    const pending = sessionStorage.getItem("pendingShare");
    if (pending) {
      sessionStorage.removeItem("pendingShare");
      const res = await api("/api/import", { method: "POST", body: JSON.parse(pending) });
      location.hash = `#/rezept/${res.id}`;
      return;
    }
    if (parts[0] === "rezept" && parts[2] === "bearbeiten") { route.current = "edit"; return await viewEdit(parts[1]); }
    if (parts[0] === "rezept" && parts[1]) { route.current = "recipe"; route.id = parts[1]; return await viewRecipe(parts[1]); }
    if (parts[0] === "neu") { route.current = "new"; return await viewNew(); }
    if (parts[0] === "kategorien") { route.current = "categories"; return await viewCategories(); }
    if (parts[0] === "einstellungen") { route.current = "settings"; return await viewSettings(); }
    route.current = "list";
    return await viewList();
  } catch (err) {
    if (err.status === 401) return;
    if (err.status === 404) { $app.innerHTML = `<div class="empty"><h2>Nicht gefunden</h2><p><a href="#/">Zur Übersicht</a></p></div>`; return; }
    $app.innerHTML = `<div class="empty"><h2>Das hat nicht geklappt</h2><p>${esc(err.message)}</p><p><button class="btn" onclick="router()">Nochmals versuchen</button></p></div>`;
  }
}

window.addEventListener("hashchange", router);
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
if (location.pathname === "/teilen") handleShare(); else router();
