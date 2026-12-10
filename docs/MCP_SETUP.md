# 库存系统 v3 MCP 接入指南（Antigravity & Codex）

通过本地 stdio MCP Server（[inventory_mcp.py](../api/scripts/inventory_mcp.py)）连接库存系统 v3 HTTP API，实现在 Antigravity 与 Codex 对话中查库、导出报价单、出入库、盘点调整与商品批量治理。

---

## 安全机制说明

1. **独立 API Token**：不把管理员登录密码交给 AI，而是通过 `.env` 中的 `AGENT_API_TOKEN`（`Authorization: Bearer ...`）鉴权，可随时轮换或清空吊销。
2. **后端只读开关（默认开启）**：`AGENT_API_READONLY=true` 时，后端只放行查询与报价单导出，拦截所有写接口返回 `403`；先连测试环境验证无误后，再按需改为 `false`。
3. **两阶段预览与防重扣**：所有写工具默认 `dry_run=true` 返回变更前后对比和 `idempotency_key`；确认提交（`dry_run=false`）时强制携带 `idempotency_key` 与预期箱数（`expected_carton_count`），网络超时重试只记一笔流水，若中途有人改过库存则返回 `409` 拦截。

---

## 第一步：配置后端 Token 并重建/重启服务

1. 生成一个高强度随机 Token（不要直接用登录密码）：

```powershell
api\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
```

2. 在 `.env` 中新增（先保持只读，测试库/本地验证通过后再决定是否打开写入）：

```env
AGENT_API_TOKEN=替换成刚才生成的随机Token
AGENT_API_READONLY=true
```

3. 重新构建并启动容器（应用最新代码与数据库迁移 `0003_movement_idempotency_key`）：

```powershell
docker compose up -d --build
```

> 建议先用本地测试容器（如 `http://127.0.0.1:18082`）验通全部流程，确认无误后再同步配置到云服务器并切换 `INVENTORY_BASE_URL` 到生产 HTTPS 域名。

---

## 第二步：接入 Antigravity

编辑全局 MCP 配置文件 `C:\Users\<你的用户名>\.gemini\config\mcp_config.json`（若已有其他服务器，将 `"inventory-v3"` 合并进 `"mcpServers"`）：

```json
{
  "mcpServers": {
    "inventory-v3": {
      "command": "d:\\库存系统v3\\api\\.venv\\Scripts\\python.exe",
      "args": ["d:\\库存系统v3\\api\\scripts\\inventory_mcp.py"],
      "env": {
        "INVENTORY_BASE_URL": "http://127.0.0.1:18082",
        "INVENTORY_API_TOKEN": "替换成与.env一致的AGENT_API_TOKEN",
        "INVENTORY_TIMEOUT_SECONDS": "30"
      }
    }
  }
}
```

保存后在 Antigravity 界面刷新 / 重启 MCP Servers，即可看到 `inventory-v3` 提供的 14 个工具。

---

## 第三步：接入 Codex

### 方式 A：CLI 一行命令注册（推荐）

```powershell
codex mcp add inventory-v3 `
  --env INVENTORY_BASE_URL=http://127.0.0.1:18082 `
  --env INVENTORY_API_TOKEN=替换成与.env一致的AGENT_API_TOKEN `
  --env INVENTORY_TIMEOUT_SECONDS=30 `
  -- d:\库存系统v3\api\.venv\Scripts\python.exe d:\库存系统v3\api\scripts\inventory_mcp.py
```

### 方式 B：手动编辑 `~/.codex/config.toml`

在 `C:\Users\<你的用户名>\.codex\config.toml` 末尾追加：

```toml
[mcp_servers.inventory-v3]
command = "d:\\库存系统v3\\api\\.venv\\Scripts\\python.exe"
args = ["d:\\库存系统v3\\api\\scripts\\inventory_mcp.py"]

[mcp_servers.inventory-v3.env]
INVENTORY_BASE_URL = "http://127.0.0.1:18082"
INVENTORY_API_TOKEN = "替换成与.env一致的AGENT_API_TOKEN"
INVENTORY_TIMEOUT_SECONDS = "30"
```

---

## 第四步：试跑与放开写权限

1. 在对话里先试只读任务（此时 `AGENT_API_READONLY=true`）：
   - “帮我查一下当前库存概览和零库存商品。”
   - “把虎跳仓库存大于 10 箱的花瓶导出一份国内报价单到 `D:\报价单.xlsx`。”
2. 确认查询与导出无误后，如需放开出入库、盘点与商品建档/编辑，将服务端的 `.env` 改为：
   ```env
   AGENT_API_READONLY=false
   ```
   并执行 `docker compose up -d --force-recreate` 使环境变量生效。
3. 执行写入时，让 AI 先预览（`dry_run=true`）并核对货号、装箱数、原箱数与变动后箱数后再确认提交。
