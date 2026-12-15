#!/bin/sh
# Redis Sentinel: стежить за master "fashion" і, якщо 2 з 3 сентинелів не бачать його 5 с,
# призначає master-ом репліку. Адреси — фіксовані IP мережі redisnet (docker-compose.yml):
# з іменами контейнерів сентинел чекав на DNS зупиненого вузла, переходив у TILT і не
# виконував failover (розділ 12.6 звіту).
# Аргумент: власна IP-адреса, яку сентинел оголошує іншим.
# Конфіг створюється лише при першому запуску: Sentinel сам дописує в нього поточного master
# і епоху конфігурації, тож після перезапуску контейнера він пам'ятає результат failover.
IP="$1"
MASTER_IP="${REDIS_MASTER_IP:-172.28.10.11}"
CONF=/data/sentinel.conf
mkdir -p /data
if [ ! -f "$CONF" ]; then
  cat > "$CONF" <<CONF
port 26379
sentinel announce-ip $IP
sentinel monitor fashion $MASTER_IP 6379 2
sentinel down-after-milliseconds fashion 5000
sentinel failover-timeout fashion 20000
sentinel parallel-syncs fashion 1
CONF
fi
exec redis-sentinel "$CONF"
