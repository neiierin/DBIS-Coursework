"use strict";

// ---------- Утиліти ----------
const view = document.getElementById("view");
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n) => Number(n).toLocaleString("uk-UA");
let meta = { seasons: [], search_enabled: false };

// Шлях запиту через шари архітектури — показується внизу сторінки
const FLOWS = {
  collections: ["GET /api/collections", "CollectionController.filter", "CollectionFacade",
    "CollectionInformationService.filter", "MongoCollectionRepository.find_by_filter", "MongoDB (mongos → шарди)"],
  collection: ["GET /api/collections/{id}", "CollectionController.get", "CollectionFacade.get_collection",
    "Collection/Brand/Designer/GarmentInformationService", "Mongo*Repository", "MongoDB (mongos → шарди)"],
  designers: ["GET /api/designers", "DesignerController.list", "DesignerFacade",
    "DesignerInformationService.get_all", "MongoDesignerRepository.get_all", "MongoDB (mongos)"],
  designer: ["GET /api/designers/{id}", "DesignerController.get", "DesignerFacade.get_designer",
    "DesignerInformationService + CollaborationService", "MongoDesigner/CollectionRepository", "MongoDB (mongos → шарди)"],
  brands: ["GET /api/brands", "BrandController.list", "BrandFacade",
    "BrandInformationService.get_all", "MongoBrandRepository.get_all", "MongoDB (mongos)"],
  brand: ["GET /api/brands/{id}", "BrandController.get", "BrandFacade.get_brand",
    "BrandInformationService + CollaborationService + CollectionInformationService", "Mongo*Repository", "MongoDB (mongos → шарди)"],
  search: ["GET /api/search", "SearchController.search", "SearchFacade",
    "FullTextSearchService", "ElasticsearchSearchRepository", "Elasticsearch"],
  analytics: ["GET /api/analytics/materials", "AnalyticsController", "AnalyticsFacade",
    "ShardMapReduceService (reduce)", "MongoShardQueryRepository (map)", "shard1rs · shard2rs · shard3rs"],
};

function showFlow(name, ms) {
  const steps = FLOWS[name];
  const footer = document.getElementById("flow");
  footer.hidden = !steps;
  if (!steps) return;
  document.getElementById("flow-steps").innerHTML = steps.map((s) => `<li><code>${esc(s)}</code></li>`).join("");
  document.getElementById("flow-time").textContent = ms == null ? "" : `відповідь за ${ms.toFixed(0)} мс`;
}

async function api(path) {
  const started = performance.now();
  const response = await fetch(path);
  const body = response.status === 204 ? null : await response.json();
  if (!response.ok) throw new Error(body?.detail ? JSON.stringify(body.detail) : response.statusText);
  return { data: body, ms: performance.now() - started };
}

const loading = () => { view.innerHTML = `<p class="loading">Завантаження…</p>`; };
const fail = (error) => { view.innerHTML = `<div class="error">Помилка: ${esc(error.message)}</div>`; };

function pager(page, size, count, onChange) {
  const wrap = document.createElement("div");
  wrap.className = "pager";
  wrap.innerHTML = `<button class="secondary" ${page === 0 ? "disabled" : ""}>← Назад</button>
    <span>Сторінка ${page + 1}</span>
    <button class="secondary" ${count < size ? "disabled" : ""}>Далі →</button>`;
  const [prev, next] = wrap.querySelectorAll("button");
  prev.onclick = () => onChange(page - 1);
  next.onclick = () => onChange(page + 1);
  return wrap;
}

function table(headers, rows) {
  if (!rows.length) return `<p class="muted">Нічого не знайдено.</p>`;
  const head = headers.map((h) => `<th class="${h.num ? "num" : ""}">${esc(h.label)}</th>`).join("");
  return `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
}

const collectionLink = (c) => `<a href="#/collections/${c.id}">${esc(c.title)}</a>`;
const designerLink = (d) => `<a href="#/designers/${d.id}">${esc(d.name)}</a>`;
const brandLink = (b) => `<a href="#/brands/${b.id}">${esc(b.name)}</a>`;

function collectionsTable(items) {
  return table(
    [{ label: "Назва" }, { label: "Сезон" }, { label: "Рік", num: true }, { label: "Дизайнерів", num: true }],
    items.map((c) => `<tr><td>${collectionLink(c)}</td><td>${esc(c.season)}</td>
      <td class="num">${c.year}</td><td class="num">${c.designer_ids.length}</td></tr>`));
}

// ---------- Колекції ----------
async function collectionsPage(params) {
  const state = {
    season: params.get("season") || "", year: params.get("year") || "",
    style: params.get("style") || "", page: Number(params.get("page") || 0),
  };
  const size = 20;
  view.innerHTML = `
    <h1>Колекції</h1>
    <p class="subtitle">Фільтр за сезоном, роком і стилем бренду. Дані — з MongoDB через усі шари застосунку.</p>
    <form class="filters" id="filters">
      <label>Сезон<select name="season"><option value="">усі</option>
        ${meta.seasons.map((s) => `<option ${s === state.season ? "selected" : ""}>${esc(s)}</option>`).join("")}
      </select></label>
      <label>Рік<input name="year" type="number" min="1900" max="2100" value="${esc(state.year)}" placeholder="напр. 2024"></label>
      <label>Стиль бренду<input name="style" value="${esc(state.style)}" placeholder="напр. етно"></label>
      <button type="submit">Показати</button>
    </form>
    <div id="list"><p class="loading">Завантаження…</p></div>`;
  document.getElementById("filters").onsubmit = (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    const query = new URLSearchParams([...form].filter(([, v]) => v));
    location.hash = `#/collections?${query}`;
  };
  const query = new URLSearchParams({ page: state.page, size });
  for (const key of ["season", "year", "style"]) if (state[key]) query.set(key, state[key]);
  try {
    const { data, ms } = await api(`/api/collections?${query}`);
    const list = document.getElementById("list");
    list.innerHTML = collectionsTable(data);
    list.appendChild(pager(state.page, size, data.length, (page) => {
      params.set("page", page);
      location.hash = `#/collections?${params}`;
    }));
    showFlow("collections", ms);
  } catch (error) { fail(error); }
}

async function collectionPage(id) {
  loading();
  try {
    const { data, ms } = await api(`/api/collections/${id}`);
    const c = data.collection;
    view.innerHTML = `
      <p><a href="#/collections">← Усі колекції</a></p>
      <h1>${esc(c.title)}</h1>
      <p class="subtitle">${esc(c.season)} ${c.year} · ${brandLink(data.brand)}</p>
      <div class="card detail"><dl>
        <dt>Бренд</dt><dd>${brandLink(data.brand)} <span class="muted">(${esc(data.brand.style_category)})</span></dd>
        <dt>Дизайнери</dt><dd>${data.designers.map(designerLink).join(", ") || "—"}</dd>
        <dt>Концепція</dt><dd class="text">${esc(c.concept_description)}</dd>
        <dt>Прес-реліз</dt><dd class="text">${esc(c.press_release)}</dd>
        <dt>Відео</dt><dd><a href="${esc(c.video_url)}" target="_blank" rel="noopener">${esc(c.video_url)}</a></dd>
      </dl></div>
      <h2>Моделі одягу (${data.garments.length})</h2>
      ${table([{ label: "Назва" }, { label: "Тип" }, { label: "Матеріал" }],
        data.garments.map((g) => `<tr><td>${esc(g.name)}</td><td>${esc(g.type)}</td><td>${esc(g.material)}</td></tr>`))}`;
    showFlow("collection", ms);
  } catch (error) { fail(error); }
}

// ---------- Дизайнери ----------
async function designersPage(params) {
  const page = Number(params.get("page") || 0);
  const size = 20;
  loading();
  try {
    const { data, ms } = await api(`/api/designers?page=${page}&size=${size}`);
    view.innerHTML = `<h1>Дизайнери</h1><p class="subtitle">Відсортовано за ім'ям.</p>
      ${table([{ label: "Ім'я" }, { label: "Стиль" }, { label: "Біографія" }],
        data.map((d) => `<tr><td>${designerLink(d)}</td><td>${esc(d.style)}</td><td class="clip">${esc(d.biography)}</td></tr>`))}`;
    view.appendChild(pager(page, size, data.length, (p) => { location.hash = `#/designers?page=${p}`; }));
    showFlow("designers", ms);
  } catch (error) { fail(error); }
}

async function designerPage(id) {
  loading();
  try {
    const { data, ms } = await api(`/api/designers/${id}`);
    const d = data.designer;
    view.innerHTML = `
      <p><a href="#/designers">← Усі дизайнери</a></p>
      <h1>${esc(d.name)}</h1><p class="subtitle">Стиль: ${esc(d.style)}</p>
      <div class="card text">${esc(d.biography)}</div>
      <h2>Колекції (${data.collections.length})</h2>${collectionsTable(data.collections)}
      <h2>Колаборації</h2>
      <p class="muted">${data.collaborations.length ? data.collaborations.map((c) => esc(c.partner_designer.name)).join(", ")
        : "Колаборації рахуватиме Neo4j — він ще не підключений."}</p>`;
    showFlow("designer", ms);
  } catch (error) { fail(error); }
}

// ---------- Бренди ----------
async function brandsPage(params) {
  const page = Number(params.get("page") || 0);
  const size = 20;
  loading();
  try {
    const { data, ms } = await api(`/api/brands?page=${page}&size=${size}`);
    view.innerHTML = `<h1>Бренди</h1><p class="subtitle">Відсортовано за назвою.</p>
      ${table([{ label: "Назва" }, { label: "Стиль" }],
        data.map((b) => `<tr><td>${brandLink(b)}</td><td>${esc(b.style_category)}</td></tr>`))}`;
    view.appendChild(pager(page, size, data.length, (p) => { location.hash = `#/brands?page=${p}`; }));
    showFlow("brands", ms);
  } catch (error) { fail(error); }
}

async function brandPage(id) {
  loading();
  try {
    const { data, ms } = await api(`/api/brands/${id}`);
    view.innerHTML = `
      <p><a href="#/brands">← Усі бренди</a></p>
      <h1>${esc(data.brand.name)}</h1><p class="subtitle">Стиль: ${esc(data.brand.style_category)}</p>
      <div class="card detail"><dl>
        <dt>Головний дизайнер</dt><dd>${designerLink(data.head_designer)} <span class="muted">(${esc(data.head_designer.style)})</span></dd>
      </dl></div>
      <h2>Колекції бренду (${data.collections.length})</h2>${collectionsTable(data.collections)}`;
    showFlow("brand", ms);
  } catch (error) { fail(error); }
}

// ---------- Пошук (Elasticsearch) ----------
async function searchPage(params) {
  const q = params.get("q") || "";
  const types = params.getAll("type");
  const checked = (t) => (!types.length || types.includes(t) ? "checked" : "");
  view.innerHTML = `
    <h1>Повнотекстовий пошук</h1>
    <p class="subtitle">Elasticsearch шукає в назвах, концепціях і прес-релізах колекцій та в біографіях дизайнерів; допускає помилки й інші форми слова.</p>
    <form class="filters" id="search-form">
      <label style="flex:1">Запит<input name="q" value="${esc(q)}" placeholder="напр. вишивка, морське узбережжя, Central Saint Martins" autofocus></label>
      <label><span><input type="checkbox" name="type" value="collection" ${checked("collection")}> колекції</span></label>
      <label><span><input type="checkbox" name="type" value="designer" ${checked("designer")}> дизайнери</span></label>
      <button type="submit">Шукати</button>
    </form>
    <div id="results"></div>`;
  document.getElementById("search-form").onsubmit = (event) => {
    event.preventDefault();
    location.hash = `#/search?${new URLSearchParams([...new FormData(event.target)])}`;
  };
  if (!meta.search_enabled) {
    document.getElementById("results").innerHTML = `<div class="error">Elasticsearch не підключено.</div>`;
    return;
  }
  if (!q) { showFlow(null); return; }
  const query = new URLSearchParams({ q, size: 20 });
  types.forEach((t) => query.append("type", t));
  try {
    const { data, ms } = await api(`/api/search?${query}`);
    // highlight приходить з Elasticsearch уже екранованим (encoder: html), тому вставляється як HTML
    document.getElementById("results").innerHTML = `<p class="muted">Знайдено: ${fmt(data.total)}</p>
      <ul class="results">${data.hits.map((h) => `<li>
        <span class="score">релевантність ${h.score.toFixed(2)}</span>
        <span class="tag ${h.entity_type}">${h.entity_type === "collection" ? "колекція" : "дизайнер"}</span>
        <a href="#/${h.entity_type}s/${h.entity_id}">${esc(h.title)}</a>
        <p>${h.highlight}</p></li>`).join("")}</ul>`;
    showFlow("search", ms);
  } catch (error) { fail(error); }
}

// ---------- Шарди і map-reduce ----------
async function analyticsPage() {
  view.innerHTML = `
    <h1>Шарди і map-reduce</h1>
    <p class="subtitle">Запит «кількість моделей одягу за матеріалом»: map виконується на кожному шарді напряму і паралельно,
      reduce — у застосунку. Результат звіряється з агрегацією через mongos.</p>
    <p><button id="run">Виконати map-reduce</button></p>
    <div id="mr"></div>
    <h2>Розподіл документів між шардами</h2>
    <div id="dist"><p class="loading">Завантаження…</p></div>`;
  document.getElementById("run").onclick = runMapReduce;
  runMapReduce();
  try {
    const { data } = await api("/api/analytics/distribution");
    const names = ["designers", "brands", "collections", "garments"];
    document.getElementById("dist").innerHTML = table(
      [{ label: "Шард" }, { label: "Адреса" }, ...names.map((n) => ({ label: n, num: true }))],
      data.map((s, i) => `<tr><td><span class="legend"><span><i class="s${i}"></i>${esc(s.shard)}</span></span></td>
        <td class="muted">${esc(s.host)}</td>${names.map((n) => `<td class="num">${fmt(s.counts[n])}</td>`).join("")}</tr>`))
      + `<p class="muted">designers і brands не шардуються, тому лежать лише на первинному шарді бази.</p>`;
  } catch (error) {
    document.getElementById("dist").innerHTML = `<div class="error">${esc(error.message)}</div>`;
  }
}

async function runMapReduce() {
  const target = document.getElementById("mr");
  target.innerHTML = `<p class="loading">Виконується…</p>`;
  try {
    const { data, ms } = await api("/api/analytics/materials");
    const shards = data.shards.map((s) => s.shard);
    const max = Math.max(1, ...data.rows.map((r) => r.total));
    target.innerHTML = `
      <div class="grid">
        <div class="stat"><b>${fmt(data.total_documents)}</b><span>документів оброблено</span></div>
        <div class="stat"><b>${shards.length}</b><span>шардів опитано паралельно</span></div>
        <div class="stat"><b>${data.map_ms} мс</b><span>map на всіх шардах (паралельно)</span></div>
        <div class="stat"><b>${data.reduce_ms} мс</b><span>reduce у застосунку</span></div>
        <div class="stat"><b>${data.router_ms} мс</b><span>та сама агрегація через mongos</span></div>
        <div class="stat ${data.router_check_ok ? "ok" : "bad"}"><b>${data.router_check_ok ? "збігається" : "розбіжність"}</b>
          <span>перевірка з mongos</span></div>
      </div>
      <h2>Map: результат кожного шарду</h2>
      ${table([{ label: "Шард" }, { label: "Адреса" }, { label: "Документів", num: true }, { label: "Груп (матеріал × тип)", num: true }, { label: "Час, мс", num: true }],
        data.shards.map((s, i) => `<tr><td><span class="legend"><span><i class="s${i}"></i>${esc(s.shard)}</span></span></td>
          <td class="muted">${esc(s.host)}</td><td class="num">${fmt(s.documents)}</td><td class="num">${s.groups}</td>
          <td class="num">${s.elapsed_ms}</td></tr>`))}
      <h2>Reduce: підсумок за матеріалами</h2>
      <div class="legend">${shards.map((s, i) => `<span><i class="s${i}"></i>${esc(s)}</span>`).join("")}</div>
      ${table([{ label: "Матеріал" }, { label: "Усього", num: true }, { label: "Внесок шардів" },
        ...shards.map((s) => ({ label: s, num: true })), { label: "Найчастіший тип" }],
        data.rows.map((r) => `<tr><td>${esc(r.material)}</td><td class="num"><b>${fmt(r.total)}</b></td>
          <td><div class="bar" style="width:${Math.max(8, (r.total / max) * 100)}%">${shards.map((s, i) =>
            `<i class="s${i}" style="width:${((r.by_shard[s] || 0) / r.total) * 100}%"></i>`).join("")}</div></td>
          ${shards.map((s) => `<td class="num">${fmt(r.by_shard[s] || 0)}</td>`).join("")}
          <td>${esc(r.top_type)} <span class="muted">(${fmt(r.top_type_count)})</span></td></tr>`))}`;
    showFlow("analytics", ms);
  } catch (error) {
    target.innerHTML = `<div class="error">${esc(error.message)}</div>`;
  }
}

// ---------- Маршрутизація ----------
async function route() {
  const [path, queryString] = (location.hash.slice(1) || "/collections").split("?");
  const params = new URLSearchParams(queryString || "");
  const [, section, id] = path.split("/");
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.section === section));
  showFlow(null);
  if (section === "collections") return id ? collectionPage(id) : collectionsPage(params);
  if (section === "designers") return id ? designerPage(id) : designersPage(params);
  if (section === "brands") return id ? brandPage(id) : brandsPage(params);
  if (section === "search") return searchPage(params);
  if (section === "analytics") return analyticsPage();
  location.hash = "#/collections";
}

window.addEventListener("hashchange", route);
api("/api/meta").then(({ data }) => { meta = data; }).catch(() => {}).finally(route);
