"use strict";
// Перемикання сторінок за адресою (#/...) та індикатор стану кластера в шапці. Підключається останнім.

async function route() {
  clearInterval(pageTimer);
  pageTimer = null;
  const [path, queryString] = (location.hash.slice(1) || "/collections").split("?");
  const params = new URLSearchParams(queryString || "");
  const [, section, id] = path.split("/");
  const navSection = section === "garments" ? "collections" : section;
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.section === navSection));
  showFlow(null);
  if (section === "monitor") return monitorPage();
  if (section === "collections") return id ? collectionPage(id) : collectionsPage(params);
  if (section === "garments" && id) return garmentPage(id);
  if (section === "designers") return id ? designerPage(id) : designersPage(params);
  if (section === "brands") return id ? brandPage(id) : brandsPage(params);
  if (section === "search") return searchPage(params);
  if (section === "analytics") return analyticsPage();
  if (section === "capacity") return capacityPage();
  if (section === "cluster") return clusterPage();
  if (section === "logs") return logsPage(params);
  location.hash = "#/monitor";
}

window.addEventListener("hashchange", route);
api("/api/meta").then(({ data }) => { meta = data; }).catch(() => {}).finally(route);

async function refreshHealth() {
  const el = document.getElementById("health");
  try {
    const { data } = await api("/api/cluster");
    const bad = data.components.filter((c) => c.status !== "ok");
    const down = bad.filter((c) => c.status === "down");
    el.className = `health ${down.length ? "down" : bad.length ? "degraded" : "ok"}`;
    el.innerHTML = `${down.length ? "○" : bad.length ? "◐" : "●"}&nbsp;${down.length ? `недоступно: ${down.length}` : bad.length ? `без частини реплік: ${bad.length}` : "усе працює"}<small>${esc(data.served_by)}</small>`;
    el.title = bad.length ? bad.map((c) => `${COMPONENT_LABELS[c.name] || c.name}: ${c.detail}`).join("\n") : "Усі компоненти працюють";
  } catch (error) {
    el.className = "health down";
    el.innerHTML = `○&nbsp;немає зв'язку з сервером`;
  }
}
refreshHealth();
setInterval(refreshHealth, 10000);
