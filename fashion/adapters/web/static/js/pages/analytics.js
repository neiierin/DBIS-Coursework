"use strict";
// Сторінка «Шарди і map-reduce».

async function analyticsPage() {
  view.innerHTML = `
    <h1 data-eyebrow="MapReduce　/　Три шарди MongoDB">Шарди і map-reduce</h1>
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
      + `<p class="muted">designers і brands шардуються за хешованим _id: кожен шард тримає приблизно третину.</p>`;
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

