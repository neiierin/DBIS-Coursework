#!/bin/sh
# Імітація вимкнення / ввімкнення «сервера»: зупиняє або запускає всі контейнери з міткою
# fashion.node=<вузол>. Так перевіряється, що система переживає втрату цілого сервера,
# незалежно від того, скільки шардів і реплік на ньому жило.
#   sh docker/node.sh stop node2
#   sh docker/node.sh start node2
#   sh docker/node.sh list
set -e
ACTION="$1"
NODE="$2"
PROJECT="${COMPOSE_PROJECT_NAME:-dbis-coursework}"
FILTER="--filter label=com.docker.compose.project=$PROJECT"
case "$ACTION" in
  stop)
    IDS=$(docker ps -q $FILTER --filter "label=fashion.node=$NODE")
    [ -n "$IDS" ] || { echo "На вузлі $NODE немає запущених контейнерів"; exit 0; }
    docker stop -t 2 $IDS >/dev/null
    echo "$(date +%T) вузол $NODE вимкнено:"; docker ps -a $FILTER --filter "label=fashion.node=$NODE" --format '  {{.Names}} {{.Status}}'
    ;;
  start)
    IDS=$(docker ps -aq $FILTER --filter "label=fashion.node=$NODE")
    docker start $IDS >/dev/null
    echo "$(date +%T) вузол $NODE увімкнено:"; docker ps $FILTER --filter "label=fashion.node=$NODE" --format '  {{.Names}} {{.Status}}'
    ;;
  list)
    docker ps -a $FILTER --format '{{.Label "fashion.node"}}\t{{.Names}}\t{{.Status}}' | grep -v '^\s' | sort
    ;;
  *)
    echo "Використання: sh docker/node.sh stop|start <node1..node4> | list"; exit 1
    ;;
esac
