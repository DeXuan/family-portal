#!/bin/bash
# ============================================================
# family-portal 全面自动化验收（在部署节点上执行）
#   用法: bash scripts/verify_all.sh
#   前提: 服务已部署并运行在 127.0.0.1:8001；nginx 网关 443
# 结果: 每条 PASS/FAIL，最后输出 PASS=n FAIL=n RESULT=...
# 说明: 会创建并删除临时测试卡片；第 7 段会重启服务验证韧性
# ============================================================
API="http://127.0.0.1:8001/api/v1"
GW="https://127.0.0.1"
PASS=0; FAIL=0
ok()   { PASS=$((PASS+1)); echo "  PASS  $1"; }
bad()  { FAIL=$((FAIL+1)); echo "  FAIL  $1"; }
chk()  { if [ "$2" = "$3" ]; then ok "$1 ($2)"; else bad "$1 (期望 $3 实际 $2)"; fi; }
code() { curl -s -o /dev/null -w "%{http_code}" "$1"; }

echo "################ 1. 单元与集成测试 ################"
if [ -d /tmp/portal-test ]; then
  cd /tmp/portal-test
  PYOUT=$(/mnt/fast/family-portal-venv/bin/python -m pytest 2>&1)
  R1=$(echo "$PYOUT" | grep -oE "[0-9]+ passed" | tail -1)
  echo "  pytest: $R1"
  case "$R1" in "43 passed") ok "pytest 全量用例（43）";; *) bad "pytest 全量用例 ($R1)";; esac
else
  echo "  SKIP  pytest（/tmp/portal-test 不存在；先 tar 上传代码与 tests 可启用）"
fi
{
  if /mnt/fast/family-portal-venv/bin/python -m ruff --version >/dev/null 2>&1; then
    if /mnt/fast/family-portal-venv/bin/python -m ruff check . >/dev/null 2>&1; then ok "ruff lint"; else bad "ruff lint"; fi
  else
    echo "  SKIP  ruff 未安装（CI 中已覆盖）"
  fi
}

echo "################ 2. API 功能矩阵 ################"
for p in /health/live /meta /service-cards /health/snapshot /health/summary /uptime "/health/history/adguard?hours=24" /metrics /health/collector; do
  chk "GET $p" "$(code "$API$p")" "200"
done
chk "GET /uptime?days=90"        "$(code "$API/uptime?days=90")" "200"
chk "GET /uptime?days=0 (422)"    "$(code "$API/uptime?days=0")" "422"
chk "GET /uptime?days=91 (422)"   "$(code "$API/uptime?days=91")" "422"
chk "history hours=168"           "$(code "$API/health/history/adguard?hours=168")" "200"
chk "history hours=0 (422)"       "$(code "$API/health/history/adguard?hours=0")" "422"
chk "history hours=169 (422)"     "$(code "$API/health/history/adguard?hours=169")" "422"
chk "未匹配路由 404"               "$(code "$API/nope")" "404"
chk "方法不允许 405"               "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$API/health/live")" "405"

# --- 404 信封 ---
E404=$(curl -s "$API/nope")
echo "$E404" | grep -q '"code":404' && echo "$E404" | grep -q '"data":null' && ok "404 统一信封" || bad "404 统一信封 ($E404)"

# --- CRUD 全生命周期（含 description/maintenance/category/order/乐观锁） ---
BIZ="verify-tmp-$$"
CREATE=$(curl -s -X POST "$API/service-cards" -H "Content-Type: application/json" \
  -d "{\"name\":\"验收临时卡\",\"url\":\"http://127.0.0.1:9/\",\"biz_id\":\"$BIZ\",\"description\":\"自动化验收\",\"category\":\"验收\",\"order\":999,\"maintenance\":true}")
CID=$(echo "$CREATE" | python3 -c "import json,sys; print(json.load(sys.stdin)['data']['id'])" 2>/dev/null)
[ -n "$CID" ] && ok "POST 创建卡片" || bad "POST 创建卡片 ($CREATE)"
echo "$CREATE" | grep -q '"description":"自动化验收"' && ok "创建返回 description" || bad "创建返回 description"
echo "$CREATE" | grep -q '"maintenance":true' && ok "创建返回 maintenance" || bad "创建返回 maintenance"

VER=$(curl -s "$API/service-cards?include_disabled=true" | python3 -c "import json,sys; print([c['version'] for c in json.load(sys.stdin)['data'] if c['id']=='$CID'][0])")
UPD=$(curl -s -X PUT "$API/service-cards/$CID" -H "Content-Type: application/json" -d "{\"name\":\"验收改名\",\"maintenance\":false,\"version\":$VER}")
echo "$UPD" | grep -q '"name":"验收改名"' && ok "PUT 更新名称" || bad "PUT 更新名称"
echo "$UPD" | grep -q '"maintenance":false' && ok "PUT 关闭维护" || bad "PUT 关闭维护"
chk "乐观锁冲突 409" "$(curl -s -o /dev/null -w '%{http_code}' -X PUT "$API/service-cards/$CID" -H 'Content-Type: application/json' -d '{"name":"x","version":0}')" "409"
chk "非法 status 400" "$(curl -s -o /dev/null -w '%{http_code}' -X PUT "$API/service-cards/$CID" -H 'Content-Type: application/json' -d '{"status":"BAD"}')" "400"
chk "非法 URL 422" "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$API/service-cards" -H 'Content-Type: application/json' -d '{"name":"x","url":"ftp://a"}')" "422"
chk "DELETE 卡片" "$(curl -s -o /dev/null -w '%{http_code}' -X DELETE "$API/service-cards/$CID")" "200"

# --- 维护模式采集跳过（用临时卡）---
BIZ2="verify-maint-$$"
C2=$(curl -s -X POST "$API/service-cards" -H "Content-Type: application/json" \
  -d "{\"name\":\"验收维护卡\",\"url\":\"http://127.0.0.1:9/\",\"biz_id\":\"$BIZ2\",\"maintenance\":true}")
CID2=$(echo "$C2" | python3 -c "import json,sys; print(json.load(sys.stdin)['data']['id'])" 2>/dev/null)
COLLECT=$(curl -s -X POST "$API/health/collect")
echo "$COLLECT" | python3 -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if '$BIZ2' not in d['data'] else 1)" && ok "采集跳过维护卡" || bad "采集跳过维护卡"
SNAP=$(curl -s "$API/health/snapshot")
echo "$SNAP" | python3 -c "import json,sys; d={x['service_id']:x for x in json.load(sys.stdin)['data']}; sys.exit(0 if d.get('$BIZ2',{}).get('status')=='MAINTENANCE' else 1)" && ok "快照显示 MAINTENANCE" || bad "快照显示 MAINTENANCE"
curl -s -X DELETE "$API/service-cards/$CID2" >/dev/null

# --- 汇总一致性 ---
SUMMARY=$(curl -s "$API/health/summary")
echo "$SUMMARY" | python3 -c "
import json,sys
d=json.load(sys.stdin)['data']
assert d['total']==d['online']+d['degraded']+d['offline']+d['unknown']+d['maintenance'], d
" && ok "汇总各状态之和 = total" || bad "汇总各状态之和 = total"

# --- 快照唯一性（平局回归）---
echo "$SNAP" | python3 -c "
import json,sys
rows=json.load(sys.stdin)['data']
ids=[r['service_id'] for r in rows]
assert len(ids)==len(set(ids)), '同一服务出现多行'
" && ok "快照每服务唯一（平局修复生效）" || bad "快照每服务唯一"

# --- metrics ---
MET=$(curl -s -D - "$API/metrics" -o /tmp/met.txt)
echo "$MET" | grep -qi "text/plain" && ok "metrics content-type" || bad "metrics content-type"
grep -q "portal_service_status{service=" /tmp/met.txt && ok "metrics 服务明细" || bad "metrics 服务明细"
grep -q "portal_collector_rounds" /tmp/met.txt && ok "metrics 采集轮次" || bad "metrics 采集轮次"
NLABEL=$(grep -c 'portal_service_status{service=' /tmp/met.txt)
chk "metrics 服务数(=10)" "$NLABEL" "10"

echo "################ 3. 数据完整性 ################"
DB=/mnt/fast/home-portal/data/family_portal.db
QC=$(python3 -c "import sqlite3; print(sqlite3.connect('$DB').execute('PRAGMA quick_check').fetchone()[0])")
chk "SQLite quick_check" "$QC" "ok"
IC=$(python3 -c "
import sqlite3
con=sqlite3.connect('$DB')
print(con.execute('PRAGMA integrity_check').fetchone()[0])")
chk "SQLite integrity_check" "$IC" "ok"
COUNTS=$(python3 -c "
import sqlite3
con=sqlite3.connect('$DB'); con.row_factory=sqlite3.Row
cards=con.execute('SELECT COUNT(*) FROM t_service_card WHERE deleted=0').fetchone()[0]
raw=con.execute('SELECT COUNT(*) FROM t_health_snapshot').fetchone()[0]
daily=con.execute('SELECT COUNT(*) FROM t_health_daily').fetchone()[0]
print(f'{cards} {raw} {daily}')")
echo "  数据量: cards/raw/daily = $COUNTS"
set -- $COUNTS
[ "$1" -ge 10 ] && ok "卡片数≥10 ($1)" || bad "卡片数 ($1)"
[ "$2" -gt 0 ]  && ok "原始快照>0 ($2)" || bad "原始快照 ($2)"
[ "$3" -gt 0 ]  && ok "日聚合>0 ($3)" || bad "日聚合 ($3)"

# --- 备份恢复演练 ---
LATEST=$(ls -t /mnt/fast/backups/portal-db/portal-*.db.gz 2>/dev/null | head -1)
if [ -n "$LATEST" ]; then
  rm -f /tmp/restore.db
  gunzip -c "$LATEST" > /tmp/restore.db
  RIC=$(python3 -c "import sqlite3; print(sqlite3.connect('/tmp/restore.db').execute('PRAGMA integrity_check').fetchone()[0])")
  chk "备份文件 integrity_check" "$RIC" "ok"
  RCARDS=$(python3 -c "import sqlite3; print(sqlite3.connect('/tmp/restore.db').execute('SELECT COUNT(*) FROM t_service_card WHERE deleted=0').fetchone()[0])")
  [ "$RCARDS" -ge 10 ] && ok "备份可恢复（卡片 $RCARDS）" || bad "备份恢复卡片数 ($RCARDS)"
  rm -f /tmp/restore.db
else
  bad "未找到备份文件"
fi

echo "################ 4. 性能与并发 ################"
LAT=$(for i in $(seq 1 50); do curl -s -o /dev/null -w "%{time_total}
" "$API/health/live"; done | python3 -c "
import sys
v=sorted(float(x) for x in sys.stdin)
print(f'{v[len(v)//2]*1000:.1f}')
")
echo "  50 次 /health/live p50 延迟 ${LAT}ms"
python3 -c "import sys; sys.exit(0 if $LAT < 50 else 1)" && ok "p50 延迟 <50ms (${LAT}ms)" || bad "p50 延迟 ${LAT}ms"
PAR=$(seq 1 20 | xargs -P 4 -I{} curl -s -o /dev/null -w "%{http_code}\n" "$API/service-cards" | grep -c 200)
chk "20 并发请求全部 200" "$PAR" "20"
SMALL=$(seq 1 10 | xargs -P 4 -I{} curl -s -o /dev/null -w "%{http_code}\n" "$API/health/summary" | grep -c 200)
chk "10 并发 summary 全部 200" "$SMALL" "10"

echo "################ 5. 网关与 PWA ################"
for f in / /css/style.css /js/app.js /manifest.webmanifest /sw.js /icons/icon-192.png /icons/icon-512.png /icons/apple-touch-icon.png; do
  chk "GW $f" "$(curl -sk -o /dev/null -w '%{http_code}' "$GW$f")" "200"
done
curl -sk -D - "$GW/manifest.webmanifest" -o /dev/null | grep -qi "application/manifest+json" && ok "manifest MIME" || bad "manifest MIME"
curl -sk -D - "$GW/sw.js" -o /dev/null | grep -qi "javascript" && ok "sw.js MIME" || bad "sw.js MIME"

echo "################ 6. 运维脚本 ################"
crontab -l | grep -q "portal-healthcheck.sh" && ok "watchdog cron 存在" || bad "watchdog cron"
crontab -l | grep -q "portal-db-backup.sh" && ok "备份 cron 存在" || bad "备份 cron"
logrotate -d /etc/logrotate.d/family-portal 2>&1 | grep -q "considering log /var/log/family-portal" && ok "logrotate 配置可解析" || bad "logrotate 配置"
# watchdog 逻辑沙箱测试（不改动真实服务）
sed -e 's#http://127.0.0.1:8001#http://127.0.0.1:9#g' -e 's#systemctl restart family-portal#echo WOULD_RESTART#g' \
    -e 's#/run/portal-healthcheck.fail#/tmp/wd_test.fail#g' /usr/local/bin/portal-healthcheck.sh > /tmp/wd_test.sh
chmod +x /tmp/wd_test.sh; rm -f /tmp/wd_test.fail
O1=$(/tmp/wd_test.sh; echo "rc=$?")
O2=$(/tmp/wd_test.sh; echo "rc=$?")
echo "$O2" | grep -q "WOULD_RESTART" && ok "watchdog 连续失败触发重启" || bad "watchdog 触发逻辑 ($O1 / $O2)"
rm -f /tmp/wd_test.sh /tmp/wd_test.fail

echo "################ 7. 重启韧性 ################"
BEFORE=$(curl -s "$API/service-cards" | python3 -c "import json,sys; print(json.load(sys.stdin)['total'])")
systemctl restart family-portal
for i in $(seq 1 25); do curl -sf -m 3 "$API/health/live" >/dev/null 2>&1 && break; sleep 2; done
AFTER=$(curl -s "$API/service-cards" | python3 -c "import json,sys; print(json.load(sys.stdin)['total'])")
chk "重启后卡片数不变" "$AFTER" "$BEFORE"
curl -s "$API/service-cards" | python3 -c "import json,sys; d=json.load(sys.stdin)['data']; assert all('description' in c and 'maintenance' in c for c in d)" && ok "重启后字段完整" || bad "重启后字段完整"
COLLECT2=$(curl -s -X POST "$API/health/collect")
echo "$COLLECT2" | python3 -c "import json,sys; d=json.load(sys.stdin); sys.exit(0 if d['online']==d['total'] and d['total']>=10 else 1)" && ok "重启后采集全在线" || bad "重启后采集"
VER=$(curl -s "$API/health/live" | python3 -c "import json,sys; print(json.load(sys.stdin)['version'])")
MVER=$(curl -s "$API/meta" | python3 -c "import json,sys; print(json.load(sys.stdin)['data']['version'])")
chk "重启后 live 版本与 meta 一致" "$VER" "$MVER"
echo "$VER" | grep -qE "^1\.[0-9]+\.[0-9]+$" && ok "版本号格式合法 ($VER)" || bad "版本号格式 ($VER)"

echo "################ 汇总 ################"
echo "PASS=$PASS FAIL=$FAIL"
[ "$FAIL" -eq 0 ] && echo "RESULT=ALL_GREEN" || echo "RESULT=HAS_FAILURES"
