"use strict";
// Сторінка «Панель керування»: швидкість генератора і читача, графіки.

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
    view.innerHTML = `<h1 data-eyebrow="Стан системи　/　Оновлення щосекунди">Панель керування</h1><div class="error">Redis не підключено — панель недоступна.</div>`;
    return;
  }
  view.innerHTML = `
    <h1 data-eyebrow="Стан системи　/　Оновлення щосекунди">Панель керування</h1>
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
      <span>записів у пакетах, повторених після збою</span></div>
    ${d.memory_available_mb == null ? "" : `<div class="stat ${d.memory_available_mb < d.memory_pause_below_mb ? "bad" : "ok"}">
      <b>${fmt(d.memory_available_mb / 1024, 1)} ГБ</b><span>вільної оперативної пам'яті</span>
      <small>${d.memory_available_mb < d.memory_pause_below_mb ? "запис на паузі" : "запис іде"} · межа паузи
        ${fmt(d.memory_pause_below_mb)} МБ · пауз: ${fmt(d.generator_memory_pauses)}</small></div>`}`;

  const write = document.getElementById("chart-write"), read = document.getElementById("chart-read");
  lineChart(write, d.history, "write_rate", "#85253c", d.rates.generator);
  lineChart(read, d.history, "read_rate", "#216653", d.rates.reader);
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

