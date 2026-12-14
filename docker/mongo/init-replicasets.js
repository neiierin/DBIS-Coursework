// Ініціалізація наборів реплік кластера: config-сервер і три шарди (по одному вузлу кожен).
// Запуск: mongosh --nodb --quiet /scripts/init-replicasets.js   (повторний запуск безпечний)
const sets = [
  { id: "cfgrs", host: "cfg:27017", configsvr: true },
  { id: "shard1rs", host: "shard1:27017" },
  { id: "shard2rs", host: "shard2:27017" },
  { id: "shard3rs", host: "shard3:27017" },
];

function isInitiated(admin) {
  try {
    return admin.runCommand({ replSetGetStatus: 1 }).ok === 1;
  } catch (error) {
    if (error.codeName === "NotYetInitialized" || error.code === 94) return false;
    throw error;
  }
}

for (const set of sets) {
  const admin = new Mongo(set.host).getDB("admin");
  if (!isInitiated(admin)) {
    const config = { _id: set.id, members: [{ _id: 0, host: set.host }] };
    if (set.configsvr) config.configsvr = true;
    admin.runCommand({ replSetInitiate: config });
    print(`${set.id}: набір реплік створено`);
  }
  for (let attempt = 0; attempt < 60; attempt++) {
    if (admin.runCommand({ hello: 1 }).isWritablePrimary) break;
    sleep(1000);
  }
  print(`${set.id}: первинний вузол готовий`);
}
