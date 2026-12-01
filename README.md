# 家庭服务门户 (family-portal)

[![CI](https://github.com/DeXuan/family-portal/actions/workflows/ci.yml/badge.svg)](https://github.com/DeXuan/family-portal/actions/workflows/ci.yml)
[![Version](https://img.shields.io/badge/version-1.2.0-blue.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](https://www.python.org/)

家庭服务器的**统一入口**：把局域网里的 NAS、路由、监控、自动化等所有服务收拢到一页，
实时显示健康状态与近 7 天可用率，点一下就直达。

零依赖前端（原生 JS，无构建）+ FastAPI 后端 + SQLite 单文件存储，适合跑在
2GB 内存的 ARM 小盒子上（本项目实战运行于 Amlogic S905L3B / Armbian）。

当前版本 **v1.2.0**：新增 PWA、管理列表拖拽排序、24h 历史 API 与可选写接口 Token。
变更记录见 [CHANGELOG.md](CHANGELOG.md)。

![门户截图](docs/screenshot.png)

---

## ✨ 功能

| 模块 | 能力 |
|---|---|
| 服务卡片 | 图标 / 名称 / **用途说明** / 分类 / 端口 / 排序；点击直链跳转；离线卡片置灰禁点 |
| 健康监控 | 60s 一轮**并行**主动探测（ONLINE / DEGRADED / OFFLINE），角标实时回显 |
| 可用率 | 每张卡片 7 天心跳条 + uptime%，支持 `GET /api/v1/uptime?days=90` 任意窗口 |
| 历史趋势 | `GET /api/v1/health/history/{service_id}?hours=1..168`，分桶降采样 ≤120 点 |
| 卡片管理 | 页内弹窗增 / 改 / 删（软删）/ 启停；桌面端拖拽排序；乐观锁防并发覆盖 |
| 维护模式 | 单张卡片暂停探测（重启/升级服务时不出假红色离线），卡片仍可点击 |
| 常用优先 | 记录点击次数，一键按使用频率排序（纯本地，不上报） |
| 离线告警 | 状态变化时推送一条（恢复也推），支持 ntfy 等任意 Webhook；**默认静默** |
| 指标导出 | `GET /api/v1/metrics` Prometheus 文本格式，可直接接入 Grafana |
| 搜索与分类 | `/` 聚焦搜索；分类 Chips；回车直达第一个在线结果；筛选条件跨刷新记忆 |
| PWA | 可添加到手机主屏；离线时回退缓存壳，健康数据不缓存（Service Worker 需 HTTPS 或 localhost / 127.0.0.1） |
| 交互反馈 | 离线 / 恢复 Toast；60s 自动刷新，回到前台立即刷新 |
| 主题 | 跟随系统深浅色 + 手动切换（localStorage 记忆） |
| 运维 | `GET /api/v1/health/live` 存活探针、`GET /api/v1/meta` 运行元信息、`POST /api/v1/health/collect` 手动采集 |
| 数据治理 | 原始快照 7 天 + 日聚合 90 天，自动滚动归档，DB 恒定小体积 |

## 🏗️ 架构

```
┌──────────────┐      HTTPS       ┌──────────────┐     127.0.0.1:8001     ┌──────────────────┐
│ 浏览器 / 手机 │ ───────────────► │    nginx     │ ─────────────────────► │  FastAPI (app.py) │
│ 静态 SPA+PWA │   反代 + 可选认证 │              │                        │  + 健康采集线程    │
└──────────────┘                  └──────────────┘                        └────────┬─────────┘
                                                                                   │ SQLite (WAL)
                                                                         ┌─────────▼─────────┐
                                                                         │ family_portal.db  │
                                                                         │ t_service_card    │
                                                                         │ t_health_snapshot │ ← 7 天原始
                                                                         │ t_health_daily    │ ← 90 天日聚合
                                                                         └───────────────────┘
```

- **探针语义**：直接对卡片 URL 发 HTTP GET（4xx 视为「服务在跑」= ONLINE，5xx/超时 = DEGRADED，连接失败 = OFFLINE）。
  测的正是「家人从门户点过去能不能连通」这条真实链路。
- **弱依赖**：健康数据缺失时前端角标降级为灰色「未知」，业务跳转永远可用。
- **探针并发**：`ThreadPoolExecutor(8)`，10 张卡片一轮实测 < 2s。
- **PWA 缓存策略**：Service Worker 只缓存壳资源（HTML / CSS / JS / 图标 / manifest），
  `/api/*` 永不缓存；离线时导航回退到缓存壳，在线时始终拉取实时健康数据。

## 🗄️ 数据模型

| 表 | 说明 | 保留 |
|---|---|---|
| `t_service_card` | 服务卡片：软删（`deleted`）、乐观锁（`version`）、分类、用途说明、维护标记、排序 | 永久 |
| `t_health_snapshot` | 原始健康快照（一轮一行/服务） | 7 天 |
| `t_health_daily` | 日聚合：探测数 / 在线 / 降级 / 离线 / 平均延迟 | 90 天 |

聚合任务每 60 轮（≈1 小时）自动执行：把超过 7 天的原始行滚动进 `t_health_daily` 后删除，
主键 `(service_id, day)` 保证幂等——崩溃后重算自愈，不会虚增统计。

## 📡 API 一览

| Method | Path | 说明 |
|---|---|---|
| GET | `/api/v1/health/live` | 存活探针（含版本号） |
| GET | `/api/v1/meta` | 版本 / DB 体积 / 数据量 / 采集器状态 |
| GET | `/api/v1/service-cards` | 卡片列表（`include_disabled=true` 含停用） |
| POST | `/api/v1/service-cards` | 新建卡片（`biz_id` 唯一，冲突 409；成功 201） |
| PUT | `/api/v1/service-cards/{card_id}` | 更新（带 `version` 乐观锁，冲突 409；支持 `description` / `maintenance`） |
| DELETE | `/api/v1/service-cards/{card_id}` | 软删除 |
| GET | `/api/v1/health/snapshot` | 每服务最新状态（`live=true` 绕过落库实时探测） |
| GET | `/api/v1/health/history/{service_id}?hours=24` | 近 N 小时趋势（1–168）：分桶降采样 ≤120 点，桶内取最差状态；无数据返回空列表 |
| GET | `/api/v1/health/summary` | 状态汇总（含 `maintenance` 计数）+ 总体判定（HEALTHY/WARNING/CRITICAL） |
| GET | `/api/v1/metrics` | Prometheus 指标（服务状态 / 采集轮次 / DB 体积 / 告警计数） |
| GET | `/api/v1/uptime?days=7` | 每服务按天可用率（1–90 天） |
| POST | `/api/v1/health/collect` | 手动触发一轮采集 |
| GET | `/api/v1/health/collector` | 采集器运行状态 |

`{service_id}` 支持卡片的 `biz_id`（如 `mihomo`）或卡片 `id`，后端会自动归一化。

业务接口统一响应信封：成功为 `{"code":0,"message":"success","data":...}`，列表 / 聚合类接口另带 `total`；
错误同样返回该结构，`code` 为 HTTP 状态码、`data` 为 `null`——包括**未匹配路由的 404 和 405**。
例外是 `/api/v1/health/live`：它返回纯探针格式 `{"status":"ok",...}`，供 nginx / 外部监控直接使用。
写接口可选启用 `PORTAL_API_TOKEN`（见下文「认证（可选）」）；`PORTAL_ENV=dev` 时可在 `/docs` 查看 OpenAPI。

## 🚀 快速开始

```bash
# 1. 代码与依赖
git clone https://github.com/DeXuan/family-portal.git /opt/family-portal
cd /opt/family-portal
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# 2. 配置
sudo mkdir -p /etc/family-portal
sudo cp deploy/env.example /etc/family-portal/env
sudo chmod 600 /etc/family-portal/env   # 按需修改 PORTAL_DB_PATH 等

# 3. systemd
sudo cp deploy/family-portal.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now family-portal
curl http://127.0.0.1:8001/api/v1/health/live

# 4. nginx（反向代理；Basic Auth 可选）
sudo cp deploy/nginx-portal.conf.example /etc/nginx/sites-available/home-portal
# 家庭内网直接使用：注释掉模板中的 auth_basic 两行
# 需要访客隔离时启用：
# sudo htpasswd -c /etc/nginx/.htpasswd-portal yourname
sudo ln -s /etc/nginx/sites-available/home-portal /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

一键部署（代码/静态文件/重启/冒烟）：

```bash
./deploy/deploy.sh root@<your-box>
```

### 数据库备份与恢复

```bash
# 5. 备份（SQLite 在线备份，WAL 下事务一致；保留最近 14 份）
chmod +x scripts/backup-db.sh
# cron：每天 03:30 备份，产物默认写入 /mnt/fast/backups/portal-db/portal-YYYYmmdd-HHMMSS.db.gz
( crontab -l 2>/dev/null; echo '30 3 * * * /opt/family-portal/scripts/backup-db.sh >> /var/log/family-portal/backup.log 2>&1' ) | crontab -
```

脚本使用 Python `sqlite3` 的在线备份 API（`Connection.backup`），并用 `gzip -t` 校验产物；
**不要直接 `cp` 数据库文件**（会丢失 `-wal` 中未 checkpoint 的数据）。备份目录可用第二个参数覆盖：

```bash
./scripts/backup-db.sh /mnt/fast/home-portal/data/family_portal.db /mnt/fast/backups/portal-db
```

恢复（先停服务，避免旧 WAL 覆盖恢复结果）：

```bash
sudo systemctl stop family-portal

# 方式一：直接解压覆盖
gunzip -c /mnt/fast/backups/portal-db/portal-YYYYmmdd-HHMMSS.db.gz \
  > /mnt/fast/home-portal/data/family_portal.db

# 方式二：sqlite3 CLI 的 .restore（需已安装 sqlite3 命令；与方式一任选其一）
gunzip -c /mnt/fast/backups/portal-db/portal-YYYYmmdd-HHMMSS.db.gz > /tmp/portal-restore.db
sqlite3 /mnt/fast/home-portal/data/family_portal.db ".restore '/tmp/portal-restore.db'"

# 清理旧 WAL / SHM 后启动
sudo rm -f /mnt/fast/home-portal/data/family_portal.db-wal \
           /mnt/fast/home-portal/data/family_portal.db-shm
sudo systemctl start family-portal
```

## ⚙️ 配置项（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `PORTAL_DB_PATH` | `/mnt/fast/home-portal/data/family_portal.db` | SQLite 路径（建议数据盘） |
| `PORTAL_LOG_DIR` | `/var/log/family-portal` | 日志目录 |
| `PORTAL_BIND_HOST` / `PORTAL_BIND_PORT` | `127.0.0.1` / `8001` | 仅本机监听，由 nginx 对外 |
| `PORTAL_ENV` | `prod` | `prod` 关闭 `/docs`，`dev` 打开 |
| `PORTAL_COLLECTOR_AUTOSTART` | `1` | 是否随进程启动采集线程（测试用 `0`） |
| `PORTAL_ALERT_URL` | 空 | 告警接收地址（如 `https://ntfy.sh/your-topic`）；留空=完全静默 |
| `PORTAL_ALERT_REPEAT_MIN` | `30` | 持续异常重复提醒间隔（分钟，0=只报变化） |
| `PORTAL_API_TOKEN` | 空（不启用） | 可选。设置后 `POST/PUT/PATCH/DELETE /api/v1/*` 需携带 `Authorization: Bearer <token>` 或 `X-Portal-Token`；留空即完全无感 |

## 🔐 认证（可选）

默认**无认证、开箱即用**：门户没有登录页，应用层也不校验请求——家庭内网里打开就能用。
`PORTAL_API_TOKEN` 不设置时完全无感，适合绝大多数家庭场景。

需要时再按需加一层，不影响日常使用：

- **网关 Basic Auth（适合有访客的网络）**：在 nginx 站点启用 `auth_basic`
  （模板见 `deploy/nginx-portal.conf.example`），用 `htpasswd` 生成口令文件；
  纯家庭内网可直接注释掉这两行。
- **写接口 Token**：设置 `PORTAL_API_TOKEN` 后，写方法需带 Token，GET 不受影响：

  ```bash
  curl -X POST http://127.0.0.1:8001/api/v1/service-cards \
    -H 'Authorization: Bearer <token>' -H 'Content-Type: application/json' \
    -d '{"name":"示例服务","url":"http://192.168.1.100:8080"}'
  ```

- 只绑定家庭内网 / Tailscale，不要把 8001 直接暴露到公网。
  完整的安全边界与可选加固见 [SECURITY.md](SECURITY.md)。

## 🧪 测试

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest -q          # 34 个用例
```

| 文件 | 用例数 | 覆盖 |
|---|---|---|
| `tests/test_api.py` | 17 | 卡片 CRUD / 校验 / 乐观锁 / 汇总 / 可用率 / history / Token |
| `tests/test_collector.py` | 5 | 探针判定 / 并行采集 / 聚合与幂等清理 |
| `tests/test_contract.py` | 12 | 统一信封 / Content-Type / 404/422 / OpenAPI / total 口径 |

`test_contract.py` 的 8 个测试函数中有 2 组参数化（各 3 条路径），pytest 收集为 12 个用例。

CI（`.github/workflows/ci.yml`）三个并行 job：`lint`（ruff）、`contract`（契约测试）、
`test`（Python 3.11 + 3.12 全量）。依赖更新由 Dependabot 每周检查 pip、每月检查 Actions。

## 🔍 设计取舍

1. **为什么不用 Uptime Kuma 的 API 做健康数据源？** Kuma 需 API Key 且 metrics 默认关闭，
   引入强耦合——Kuma 一挂全部卡片变灰。自探针零依赖，且测的是「门户→服务」的真实链路。
2. **为什么原始数据只留 7 天？** 10 服务 × 1440 轮/天 ≈ 1.4 万行/天，30 天即 40 万行、80MB。
   滚动聚合后可用率趋势完整保留，DB 稳定在个位数 MB，适配小盒子的慢速存储。
3. **为什么默认不做认证？** 单用户家庭场景，可用性优先于安全纵深。认证放在 nginx 作为可选项，
   写接口再用 `PORTAL_API_TOKEN` 兜底，不引入账号体系，减少攻击面与维护成本。
4. **为什么 404 也统一信封？** 前端和监控脚本只需处理一种错误格式：
   业务错误、参数错误、未匹配路由（404/405）都读 `code` / `message` / `data`，无需按来源分支。

## 🙏 参考与致谢

功能设计与交互借鉴了以下开源项目：

- [gethomepage/homepage](https://github.com/gethomepage/homepage) — 服务卡片分组、状态点、延迟展示
- [louislam/uptime-kuma](https://github.com/louislam/uptime-kuma) — 心跳条（heartbeat bar）式可用率可视化
- [TwiN/gatus](https://github.com/TwiN/gatus) — 健康检查与 uptime 统计口径
- [bastienwirtz/homer](https://github.com/bastienwirtz/homer) — 搜索过滤、图标选择、编辑表单布局
- [Lissy93/dashy](https://github.com/Lissy93/dashy) — 分类 sections 与卡片管理交互
- [ajnart/homarr](https://github.com/ajnart/homarr) — 模态框内联编辑工作流

## 🗺️ 路线图

- [x] 服务分组拖拽排序（管理列表，桌面端）
- [x] 单卡片 24h 历史数据接口（`GET /api/v1/health/history/{service_id}`；前端曲线待接入）
- [x] CI 门禁（ruff + 契约测试 + Python 3.11/3.12 全量测试）
- [x] PWA（可安装、离线壳）
- [ ] 邮件 / Telegram 离线告警（参考 Gatus 的通知器设计）
- [ ] 应用层账号体系（当前依赖 nginx Basic Auth，可选）
- [ ] 多语言（当前仅中文）
- [ ] Prometheus / OpenMetrics 指标导出

## 📄 License

[MIT](LICENSE) © 2026 DeXuan