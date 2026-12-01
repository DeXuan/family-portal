# 家庭服务门户 (family-portal)

[![CI](https://github.com/DeXuan/family-portal/actions/workflows/ci.yml/badge.svg)](https://github.com/DeXuan/family-portal/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](https://www.python.org/)

家庭服务器的**统一入口**：把局域网里的 NAS、路由、监控、自动化等所有服务收拢到一页，
实时显示健康状态与近 7 天可用率，点一下就直达。

零依赖前端（原生 JS，无构建）+ FastAPI 后端 + SQLite 单文件存储，适合跑在
2GB 内存的 ARM 小盒子上（本项目实战运行于 Amlogic S905L3B / Armbian）。

![门户截图](docs/screenshot.png)

---

## ✨ 功能

| 模块 | 能力 |
|---|---|
| 服务卡片 | 图标 / 名称 / 分类 / 端口 / 排序；点击直链跳转；离线卡片置灰禁点 |
| 健康监控 | 60s 一轮**并行**主动探测（ONLINE / DEGRADED / OFFLINE），角标实时回显 |
| 可用率 | 每张卡片 7 天心跳条 + uptime%，支持 `/uptime?days=90` 任意窗口 |
| 卡片管理 | 页内弹窗增 / 改 / 删（软删）/ 启停，乐观锁防并发覆盖 |
| 搜索与分类 | `/` 快捷键聚焦搜索（名称/地址/分类）；分类 Chips 过滤 |
| 主题 | 跟随系统深浅色 + 手动切换（localStorage 记忆） |
| 运维 | `/health/live` 存活探针、`/meta` 运行元信息、`/health/collect` 手动采集 |
| 数据治理 | 原始快照 7 天 + 日聚合 90 天，自动滚动归档，DB 恒定小体积 |

## 🏗️ 架构

```
┌─────────────┐      HTTPS       ┌──────────────┐     127.0.0.1:8001     ┌──────────────────┐
│  浏览器/手机 │ ───────────────► │    nginx     │ ─────────────────────► │  FastAPI (app.py) │
│  静态 SPA   │   Basic Auth     │  反向代理+认证 │                        │  + 健康采集线程    │
└─────────────┘                  └──────────────┘                        └────────┬─────────┘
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

## 🗄️ 数据模型

| 表 | 说明 | 保留 |
|---|---|---|
| `t_service_card` | 服务卡片：软删（`deleted`）、乐观锁（`version`）、分类、排序 | 永久 |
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
| POST | `/api/v1/service-cards` | 新建卡片（`biz_id` 唯一，冲突 409） |
| PUT | `/api/v1/service-cards/{id}` | 更新（带 `version` 乐观锁，冲突 409） |
| DELETE | `/api/v1/service-cards/{id}` | 软删除 |
| GET | `/api/v1/health/snapshot` | 每服务最新状态（`live=true` 绕过落库实时探测） |
| GET | `/api/v1/health/summary` | 状态汇总 + 总体判定（HEALTHY/WARNING/CRITICAL） |
| GET | `/api/v1/uptime?days=7` | 每服务按天可用率（1–90 天） |
| POST | `/api/v1/health/collect` | 手动触发一轮采集 |
| GET | `/api/v1/health/collector` | 采集器运行状态 |

统一响应格式：`{"code":0,"message":"success","data":...,"total":n}`；
`PORTAL_ENV=dev` 时可在 `/docs` 查看 OpenAPI。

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

# 4. nginx（认证 + 静态 + 反代）
sudo cp deploy/nginx-portal.conf.example /etc/nginx/sites-available/home-portal
sudo htpasswd -c /etc/nginx/.htpasswd-portal yourname
sudo ln -s /etc/nginx/sites-available/home-portal /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

一键部署（代码/静态文件/重启/冒烟）：

```bash
./deploy/deploy.sh root@<your-box>
```

## ⚙️ 配置项（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `PORTAL_DB_PATH` | `/mnt/fast/home-portal/data/family_portal.db` | SQLite 路径（建议数据盘） |
| `PORTAL_LOG_DIR` | `/var/log/family-portal` | 日志目录 |
| `PORTAL_BIND_HOST` / `PORTAL_BIND_PORT` | `127.0.0.1` / `8001` | 仅本机监听，由 nginx 对外 |
| `PORTAL_ENV` | `prod` | `prod` 关闭 `/docs`，`dev` 打开 |
| `PORTAL_COLLECTOR_AUTOSTART` | `1` | 是否随进程启动采集线程（测试用 `0`） |

## 🧪 测试

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest -q          # 17 个用例：CRUD / 验证 / 乐观锁 / 汇总 / 可用率 / 聚合 / 探针判定
```

CI 在 GitHub Actions 上对 Python 3.11 / 3.12 双版本跑全量测试。

## 🔍 设计取舍

1. **为什么不用 Uptime Kuma 的 API 做健康数据源？** Kuma 需 API Key 且 metrics 默认关闭，
   引入强耦合——Kuma 一挂全部卡片变灰。自探针零依赖，且测的是「门户→服务」的真实链路。
2. **为什么原始数据只留 7 天？** 10 服务 × 1440 轮/天 ≈ 1.4 万行/天，30 天即 40 万行、80MB。
   滚动聚合后可用率趋势完整保留，DB 稳定在个位数 MB，适配小盒子的慢速存储。
3. **为什么认证放在 nginx？** 单用户家庭场景，Basic Auth + HTTPS 足够；应用层不重复造账号体系，
   减少攻击面与维护成本（`/api/v1/meta` 等接口同样被网关保护）。

## 🙏 参考与致谢

功能设计与交互借鉴了以下开源项目：

- [gethomepage/homepage](https://github.com/gethomepage/homepage) — 服务卡片分组、状态点、延迟展示
- [louislam/uptime-kuma](https://github.com/louislam/uptime-kuma) — 心跳条（heartbeat bar）式可用率可视化
- [TwiN/gatus](https://github.com/TwiN/gatus) — 健康检查与 uptime 统计口径
- [bastienwirtz/homer](https://github.com/bastienwirtz/homer) — 搜索过滤、图标选择、编辑表单布局
- [Lissy93/dashy](https://github.com/Lissy93/dashy) — 分类 sections 与卡片管理交互
- [ajnart/homarr](https://github.com/ajnart/homarr) — 模态框内联编辑工作流

## 🗺️ 路线图

- [ ] 应用层账号体系（当前依赖 nginx Basic Auth）
- [ ] 服务分组拖拽排序
- [ ] 单卡片 24h 历史曲线（`/uptime` 已具备数据基础）
- [ ] 邮件 / Telegram 离线告警（参考 Gatus 的通知器设计）
- [ ] 多语言（当前仅中文）

## 📄 License

[MIT](LICENSE) © 2026 DeXuan