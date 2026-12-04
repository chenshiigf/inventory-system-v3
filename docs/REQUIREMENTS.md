# 库存系统 v3 需求规格说明书（PRD）

## 1. 项目定位与目标

将库存系统 v1（`D:\inventory-system`）在 `d:\库存系统v3` 中进行全新重构：彻底剥离一次性历史补丁与外挂模块，保留并打磨日常核心进销存、多包装与报价单导出能力；采用 **Docker 单容器 + 宿主机 Nginx（Cloudflare 域名 + HTTPS）** 部署，并通过清晰的分层为后续引入 AI 助手（查找与操作工具）做好基础设施准备。

- **预期负载**：1~5 人小团队日常使用，2,000~10,000 款商品，单机云服务器低并发运行。
- **未来 AI 助手底座**：
  - v3 第一版不内嵌 AI 找货、视觉检索或大模型调用代码，也不写无用的冗余接口。
  - 所有核心业务规则、校验、事务与流水写入收敛在纯 Python `api/app/services/` 层，与 HTTP Router 解耦；所有接口统一受鉴权依赖保护。后续引入 AI 助手（Function Calling / MCP / 独立服务）时可直接复用同一套 Service 函数。

## 2. 明确的非目标（v3 第一版不做）

- 不包含 AI 视觉找货、生产图库镜像同步、百炼 SDK（拆分为独立服务）。
- 不包含 Excel 批量导入（存量数据通过一次性离线数据库迁移脚本无损迁入）。
- 不包含旧三段分类号、`Category.code`、`next_product_sequence` 及历史换号切换/预演/维护门禁。
- 不包含缩略图双份存储（仅维护单张主图）。
- 不包含商品列表画廊视图、表格行内重复的流水弹窗、批量入库/批量盘点调整、流水 Excel 导出。
- 不包含多账号/角色权限、客户/订单/供应商/进货成本/利润模块；OSS 云备份暂缓（先实现本地自动定时备份）。

---

## 3. 系统架构与技术栈

- **后端**：Python 3.12+ + FastAPI + SQLAlchemy 2 + Alembic + SQLite（WAL 模式）+ Pillow + openpyxl + bcrypt。
- **前端**：Vite + React 19 + TypeScript + React Router + Ant Design 6（静态打包后由 FastAPI 统一托管）。
- **部署**：多阶段单镜像 Docker（单 Uvicorn worker）+ `docker-compose.yml` 挂载 `/data` 持久化卷；宿主机 Nginx 反代至 `127.0.0.1:8102` 并终止 Cloudflare 域名 HTTPS。

---

## 4. 功能需求明细

### 4.1 单账号认证与安全边界
1. 环境变量配置 `AUTH_USERNAME`、`AUTH_PASSWORD_HASH`（bcrypt 哈希）、`AUTH_SECRET_KEY`、`SESSION_TTL_DAYS`（默认 7 天）。
2. 登录（`POST /api/auth/login`）：校验账号密码，单 IP 连续失败限流（默认 15 分钟内最多 10 次，超限返回 429），校验通过后下发签名 `HttpOnly`、`SameSite=Lax`、`Secure`（生产默认 `true`）Session Cookie。
3. 退出（`POST /api/auth/logout`）与会话查询（`GET /api/auth/me`）。
4. 除 `/api/health` 与 `/api/auth/{login,logout,me}` 外，**全部业务 API 与主图读取路由 `GET /api/uploads/products/{filename}` 均要求登录鉴权**。

### 4.2 概览看板（`/`）
1. 统计在用商品（`is_active = true`）的：在用商品数、总库存箱数、零库存商品数，三项卡片均可点击并携带筛选参数跳转到商品列表页。
2. 一级分类分布：按总库存箱数降序展示各一级分类（及「未分类」）的商品数、总箱数与占比，可点击穿透筛选。
3. 仓库库存分布：展示各仓库的总箱数与占比，可点击穿透筛选。

### 4.3 仓库管理（`/warehouses`）
1. 展示仓库列表及每个仓库的关联商品数、当前总箱数。
2. 支持新增、重命名（首尾去空格，大小写不敏感判重，数据库级 `COLLATE NOCASE` 唯一约束）。
3. 删除保护：仓库下仍有关联商品或历史库存流水时禁止删除，返回 409。

### 4.4 分类管理（`/categories`）
1. 严格两级分类（一级分类 → 二级分类）；商品只能归属二级分类。
2. 彻底移除分类编号 `code` 与 `next_product_sequence`。
3. 支持新增一级/二级分类、重命名、删除；同级同名判重（大小写不敏感）在写事务与数据库部分唯一索引双层保障。
4. 删除保护：存在子分类或关联商品时禁止删除，返回 409。

### 4.5 商品管理（`/products` 与 `/products/:id`）
1. **仅表格视图**，默认每页 100 条（支持切换 20 / 50 / 100）。
2. **商品编号与排序**：
   - 存量历史商品保留 6 位纯数字 `25xxxx`。
   - 新建商品按北京时间自动生成月度纯数字编号 `YYMMNN`（如 `261201`..`261299` → 同月超过 99 款自动 7 位 `2612100`），通过 `product_code_months` 单调递增且永不复用，建档后只读不可改。
   - 排序规则：按 `(前 4 位前缀, 编号长度, 编号, id)` 升序，保证 `250001 < 252xxx < 261201 < 261299 < 2612100`。
   - 保留选填「原货号」（`original_product_code`，最大 100 字符，可修改/清空）。
3. **筛选与搜索**：
   - 支持仓库（选仓库后分类下拉联动仅显示该仓有商品的分类）、二级级联分类、商品状态（默认在用，可选已停用/全部）、库存箱数区间（最少~最多）、关键词搜索（匹配 `product_code`、`original_product_code`、`size`、`remark`）。
   - 筛选与页码同步至 URL；进入详情页返回时恢复列表筛选条件与滚动位置。
4. **字段与单主图（无缩略图）**：
   - 1 商品 = 1 仓库（必填）、二级分类（必填）、至少 1 个包装规格（必填）。
   - 选填：原货号、主图、尺寸（≤200）、单位（仅 `pcs` / `set` / 空）、单价（`Numeric(12,2) >= 0`）、备注（≤2000）。
   - 单主图：支持上传 JPG/PNG/WEBP（≤10MB，≤40MP 防解码炸弹、拒绝动图、按 EXIF 自动转正），统一编码为最大边 1600px 单张 WebP 存至 `products/{uuid}.webp`；不生成缩略图。
   - 编辑弹窗支持「清空图片」；保存提交后自动清理不再被引用的旧主图，另配定时任务清理超 24 小时的孤儿上传图。
5. **包装规格与软停用**：
   - 新建商品初始库存固定为 0 箱，须通过「入库」增加；编辑商品不可直接修改库存箱数。
   - 单包装允许 `packing_qty` 留空，多包装每行必填正整数且同商品内不可重复；删除包装需当前库存 = 0 且至少留 1 个包装；`product_packagings` 启用 `sqlite_autoincrement` 防止已删 ID 复用。
   - 禁止硬删除商品，仅支持软停用；停用后禁止入库/出库，仍允许盘点调整与编辑资料，可随时重新启用。
6. **表格高效操作**：
   - 行内快捷改备注。
   - 本页批量编辑（`POST /api/products/batch/edit`）：批量改尺寸、装箱数、单位、单价、备注，带 `updated_at` 乐观锁、支持同商品两包装互换装箱数、修改有库存包装装箱数时返回 409 触发前端二次确认。
   - 跨页批量模式（≤100 款）：批量出库、批量修改分类、批量启停、批量导出报价单。

### 4.6 库存操作与库存流水（`/inventory-movements`）
1. **入库（`IN`）**：仅限在用商品；可选已有包装，或直接填写新装箱数自动创建新包装规格；数量为正整数，备注选填。
2. **出库（`OUT`）**：仅限在用商品；必选已有包装，允许先出库形成负库存。
3. **盘点调整（`ADJUST`）**：在用与已停用商品均可操作；输入盘点后实际箱数（允许正数、0 或负数，且须与当前不同），强制填写调整原因。
4. **批量出库**：预加载所选商品各包装最新库存，单事务原子扣减并生成流水（≤100 商品、≤1000 明细行）。
5. **流水查询**：
   - 按商品编号搜索：**同时匹配现编号 `product_code` 与原货号 `original_product_code`**。
   - 按日期范围筛选：**按北京时间（`Asia/Shanghai`）自然日 00:00~次日 00:00 换算 UTC 区间查询**，彻底消除 00:00–08:00 跨天错位。
   - 支持按流水类型、仓库、商品/包装 ID 筛选与分页；记录变动前/后箱数及装箱数、单位快照。

### 4.7 报价单导出
- 接口：`POST /api/products/batch/export-quote`，按商品列表顺序导出，每包装一行，居中嵌入缩放 PNG 主图，转义 Excel 公式注入字符。
- **国内模板（中文 / RMB）**：序号、图片、商品编号、尺寸、装箱数、单位、单价（RMB）、当前库存（箱）、备注，带自动筛选。
- **海外模板（English / RMB 或 USD）**：可配置抬头 `QUOTE_OVERSEAS_TITLE`，支持 USD 汇率换算与有效期天数，开启工作表保护仅放开蓝色订购箱数与备注列，带数据校验、超库存标红条件格式、汇总公式（含混合单位与待定价检测）。

### 4.8 运维与迁移（Phase 4 落地）
- 容器内定时 SQLite 在线快照与每周全量备份、完整性校验、超期自动清理及离线恢复工具。
- `v1 → v3` 一次性离线数据库无损迁移及核对脚本。

---

## 5. 数据表设计（6 张精简 SQLite 表）

SQLite 连接开启 `WAL`、`busy_timeout=5000`、`foreign_keys=ON`、`synchronous=NORMAL`；写事务使用 `BEGIN IMMEDIATE`。

1. `warehouses`：`id`, `name`（`COLLATE NOCASE` 唯一）, `sort_order`, `created_at`, `updated_at`。
2. `categories`：`id`, `name`, `parent_id`, `sort_order`, `created_at`, `updated_at`（顶级与子级分别建 `COLLATE NOCASE` 部分唯一索引）。
3. `products`：`id`, `category_id`, `warehouse_id`, `product_code`（部分唯一）, `original_product_code`, `is_active`, `image_path`, `size`, `unit`, `price`, `remark`, `created_at`, `updated_at`。
4. `product_packagings`：`id`（`sqlite_autoincrement`）, `product_id`, `packing_qty`, `carton_count`, `sort_order`, `created_at`, `updated_at`。
5. `inventory_movements`：`id`, `product_id`, `product_packaging_id`（`ON DELETE SET NULL`）, `warehouse_id`, `movement_type`, `quantity`, `before_carton_count`, `after_carton_count`, `packing_qty_snapshot`, `unit_snapshot`, `remark`, `created_at`。
6. `product_code_months`：`period_ym`（PK `YYYYMM`）, `next_sequence`。
