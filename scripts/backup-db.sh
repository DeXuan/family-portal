#!/usr/bin/env bash
# -*- coding: utf-8 -*-
# =============================================================================
# 家庭门户 SQLite 在线备份脚本
#
# 用法：
#   ./scripts/backup-db.sh [DB路径] [备份目录]
#
#   参数缺省值：
#     DB路径   = /mnt/fast/home-portal/data/family_portal.db
#     备份目录 = /mnt/fast/backups/portal-db
#
#   示例：
#     ./scripts/backup-db.sh
#     ./scripts/backup-db.sh /mnt/fast/home-portal/data/family_portal.db /mnt/fast/backups/portal-db
#
# 特性：
#   * 使用 Python sqlite3 的在线备份 API（Connection.backup），WAL 模式下
#     也能得到事务一致的快照；禁止直接 cp .db（会丢 -wal 中未 checkpoint 的数据）。
#   * 输出 portal-YYYYmmdd-HHMMSS.db.gz（gzip 压缩），并做 gzip 完整性校验。
#   * 自动保留最近 14 份，更旧的自动删除。
#   * set -euo pipefail：任一步失败立即退出，便于 cron 告警。
#
# 部署提示（重要）：
#   本文件在 Windows 工作区创建，Git 无法记录 Unix 可执行位。
#   部署到 Linux 节点后请执行一次：
#     chmod +x scripts/backup-db.sh
#
# cron 示例（每天 03:30 备份，日志追加到备份日志文件）：
#   30 3 * * * /opt/family-portal/scripts/backup-db.sh >> /var/log/family-portal/backup.log 2>&1
#
# 退出码：0 = 成功；非 0 = 失败（数据库不存在 / 备份或压缩校验失败等）。
# =============================================================================
set -euo pipefail

DB_PATH="${1:-/mnt/fast/home-portal/data/family_portal.db}"
BACKUP_DIR="${2:-/mnt/fast/backups/portal-db}"
KEEP_COUNT=14
PYTHON_BIN="${PYTHON_BIN:-python3}"

log() {
    printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

die() {
    log "错误: $*" >&2
    if [ -n "${TARGET:-}" ]; then
        rm -f -- "$TARGET"   # 不留校验失败的半成品
    fi
    exit 1
}

command -v "$PYTHON_BIN" >/dev/null 2>&1 || die "找不到 $PYTHON_BIN（可用 PYTHON_BIN=/path/to/python3 指定）"
[ -f "$DB_PATH" ] || die "数据库不存在: $DB_PATH"

mkdir -p "$BACKUP_DIR"

TS="$(date '+%Y%m%d-%H%M%S')"
TARGET="$BACKUP_DIR/portal-${TS}.db.gz"
TMP_DB="$(mktemp "$BACKUP_DIR/.portal-${TS}-XXXXXX")"
cleanup() { rm -f -- "$TMP_DB"; }
on_error() { rm -f -- "$TMP_DB" "$TARGET"; }   # 失败时不留半成品，避免被保留策略当成有效备份
trap cleanup EXIT
trap on_error ERR

log "开始备份: $DB_PATH -> $TARGET"

# 在线备份 + 完整性自检：backup() 内部按页复制并持有读锁，保证快照一致。
# 注意：这里必须用 Python 的 sqlite3 标准库，不要改为 cp / sqlite3 .dump。
"$PYTHON_BIN" - "$DB_PATH" "$TMP_DB" <<'PY'
import sqlite3
import sys

src_path, dst_path = sys.argv[1], sys.argv[2]
src = sqlite3.connect(src_path, timeout=30)
dst = sqlite3.connect(dst_path)
try:
    src.backup(dst)                      # SQLite Online Backup API（WAL 安全）
    check = dst.execute("PRAGMA quick_check").fetchone()[0]
    if check != "ok":
        raise SystemExit(f"备份库完整性校验失败: {check}")
finally:
    dst.close()
    src.close()
PY

gzip -9 -c -- "$TMP_DB" > "$TARGET"
gzip -t -- "$TARGET" || die "gzip 校验失败: $TARGET"

log "备份完成: $TARGET ($(du -h -- "$TARGET" | cut -f1))"

# 备份已校验通过；后续保留策略失败时不要删除这份有效备份
trap - ERR

# ---------- 保留策略：只保留最近 KEEP_COUNT 份 ----------
shopt -s nullglob
backups=( "$BACKUP_DIR"/portal-*.db.gz )
if (( ${#backups[@]} > KEEP_COUNT )); then
    # 按修改时间从新到旧排序，删除第 KEEP_COUNT 份之后的
    mapfile -t sorted < <(ls -1t -- "${backups[@]}")
    for old in "${sorted[@]:KEEP_COUNT}"; do
        rm -f -- "$old"
        log "清理旧备份: $old"
    done
    remaining=$KEEP_COUNT
else
    remaining=${#backups[@]}
fi

log "备份结束: 当前保留 ${remaining} 份（上限 ${KEEP_COUNT}）"