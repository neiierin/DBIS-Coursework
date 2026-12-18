"use strict";
// Картки і таблиці, які повторюються на кількох сторінках.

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
      <div class="photo">${coverSvg(c)}</div>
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

// Розділ, що спирається на допоміжне сховище (граф Neo4j). Якщо воно недоступне, API
// позначає розділ у data.unavailable — показуємо повідомлення замість (хибного) «нічого немає»
const isUnavailable = (data, section) => (data.unavailable || []).includes(section);
function unavailableNotice(data) {
  return `<div class="notice">⚠ ${esc(data.unavailable_message)}</div>`;
}
function graphSection(data, section, render) {
  return isUnavailable(data, section) ? unavailableNotice(data) : render();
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
