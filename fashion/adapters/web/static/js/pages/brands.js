"use strict";
// Сторінки «Бренди» і картка бренду.

async function brandsPage(params) {
  const page = Number(params.get("page") || 0);
  const order = params.get("order") || "new";
  const size = 24;
  loading();
  try {
    const { data, ms } = await api(`/api/brands?page=${page}&size=${size}&order=${order}`);
    view.innerHTML = `<div class="page-head"><h1 data-eyebrow="Довідник　/　Модні доми">Бренди</h1>${orderSwitch("brands", order)}</div>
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
        <div class="hero-text"><h1 data-eyebrow="Модний дім">${esc(data.brand.name)}</h1>
          <p class="subtitle"><span class="tag">${esc(data.brand.style_category)}</span></p></div></div>
      <div class="card person">${avatarSvg(head, 64)}
        <div><span class="muted">Головний дизайнер</span><br>${designerLink(head)}
          <p class="text">${esc(head.biography)}</p></div></div>
      <h2>Колекції бренду (${data.collections.length})</h2>${collectionCards(data.collections)}
      <h2>Колаборації головного дизайнера${isUnavailable(data, "collaborations") ? "" : ` (${data.collaborations.length})`}</h2>
      ${graphSection(data, "collaborations", () => collaborationsTable(data.collaborations))}
      <h2>Схожі бренди</h2>
      <p class="muted">Спершу та сама стилістика, далі — більше спільних дизайнерів (граф Neo4j).</p>
      ${graphSection(recommendations.data, "similar_brands", () => similarBrandsTable(recommendations.data.similar_brands))}`;
    showFlow("brand", Math.max(ms, recommendations.ms));
  } catch (error) { fail(error); }
}

