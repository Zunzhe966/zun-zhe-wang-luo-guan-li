# 02 · Rust 后端

## 模块一览（v0.5.0）

| 文件 | 行数 | 职责 |
|---|---|---|
| `core.rs` | 279 | **核心状态机**：`start / stop / recover / recover_if_stale / login_heal / reload_rules / status`；规则生成 `settings_to_app_rules` |
| `lib.rs` | 1263 | Tauri 命令薄壳（状态/配置/应用扫描/启停恢复/SSH/服务器）；生命周期收尾；`--cli` 实现；测试 |
| `mihomo.rs` | 1110 | 内核配置生成（规则/监听/防泄漏）、启停、状态、热重载 |
| `config.rs` | 1266 | 配置结构、读写、兼容迁移、清空保护、订阅解析 |
| `apps.rs` | 939 | 扫描 `/Applications` 等 + 运行中进程，生成进程规则 |
| `ssh.rs` | 670 | ssh/expect 交互与非交互执行 |
| `dns_guard.rs` | 424 | DNS 查询探测、`repair_to_dhcp`、`connectivity_ok`（DNS + 外网 443） |
| `system_proxy.rs` | 376 | 系统代理写入/对账/关闭、脏地址复位、`entry_active` |
| `updater.rs` | 321 | 更新通道、检查/下载/验签/安装 |
| `keychain.rs` | 69 | 读取 SSH 密钥（macOS Keychain） |
| `main.rs` | 41 | 入口与命令行开关 |
| bin `dump_conf`、`magic_probe` | — | 调试工具：规则输出 / 启停探针 |

**已删除**：`ledger.rs`、`auditor.rs`、`pac.rs`（账本、体检、PAC）。

## 核心 API（core.rs）

```rust
pub fn start() -> Result<MihomoStatus, String>   // 节点/DNS 校验 → 起内核 → 系统代理 + 对账；失败全回滚
pub fn stop() -> Result<(), String>              // 停内核 + 关系统代理
pub fn recover() -> String                       // 恢复正常：关代理/PAC → 按需修 DNS → 真实验证 → 人话结论
pub fn recover_if_stale() -> Option<String>      // 入口开着但内核不在 → recover()
pub fn login_heal() -> String                    // 登录自愈：残留 + DNS 钉死修复
pub fn reload_rules() -> Result<(), String>      // 内核在跑时热更新规则
pub fn status() -> CoreStatus                    // {running, proxyPort, nodes, selectedNode, systemProxy}
pub fn status_json() -> String
pub fn settings_to_app_rules(...) -> Vec<(Vec<String>, String)>
```

规则：`domainRules` + 已确认的 `apps` → mihomo 规则；未命中一律 `MATCH,DIRECT`。

## Tauri 命令（24 个）

| 分类 | 命令 |
|---|---|
| 状态/配置 | `get_status`、`get_config`、`save_config`、`scan_apps` |
| 分流 | `start_proxy`、`stop_proxy`、`recover_network` |
| 健康 | `check_dns`、`repair_dns` |
| 订阅/API | `fetch_subscription`、`proxy_api` |
| SSH | `ssh_connect`、`ssh_write`、`ssh_read`、`ssh_disconnect`、`ssh_exec` |
| 服务器 | `server_metrics`、`select_ssh_server`、`delete_ssh_server`、`self_test` |
| 更新 | `get_update_channel`、`set_update_channel`、`check_channel_update`、`install_channel_update` |

**已删除命令**：`check_conflicts`、`takeover_plan`、`kill_foreign_proxies`、`list_foreign_proxies`、`audit_network`、`restore_network`、`reapply_takeover`、`accept_drift`、`set_system_proxy`。

## 无界面开关（main.rs）

| 参数 | 作用 |
|---|---|
| `--cli status` | JSON 状态（`running/proxyPort/nodes/selectedNode/systemProxy`） |
| `--cli start` | 开启分流；输出 `{ok, error?, status?}` |
| `--cli stop` | 关闭分流 |
| `--cli recover` | 恢复正常网络 |
| `--cli reload` | 热更新规则 |
| `--selfheal` | 登录自愈（launchd 调用） |
| `--dns-check` | 只读 DNS 体检 JSON |
| `--repair-dns` | 手工 DNS 改回自动 |
| `--proxy-status` | 状态 + DNS JSON |
| `--install-selfheal` | 安装/刷新 LaunchAgent |

## 系统代理读写要点（system_proxy.rs）

- `set_system_proxy(true, 7891)`：先关旧 PAC → 逐服务写 HTTP/HTTPS/SOCKS → 开启 → 读回核对（scutil 全局开关 + 端口匹配）。
- 关闭：逐服务复位脏 `Server`（非空且不是 127.0.0.1 → 写回 127.0.0.1:0）→ 关闭三条通道；`disable_everything` 额外关闭 PAC。
- 列表过滤蓝牙/Thunderbolt Bridge/iPhone 等虚拟服务。
- `entry_active()` 只认我们自己的 7891 或旧本地 PAC。

## 生命周期（lib.rs::run）

信号收尾（SIGTERM/SIGHUP）→ 停内核 + 关代理；安装/刷新登录自愈；启动残留自愈并写一次性提示；看门狗（15s）入口开但内核不在 → `recover()`；RunEvent::Exit → 停内核 + 断 SSH + 关代理、关代理。

## 测试

`cargo test --offline`：56 项通过（含配置解析/清空保护、system_proxy 解析与脏地址、DNS 解析器、SSH 指标解析、HTTP 响应解析等）。
