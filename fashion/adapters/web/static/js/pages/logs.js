"use strict";
// Сторінка «Логи»: журнал усіх процесів і рівні логування.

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
    view.innerHTML = `<h1 data-eyebrow="Сервісне вікно　/　Журнал подій">Логи</h1><div class="error">Redis не підключено — спільний журнал недоступний. Логи є у файлах ./logs/*.log.</div>`;
    return;
  }
  view.innerHTML = `
    <h1 data-eyebrow="Сервісне вікно　/　Журнал подій">Логи</h1>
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

