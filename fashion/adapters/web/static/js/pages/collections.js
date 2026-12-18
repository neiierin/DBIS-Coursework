"use strict";
// Сторінки «Колекції», картка колекції і картка моделі одягу.

async function collectionsPage(params) {
  const state = {
    season: params.get("season") || "", year: params.get("year") || "",
    style: params.get("style") || "", page: Number(params.get("page") || 0),
  };
  const size = 20;
  view.innerHTML = `
    <h1 data-eyebrow="Архів показів　/　MongoDB">Колекції</h1>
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
        <div class="hero-text"><h1 data-eyebrow="Колекція">${esc(c.title)}</h1>
          <p class="subtitle">${season(c)} ${c.year} · ${brandLink(data.brand)}</p></div></div>
      <div class="card detail"><dl>
        <dt>Бренд</dt><dd>${brandLink(data.brand)} <span class="muted">(${esc(data.brand.style_category)})</span></dd>
        <dt>Дизайнери</dt><dd>${data.designers.map(designerLink).join(", ") || "—"}</dd>
        <dt>Сезон</dt><dd>${esc(seasonLabel(c.season))} ${c.year}</dd>
        <dt>Концепція</dt><dd class="text">${esc(c.concept_description)}</dd>
        <dt>Прес-реліз показу</dt><dd class="text">${esc(c.press_release)}</dd>
        ${c.critic_review ? `<dt>Коментар критика</dt><dd class="text"><blockquote class="review">${esc(c.critic_review)}</blockquote></dd>` : ""}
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
        <div class="hero-text"><h1 data-eyebrow="Модель одягу">${esc(g.name)}</h1>
          <p class="subtitle">${esc(g.type)} · ${esc(g.material)}</p></div></div>
      <div class="card detail"><dl>
        <dt>Колекція</dt><dd>${collectionLink(c)} · ${season(c)} ${c.year}</dd>
        <dt>Бренд</dt><dd>${brandLink(data.brand)} <span class="muted">(${esc(data.brand.style_category)})</span></dd>
        <dt>Відео показу</dt><dd><a href="${esc(c.video_url)}" target="_blank" rel="noopener">▶ дивитися показ</a></dd>
      </dl></div>
      <h2>Рекомендації: речі з тієї ж колекції (${rec.same_collection_garments.length})</h2>
      ${garmentCards(rec.same_collection_garments, "Інших речей у колекції немає.")}
      <h2>Рекомендації: схожі бренди</h2>${graphSection(rec, "similar_brands", () => similarBrandsTable(rec.similar_brands))}`;
    showFlow("garment", ms);
  } catch (error) { fail(error); }
}

