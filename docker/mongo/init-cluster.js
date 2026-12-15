// Додає шарди до кластера через mongos. Шардування колекцій робить застосунок
// (міграція 001, fashion/migrations.py), бо ключі шардування — частина моделі даних.
// Запуск: mongosh --host mongos:27017 --quiet /scripts/init-cluster.js   (повторний запуск безпечний)
//
// Рядок підключення шарду містить усі члени набору реплік. Для вже доданого шарду mongos
// сам оновлює список членів у config.shards, коли набір реплік розширюється (rs.add).
const admin = db.getSiblingDB("admin");
const existing = admin.runCommand({ listShards: 1 }).shards.map((shard) => shard._id);

for (const name of ["shard1rs", "shard2rs", "shard3rs"]) {
  if (existing.includes(name)) continue;
  const prefix = name.replace("rs", "");
  const host = `${name}/${prefix}:27017,${prefix}-b:27017,${prefix}-c:27017`;
  admin.runCommand({ addShard: host, name });
  print(`${name}: шард додано`);
}
for (const shard of admin.runCommand({ listShards: 1 }).shards) {
  print(`${shard._id}: ${shard.host}`);
}
