"use strict";

// ---------- Утиліти ----------
const view = document.getElementById("view");
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n, digits = 0) => Number(n).toLocaleString("uk-UA", { maximumFractionDigits: digits });
let meta = { seasons: [], season_labels: {}, search_enabled: false, monitor_enabled: false };
let pageTimer = null;   // таймер оновлення панелі керування; зупиняється при переході

const seasonLabel = (code) => meta.season_labels[code] || code;
const season = (c) => `<span class="tag season">${esc(seasonLabel(c.season))}</span>`;

// Шлях запиту через шари архітектури — показується внизу сторінки
const FLOWS = {
  monitor: ["GET /api/monitor/stats", "MonitorController.stats", "MonitoringFacade",
    "MonitoringService", "MongoStorageStatsRepository + RedisWorkerControlRepository + RedisSearchLogRepository",
    "MongoDB (mongos) + Redis"],
  collections: ["GET /api/collections", "CollectionController.filter", "CollectionFacade",
    "CollectionInformationService.filter", "MongoCollectionRepository.find_by_filter", "MongoDB (mongos → шарди)"],
  collection: ["GET /api/collections/{id}", "CollectionController.get", "CollectionFacade.get_collection",
    "Collection/Brand/Designer/GarmentInformationService", "Mongo*Repository", "MongoDB (mongos → шарди)"],
  garment: ["GET /api/garments/{id}", "RecommendationController.garment", "RecommendationFacade.garment_card",
    "BrandRecommendationService + *InformationService", "MongoGarmentRepository + Neo4jRecommendationRepository",
    "MongoDB + Neo4j"],
  designers: ["GET /api/designers", "DesignerController.list", "DesignerFacade",
    "DesignerInformationService.get_all", "MongoDesignerRepository.get_all + MongoCollectionRepository.find_by_designer_ids", "MongoDB (mongos)"],
  designer: ["GET /api/designers/{id}", "DesignerController.get", "DesignerFacade.get_designer",
    "DesignerInformationService + CollaborationService", "MongoDesigner/CollectionRepository + Neo4jRelationRepository",
    "MongoDB + Neo4j"],
  brands: ["GET /api/brands", "BrandController.list", "BrandFacade",
    "BrandInformationService.get_all", "MongoBrandRepository.get_all", "MongoDB (mongos)"],
  brand: ["GET /api/brands/{id} (+ /recommendations)", "BrandController + RecommendationController",
    "BrandFacade + RecommendationFacade", "CollaborationService + BrandRecommendationService",
    "Mongo*Repository + Neo4jRelation/RecommendationRepository", "MongoDB + Neo4j"],
  search: ["GET /api/search", "SearchController.search", "SearchFacade",
    "SearchCacheService → FullTextSearchService", "RedisCacheRepository → ElasticsearchSearchRepository",
    "Redis → Elasticsearch"],
  cluster: ["GET /api/cluster", "ClusterController.status", "ClusterFacade", "ClusterStatusService",
    "Mongo/Elasticsearch/Redis/Neo4jClusterStatusRepository", "replSetGetStatus · _cat/nodes · Sentinel · RETURN 1"],
  analytics: ["GET /api/analytics/materials", "AnalyticsController", "AnalyticsFacade",
    "ShardMapReduceService (reduce)", "MongoShardQueryRepository (map)", "shard1rs · shard2rs · shard3rs"],
  logs: ["GET /api/logs", "LogController.search", "LogFacade", "LogService (фільтр, пошук)",
    "RedisLogStoreRepository (XREVRANGE / XRANGE)", "Redis Stream logs:stream ← усі процеси"],
};

function showFlow(name, ms) {
  const steps = FLOWS[name];
  const footer = document.getElementById("flow");
  footer.hidden = !steps;
  if (!steps) return;
  document.getElementById("flow-steps").innerHTML = steps.map((s) => `<li><code>${esc(s)}</code></li>`).join("");
  document.getElementById("flow-time").textContent = ms == null ? "" : `відповідь за ${ms.toFixed(0)} мс`;
}

async function api(path, options) {
  const started = performance.now();
  const response = await fetch(path, options);
  const text = response.status === 204 ? "" : await response.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch {
    // nginx віддає HTML (502/504), коли вебвузол перезапускається або вимкнений
    throw new Error(`сервер тимчасово недоступний (HTTP ${response.status}), спробуйте ще раз за кілька секунд`);
  }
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

function table(headers, rows, empty = "Нічого не знайдено.") {
  if (!rows.length) return `<p class="muted">${esc(empty)}</p>`;
  const head = headers.map((h) => `<th class="${h.num ? "num" : ""}">${esc(h.label)}</th>`).join("");
  return `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
}

const collectionLink = (c) => `<a href="#/collections/${c.id}">${esc(c.title)}</a>`;
const designerLink = (d) => `<a href="#/designers/${d.id}">${esc(d.name)}</a>`;
const brandLink = (b) => `<a href="#/brands/${b.id}">${esc(b.name)}</a>`;
const garmentLink = (g) => `<a href="#/garments/${g.id}">${esc(g.name)}</a>`;

function collectionsTable(items) {
  return table(
    [{ label: "" }, { label: "Назва" }, { label: "Сезон" }, { label: "Рік", num: true }, { label: "Дизайнерів", num: true }],
    items.map((c) => `<tr><td class="thumb">${coverSvg(c, "cover-thumb")}</td><td>${collectionLink(c)}</td><td>${season(c)}</td>
      <td class="num">${c.year}</td><td class="num">${c.designer_ids.length}</td></tr>`));
}

function collectionCards(items) {
  if (!items.length) return `<p class="muted">Нічого не знайдено.</p>`;
  return `<div class="cards">${items.map((c) => `
    <a class="item-card" href="#/collections/${c.id}">
      ${coverSvg(c)}
      <div class="item-body"><b>${esc(c.title)}</b>
        <span class="muted">${esc(seasonLabel(c.season))} ${c.year}</span></div>
    </a>`).join("")}</div>`;
}

function designerCards(items) {
  if (!items.length) return `<p class="muted">Нічого не знайдено.</p>`;
  return `<div class="cards people">${items.map(({ designer: d, collections }) => `
    <div class="item-card designer-card">
      <a class="row-head" href="#/designers/${d.id}">${avatarSvg(d, 56)}
        <div class="item-body"><b>${esc(d.name)}</b><span class="tag">${esc(d.style)}</span></div></a>
      <div class="designer-work">
        <span class="muted">${collections.length ? `Колекцій: ${collections.length}` : "Колекцій ще немає"}</span>
        ${collections.slice(0, 3).map((c) => `<a class="work" href="#/collections/${c.id}">
          ${coverSvg(c, "cover-mini")}<span>${esc(c.title)}</span><small>${esc(seasonLabel(c.season))} ${c.year}</small></a>`).join("")}
        ${collections.length > 3 ? `<a class="more" href="#/designers/${d.id}">усі ${collections.length} →</a>` : ""}
      </div>
    </div>`).join("")}</div>`;
}

function brandCards(items) {
  if (!items.length) return `<p class="muted">Нічого не знайдено.</p>`;
  return `<div class="cards people">${items.map((b) => `
    <a class="item-card row" href="#/brands/${b.id}">
      ${brandSvg(b, 56)}
      <div class="item-body"><b>${esc(b.name)}</b><span class="tag">${esc(b.style_category)}</span></div>
    </a>`).join("")}</div>`;
}

function garmentCards(items, empty = "Моделей одягу немає.") {
  if (!items.length) return `<p class="muted">${esc(empty)}</p>`;
  return `<div class="cards garments">${items.map((g) => `
    <a class="item-card" href="#/garments/${g.id}">
      <div class="garment-box">${garmentSvg(g, 84)}</div>
      <div class="item-body"><b>${esc(g.name)}</b><span class="muted">${esc(g.type)} · ${esc(g.material)}</span></div>
    </a>`).join("")}</div>`;
}

function orderSwitch(section, order) {
  const option = (value, label) =>
    `<a class="${order === value ? "active" : ""}" href="#/${section}?order=${value}">${label}</a>`;
  return `<div class="switch">${option("new", "Спершу нові")}${option("name", "За абеткою")}</div>`;
}

function collaborationsTable(items) {
  return table([{ label: "Партнер-дизайнер" }, { label: "Спільна колекція" }, { label: "Рік", num: true }],
    items.map((c) => `<tr><td class="with-art">${avatarSvg({ id: c.partner_id, name: c.partner_name }, 28)}<a href="#/designers/${c.partner_id}">${esc(c.partner_name)}</a></td>
      <td><a href="#/collections/${c.collection_id}">${esc(c.collection_title)}</a></td>
      <td class="num">${c.year}</td></tr>`),
    "Колаборацій не знайдено: дизайнер працював над колекціями сам.");
}

function similarBrandsTable(items) {
  return table([{ label: "Бренд" }, { label: "Стиль" }, { label: "Чому схожий" }],
    items.map((s) => {
      const reasons = [];
      if (s.same_style) reasons.push("та сама стилістика");
      if (s.shared_designers) reasons.push(`спільних дизайнерів: ${s.shared_designers}`);
      return `<tr><td class="with-art">${brandSvg(s.brand, 28)}${brandLink(s.brand)}</td><td>${esc(s.brand.style_category)}</td>
        <td class="muted">${esc(reasons.join(", "))}</td></tr>`;
    }), "Схожих брендів не знайдено.");
}

// ---------- Панель керування ----------
const GENERATOR_STEPS = [0, 10, 25, 50, 100, 250, 500, 1000, 2000, 3000, 4000, 5000];
const READER_STEPS = [0, 5, 10, 20, 50, 100, 200, 300, 500, 1000];

function rateControl(kind, title, unit, steps, hint) {
  return `<div class="card control ${kind}">
    <h3>${esc(title)}</h3>
    <div class="row">
      <span class="value" id="${kind}-value">—<small> ${esc(unit)}</small></span>
      <input type="range" id="${kind}-range" min="0" max="${steps.length - 1}" step="1" value="0"
        aria-label="${esc(title)}">
      <input type="number" id="${kind}-input" min="0" max="${steps.at(-1)}" step="1" aria-label="${esc(title)}, точне значення">
    </div>
    <div class="presets">${steps.filter((s) => s === 0 || [10, 100, 500, 1000, 5000, 50, 200].includes(s))
      .map((s) => `<button type="button" class="secondary" data-kind="${kind}" data-rate="${s}">${s === 0 ? "пауза" : fmt(s)}</button>`).join("")}</div>
    <p class="muted" style="margin:10px 0 0;font-size:13px">${hint}</p>
  </div>`;
}

const nearestStep = (steps, value) => steps.reduce((best, s, i) =>
  (Math.abs(s - value) < Math.abs(steps[best] - value) ? i : best), 0);

async function setRate(kind, value) {
  try {
    const { data } = await api("/api/monitor/rates", {
      method: "PUT", headers: { "content-type": "application/json" },
      body: JSON.stringify({ [kind]: Number(value) }),
    });
    showRates(data);
  } catch (error) { alert(error.message); }
}

function showRates(rates) {
  for (const [kind, steps] of [["generator", GENERATOR_STEPS], ["reader", READER_STEPS]]) {
    const value = document.getElementById(`${kind}-value`);
    if (!value) return;
    value.innerHTML = `${rates[kind] ? fmt(rates[kind]) : "пауза"}<small> ${kind === "generator" ? "записів/с" : "читань/с"}</small>`;
    document.getElementById(`${kind}-range`).value = nearestStep(steps, rates[kind]);
    const input = document.getElementById(`${kind}-input`);
    if (document.activeElement !== input) input.value = rates[kind];
  }
}

// Лінійний графік одного ряду: одна вісь Y, пунктир — цільова швидкість, наведення — точне значення
function lineChart(el, points, key, color, target) {
  const width = el.querySelector("svg").clientWidth || 500, height = 170, padL = 44, padR = 8, padT = 10, padB = 22;
  const values = points.map((p) => p[key]);
  const max = Math.max(10, target || 0, ...values) * 1.1;
  const t0 = points.length ? points[0].at : 0, t1 = points.length ? points.at(-1).at : 1;
  const x = (t) => padL + ((t - t0) / Math.max(1, t1 - t0)) * (width - padL - padR);
  const y = (v) => padT + (1 - v / max) * (height - padT - padB);
  const ticks = [0, max / 2, max].map((v) => Math.round(v / 10) * 10);
  const path = points.map((p, i) => `${i ? "L" : "M"}${x(p.at).toFixed(1)},${y(p[key]).toFixed(1)}`).join("");
  const area = points.length ? `${path}L${x(t1).toFixed(1)},${y(0)}L${x(t0).toFixed(1)},${y(0)}Z` : "";
  el.querySelector("svg").innerHTML = `
    ${ticks.map((v) => `<line class="grid-line" x1="${padL}" x2="${width - padR}" y1="${y(v)}" y2="${y(v)}"/>
      <text class="axis-label" x="${padL - 6}" y="${y(v) + 4}" text-anchor="end">${fmt(v)}</text>`).join("")}
    <text class="axis-label" x="${padL}" y="${height - 4}">−${Math.round(t1 - t0)} с</text>
    <text class="axis-label" x="${width - padR}" y="${height - 4}" text-anchor="end">зараз</text>
    ${target ? `<line class="target" x1="${padL}" x2="${width - padR}" y1="${y(target)}" y2="${y(target)}"/>
      <text class="axis-label" x="${width - padR}" y="${y(target) - 4}" text-anchor="end">ціль ${fmt(target)}</text>` : ""}
    <path class="area" d="${area}" fill="${color}"/>
    <path class="series" d="${path}" stroke="${color}"/>
    <line class="crosshair" y1="${padT}" y2="${height - padB}" visibility="hidden"/>
    <circle class="dot" r="4" fill="${color}" visibility="hidden"/>
    <rect x="${padL}" y="0" width="${width - padL - padR}" height="${height}" fill="transparent"/>`;
  const svg = el.querySelector("svg"), tip = el.querySelector(".tooltip");
  const cross = svg.querySelector(".crosshair"), dot = svg.querySelector(".dot");
  svg.onmousemove = (event) => {
    if (!points.length) return;
    const rect = svg.getBoundingClientRect();
    const px = event.clientX - rect.left;
    const p = points.reduce((a, b) => (Math.abs(x(b.at) - px) < Math.abs(x(a.at) - px) ? b : a));
    cross.setAttribute("x1", x(p.at)); cross.setAttribute("x2", x(p.at)); cross.setAttribute("visibility", "visible");
    dot.setAttribute("cx", x(p.at)); dot.setAttribute("cy", y(p[key])); dot.setAttribute("visibility", "visible");
    tip.hidden = false;
    tip.style.left = `${x(p.at)}px`; tip.style.top = `${y(p[key]) + 30}px`;
    tip.textContent = `${new Date(p.at * 1000).toLocaleTimeString("uk-UA")} · ${fmt(p[key], 1)}/с`;
  };
  svg.onmouseleave = () => {
    cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); tip.hidden = true;
  };
}

function chartCard(id, title) {
  return `<div class="card chart" id="${id}"><div class="head"><h3>${esc(title)}</h3><span class="now">—</span></div>
    <svg role="img" aria-label="${esc(title)}"></svg><div class="tooltip" hidden></div></div>`;
}

async function monitorPage() {
  if (!meta.monitor_enabled) {
    view.innerHTML = `<h1>Панель керування</h1><div class="error">Redis не підключено — панель недоступна.</div>`;
    return;
  }
  view.innerHTML = `
    <h1>Панель керування</h1>
    <p class="subtitle">Швидкість генератора і фонового читання змінюється без перезапуску; статистика оновлюється щосекунди.
      Швидкість запису рахується із запиту кількості документів до MongoDB, а не зі слів генератора.</p>
    <div class="controls">
      ${rateControl("generator", "Генератор: запис у БД", "записів/с", GENERATOR_STEPS,
        "Дизайнери, бренди, колекції і моделі одягу пакетами → MongoDB (3 шарди) → Elasticsearch і Neo4j.")}
      ${rateControl("reader", "Фонове читання (тіньовий режим)", "читань/с", READER_STEPS,
        "Картки колекцій (MongoDB) і брендів (MongoDB + Neo4j); повторів — не більше 20%.")}
    </div>
    <div class="grid tiles4" id="tiles"></div>
    <div class="charts">${chartCard("chart-write", "Запис у MongoDB, документів/с")}${chartCard("chart-read", "Фонове читання, читань/с")}</div>
    <details id="history-table"><summary>Таблиця значень графіків</summary><div></div></details>
    <h2>Документи в MongoDB</h2><div id="counts"></div>
    <h2>Останні пошукові запити</h2><div id="searches"></div>`;

  for (const [kind, steps] of [["generator", GENERATOR_STEPS], ["reader", READER_STEPS]]) {
    const range = document.getElementById(`${kind}-range`);
    range.oninput = () => { document.getElementById(`${kind}-input`).value = steps[range.value]; };
    range.onchange = () => setRate(kind, steps[range.value]);
    document.getElementById(`${kind}-input`).onchange = (event) => setRate(kind, event.target.value);
  }
  view.querySelectorAll(".presets button").forEach((b) => { b.onclick = () => setRate(b.dataset.kind, b.dataset.rate); });

  const refresh = async () => {
    try {
      const { data, ms } = await api("/api/monitor/stats");
      if (!document.getElementById("tiles")) return;
      renderMonitor(data);
      showFlow("monitor", ms);
    } catch (error) {
      const tiles = document.getElementById("tiles");
      if (tiles) tiles.innerHTML = `<div class="error">${esc(error.message)}</div>`;
    }
  };
  await refresh();
  pageTimer = setInterval(refresh, 1000);
}

function renderMonitor(d) {
  showRates(d.rates);
  const lat = d.read_latency_ms;
  document.getElementById("tiles").innerHTML = `
    <div class="stat"><b>${fmt(d.generated_total)}</b><span>згенеровано записів («переглянуто ресурсів»)</span></div>
    <div class="stat"><b>${fmt(d.saved_total)}</b><span>успішно збережено документів у MongoDB</span>
      <small>запит до БД: ${d.count_ms} мс</small></div>
    <div class="stat"><b>${fmt(d.write_rate)}/с</b><span>швидкість запису (за лічильником БД)</span>
      <small>ціль ${d.rates.generator ? fmt(d.rates.generator) + "/с" : "— пауза"}</small></div>
    <div class="stat"><b>${fmt(d.reads_total)}</b><span>фонових читань виконано</span>
      <small>помилок: ${fmt(d.read_errors)} · пропущено через перевантаження: ${fmt(d.read_skipped)}</small></div>
    <div class="stat"><b>${fmt(d.read_rate)}/с</b><span>поточна швидкість читання</span>
      <small>ціль ${d.rates.reader ? fmt(d.rates.reader) + "/с" : "— пауза"}</small></div>
    <div class="stat"><b>${lat.p50} / ${lat.p95} мс</b><span>затримка читання p50 / p95</span>
      <small>макс. ${lat.max} мс (останні 1000)</small></div>
    <div class="stat ${d.read_repeat_share <= 0.2 ? "ok" : "bad"}"><b>${fmt(d.read_repeat_share * 100, 1)}%</b>
      <span>повторних читань (межа 20%)</span></div>
    <div class="stat ${d.generator_failed ? "bad" : ""}"><b>${fmt(d.generator_failed)}</b>
      <span>записів у пакетах, повторених після збою</span></div>`;

  const write = document.getElementById("chart-write"), read = document.getElementById("chart-read");
  lineChart(write, d.history, "write_rate", "#496f5d", d.rates.generator);
  lineChart(read, d.history, "read_rate", "#664c43", d.rates.reader);
  write.querySelector(".now").textContent = `${fmt(d.write_rate)}/с`;
  read.querySelector(".now").textContent = `${fmt(d.read_rate)}/с`;

  const details = document.getElementById("history-table");
  if (details.open) {
    details.querySelector("div").innerHTML = table(
      [{ label: "Час" }, { label: "Запис, док/с", num: true }, { label: "Генератор, зап./с", num: true }, { label: "Читання, /с", num: true }],
      d.history.slice(-20).reverse().map((p) => `<tr><td>${new Date(p.at * 1000).toLocaleTimeString("uk-UA")}</td>
        <td class="num">${fmt(p.write_rate, 1)}</td><td class="num">${fmt(p.generated_rate, 1)}</td><td class="num">${fmt(p.read_rate, 1)}</td></tr>`));
  }

  const names = { designers: "дизайнери", brands: "бренди", collections: "колекції", garments: "моделі одягу" };
  document.getElementById("counts").innerHTML = table(
    Object.keys(names).map((n) => ({ label: names[n], num: true })),
    [`<tr>${Object.keys(names).map((n) => `<td class="num">${fmt(d.saved_by_collection[n] || 0)}</td>`).join("")}</tr>`]);

  document.getElementById("searches").innerHTML = table(
    [{ label: "Час" }, { label: "Запит" }, { label: "Нормалізований ключ кешу" }, { label: "Статус" },
      { label: "Знайдено", num: true }, { label: "Кеш" }, { label: "мс", num: true }],
    d.recent_searches.map((s) => `<tr><td class="muted">${new Date(s.at * 1000).toLocaleTimeString("uk-UA")}</td>
      <td><a href="#/search?q=${encodeURIComponent(s.query)}">${esc(s.query)}</a></td>
      <td class="muted"><code>${esc(s.cache_key.split(":").pop())}</code></td>
      <td><span class="status ${s.total ? "found" : "empty"}">${s.total ? "✓" : "∅"} ${esc(s.status)}</span></td>
      <td class="num">${fmt(s.total)}</td><td>${s.cached ? "так" : "ні"}</td><td class="num">${s.took_ms}</td></tr>`),
    "Пошукових запитів ще не було.");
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
        ${meta.seasons.map((s) => `<option value="${esc(s)}" ${s === state.season ? "selected" : ""}>${esc(seasonLabel(s))}</option>`).join("")}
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
    list.innerHTML = collectionCards(data);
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
      <div class="hero">${coverSvg(c, "cover-hero")}
        <div class="hero-text"><h1>${esc(c.title)}</h1>
          <p class="subtitle">${season(c)} ${c.year} · ${brandLink(data.brand)}</p></div></div>
      <div class="card detail"><dl>
        <dt>Бренд</dt><dd>${brandLink(data.brand)} <span class="muted">(${esc(data.brand.style_category)})</span></dd>
        <dt>Дизайнери</dt><dd>${data.designers.map(designerLink).join(", ") || "—"}</dd>
        <dt>Сезон</dt><dd>${esc(seasonLabel(c.season))} ${c.year}</dd>
        <dt>Концепція</dt><dd class="text">${esc(c.concept_description)}</dd>
        <dt>Прес-реліз показу</dt><dd class="text">${esc(c.press_release)}</dd>
        <dt>Відео показу</dt><dd><a href="${esc(c.video_url)}" target="_blank" rel="noopener">▶ дивитися показ</a>
          <span class="muted">${esc(c.video_url)}</span></dd>
      </dl></div>
      <h2>Моделі одягу (${data.garments.length})</h2>
      ${garmentCards(data.garments)}`;
    showFlow("collection", ms);
  } catch (error) { fail(error); }
}

async function garmentPage(id) {
  loading();
  try {
    const { data, ms } = await api(`/api/garments/${id}`);
    const g = data.garment, c = data.collection, rec = data.recommendations;
    view.innerHTML = `
      <p><a href="#/collections/${c.id}">← Колекція «${esc(c.title)}»</a></p>
      <div class="hero">
        <div class="garment-box big">${garmentSvg(g, 110)}</div>
        <div class="hero-text"><h1>${esc(g.name)}</h1>
          <p class="subtitle">${esc(g.type)} · ${esc(g.material)}</p></div></div>
      <div class="card detail"><dl>
        <dt>Колекція</dt><dd>${collectionLink(c)} · ${season(c)} ${c.year}</dd>
        <dt>Бренд</dt><dd>${brandLink(data.brand)} <span class="muted">(${esc(data.brand.style_category)})</span></dd>
        <dt>Відео показу</dt><dd><a href="${esc(c.video_url)}" target="_blank" rel="noopener">▶ дивитися показ</a></dd>
      </dl></div>
      <h2>Рекомендації: речі з тієї ж колекції (${rec.same_collection_garments.length})</h2>
      ${garmentCards(rec.same_collection_garments, "Інших речей у колекції немає.")}
      <h2>Рекомендації: схожі бренди</h2>${similarBrandsTable(rec.similar_brands)}`;
    showFlow("garment", ms);
  } catch (error) { fail(error); }
}

// ---------- Дизайнери ----------
async function designersPage(params) {
  const page = Number(params.get("page") || 0);
  const order = params.get("order") || "new";
  const size = 24;
  loading();
  try {
    const { data, ms } = await api(`/api/designers?page=${page}&size=${size}&order=${order}`);
    view.innerHTML = `<div class="page-head"><h1>Дизайнери</h1>${orderSwitch("designers", order)}</div>
      ${designerCards(data)}`;
    view.appendChild(pager(page, size, data.length, (p) => { location.hash = `#/designers?order=${order}&page=${p}`; }));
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
      <div class="hero">${avatarSvg(d, 120)}
        <div class="hero-text"><h1>${esc(d.name)}</h1><p class="subtitle"><span class="tag">${esc(d.style)}</span></p></div></div>
      <div class="card text">${esc(d.biography)}</div>
      <h2>Колекції (${data.collections.length})</h2>${collectionCards(data.collections)}
      <h2>Колаборації (${data.collaborations.length})</h2>
      <p class="muted">Дизайнери, з якими разом створено колекції (граф Neo4j).</p>
      ${collaborationsTable(data.collaborations)}`;
    showFlow("designer", ms);
  } catch (error) { fail(error); }
}

// ---------- Бренди ----------
async function brandsPage(params) {
  const page = Number(params.get("page") || 0);
  const order = params.get("order") || "new";
  const size = 24;
  loading();
  try {
    const { data, ms } = await api(`/api/brands?page=${page}&size=${size}&order=${order}`);
    view.innerHTML = `<div class="page-head"><h1>Бренди</h1>${orderSwitch("brands", order)}</div>
      ${brandCards(data)}`;
    view.appendChild(pager(page, size, data.length, (p) => { location.hash = `#/brands?order=${order}&page=${p}`; }));
    showFlow("brands", ms);
  } catch (error) { fail(error); }
}

async function brandPage(id) {
  loading();
  try {
    const [{ data, ms }, recommendations] = await Promise.all([
      api(`/api/brands/${id}`), api(`/api/brands/${id}/recommendations`)]);
    const head = data.head_designer;
    view.innerHTML = `
      <p><a href="#/brands">← Усі бренди</a></p>
      <div class="hero">${brandSvg(data.brand, 120)}
        <div class="hero-text"><h1>${esc(data.brand.name)}</h1>
          <p class="subtitle"><span class="tag">${esc(data.brand.style_category)}</span></p></div></div>
      <div class="card person">${avatarSvg(head, 64)}
        <div><span class="muted">Головний дизайнер</span><br>${designerLink(head)}
          <p class="text">${esc(head.biography)}</p></div></div>
      <h2>Колекції бренду (${data.collections.length})</h2>${collectionCards(data.collections)}
      <h2>Колаборації головного дизайнера (${data.collaborations.length})</h2>
      ${collaborationsTable(data.collaborations)}
      <h2>Схожі бренди</h2>
      <p class="muted">Спершу та сама стилістика, далі — більше спільних дизайнерів (граф Neo4j).</p>
      ${similarBrandsTable(recommendations.data.similar_brands)}`;
    showFlow("brand", Math.max(ms, recommendations.ms));
  } catch (error) { fail(error); }
}

// ---------- Пошук (Redis + Elasticsearch) ----------
async function searchPage(params) {
  const q = params.get("q") || "";
  const types = params.getAll("type");
  const checked = (t) => (!types.length || types.includes(t) ? "checked" : "");
  view.innerHTML = `
    <h1>Повнотекстовий пошук</h1>
    <p class="subtitle">Концепції колекцій, прес-релізи показів і біографії дизайнерів (Elasticsearch, допускає помилки).
      Запит нормалізується (регістр, закінчення, порядок слів) і кешується в Redis на 60 с.</p>
    <form class="filters" id="search-form">
      <label style="flex:1">Запит<input name="q" value="${esc(q)}" placeholder="напр. вишивка, весна-літо 2024, Central Saint Martins" autofocus></label>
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
    document.getElementById("results").innerHTML = `
      <p class="muted">${data.total ? `Знайдено: ${fmt(data.total)}` : "Пусто — нічого не знайдено"} ·
        ${data.cached ? "з кешу Redis" : "з Elasticsearch"} за ${data.took_ms} мс ·
        ключ кешу <code>${esc(data.cache_key.split(":").pop())}</code></p>
      <ul class="results">${data.hits.map((h) => `<li>
        ${h.entity_type === "collection" ? coverSvg({ id: h.entity_id }, "cover-thumb")
          : avatarSvg({ id: h.entity_id, name: h.title }, 44)}
        <div>
        <span class="score">релевантність ${h.score.toFixed(2)}</span>
        <span class="tag ${h.entity_type}">${h.entity_type === "collection" ? "колекція" : "дизайнер"}</span>
        <a href="#/${h.entity_type}s/${h.entity_id}">${esc(h.title)}</a>
        <p>${h.highlight}</p></div></li>`).join("")}</ul>`;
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
        <div class="stat ${data.router_check_ok ? "ok" : "bad"}"><b>${data.router_check_ok ? "✓ збігається" : "✗ розбіжність"}</b>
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
            `<i class="s${i}" title="${esc(s)}: ${fmt(r.by_shard[s] || 0)}" style="width:${((r.by_shard[s] || 0) / r.total) * 100}%"></i>`).join("")}</div></td>
          ${shards.map((s) => `<td class="num">${fmt(r.by_shard[s] || 0)}</td>`).join("")}
          <td>${esc(r.top_type)} <span class="muted">(${fmt(r.top_type_count)})</span></td></tr>`))}`;
    showFlow("analytics", ms);
  } catch (error) {
    target.innerHTML = `<div class="error">${esc(error.message)}</div>`;
  }
}

// ---------- Кластер: репліки та відмовостійкість ----------
const COMPONENT_LABELS = {
  mongos: "MongoDB: маршрутизатори", cfgrs: "MongoDB: config-сервери", shard1rs: "MongoDB: шард 1",
  shard2rs: "MongoDB: шард 2", shard3rs: "MongoDB: шард 3", elasticsearch: "Elasticsearch",
  redis: "Redis + Sentinel", neo4j: "Neo4j",
};
const STATUS_LABELS = { ok: "усе працює", degraded: "частково недоступний", down: "недоступний", unknown: "невідомо" };
const stateClass = (m) => !m.healthy ? "down"
  : ["PRIMARY", "master", "MASTER", "UP"].includes(m.state) ? "primary" : "secondary";

// Пульт відмов: вимкнення/ввімкнення «серверів» і окремих контейнерів (fashion/chaos.py)
const APP_SERVICES = { web: "вебвузол", "web-2": "вебвузол", generator: "генератор", reader: "фоновий читач" };
let chaos = null;           // { containers: [...] } або null, якщо пульт недоступний
let lastCluster = null;

async function chaosAction(path, label) {
  const note = document.getElementById("chaos-note");
  note.innerHTML = `<span class="loading">${esc(label)}…</span>`;
  try {
    const { data, ms } = await api(path, { method: "POST" });
    note.innerHTML = `✓ ${esc(label)}: ${esc((data.containers || [data.container]).join(", "))} · ${fmt(ms)} мс.
      Стан оновиться за 2–20 с (вибори первинного вузла, failover Redis).`;
  } catch (error) {
    note.innerHTML = `<span class="bad-text">${esc(label)}: ${esc(error.message)}</span>`;
  }
  refreshCluster();
}

async function refreshCluster() {
  const [cluster, ch, events] = await Promise.allSettled([
    api("/api/cluster"), api("/api/chaos/containers"),
    api("/api/logs?level=ERROR&level=WARNING&limit=8"),
  ]);
  if (!document.getElementById("cluster-nodes")) return;
  chaos = ch.status === "fulfilled" ? ch.value.data : null;
  if (cluster.status === "fulfilled") {
    lastCluster = cluster.value.data;
    showFlow("cluster", cluster.value.ms);
  } else {
    lastCluster = null;
    document.getElementById("cluster-summary").innerHTML =
      `<div class="error" style="grid-column:1/-1">Вебвузли не відповідають: ${esc(cluster.reason.message)}.
        Якщо вимкнено обидва вузли з вебсерверами (node1 і node3) — увімкніть один із них кнопкою нижче.</div>`;
  }
  renderCluster(lastCluster);
  const feed = document.getElementById("cluster-events");
  if (events.status === "fulfilled") {
    feed.innerHTML = events.value.data.entries.length ? events.value.data.entries.map((e) => logRow(e, new URLSearchParams())).join("")
      : `<p class="muted log-empty">Помилок і попереджень немає.</p>`;
  }
}

async function clusterPage() {
  view.innerHTML = `
    <h1>Кластер</h1>
    <p class="subtitle">Розміщення реплік по чотирьох «серверах» (node1–node4) і їхній стан щодві секунди.
      Кнопки на картках вимикають і вмикають цілий сервер або окремий контейнер — так демонструються відмова й відновлення.</p>
    <div id="cluster-summary" class="grid tiles4"></div>
    <p id="chaos-note" class="chaos-note muted"></p>
    <div id="cluster-nodes" class="nodes"></div>
    <div class="two-cols">
      <div><h2>Компоненти</h2><div id="cluster-components"></div></div>
      <div><h2>Останні помилки й попередження <a class="h-link" href="#/logs?level=ERROR&level=WARNING">усі логи →</a></h2>
        <div id="cluster-events" class="log-console compact"></div></div>
    </div>
    <details class="card scenarios"><summary><b>Сценарії демонстрації відмов</b></summary>
      <ol>
        <li><b>Падіння первинного вузла шарду.</b> Зупиніть <code>shard2</code> (PRIMARY) кнопкою ⏻. За ~10–12 с одна з реплік
          стає PRIMARY, запис триває; у «Логах» видно повтори генератора. Увімкніть — вузол повертається як SECONDARY і доганяє оплог.</li>
        <li><b>Вимкнення цілого сервера.</b> «Вимкнути сервер» на node2: зникають shard2 (P), репліки shard1, cfg-b, es02, sentinel-2, генератор.
          Кожен набір реплік зберігає більшість (2 з 3) — дані доступні. «Увімкнути» — усе відновлюється без втручання.</li>
        <li><b>Відмова Redis master.</b> Зупиніть <code>redis</code> на node1: Sentinel за ~5 с робить master із <code>redis-replica</code>,
          панель керування і кеш працюють далі; журнал логів дописує записи з буфера.</li>
        <li><b>Відмова вебвузла.</b> Вимкніть node1 (там <code>web</code>): балансувальник переводить запити на <code>web-2</code> — сторінка
          продовжує оновлюватися, у підписі «відповів вебвузол» видно web-2.</li>
        <li><b>Neo4j або Elasticsearch.</b> Зупиніть <code>neo4j</code>: рекомендації повертають 503, а зміни чекають у черзі outbox
          (лічильник «змін чекають проєкції»); після запуску черга спорожніє сама.</li>
        <li><b>Втрата більшості.</b> Вимкніть node2 і node3 одночасно: shard2 втрачає більшість і стає лише для читання — запис у нього
          зупиняється (так і має бути: краще відмовити, ніж втратити дані). Увімкніть один сервер — запис відновиться.</li>
      </ol></details>
    <h2>Відмова і відновлення: терміналом</h2>
    <p class="muted">Те саме без інтерфейсу: <code>sh docker/node.sh stop node2</code> / <code>sh docker/node.sh start node2</code>.</p>`;
  await refreshCluster();
  pageTimer = setInterval(refreshCluster, 2000);
}

function containerFor(host) {
  if (!chaos) return null;
  const service = host.split(":")[0];
  return chaos.containers.find((c) => c.service === service || c.name === service) || null;
}

function powerButton(c) {
  if (!c) return "";
  const running = c.state === "running";
  return `<button class="power ${running ? "on" : "off"}" title="${running ? "Зупинити" : "Запустити"} ${esc(c.service)}"
    data-container="${esc(c.name)}" data-verb="${running ? "stop" : "start"}" aria-label="${running ? "Зупинити" : "Запустити"} ${esc(c.service)}">⏻</button>`;
}

function renderCluster(d) {
  const nodes = ["node1", "node2", "node3", "node4"];
  if (d) {
    const counts = { ok: 0, degraded: 0, down: 0 };
    d.components.forEach((c) => { counts[c.status] = (counts[c.status] || 0) + 1; });
    document.getElementById("cluster-summary").innerHTML = `
      <div class="stat ok"><b>${counts.ok}</b><span>компонентів працюють повністю</span></div>
      <div class="stat ${counts.degraded ? "warn" : ""}"><b>${counts.degraded}</b><span>працюють без частини реплік</span></div>
      <div class="stat ${counts.down ? "bad" : ""}"><b>${counts.down}</b><span>недоступні</span></div>
      <div class="stat ${d.outbox_pending > 0 ? "warn" : ""}"><b>${fmt(Math.max(d.outbox_pending, 0))}</b>
        <span>змін чекають проєкції в Elasticsearch / Neo4j</span><small>відповів вебвузол ${esc(d.served_by)} · ${d.took_ms} мс</small></div>`;
  }
  document.getElementById("cluster-nodes").innerHTML = nodes.map((node) => {
    const members = d ? d.components.flatMap((c) => c.members.filter((m) => m.node === node).map((m) => ({ ...m, component: c.name }))) : [];
    const shown = new Set(members.map((m) => containerFor(m.host)?.name).filter(Boolean));
    const onNode = chaos ? chaos.containers.filter((c) => c.node === node) : [];
    // контейнери, яких немає серед реплік (вебвузли, генератор, читач, Neo4j, якщо стан не отримано)
    const extra = onNode.filter((c) => !shown.has(c.name));
    const runningAll = onNode.filter((c) => c.state === "running").length;
    const alive = members.filter((m) => m.healthy).length;
    const off = chaos ? runningAll === 0 : (members.length && alive === 0);
    const buttons = chaos ? `<div class="node-actions">
        ${runningAll ? `<button class="danger small" data-node="${node}" data-verb="stop">Вимкнути сервер</button>` : ""}
        ${runningAll < onNode.length ? `<button class="small" data-node="${node}" data-verb="start">Увімкнути</button>` : ""}</div>` : "";
    return `<div class="node ${off ? "off" : ""}"><h3>${esc(node)} <small>${chaos ? `${runningAll} з ${onNode.length} контейнерів` : `${alive} з ${members.length} працюють`}</small></h3>
      ${buttons}
      ${members.map((m) => `<div class="member ${stateClass(m)}" title="${esc(m.detail)}">
        <span>${esc(m.host.split(":")[0])}</span><b>${esc(m.state)} ${powerButton(containerFor(m.host))}</b>
        ${m.lag_s ? `<small>відставання ${m.lag_s} с</small>` : ""}</div>`).join("")}
      ${extra.map((c) => `<div class="member ${c.state === "running" ? "app" : "down"}">
        <span>${esc(c.service)}</span><b>${c.state === "running" ? esc(APP_SERVICES[c.service] || "працює") : "DOWN"} ${powerButton(c)}</b></div>`).join("")}
      </div>`;
  }).join("");
  document.querySelectorAll("#cluster-nodes [data-node]").forEach((b) => {
    b.onclick = () => {
      const verb = b.dataset.verb;
      if (verb === "stop" && !confirm(`Вимкнути всі контейнери сервера ${b.dataset.node}?`)) return;
      chaosAction(`/api/chaos/nodes/${b.dataset.node}/${verb}`, `${verb === "stop" ? "Вимкнення" : "Увімкнення"} ${b.dataset.node}`);
    };
  });
  document.querySelectorAll("#cluster-nodes [data-container]").forEach((b) => {
    b.onclick = () => chaosAction(`/api/chaos/containers/${b.dataset.container}/${b.dataset.verb}`,
      `${b.dataset.verb === "stop" ? "Зупинка" : "Запуск"} ${b.dataset.container.replace("fashion-", "")}`);
  });
  if (!chaos) {
    document.getElementById("chaos-note").textContent = document.getElementById("chaos-note").textContent ||
      "Пульт відмов недоступний (контейнер chaos не запущено) — керуйте вузлами з терміналу: sh docker/node.sh stop node2.";
  }
  if (d) {
    document.getElementById("cluster-components").innerHTML = table(
      [{ label: "Компонент" }, { label: "Стан" }, { label: "Подробиці" }],
      d.components.map((c) => `<tr><td>${esc(COMPONENT_LABELS[c.name] || c.name)}</td>
        <td><span class="status ${c.status}">${esc(STATUS_LABELS[c.status] || c.status)}</span></td>
        <td class="muted">${esc(c.detail)}</td></tr>`));
  }
}

// ---------- Логи: журнал усіх процесів у реальному часі ----------
const LOG_LEVEL_NAMES = ["ERROR", "WARNING", "INFO", "DEBUG"];
const LOG_LEVEL_LABELS = { ERROR: "помилки", WARNING: "попередження", INFO: "інформація", DEBUG: "налагодження" };
const LOG_PERIODS = [["", "увесь журнал"], ["300", "останні 5 хв"], ["900", "останні 15 хв"], ["3600", "остання година"], ["86400", "останні 24 год"]];
const LOG_MAX_ROWS = 1500;
const logState = { entries: [], lastId: null, oldestId: null, exhausted: false, query: null, settings: null };

function logQueryFromForm(form) {
  const data = new FormData(form);
  const params = new URLSearchParams();
  if (data.get("q")) params.set("q", data.get("q"));
  if (data.get("regex")) params.set("regex", "true");
  data.getAll("level").forEach((l) => params.append("level", l));
  if (data.get("service")) params.append("service", data.get("service"));
  if (data.get("logger")) params.set("logger", data.get("logger"));
  if (data.get("since")) params.set("since", data.get("since"));
  return params;
}

function highlight(text, query) {
  const safe = esc(text);
  const q = query.get("q");
  if (!q) return safe;
  let pattern;
  try {
    pattern = new RegExp(query.get("regex") ? q : q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
  } catch { return safe; }
  // підсвічуємо по екранованому тексту: шукаємо збіги в оригіналі і екрануємо частини окремо
  let out = "", last = 0;
  for (const m of text.matchAll(pattern)) {
    if (!m[0]) break;
    out += esc(text.slice(last, m.index)) + `<mark>${esc(m[0])}</mark>`;
    last = m.index + m[0].length;
  }
  return out + esc(text.slice(last));
}

function logRow(e, query) {
  const t = new Date(e.at * 1000);
  const time = t.toLocaleTimeString("uk-UA") + "." + String(t.getMilliseconds()).padStart(3, "0");
  const lines = e.message.split("\n");
  const first = highlight(lines[0], query);
  const rest = lines.length > 1 ? `<details><summary>ще ${lines.length - 1} рядк.</summary><pre>${highlight(lines.slice(1).join("\n"), query)}</pre></details>` : "";
  return `<div class="log-row lvl-${esc(e.level)}">
    <time title="${esc(t.toLocaleString("uk-UA"))}">${time}</time>
    <span class="lvl">${esc(e.level)}</span>
    <span class="svc">${esc(e.service)}</span>
    <span class="lg" title="${esc(e.logger)}">${esc(e.logger)}</span>
    <span class="msg">${first}${rest}</span></div>`;
}

function renderLogs() {
  const consoleEl = document.getElementById("log-console");
  if (!consoleEl) return;
  const q = logState.query;
  consoleEl.innerHTML = logState.entries.length
    ? logState.entries.map((e) => logRow(e, q)).join("")
    : `<p class="muted log-empty">Записів за цими умовами немає.</p>`;
  const counts = { ERROR: 0, WARNING: 0 };
  logState.entries.forEach((e) => { if (e.level === "ERROR" || e.level === "CRITICAL") counts.ERROR++; else if (e.level === "WARNING") counts.WARNING++; });
  const s = logState.settings;
  document.getElementById("log-tiles").innerHTML = `
    <div class="stat"><b>${fmt(logState.entries.length)}</b><span>записів на екрані</span>
      <small>${logState.exhausted ? "старіших збігів немає" : "старіші — кнопкою внизу"}</small></div>
    <div class="stat ${counts.ERROR ? "bad" : "ok"}"><b>${fmt(counts.ERROR)}</b><span>помилок (ERROR) серед них</span></div>
    <div class="stat ${counts.WARNING ? "warn" : ""}"><b>${fmt(counts.WARNING)}</b><span>попереджень (WARNING)</span></div>
    <div class="stat"><b>${s ? fmt(s.stream_length) : "—"}</b><span>записів у журналі</span>
      <small>зберігаються останні ${s ? fmt(s.stream_capacity) : "—"}</small></div>`;
  document.getElementById("log-more").hidden = logState.exhausted;
}

async function loadLogs(form, append = false) {
  const status = document.getElementById("log-status");
  const params = logQueryFromForm(form);
  if (!append) { logState.query = params; }
  const request = new URLSearchParams(logState.query);
  request.set("limit", "300");
  if (append && logState.oldestId) request.set("before", logState.oldestId);
  status.textContent = "Пошук…";
  try {
    const { data, ms } = await api(`/api/logs?${request}`);
    logState.entries = append ? logState.entries.concat(data.entries) : data.entries;
    logState.exhausted = data.exhausted;
    if (!append) logState.lastId = data.last_id;
    logState.oldestId = logState.entries.length ? logState.entries.at(-1).id : null;
    status.textContent = `переглянуто ${fmt(data.scanned)} записів за ${fmt(data.took_ms, 0)} мс`;
    renderLogs();
    showFlow("logs", ms);
  } catch (error) {
    status.innerHTML = `<span class="bad-text">${esc(error.message)}</span>`;
  }
}

async function pollLogs() {
  if (!document.getElementById("log-live")?.checked || !logState.query) return;
  const request = new URLSearchParams(logState.query);
  request.delete("since");
  if (logState.lastId) request.set("after", logState.lastId);
  request.set("limit", "500");
  try {
    const { data } = await api(`/api/logs?${request}`);
    if (data.last_id) logState.lastId = data.last_id;
    if (data.entries.length) {
      logState.entries = data.entries.concat(logState.entries).slice(0, LOG_MAX_ROWS);
      logState.oldestId = logState.entries.at(-1).id;
      renderLogs();
    }
    document.getElementById("log-live-state").textContent = `оновлено ${new Date().toLocaleTimeString("uk-UA")}`;
  } catch (error) {
    document.getElementById("log-live-state").innerHTML = `<span class="bad-text">немає зв'язку: ${esc(error.message)}</span>`;
  }
}

function renderLogSettings(s) {
  logState.settings = s;
  const services = s.services.map((x) => x.service);
  const serviceSelect = document.querySelector("#log-filters select[name=service]");
  if (serviceSelect) {
    const current = serviceSelect.value;
    serviceSelect.innerHTML = `<option value="">усі процеси</option>` + services.map((x) => `<option ${x === current ? "selected" : ""}>${esc(x)}</option>`).join("");
  }
  document.getElementById("logger-list").innerHTML = s.loggers.map((l) => `<option value="${esc(l)}">`).join("");
  const levelForm = document.getElementById("level-form");
  const chosenLogger = levelForm.logger.value;
  levelForm.logger.innerHTML = s.loggers.map((l) => `<option ${l === chosenLogger ? "selected" : ""}>${esc(l)}</option>`).join("");
  const svc = levelForm.service.value;
  levelForm.service.innerHTML = `<option value="*">усі процеси</option>` + services.map((x) => `<option ${x === svc ? "selected" : ""}>${esc(x)}</option>`).join("");

  document.getElementById("log-services").innerHTML = s.services.map((x) => `
    <span class="svc-pill ${x.alive ? "alive" : "gone"}" title="останній сигнал ${new Date(x.last_seen * 1000).toLocaleTimeString("uk-UA")}">
      ${x.alive ? "●" : "○"} ${esc(x.service)}</span>`).join("") || `<span class="muted">ще жоден процес не надсилав логів</span>`;

  const effective = (logger) => {
    const o = s.overrides.find((x) => x.logger === logger && x.service === "*");
    return o ? `<b>${esc(o.level)}</b> <span class="muted">(з інтерфейсу)</span>` : `${esc(s.defaults[logger] || "успадковує")} <span class="muted">(конфігурація)</span>`;
  };
  document.getElementById("level-table").innerHTML = table(
    [{ label: "Логер" }, { label: "Що пише" }, { label: "Рівень у всіх процесах" }, { label: "Окремо для процесу" }, { label: "" }],
    s.loggers.map((l) => {
      const perService = s.overrides.filter((x) => x.logger === l && x.service !== "*");
      const hasOverride = s.overrides.some((x) => x.logger === l);
      return `<tr><td><code>${esc(l)}</code></td><td class="muted">${esc(LOGGER_HINTS[l] || "")}</td><td>${effective(l)}</td>
        <td>${perService.map((x) => `<span class="tag">${esc(x.service)}: ${esc(x.level)}
          <button class="link" data-reset="${esc(l)}" data-service="${esc(x.service)}" title="скинути">×</button></span>`).join("") || `<span class="muted">—</span>`}</td>
        <td>${hasOverride && s.overrides.some((x) => x.logger === l && x.service === "*")
          ? `<button class="secondary small" data-reset="${esc(l)}" data-service="*">Скинути</button>` : ""}</td></tr>`;
    }));
  document.querySelectorAll("#level-table [data-reset]").forEach((b) => {
    b.onclick = () => changeLogLevel("DELETE", b.dataset.reset, b.dataset.service);
  });
}

const LOGGER_HINTS = {
  "fashion": "увесь застосунок (батьківський для всіх нижче)",
  "fashion.db": "усі запити до баз даних; DEBUG — кожен запит, вузол і час",
  "fashion.db.mongo": "MongoDB: команди, вузол (шард/репліка), мс",
  "fashion.db.elasticsearch": "Elasticsearch: пошук та індексація",
  "fashion.db.neo4j": "Neo4j: запити Cypher",
  "fashion.db.redis": "Redis: кеш пошуку, панель керування",
  "fashion.web": "HTTP API: помилки 5xx, повільні запити, DEBUG — кожен запит",
  "fashion.services": "бізнес-логіка, проєкції, черга outbox",
  "fashion.generator": "генератор даних: пакети, повтори після збою",
  "fashion.reader": "фонове читання",
  "fashion.migrations": "міграції схеми",
  "fashion.main": "запуск процесів, підключення до БД",
  "uvicorn.access": "журнал доступу вебсервера (INFO — кожен запит)",
  "uvicorn.error": "вебсервер: старт, зупинка, необроблені помилки",
};

async function changeLogLevel(method, logger, service, level) {
  try {
    const { data } = method === "PUT"
      ? await api("/api/logs/levels", { method, headers: { "content-type": "application/json" }, body: JSON.stringify({ logger, level, service }) })
      : await api(`/api/logs/levels?${new URLSearchParams({ logger, service })}`, { method });
    renderLogSettings(data);
    document.getElementById("level-note").textContent =
      `Застосовано. Процеси підхоплять зміну протягом ~2 с (${new Date().toLocaleTimeString("uk-UA")}).`;
  } catch (error) { alert(error.message); }
}

async function logsPage(params) {
  if (!meta.logs_enabled) {
    view.innerHTML = `<h1>Логи</h1><div class="error">Redis не підключено — спільний журнал недоступний. Логи є у файлах ./logs/*.log.</div>`;
    return;
  }
  view.innerHTML = `
    <h1>Логи</h1>
    <p class="subtitle">Спільний журнал усіх процесів — вебвузлів, генератора, фонового читача — у реальному часі.
      Рівні логування змінюються внизу сторінки без перезапуску. Активні процеси: <span id="log-services"></span></p>
    <div id="log-tiles" class="grid tiles4"></div>
    <form id="log-filters" class="filters log-filters" autocomplete="off">
      <label class="grow">Пошук у тексті <input name="q" type="search" placeholder="напр.: недоступн, shard2, Traceback" value="${esc(params.get("q") || "")}"></label>
      <label class="check"><input type="checkbox" name="regex"> регулярний вираз</label>
      <fieldset class="levels"><legend>Рівні</legend>
        ${LOG_LEVEL_NAMES.map((l) => `<label class="lvl-chip lvl-${l}"><input type="checkbox" name="level" value="${l}" ${params.getAll("level").length ? (params.getAll("level").includes(l) ? "checked" : "") : (l !== "DEBUG" ? "checked" : "")}>
          ${l} <small>${LOG_LEVEL_LABELS[l]}</small></label>`).join("")}
      </fieldset>
      <label>Процес <select name="service"><option value="">усі процеси</option></select></label>
      <label>Логер (префікс) <input name="logger" list="logger-list" placeholder="fashion.db" value="${esc(params.get("logger") || "")}"></label>
      <datalist id="logger-list"></datalist>
      <label>Період <select name="since">${LOG_PERIODS.map(([v, t]) => `<option value="${v}">${t}</option>`).join("")}</select></label>
      <button>Знайти</button>
      <button type="button" class="secondary" id="log-reset">Скинути фільтри</button>
    </form>
    <div class="log-toolbar">
      <label class="check"><input type="checkbox" id="log-live" checked> живе оновлення (щосекунди)</label>
      <span id="log-live-state" class="muted"></span>
      <span id="log-status" class="muted"></span>
    </div>
    <div id="log-console" class="log-console" role="log" aria-live="off"></div>
    <p><button id="log-more" class="secondary" hidden>Завантажити старіші</button></p>

    <h2>Рівні логування</h2>
    <div class="card">
      <form id="level-form" class="filters" style="margin:0">
        <label>Логер <select name="logger"></select></label>
        <label>Де <select name="service"><option value="*">усі процеси</option></select></label>
        <label>Рівень <select name="level">${["ERROR", "WARNING", "INFO", "DEBUG"].map((l) => `<option ${l === "DEBUG" ? "selected" : ""}>${l}</option>`).join("")}</select></label>
        <button>Застосувати</button>
      </form>
      <p id="level-note" class="muted" style="margin:10px 0 0">Рівень пропускає повідомлення цього рівня і серйозніші:
        ERROR — лише помилки; WARNING — + попередження; INFO — + звичайні події; DEBUG — усе, зокрема кожен запит до БД.</p>
    </div>
    <div id="level-table"></div>`;

  const form = document.getElementById("log-filters");
  if (params.get("service")) form.service.innerHTML += `<option selected>${esc(params.get("service"))}</option>`;
  form.onsubmit = (event) => { event.preventDefault(); loadLogs(form); };
  form.querySelectorAll("input[type=checkbox], select").forEach((el) => { el.onchange = () => loadLogs(form); });
  document.getElementById("log-reset").onclick = () => {
    form.reset();
    form.querySelectorAll("input[name=level]").forEach((c) => { c.checked = c.value !== "DEBUG"; });
    loadLogs(form);
  };
  document.getElementById("log-more").onclick = () => loadLogs(form, true);
  document.getElementById("level-form").onsubmit = (event) => {
    event.preventDefault();
    const f = event.target;
    changeLogLevel("PUT", f.logger.value, f.service.value, f.level.value);
  };

  try { renderLogSettings((await api("/api/logs/settings")).data); } catch (error) { /* журнал покаже помилку нижче */ }
  await loadLogs(form);
  let tick = 0;
  pageTimer = setInterval(async () => {
    await pollLogs();
    if (++tick % 5 === 0) {
      try { renderLogSettings((await api("/api/logs/settings")).data); } catch { /* наступного разу */ }
    }
  }, 1000);
}

// ---------- Маршрутизація ----------
async function route() {
  clearInterval(pageTimer);
  pageTimer = null;
  const [path, queryString] = (location.hash.slice(1) || "/collections").split("?");
  const params = new URLSearchParams(queryString || "");
  const [, section, id] = path.split("/");
  const navSection = section === "garments" ? "collections" : section;
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.section === navSection));
  showFlow(null);
  if (section === "monitor") return monitorPage();
  if (section === "collections") return id ? collectionPage(id) : collectionsPage(params);
  if (section === "garments" && id) return garmentPage(id);
  if (section === "designers") return id ? designerPage(id) : designersPage(params);
  if (section === "brands") return id ? brandPage(id) : brandsPage(params);
  if (section === "search") return searchPage(params);
  if (section === "analytics") return analyticsPage();
  if (section === "cluster") return clusterPage();
  if (section === "logs") return logsPage(params);
  location.hash = "#/monitor";
}

window.addEventListener("hashchange", route);
api("/api/meta").then(({ data }) => { meta = data; }).catch(() => {}).finally(route);

// ---------- Індикатор стану кластера в шапці ----------
async function refreshHealth() {
  const el = document.getElementById("health");
  try {
    const { data } = await api("/api/cluster");
    const bad = data.components.filter((c) => c.status !== "ok");
    const down = bad.filter((c) => c.status === "down");
    el.className = `health ${down.length ? "down" : bad.length ? "degraded" : "ok"}`;
    el.innerHTML = `${down.length ? "○" : bad.length ? "◐" : "●"}&nbsp;${down.length ? `недоступно: ${down.length}` : bad.length ? `без частини реплік: ${bad.length}` : "усе працює"}<small>${esc(data.served_by)}</small>`;
    el.title = bad.length ? bad.map((c) => `${COMPONENT_LABELS[c.name] || c.name}: ${c.detail}`).join("\n") : "Усі компоненти працюють";
  } catch (error) {
    el.className = "health down";
    el.innerHTML = `○&nbsp;немає зв'язку з сервером`;
  }
}
refreshHealth();
setInterval(refreshHealth, 10000);
