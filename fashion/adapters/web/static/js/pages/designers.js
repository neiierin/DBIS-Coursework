"use strict";
// Сторінки «Дизайнери» і картка дизайнера.

async function designersPage(params) {
  const page = Number(params.get("page") || 0);
  const order = params.get("order") || "new";
  const size = 24;
  loading();
  try {
    const { data, ms } = await api(`/api/designers?page=${page}&size=${size}&order=${order}`);
    view.innerHTML = `<div class="page-head"><h1 data-eyebrow="Довідник　/　Дизайнери">Дизайнери</h1>${orderSwitch("designers", order)}</div>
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
        <div class="hero-text"><h1 data-eyebrow="Дизайнер">${esc(d.name)}</h1><p class="subtitle"><span class="tag">${esc(d.style)}</span></p></div></div>
      <div class="card text">${esc(d.biography)}</div>
      <h2>Колекції (${data.collections.length})</h2>${collectionCards(data.collections)}
      <h2>Колаборації${isUnavailable(data, "collaborations") ? "" : ` (${data.collaborations.length})`}</h2>
      <p class="muted">Дизайнери, з якими разом створено колекції (граф Neo4j).</p>
      ${graphSection(data, "collaborations", () => collaborationsTable(data.collaborations))}`;
    showFlow("designer", ms);
  } catch (error) { fail(error); }
}

