"use strict";
// Сторінка «Кластер»: репліки, вузли, пульт відмов.

const COMPONENT_LABELS = {
  mongos: "MongoDB: маршрутизатори", cfgrs: "MongoDB: config-сервери", shard1rs: "MongoDB: шард 1",
  shard2rs: "MongoDB: шард 2", shard3rs: "MongoDB: шард 3", elasticsearch: "Elasticsearch",
  redis: "Redis + Sentinel", neo4j: "Neo4j",
};
const STATUS_LABELS = { ok: "усе працює", degraded: "частково недоступний", down: "недоступний", unknown: "невідомо" };
const stateClass = (m) => !m.healthy ? "down"
  : ["PRIMARY", "master", "MASTER", "UP"].includes(m.state) ? "primary" : "secondary";

// Пульт відмов: вимкнення/ввімкнення «серверів» і окремих контейнерів (fashion/chaos.py)
const APP_SERVICES = { web: "вебвузол", "web-2": "вебвузол", generator: "генератор", reader: "фоновий читач" };
let chaos = null;           // { containers: [...] } або null, якщо пульт недоступний
let lastCluster = null;

async function chaosAction(path, label) {
  const note = document.getElementById("chaos-note");
  note.innerHTML = `<span class="loading">${esc(label)}…</span>`;
  try {
    const { data, ms } = await api(path, { method: "POST" });
    note.innerHTML = `✓ ${esc(label)}: ${esc((data.containers || [data.container]).join(", "))} · ${fmt(ms)} мс.
      Стан оновиться за 2–20 с (вибори первинного вузла, failover Redis).`;
  } catch (error) {
    note.innerHTML = `<span class="bad-text">${esc(label)}: ${esc(error.message)}</span>`;
  }
  refreshCluster();
}

async function refreshCluster() {
  const [cluster, ch, events] = await Promise.allSettled([
    api("/api/cluster"), api("/api/chaos/containers"),
    api("/api/logs?level=ERROR&level=WARNING&limit=8"),
  ]);
  if (!document.getElementById("cluster-nodes")) return;
  chaos = ch.status === "fulfilled" ? ch.value.data : null;
  if (cluster.status === "fulfilled") {
    lastCluster = cluster.value.data;
    showFlow("cluster", cluster.value.ms);
  } else {
    lastCluster = null;
    document.getElementById("cluster-summary").innerHTML =
      `<div class="error" style="grid-column:1/-1">Вебвузли не відповідають: ${esc(cluster.reason.message)}.
        Якщо вимкнено обидва вузли з вебсерверами (node1 і node3) — увімкніть один із них кнопкою нижче.</div>`;
  }
  renderCluster(lastCluster);
  const feed = document.getElementById("cluster-events");
  if (events.status === "fulfilled") {
    feed.innerHTML = events.value.data.entries.length ? events.value.data.entries.map((e) => logRow(e, new URLSearchParams())).join("")
      : `<p class="muted log-empty">Помилок і попереджень немає.</p>`;
  }
}

async function clusterPage() {
  view.innerHTML = `
    <h1 data-eyebrow="Реплікація　/　Чотири сервери">Кластер</h1>
    <p class="subtitle">Розміщення реплік по чотирьох «серверах» (node1–node4) і їхній стан щодві секунди.
      Кнопки на картках вимикають і вмикають цілий сервер або окремий контейнер — так демонструються відмова й відновлення.</p>
    <div id="cluster-summary" class="grid tiles4"></div>
    <p id="chaos-note" class="chaos-note muted"></p>
    <div id="cluster-nodes" class="nodes"></div>
    <div class="two-cols">
      <div><h2>Компоненти</h2><div id="cluster-components"></div></div>
      <div><h2>Останні помилки й попередження <a class="h-link" href="#/logs?level=ERROR&level=WARNING">усі логи →</a></h2>
        <div id="cluster-events" class="log-console compact"></div></div>
    </div>
    <details class="card scenarios"><summary><b>Сценарії демонстрації відмов</b></summary>
      <ol>
        <li><b>Падіння первинного вузла шарду.</b> Зупиніть <code>shard2</code> (PRIMARY) кнопкою ⏻. За ~10–12 с одна з реплік
          стає PRIMARY, запис триває; у «Логах» видно повтори генератора. Увімкніть — вузол повертається як SECONDARY і доганяє оплог.</li>
        <li><b>Вимкнення цілого сервера.</b> «Вимкнути сервер» на node2: зникають shard2 (P), репліки shard1, cfg-b, es02, redis-replica-2, sentinel-2, генератор.
          Кожен набір реплік зберігає більшість (2 з 3) — дані доступні. «Увімкнути» — усе відновлюється без втручання.</li>
        <li><b>Відмова Redis master.</b> Зупиніть <code>redis</code> на node1: Sentinel за ~5 с робить master одну з реплік (<code>redis-replica</code> або <code>redis-replica-2</code>),
          панель керування і кеш працюють далі; журнал логів дописує записи з буфера.</li>
        <li><b>Відмова вебвузла.</b> Вимкніть node1 (там <code>web</code>): балансувальник переводить запити на <code>web-2</code> — сторінка
          продовжує оновлюватися, у підписі «відповів вебвузол» видно web-2.</li>
        <li><b>Neo4j або Elasticsearch.</b> Зупиніть <code>neo4j</code>: рекомендації повертають 503, а зміни чекають у черзі outbox
          (лічильник «змін чекають проєкції»); після запуску черга спорожніє сама.</li>
        <li><b>Втрата більшості.</b> Вимкніть node2 і node3 одночасно: shard2 втрачає більшість і стає лише для читання — запис у нього
          зупиняється (так і має бути: краще відмовити, ніж втратити дані). Увімкніть один сервер — запис відновиться.</li>
      </ol></details>
    <h2>Відмова і відновлення: терміналом</h2>
    <p class="muted">Те саме без інтерфейсу: <code>sh docker/node.sh stop node2</code> / <code>sh docker/node.sh start node2</code>.</p>`;
  await refreshCluster();
  pageTimer = setInterval(refreshCluster, 2000);
}

function containerFor(host) {
  if (!chaos) return null;
  const service = host.split(":")[0];
  return chaos.containers.find((c) => c.service === service || c.name === service) || null;
}

function powerButton(c) {
  if (!c) return "";
  const running = c.state === "running";
  return `<button class="power ${running ? "on" : "off"}" title="${running ? "Зупинити" : "Запустити"} ${esc(c.service)}"
    data-container="${esc(c.name)}" data-verb="${running ? "stop" : "start"}" aria-label="${running ? "Зупинити" : "Запустити"} ${esc(c.service)}">⏻</button>`;
}

function renderCluster(d) {
  const nodes = ["node1", "node2", "node3", "node4"];
  if (d) {
    const counts = { ok: 0, degraded: 0, down: 0 };
    d.components.forEach((c) => { counts[c.status] = (counts[c.status] || 0) + 1; });
    document.getElementById("cluster-summary").innerHTML = `
      <div class="stat ok"><b>${counts.ok}</b><span>компонентів працюють повністю</span></div>
      <div class="stat ${counts.degraded ? "warn" : ""}"><b>${counts.degraded}</b><span>працюють без частини реплік</span></div>
      <div class="stat ${counts.down ? "bad" : ""}"><b>${counts.down}</b><span>недоступні</span></div>
      <div class="stat ${d.outbox_pending > 0 ? "warn" : ""}"><b>${fmt(Math.max(d.outbox_pending, 0))}</b>
        <span>змін чекають проєкції в Elasticsearch / Neo4j</span><small>відповів вебвузол ${esc(d.served_by)} · ${d.took_ms} мс</small></div>`;
  }
  document.getElementById("cluster-nodes").innerHTML = nodes.map((node) => {
    const members = d ? d.components.flatMap((c) => c.members.filter((m) => m.node === node).map((m) => ({ ...m, component: c.name }))) : [];
    const shown = new Set(members.map((m) => containerFor(m.host)?.name).filter(Boolean));
    const onNode = chaos ? chaos.containers.filter((c) => c.node === node) : [];
    // контейнери, яких немає серед реплік (вебвузли, генератор, читач, Neo4j, якщо стан не отримано)
    const extra = onNode.filter((c) => !shown.has(c.name));
    const runningAll = onNode.filter((c) => c.state === "running").length;
    const alive = members.filter((m) => m.healthy).length;
    const off = chaos ? runningAll === 0 : (members.length && alive === 0);
    const buttons = chaos ? `<div class="node-actions">
        ${runningAll ? `<button class="danger small" data-node="${node}" data-verb="stop">Вимкнути сервер</button>` : ""}
        ${runningAll < onNode.length ? `<button class="small" data-node="${node}" data-verb="start">Увімкнути</button>` : ""}</div>` : "";
    return `<div class="node ${off ? "off" : ""}"><h3>${esc(node)} <small>${chaos ? `${runningAll} з ${onNode.length} контейнерів` : `${alive} з ${members.length} працюють`}</small></h3>
      ${buttons}
      ${members.map((m) => `<div class="member ${stateClass(m)}" title="${esc(m.detail)}">
        <span>${esc(m.host.split(":")[0])}</span><b>${esc(m.state)} ${powerButton(containerFor(m.host))}</b>
        ${m.lag_s ? `<small>відставання ${m.lag_s} с</small>` : ""}</div>`).join("")}
      ${extra.map((c) => `<div class="member ${c.state === "running" ? "app" : "down"}">
        <span>${esc(c.service)}</span><b>${c.state === "running" ? esc(APP_SERVICES[c.service] || "працює") : "DOWN"} ${powerButton(c)}</b></div>`).join("")}
      </div>`;
  }).join("");
  document.querySelectorAll("#cluster-nodes [data-node]").forEach((b) => {
    b.onclick = () => {
      const verb = b.dataset.verb;
      if (verb === "stop" && !confirm(`Вимкнути всі контейнери сервера ${b.dataset.node}?`)) return;
      chaosAction(`/api/chaos/nodes/${b.dataset.node}/${verb}`, `${verb === "stop" ? "Вимкнення" : "Увімкнення"} ${b.dataset.node}`);
    };
  });
  document.querySelectorAll("#cluster-nodes [data-container]").forEach((b) => {
    b.onclick = () => chaosAction(`/api/chaos/containers/${b.dataset.container}/${b.dataset.verb}`,
      `${b.dataset.verb === "stop" ? "Зупинка" : "Запуск"} ${b.dataset.container.replace("fashion-", "")}`);
  });
  if (!chaos) {
    document.getElementById("chaos-note").textContent = document.getElementById("chaos-note").textContent ||
      "Пульт відмов недоступний (контейнер chaos не запущено) — керуйте вузлами з терміналу: sh docker/node.sh stop node2.";
  }
  if (d) {
    document.getElementById("cluster-components").innerHTML = table(
      [{ label: "Компонент" }, { label: "Стан" }, { label: "Подробиці" }],
      d.components.map((c) => `<tr><td>${esc(COMPONENT_LABELS[c.name] || c.name)}</td>
        <td><span class="status ${c.status}">${esc(STATUS_LABELS[c.status] || c.status)}</span></td>
        <td class="muted">${esc(c.detail)}</td></tr>`));
  }
}

