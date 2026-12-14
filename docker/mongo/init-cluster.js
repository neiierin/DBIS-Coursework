// Додає шарди до кластера через mongos. Шардування колекцій робить застосунок
// (fashion/adapters/outbound.py, init_mongo_sharding), бо ключі шардування — частина моделі даних.
// Запуск: mongosh --host mongos:27017 --quiet /scripts/init-cluster.js   (повторний запуск безпечний)
const admin = db.getSiblingDB("admin");
const existing = admin.runCommand({ listShards: 1 }).shards.map((shard) => shard._id);

for (const [name, host] of [
  ["shard1rs", "shard1rs/shard1:27017"],
  ["shard2rs", "shard2rs/shard2:27017"],
  ["shard3rs", "shard3rs/shard3:27017"],
]) {
  if (!existing.includes(name)) {
    admin.runCommand({ addShard: host, name });
    print(`${name}: шард додано`);
  }
}
print("Шарди кластера: " + admin.runCommand({ listShards: 1 }).shards.map((s) => s._id).join(", "));
