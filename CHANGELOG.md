# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 格式，版本号遵循语义化版本。

## [Unreleased]

（占位：后续变更先记录在此，发版时归档到对应版本号。）

## [1.4.2] - 2026-12-01

### Fixed

- 移动端顶栏布局：标题曾被按钮挤压成竖排；小屏下品牌独占一行、操作区换行、
  搜索框可收缩，并约束两列卡片等宽（实测 390px 视口 `scrollWidth == innerWidth`，零横向溢出）
- 新增 `scripts/verify_all.sh`：节点侧一键全面验收（API 矩阵 / 数据完整性 / 备份恢复 /
  性能并发 / 网关 PWA / 运维脚本 / 重启韧性，共 64 项断言）

## [1.4.1] - 2026-12-01

### Fixed

- 最新快照查询在 `checked_at` 同秒平局时返回同一服务的多行，导致快照/汇总/指标不一致
  （三处 `MAX(checked_at)` 自连接改为 `ROW_NUMBER()` 取每服务最新一行，附回归测试）
- 触发场景：手动采集与定时采集落在同一秒（CI 中暴露，生产概率低但真实存在）

### Added

- 搜索框同时匹配卡片用途说明（描述文字）
- 卡片「最近检查时间」每 20s 就地走动刷新（零网络请求，节省小盒子资源）

## [1.4.0] - 2026-12-01

### Added

- 离线告警（`notify.py`）：状态变化时推送一条（恢复也推），支持 ntfy 等任意接受 POST
  纯文本的地址；持续异常按 `PORTAL_ALERT_REPEAT_MIN` 重复提醒；维护模式进出不告警；
  **默认完全静默**（不配置 URL 即无任何网络请求），发送失败不影响采集
- Prometheus 指标端点 `GET /api/v1/metrics`：服务状态（1/0.5/0/-1/-2）、采集轮次、
  原始快照行数、DB 字节数、告警发送计数；`/meta` 增加 `alerts` 运行状态
- 告警与采集器集成测试（6 例，含失败降级与重复提醒窗口）

### Changed

- 版本号 1.4.0；配置模板补充 `PORTAL_ALERT_URL` / `PORTAL_ALERT_REPEAT_MIN`

## [1.3.0] - 2026-12-01

### Added

- 卡片用途说明（`description`，≤100 字）：卡片上直接展示一句话说明，家人也能看懂；
  预置 10 个服务的默认说明在迁移时自动回填（仅补空值）
- 维护模式（`maintenance`）：单卡暂停探测，服务升级时不再误报离线；
  快照返回 `MAINTENANCE` 状态、汇总单独计数且不影响整体判定，卡片仍可点击进入
- 常用优先：前端记录点击次数（localStorage，不上报），一键按使用频率排序；
  开关与筛选条件一起跨刷新记忆
- 管理列表新增「设为维护 / 结束维护」快捷按钮与维护标记

### Changed

- `/api/v1/health/summary` 增加 `maintenance` 字段（各状态之和等于 `total`）
- `POST/PUT /api/v1/service-cards` 支持 `description` 与 `maintenance`
- 版本号 1.3.0

## [1.2.0] - 2026-12-01

### Added

- PWA：新增 `static/manifest.webmanifest` 与 `static/sw.js`，可添加到手机主屏；壳资源
  cache-first + 后台更新，`/api/*` 永不缓存，离线导航回退缓存壳（Service Worker 仅在 HTTPS 或 localhost / 127.0.0.1 注册）
- 管理列表拖拽排序：桌面端 HTML5 drag，按 10/20/30… 重排 `order`，逐卡携带 `version` 乐观锁
- 筛选记忆：分类与搜索词写入 localStorage（`portal-filter-cat` / `portal-filter-q`），刷新后保持
- 搜索框回车直达：打开当前筛选结果中的第一张在线卡片
- `GET /api/v1/health/history/{service_id}?hours=1..168`：近 N 小时健康趋势，
  窗口内等分桶降采样，最多 120 个点；桶内取最差状态（OFFLINE > DEGRADED > ONLINE），延迟取有效值平均
- 可选应用层 Token（`PORTAL_API_TOKEN`）：仅拦截 `/api/v1/*` 的 POST/PUT/PATCH/DELETE，
  支持 `Authorization: Bearer <token>` 与 `X-Portal-Token`；未设置时不启用
- Starlette 层异常统一信封：未匹配路由（404）与方法不允许（405）也返回 `{code, message, data}`
- `scripts/backup-db.sh`：基于 Python `sqlite3` 在线备份 API 的 WAL 安全备份，
  gzip 压缩并校验，自动保留最近 14 份
- 工程门禁：`ruff.toml`（只查真错误）、`tests/test_contract.py` 契约测试、
  CI 三个 job（lint / contract / full tests on Python 3.11 + 3.12）
- Dependabot：pip 依赖每周检查、GitHub Actions 每月检查
- `SECURITY.md`：家庭内网模式的安全默认姿态、可选加固与部署检查清单

### Changed

- 认证定位明确为「可选」：默认无登录、应用层不校验；需要时由 nginx Basic Auth 承担，
  写接口可用 `PORTAL_API_TOKEN` 兜底（不引入账号体系）
- 测试规模从 18 个用例增至 34 个（`test_api.py` 17 / `test_collector.py` 5 / `test_contract.py` 12）
- 文档与配置模板更新至 v1.2.0：README 补充 PWA、拖拽排序、history API、备份恢复与可选认证；
  `deploy/env.example` 增加 `PORTAL_API_TOKEN` 说明
- 部署运维：备份脚本提供 cron 03:30 示例（保留 14 份）；日志轮转与进程级自愈不在应用内实现，
  沿用部署层的 systemd `Restart=always`（logrotate 需按环境自行配置）

### Fixed

- mihomo 预置种子地址校正为 `https://192.168.1.93/metacubexd/`（原指向仅监听 127.0.0.1 的 API 端口，
  新装实例会误报离线）

## [1.1.0] - 2026-12-01

### Added

- 初始公开版本：家庭服务统一门户（FastAPI + 原生 JS + SQLite）
- 服务卡片管理：增 / 改 / 删（软删）/ 启停、分类、排序、`version` 乐观锁
- 60s 一轮并行健康采集（`ThreadPoolExecutor`），ONLINE / DEGRADED / OFFLINE 三态判定
- 汇总与可用率 API：`/api/v1/health/summary`、`/api/v1/uptime`、`/api/v1/meta`、存活探针 `/api/v1/health/live`
- SQLite 两级存储：原始快照保留 7 天，滚动聚合为日统计保留 90 天，DB 稳定在个位数 MB
- 前端 v2：卡片网格、7 天心跳条、搜索与分类过滤、深浅色主题、60s 自动刷新
- pytest 18 个用例与 GitHub Actions CI

### Fixed

- 前端空 class token 崩溃：延迟样式为空字符串时不再调用 `classList.add('')`，避免抛 `DOMException`
- `/api/v1/uptime` 窗口缺口：近 N 天窗口按 `days-1` 对齐，首日不再出现空档