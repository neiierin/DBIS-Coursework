"use strict";
// Спільне для всіх сторінок: запити до API, шлях запиту внизу сторінки, таблиці, посилання.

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
