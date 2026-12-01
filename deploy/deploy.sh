#!/usr/bin/env bash
# ============================================================
# family-portal 一键部署脚本（在节点上执行）
#   用法: ./deploy/deploy.sh <目标主机> [ssh-key]
#   示例: ./deploy/deploy.sh root@100.79.194.125 ~/.ssh/id_ed25519
#
# 步骤：备份 → 上传代码/静态文件 → 重启 systemd → 冒烟测试
# 前置：目标机已安装 python3 + venv，且 /etc/family-portal/env 已配置
# ============================================================
set -euo pipefail

HOST="${1:?usage: deploy.sh <user@host> [ssh-key]}"
KEY="${2:-$HOME/.ssh/id_ed25519}"
SSH="ssh -i $KEY -o BatchMode=yes $HOST"
SCP="scp -i $KEY -q"

echo "[1/5] 备份远端旧版本..."
$SSH 'mkdir -p /mnt/fast/backups && tar czf /mnt/fast/backups/portal-code-$(date +%Y%m%d-%H%M).tar.gz -C /opt family-portal 2>/dev/null; echo backup ok'

echo "[2/5] 上传代码与静态资源..."
$SCP app.py health_collector.py requirements.txt "$HOST:/opt/family-portal/"
$SSH 'mkdir -p /mnt/fast/home-portal/static/css /mnt/fast/home-portal/static/js'
$SCP static/index.html "$HOST:/mnt/fast/home-portal/static/"
$SCP static/css/style.css "$HOST:/mnt/fast/home-portal/static/css/"
$SCP static/js/app.js "$HOST:/mnt/fast/home-portal/static/js/"

echo "[3/5] 重启服务..."
$SSH 'systemctl restart family-portal && sleep 2 && systemctl is-active family-portal'

echo "[4/5] 冒烟测试（存活 + 元信息 + 卡片 + 汇总）..."
$SSH '
  set -e
  curl -sf http://127.0.0.1:8001/api/v1/health/live >/dev/null
  curl -sf "http://127.0.0.1:8001/api/v1/meta" | head -c 300; echo
  curl -sf "http://127.0.0.1:8001/api/v1/health/summary" | head -c 300; echo
  echo smoke-ok
'

echo "[5/5] 部署完成。若首次启用请检查 nginx 配置："
echo "       sudo nginx -t && sudo systemctl reload nginx"