#!/usr/bin/env bash
# 等待线上锁释放后，补抓 acct1 2026-11-25~11-29 的京准通花费，并触发利润整段重算。
# 背景：2026-11-30 该段抓取遇到京东连接挂起，四路报表全失败，
#       fetch_into_cache 误把它写成 noSpend=0 的空表缓存；这里重新抓一次。
set -u

BASE=http://127.0.0.1:8011
LOG=/tmp/acct1_backfill.log
CACHE=/opt/jd-roi/docker-data/reports/paycomm_spend_acct1_2026-11-25_2026-11-29.json

log() { echo "[$(date '+%F %T')] $*" >>"$LOG"; }

log "start: 等锁释放后补抓 acct1 2026-11-25~2026-11-29"

started=0
for _ in $(seq 1 180); do
  resp=$(curl -s -X POST "$BASE/api/paycomm/spend/run?account=acct1&start=2026-11-25&end=2026-11-29&force=1")
  case "$resp" in
    *'"ok":true'*) started=1; log "已启动抓取: $resp"; break ;;
  esac
  sleep 30
done
if [ "$started" != 1 ]; then
  log "启动失败：锁一直被占用，退出"
  exit 1
fi

for _ in $(seq 1 120); do
  s=$(curl -s "$BASE/api/paycomm/spend/status")
  case "$s" in
    *'"active":false'*) log "抓取结束: $s"; break ;;
  esac
  sleep 15
done

verdict=$(python3 - "$CACHE" <<'PY'
import json, sys
p = sys.argv[1]
try:
    d = json.load(open(p))
except Exception as exc:
    print(f"missing|{exc}")
    raise SystemExit(0)
t = (d.get("spend") or {}).get("totals") or {}
errs = list((t.get("sourceErrors") or {}).keys())
rows = len(d.get("rows") or [])
print(f"ok|rows={rows}|total={t.get('total')}|errors={errs}" if rows and not d.get("noSpend")
      else f"bad|rows={rows}|total={t.get('total')}|noSpend={d.get('noSpend')}|errors={errs}")
PY
)
log "缓存校验: $verdict"

case "$verdict" in
  ok\|*) ;;
  *) log "抓取结果仍不可用，未触发重算（避免把 0 花费算进利润表）"; exit 1 ;;
esac

resp=$(curl -s -X POST "$BASE/api/profit/run?account=all&start=2026-11-01&end=2026-11-29&force=1")
log "已触发利润重算: $resp"

for _ in $(seq 1 120); do
  s=$(curl -s "$BASE/api/profit/status?rows=0")
  case "$s" in
    *'"active":false'*)
      case "$s" in
        *'"error":null'*) log "重算完成: $s";;
        *) log "重算结束但报错: $s";;
      esac
      break ;;
  esac
  sleep 15
done

log "done"
