# 库存系统 v3 部署、迁移与备份运维手册

## 1. 上线前准备

1. 复制环境变量模板并填写认证信息：

```bash
cp deploy/.env.example .env
```

2. 生成管理员密码的 bcrypt 哈希与随机密钥：

```bash
python3 api/scripts/hash_password.py
```

将输出的哈希值**用单引号包裹**写入 `.env`（防止 Docker Compose 将 `$2b$...` 当作环境变量展开）：

```env
AUTH_PASSWORD_HASH='$2b$12$...'
```

并设置强随机的 `AUTH_SECRET_KEY`（至少 32 字节）与 `AUTH_USERNAME`。
> 本地 HTTP（无 HTTPS）调试时需将 `.env` 中 `COOKIE_SECURE=false`；生产 HTTPS（Cloudflare + Nginx）保持 `COOKIE_SECURE=true`。

3. （可选）如需启用右下角 **AI 库存助手**，在 `.env` 补充任意 OpenAI 兼容协议配置（未配置 `AI_API_KEY` 时系统正常运行，助手页展示配置提示）：

```env
# 阿里百炼（推荐，与后续视觉/识图能力共用 Key）
AI_API_KEY=sk-...
AI_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
AI_MODEL=qwen-plus
AI_TIMEOUT_SECONDS=60
# 识图出库视觉与向量模型（可选，以下为默认值）
# AI_VL_MODEL=qwen3-vl-plus
# AI_EMBED_MODEL=qwen3-vl-embedding
# AI_EMBED_ENDPOINT=https://dashscope.aliyuncs.com/api/v1/services/embeddings/multimodal-embedding/multimodal-embedding
# AI_OUTBOUND_TTL_DAYS=7

# 其他可选服务商示例：
# DeepSeek: AI_BASE_URL=https://api.deepseek.com/v1  AI_MODEL=deepseek-chat
# OpenAI:   AI_BASE_URL=https://api.openai.com/v1    AI_MODEL=gpt-4o-mini
# Ollama:   AI_BASE_URL=http://127.0.0.1:11434/v1    AI_API_KEY=ollama  AI_MODEL=qwen2.5:7b
```

如已有存量向量索引（如 `xinmao_product_vectors_v1.sqlite`），可执行一次性命令导入至 `data/ai_vectors.sqlite` 避免重复调用向量接口：

```bash
python api/scripts/import_vectors.py --legacy-db /path/to/xinmao_product_vectors_v1.sqlite --data-dir ./data
```

---

## 2. 存量数据从 v1 无损迁移（上线前执行）

在停写或确认最新离线备份的 v1 数据目录（含 `inventory.db` 与 `uploads/`）后执行：

```bash
python3 api/scripts/migrate_from_v1.py \
  --v1-db /path/to/v1/inventory.db \
  --v1-uploads /path/to/v1/uploads \
  --target-data-dir ./data
```

脚本会校验并转换：
- 仓库、两级分类、商品（保留 `25xxxx` / `YYMMNN` 编号）、多包装库存、历史库存流水；
- 按商品当前最后入库年月回填 `product_code_months` 序列表；
- 仅迁移单张主图至 `./data/uploads/products/*.webp`（跳过 v1 缩略图），并输出前后对照核对统计。

---

## 3. 双模式容器部署与宿主机 Nginx

本项目统一采用**「高配源码直建 / 低配预构建拉取」**两套标准模式，共用同一个 [Dockerfile](../Dockerfile) 与 [docker-compose.yml](../docker-compose.yml)：

### 模式一：高配服务器 / Mac mini（本地源码直建）

适用于内存充裕的机器（可顺畅完成前端 `tsc` + `vite build`）：

```bash
mkdir -p data
docker compose up -d --build
docker compose logs -f
```

### 模式二：低配云服务器（CI 构镜像，服务器零构建）

低配 ECS 上跑前端编译容易吃满内存卡死，改为由 GitHub Actions 在云端编译打包双架构镜像（`linux/amd64` + `linux/arm64`）并推送到阿里云 ACR，服务器只负责拉取并重启：

1. **一次性配置（GitHub + 阿里云 ACR 个人版）**：
   - 在阿里云容器镜像服务（ACR 个人版，免费）创建命名空间与仓库（如 `inventory-system-v3`）；
   - 在 GitHub 仓库 `Settings -> Secrets and variables -> Actions` 添加 3 个 Secrets：
     - `ACR_IMAGE`：仓库完整地址（不含 tag），例如 `crpi-xxxx.cn-hangzhou.personal.cr.aliyuncs.com/my-ns/inventory-system-v3`
     - `ACR_USERNAME`：阿里云 ACR 访问凭证用户名
     - `ACR_PASSWORD`：阿里云 ACR 访问凭证密码 / 固定密码
   - 以后每次 `git push origin master` 或推送版本 tag（如 `v3.1.0`），[.github/workflows/release-image.yml](../.github/workflows/release-image.yml) 会自动构建并推送 `latest`、`sha-xxxxxxx` 及对应 tag 镜像。

2. **服务器首次配置**：
   - 登录镜像仓库并在 `.env` 填入镜像地址：
     ```bash
     docker login <你的ACR域名>
     # 在 .env 中添加：
     # INVENTORY_IMAGE=crpi-xxxx.cn-hangzhou.personal.cr.aliyuncs.com/my-ns/inventory-system-v3:latest
     ```

3. **日常发版与按版本回滚**（服务器 0 编译）：
   ```bash
   cd /opt/inventory-system-v3
   docker compose -f docker-compose.yml -f docker-compose.image.yml pull
   docker compose -f docker-compose.yml -f docker-compose.image.yml up -d --no-build
   ```
   - 如需回滚到指定版本，只需把 `.env` 中的 `INVENTORY_IMAGE` 末尾 tag 改为历史 `sha-xxxxxxx` 或 `v3.x.x`，再执行上面两条命令即可。

验证健康检查（宿主机映射端口见 [docker-compose.yml](../docker-compose.yml)）：

```bash
curl -s http://127.0.0.1:18082/api/health
```

### 配置宿主机 Nginx（Cloudflare + HTTPS）

参考 [deploy/nginx.conf.example](../deploy/nginx.conf.example) 配置域名证书与 `proxy_pass http://127.0.0.1:8102`，重点保留：
- `X-Real-IP` / `X-Forwarded-For` / `X-Forwarded-Proto` 请求头（供 FastAPI 限流与代理识别）；
- `client_max_body_size 20m`（防止大图上传被 Nginx 拦截）；
- `proxy_read_timeout 120s`（大批量报价单导出预留时间）。

---

## 4. 自动备份与恢复

### 自动定时任务（默认开启 `BACKUP_ENABLED=true`）
- **每日 03:30（北京时间）**：执行 SQLite 在线备份 + `PRAGMA quick_check`，存至 `/data/backups/daily/`，保留 14 天；清理超过 24 小时未被任何商品引用的孤儿主图。
- **每周日 04:00（北京时间）**：全量归档数据库与 `/data/uploads/` 至 `/data/backups/weekly/`，保留 8 周。

### 手动备份与离线恢复

```bash
# 容器内手动执行一次每日或每周备份
docker exec inventory-v3 python /app/api/scripts/backup.py --mode daily
docker exec inventory-v3 python /app/api/scripts/backup.py --mode weekly

# 停机恢复到指定数据目录（会校验完整性并保留恢复目标 backups/ 目录）
docker compose down
python3 api/scripts/restore.py --backup /path/to/backup-file --target-data-dir ./data
docker compose up -d
```
