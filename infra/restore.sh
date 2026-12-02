#!/usr/bin/env bash
# 恢复演练：把 dump 恢复到指定数据库名（默认 beacon_restore_drill），并把文件包解到指定目录。
# 用法：infra/restore.sh <dump 文件> [目标库名] [文件包] [目标目录]
set -euo pipefail
DUMP="${1:?用法: restore.sh <dump> [目标库] [tgz] [目录]}"
DB="${2:-beacon_restore_drill}"
TGZ="${3:-}"
DIR="${4:-}"
# 只允许恢复到演练库：库名限定为小写标识符，且不能是工作库、测试库或系统库。
if ! [[ "$DB" =~ ^[a-z_][a-z0-9_]{0,62}$ ]]; then echo "目标库名无效：$DB" >&2; exit 2; fi
case "$DB" in beacon|beacon_test|postgres|template0|template1)
  echo "拒绝覆盖 $DB：恢复演练只能写入单独的库" >&2; exit 2;;
esac
if [ "${BEACON_RESTORE_CONFIRM:-}" != "$DB" ]; then
  if [ -t 0 ]; then
    read -r -p "将删除并重建数据库 $DB，输入库名确认：" answer
    [ "$answer" = "$DB" ] || { echo "未确认，已取消" >&2; exit 1; }
  else
    echo "非交互运行需设置 BEACON_RESTORE_CONFIRM=$DB" >&2; exit 1
  fi
fi
docker exec beacon-postgres psql -U beacon -d postgres -qc "DROP DATABASE IF EXISTS \"$DB\";" -c "CREATE DATABASE \"$DB\" OWNER beacon;"
docker exec -i beacon-postgres pg_restore -U beacon -d "$DB" --no-owner < "$DUMP"
docker exec beacon-postgres psql -U beacon -d "$DB" -Atc "select count(*) from information_schema.tables where table_schema='public';" | sed 's/^/tables restored: /'
if [ -n "$TGZ" ] && [ -n "$DIR" ]; then mkdir -p "$DIR"; tar -xzf "$TGZ" -C "$DIR"; echo "files restored to $DIR: $(find "$DIR" -type f | wc -l | tr -d ' ') files"; fi
echo "restore drill done into database $DB"
