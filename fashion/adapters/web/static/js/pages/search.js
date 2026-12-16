"use strict";
// Сторінка «Пошук»: Elasticsearch і кеш Redis.

async function searchPage(params) {
  const q = params.get("q") || "";
  const types = params.getAll("type");
  const checked = (t) => (!types.length || types.includes(t) ? "checked" : "");
  view.innerHTML = `
    <h1 data-eyebrow="Elasticsearch　/　Redis-кеш">Повнотекстовий пошук</h1>
    <p class="subtitle">Концепції колекцій, прес-релізи показів, коментарі критиків і біографії дизайнерів (Elasticsearch, допускає помилки).
      Запит нормалізується (регістр, закінчення, порядок слів) і кешується в Redis на 60 с.
      Фразу в лапках — «тримає увесь показ» — шукають дослівно; вставлене ціле речення без лапок теж знаходиться першим.</p>
    <form class="filters" id="search-form">
      <label style="flex:1">Запит<input name="q" value="${esc(q)}" placeholder="напр. вишивка, весна-літо 2024, «тримає увесь показ»" autofocus></label>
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

