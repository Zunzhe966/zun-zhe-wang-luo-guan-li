# 04 · MCP 适配层（`mcp/server.py`）

> v0.5.0 瘦身后约 1,859 行，**不再是第二套引擎**。

## 角色

- 对 AI 客户端暴露 27 个工具（stdio JSON-RPC / 可选 HTTP 19092）。
- **状态、开启、关闭、恢复正常网络** → 调用主程序：`magic-agent --cli status|start|stop|recover|reload`。
- **规则/软件/节点**：读写 `config.json`（含清空保护），改完调用 `--cli reload` 热更新。
- **SSH/服务器/更新/免费模型/网络探测**：Python 侧独立实现（不涉及系统代理/内核启停）。
- 二进制定位：环境变量 `MAGIC_AGENT_BIN` → `/Applications/尊者网络管理.app/Contents/MacOS/magic-agent` → 项目 `target/{release,debug}/magic-agent`。

## 工具清单（27）

| 工具 | 说明 |
|---|---|
| `status` | 内核/系统代理/节点/DNS 状态（CLI status + DNS 体检） |
| `start_proxy` | 开启分流（CLI start） |
| `stop_proxy` | 关闭分流（CLI stop） |
| `restore_network` | **恢复正常网络**（CLI recover，返回人话结论） |
| `list_nodes` / `switch_node` | 节点列表 / 切换（API 秒切） |
| `list_apps` / `set_app_mode` | 软件分流配置 |
| `list_domain_rules` / `add_domain_rule` / `remove_domain_rule` | 域名规则（含参数校验与注入防护） |
| `fetch_subscription` | 拉订阅并合并节点 |
| `test_node_delay` / `node_health` | 节点延迟 |
| `check_network` | 百度直连 + 当前节点到 Google 连通性 |
| `download_proxy` / `probe_route` | 7892/7893 双路出口与实测对比 |
| `list_connections` | 实时连接（mihomo API） |
| `doctor` | 自检：内核/系统代理/节点/DNS |
| `check_update` / `apply_update` | 更新检查与验签安装 |
| `list_free_models` / `guide` | 免费模型台账 / 使用手册 |
| `server_metrics` / `list_servers` / `select_server` / `ssh_exec` | 云服务器 |

**已删除**：`audit_network`、`remove_privileged_helper`、`set_system_proxy`、`reapply_takeover`；对应的审计、账本、PAC、入口模式逻辑一并删除。

## 与 Rust 的契约

- `--cli` 输出 JSON；失败时 `{ "ok": false, "error": "..." }`。
- `status` 输出：`{running, proxyPort, nodes, selectedNode, systemProxy}`（camelCase）。
- 失败不吞：`start_proxy`/`stop_proxy` 把 `error` 作为 `message` 返回给 AI。
- 写规则后若内核在跑：`--cli reload` 失败会返回 `ok:false` 并说明"配置已保存但热更新失败"。

## HTTP 桥（可选，19092）

- `/health` 只读免鉴权（探活）。
- `/extension`、`/rpc`：一律要求 Bearer token；带 `Origin` 时还必须同源。**不再**以"没有 Origin"作为免鉴权理由。
- token 存 `~/Library/Application Support/magic-agent/http-bridge.token`（0600）。
- 跨站请求 403；缺 token 的任何请求 401。
- 更新工具：`check_update` 读已安装 App 的 `Info.plist` 版本；`apply_update` 先直连，失败且内核在跑时自动走代理重试。

## 回归测试（13 项）

`tests/test_regressions.py`：工具表/裁剪、CLI 委托（状态/开关/恢复）、规则热更新失败暴露、域名校验与持久化、doctor、双路指标、HTTP 桥鉴权与兼容、`list_servers` 指标结构。
