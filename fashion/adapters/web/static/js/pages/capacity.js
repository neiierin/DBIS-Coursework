"use strict";
// Сторінка «Вузькі місця»: пропускна здатність кожного шару, виміряна командою capacity.

async function capacityPage() {
  view.innerHTML = `
    <h1 data-eyebrow="Bottlenecks　/　Пропускна здатність">Вузькі місця</h1>
    <p class="subtitle">Кожен шар навантажено окремо «до упору» (замкнений цикл, без інших навантажень):
      скільки операцій за секунду він витримує. Зверху — найширше місце, внизу — найвужче.</p>
    <div id="capacity"><p class="loading">Завантаження…</p></div>`;
  try {
    const { data, ms } = await api("/api/capacity");
    renderCapacity(data);
    showFlow("capacity", ms);
  } catch (error) {
    document.getElementById("capacity").innerHTML = `<div class="error">${esc(error.message)}</div>`;
  }
}

function renderCapacity(report) {
  const layers = [...report.layers].sort((a, b) => b.ops_per_s - a.ops_per_s);   // широке -> вузьке
  const values = layers.map((l) => Math.max(1, l.ops_per_s));
  const lo = Math.log10(Math.min(...values)), hi = Math.log10(Math.max(...values));
  const width = (v) => 14 + 86 * ((Math.log10(Math.max(1, v)) - lo) / Math.max(0.001, hi - lo));
  const narrowest = layers[layers.length - 1], widest = layers[0];
  const by = Object.fromEntries(layers.map((l) => [l.key, l]));
  const rate = (key) => (by[key] ? `${fmt(by[key].ops_per_s)} ${by[key].unit}` : "—");
  const latency = (l) => (l.p50_ms == null ? "середнє за 15 с" : `p50 ${fmt(l.p50_ms, 1)} · p95 ${fmt(l.p95_ms, 1)} мс`);

  document.getElementById("capacity").innerHTML = `
    <div class="grid">
      <div class="stat"><b>${rate("generator")}</b><span>максимальна швидкість запису (весь конвеєр)</span></div>
      <div class="stat"><b>${rate("es_search")}</b><span>пошук без кешу (Elasticsearch)</span></div>
      <div class="stat"><b>${rate("api_search_cached")}</b><span>пошук із кешем Redis через API</span></div>
      <div class="stat warn"><b>${fmt(narrowest.ops_per_s)}/с</b><span>найвужче: ${esc(narrowest.name)}</span></div>
    </div>
    <div class="funnel">
      ${layers.map((l) => `
        <div class="funnel-row ${l === narrowest ? "narrowest" : l === widest ? "widest" : ""}">
          <div class="funnel-label"><b>${esc(l.name)}</b><small>${esc(l.bound)}</small></div>
          <div class="funnel-track"><div class="funnel-bar" style="width:${width(l.ops_per_s)}%">
            ${fmt(l.ops_per_s)} <small>${esc(l.unit)}</small></div></div>
          <div class="funnel-meta">${latency(l)}${l.errors ? ` · помилок ${fmt(l.errors)}` : ""}
            ${l.theoretical_ops_per_s ? `<br>сервер, теоретично: ~${fmt(l.theoretical_ops_per_s)}/с` : ""}</div>
        </div>`).join("")}
    </div>
    <p class="muted">Ширина — логарифмічна шкала (значення відрізняються в тисячі разів).
      Виміряно ${esc(report.measured_at)}, по ${report.seconds} с на шар; клієнт навантаження — ${esc(report.client)}.
      Усі «сервери» — контейнери на одному комп'ютері (${report.cpus} ядер), тож шари конкурують за ті самі CPU і диск.</p>
    <h2>Чому саме так і як розширити</h2>
    ${table([{ label: "Шар" }, { label: "Пропускна здатність", num: true }, { label: "Що обмежує" }, { label: "Як розширити" }],
      [...layers].reverse().map((l) => `<tr><td><b>${esc(l.name)}</b><br><span class="tag season">${esc(l.bound)}</span></td>
        <td class="num">${fmt(l.ops_per_s)}<br><span class="muted">${esc(l.unit)}</span></td>
        <td class="muted">${esc(l.why)}</td><td>${esc(l.scale)}</td></tr>`))}
    <p class="muted">Оновити цифри: <code>docker compose run --rm tools python -m fashion.main capacity</code></p>`;
}
