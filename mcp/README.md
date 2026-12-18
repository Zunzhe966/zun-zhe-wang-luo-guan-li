# 网络管理 MCP Server

让 AI 助手（Claude Desktop / Codex / WorkBuddy 等）帮不懂电脑的人管理网络：查看状态、开启/关闭分流、一键恢复正常网络、管理软件/域名规则和云服务器。

## 是什么

- MCP 协议服务器（stdio；可选 HTTP 桥 19092）。
- 暴露 **27 个工具**（以 `TOOLS` 数组为准）。
- **核心动作（status / start_proxy / stop_proxy / restore_network）直接调用主程序的 `--cli`**，与桌面界面使用同一套 Rust 核心实现；本文件只做协议适配与参数校验。
- 默认状态是「正常上网」；只有 `start_proxy` 才会把系统代理指向 127.0.0.1:7891。
- 用户说"上不了网"时，AI 应先调用 `restore_network`：关所有代理/PAC、修复被写死且不通的 DNS、实际探测联网结果并返回人话结论。

## 主要工具

| 工具 | 说明 |
|---|---|
| `status` | 是否分流、系统代理状态、节点/当前节点、DNS 状态 |
| `start_proxy` | 开启分流（系统代理 → 127.0.0.1:7891，按规则决定直连/节点） |
| `stop_proxy` | 关闭分流 |
| `restore_network` | **一键恢复正常网络**（停内核 + 清代理/PAC + 修 DNS + 真实连通验证） |
| `list_nodes` / `switch_node` / `test_node_delay` / `node_health` / `fetch_subscription` | 节点与订阅 |
| `list_apps` / `set_app_mode` / `list_domain_rules` / `add_domain_rule` / `remove_domain_rule` | 软件/域名分流 |
| `check_network` / `download_proxy` / `probe_route` / `list_connections` | 连通性、双路出口（7892/7893）、实时连接 |
| `doctor` / `check_update` / `apply_update` / `list_free_models` / `guide` | 自检、更新、台账、手册 |
| `list_servers` / `select_server` / `server_metrics` / `ssh_exec` | 云服务器（非交互命令，无隧道/端口转发） |

已删除：`set_system_proxy`、`audit_network`、`remove_privileged_helper`、`reapply_takeover`。

## 运行

```bash
# stdio（给 MCP 客户端配置 command = python3, args = [".../mcp/server.py"]）
python3 mcp/server.py

# 可选 HTTP 桥
python3 mcp/server.py --http 19092
```

二进制定位顺序：`MAGIC_AGENT_BIN` 环境变量 → `/Applications/尊者网络管理.app/Contents/MacOS/magic-agent` → 项目 `src-tauri/target/{release,debug}/magic-agent`。找不到时工具会返回明确错误。

## 安全

- HTTP 桥 `/extension`、`/rpc` 一律需要 Bearer token（`Authorization: Bearer <token>`）；跨站 Origin 403；仅 `/health` 只读免鉴权。
- token 存放在 `~/Library/Application Support/magic-agent/http-bridge.token`（0600）；请求头 `Authorization: Bearer <token>`。
- `check_update` 读已安装 App 的版本号；GitHub 通道先直连，失败且内核在跑时走节点代理。
- 本 server 不修改系统网络设置，一切系统级动作都由主程序 `--cli` 完成。
