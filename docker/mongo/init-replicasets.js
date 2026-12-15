// Ініціалізація наборів реплік: config-сервер і три шарди, по 3 члени на 3 різних «вузлах» (серверах).
// Запуск: mongosh --nodb --quiet /scripts/init-replicasets.js   (повторний запуск безпечний)
//
// Розміщення (розділ 12 звіту): кожен шард живе на 3 з 4 вузлів, і на кожному вузлі — своя
// комбінація шардів. Падіння будь-якого вузла лишає кожному набору 2 з 3 членів (більшість:
// запис триває), падіння будь-яких двох — щонайменше 1 копію кожного шарду (дані не втрачено).
//
//            node1         node2         node3         node4
//   cfgrs    cfg (P)       cfg-b                       cfg-c
//   shard1rs shard1 (P)    shard1-b      shard1-c
//   shard2rs               shard2 (P)    shard2-b      shard2-c
//   shard3rs shard3-c                    shard3 (P)    shard3-b
//
// (P) — бажаний первинний вузол: первинні вузли розкладено по різних серверах, щоб запис
// навантажував усі вузли, а не один. Пріоритети однакові (1): з priority 2 вузол, що повернувся
// після збою, сам забирав роль первинного ще до того, як наздогнав інших, і набір 10 с лишався
// без первинного (розділ 12.6 звіту). Тепер повернення ролі — окремий керований крок у кінці
// цього скрипта: решту вторинних «заморожуємо» і просимо первинний поступитися (stepDown) —
// обрати можуть лише бажаний вузол, перемикання займає частки секунди.
// Повторний запуск після збою: docker compose run --rm mongo-rs-init
//
// Наявний кластер (один член у наборі) розширюється онлайн: члени додаються по одному
// (правило MongoDB 4.4+: один голосуючий член за reconfig). Новий член має стан newlyAdded
// і не голосує, доки не завершить initial sync — копіювання даних з наявного члена.
const sets = [
  { id: "cfgrs", configsvr: true, members: ["cfg:27017", "cfg-b:27017", "cfg-c:27017"] },
  { id: "shard1rs", members: ["shard1:27017", "shard1-b:27017", "shard1-c:27017"] },
  { id: "shard2rs", members: ["shard2:27017", "shard2-b:27017", "shard2-c:27017"] },
  { id: "shard3rs", members: ["shard3:27017", "shard3-b:27017", "shard3-c:27017"] },
];
const PREFERRED_PRIMARY = 0;   // перший у списку

function isInitiated(admin) {
  try {
    return admin.runCommand({ replSetGetStatus: 1 }).ok === 1;
  } catch (error) {
    if (error.codeName === "NotYetInitialized" || error.code === 94) return false;
    throw error;
  }
}

function priorityOf(set, host) {
  return 1;
}

// Повертає роль первинного бажаному вузлу, якщо він живий і наздогнав первинний (лаг < 2 с)
function restorePreferredPrimary(set) {
  const preferred = set.members[PREFERRED_PRIMARY];
  const admin = connectToPrimary(set);
  const status = admin.runCommand({ replSetGetStatus: 1 });
  const primary = status.members.find((m) => m.stateStr === "PRIMARY");
  const target = status.members.find((m) => m.name === preferred);
  if (!primary || primary.name === preferred) return;
  if (!target || target.stateStr !== "SECONDARY" || primary.optimeDate - target.optimeDate > 2000) {
    print(`${set.id}: ${preferred} ще не готовий стати первинним (${target ? target.stateStr : "немає"})`);
    return;
  }
  for (const m of status.members) {
    if (m.name !== preferred && m.stateStr === "SECONDARY") new Mongo(m.name).getDB("admin").runCommand({ replSetFreeze: 30 });
  }
  try {
    admin.runCommand({ replSetStepDown: 30, secondaryCatchUpPeriodSecs: 10 });
  } catch (error) {
    // з'єднання з колишнім первинним рветься під час stepDown — це очікувано
  }
  const started = Date.now();
  let now = null;
  while (Date.now() - started < 30000) {
    try {
      const hello = new Mongo(preferred).getDB("admin").runCommand({ hello: 1 });
      if (hello.primary) { now = hello.primary; if (now === preferred) break; }
    } catch (error) { /* вибори ще тривають */ }
    sleep(200);
  }
  print(`${set.id}: вибори завершено за ${Date.now() - started} мс`);
  for (const m of status.members) {
    if (m.name !== preferred) {
      try { new Mongo(m.name).getDB("admin").runCommand({ replSetFreeze: 0 }); } catch (error) { /* недоступний */ }
    }
  }
  print(`${set.id}: роль первинного передано ${primary.name} -> ${now}`);
}

function connectToPrimary(set) {
  for (let attempt = 0; attempt < 120; attempt++) {
    for (const host of set.members) {
      try {
        const admin = new Mongo(host).getDB("admin");
        const hello = admin.runCommand({ hello: 1 });
        if (hello.isWritablePrimary) return admin;
        if (hello.primary) return new Mongo(hello.primary).getDB("admin");
      } catch (error) {
        // вузол ще стартує або недоступний — пробуємо інший
      }
    }
    sleep(1000);
  }
  throw new Error(`${set.id}: первинний вузол не знайдено`);
}

for (const set of sets) {
  const first = new Mongo(set.members[0]).getDB("admin");
  if (!isInitiated(first)) {
    const config = {
      _id: set.id,
      members: set.members.map((host, i) => ({ _id: i, host, priority: priorityOf(set, host) })),
    };
    if (set.configsvr) config.configsvr = true;
    first.runCommand({ replSetInitiate: config });
    print(`${set.id}: набір реплік створено (${set.members.join(", ")})`);
  }

  let admin = connectToPrimary(set);
  for (const host of set.members) {
    const config = admin.runCommand({ replSetGetConfig: 1 }).config;
    if (config.members.some((m) => m.host === host)) continue;
    const nextId = Math.max(...config.members.map((m) => m._id)) + 1;
    config.members.push({ _id: nextId, host, priority: priorityOf(set, host) });
    config.version += 1;
    delete config.term;   // term виставляє первинний вузол
    const result = admin.runCommand({ replSetReconfig: config, maxTimeMS: 120000 });
    if (result.ok !== 1) throw new Error(`${set.id}: не вдалося додати ${host}: ${tojson(result)}`);
    print(`${set.id}: додано член ${host} (initial sync з наявних членів)`);
    admin = connectToPrimary(set);
  }

  // Пріоритети: однакові (виправляє старі конфігурації з priority 2)
  const config = admin.runCommand({ replSetGetConfig: 1 }).config;
  let changed = false;
  for (const member of config.members) {
    const priority = priorityOf(set, member.host);
    if (member.priority !== priority) {
      member.priority = priority;
      changed = true;
    }
  }
  if (changed) {
    config.version += 1;
    delete config.term;   // term виставляє первинний вузол
    admin.runCommand({ replSetReconfig: config, maxTimeMS: 120000 });
    print(`${set.id}: пріоритети оновлено`);
  }
  restorePreferredPrimary(set);
  const status = connectToPrimary(set).runCommand({ replSetGetStatus: 1 });
  print(`${set.id}: ` + status.members.map((m) => `${m.name}=${m.stateStr}`).join(", "));
}
