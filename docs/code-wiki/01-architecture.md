# 01 · 架构

## 一句话

`core.rs` 管"正常/分流中"两个状态；`system_proxy.rs` 只管系统代理的写与对账；`dns_guard.rs` 只负责 DNS 体检/修复/连通验证；`mihomo.rs` 管内核。`lib.rs` 是 Tauri 薄壳，`main.rs` 提供 `--cli` 与几个无界面开关给 MCP/自愈用。**三层（GUI、CLI、MCP）共用一套实现。**

## 状态机

```
             start()                             stop() / recover()
   ┌──────────────┐   ──────────────────▶   ┌──────────────┐
   │   正常（默认）  │                         │   分流中       │
   └──────────────┘   ◀──────────────────   └──────────────┘
        ▲   ▲            recover_if_stale()         │
        │   └──────────── 看门狗/启动自检/登录自愈 ────┘
        └────────────── 退出/信号收尾
```

- **正常**：系统里没有指向我们端口的代理；DNS 正常时不动 DNS。
- **分流中**：mihomo 在跑 + 系统代理指向 127.0.0.1:7891。
- `start()`：节点非空 → DNS 可解析 → 起内核 → 设置代理并对账；任一步失败 → 停内核 + 清入口 + 报错。
- `recover()`：停内核 → 关所有服务代理/旧版 PAC/脏地址 →（仅当解析失败且像手工钉死）DNS 改回自动 → DNS+外网 443 真实探测 → 返回人话结论。
- `recover_if_stale()`：入口开着但内核不在 → `recover()`。启动、看门狗、登录自愈共用。

## 生命周期（全部要回正常）

- 退出（窗口关闭 / Cmd+Q / RunEvent::Exit）与 SIGTERM/SIGHUP：停内核 + 关系统代理。
- App 运行中看门狗（15s）：入口开着但内核不在 → 恢复正常。
- 启动自检：上次强杀/断电残留 → 恢复正常，并把结论作为一次性提示显示在总览。
- 登录自愈 LaunchAgent `com.magic.agent.selfheal`（`--selfheal`）：清理残留入口 + 修复被手工写死且不通的 DNS。
- **打开 App 不再自动开启代理**。

## 入口判定（安全边界）

`system_proxy::entry_active()` 只认：HTTP/SOCKS 指向 127.0.0.1:7891，或旧版本地 PAC（127.0.0.1:18080/18090）。**不认**用户自己或其他软件的代理/PAC —— 避免把别人的设置当"残留"清掉。

## 进程模型

- GUI：`magic-agent`（Tauri），用户态启动；内核 mihomo 是独立子进程（`magic-agent/runtime/bin/mihomo`），用户态。
- 登录自愈：launchd 以当前用户运行 `magic-agent --selfheal`。
- MCP：`python3 mcp/server.py`（stdio 或 HTTP 19092）；状态/启停/恢复通过子进程调用 `magic-agent --cli <cmd>`。
- 无 root、无 sudo、无 osascript、无 TUN。

## 文件位置

| 路径 | 内容 |
|---|---|
| `~/Library/Application Support/magic-agent/config.json` | 配置（nodes/apps/domainRules/ssh 等）；0600；清空保护 |
| `.../magic-agent/runtime/mihomo.yaml` | 生成的 mihomo 配置（含 secret，0600） |
| `.../magic-agent/runtime/mihomo.log` | 内核日志（0600，>10MB 轮转） |
| `~/Library/LaunchAgents/com.magic.agent.selfheal.plist` | 登录自愈 |
| `.../magic-agent/http-bridge.token` | MCP HTTP 桥 token（0600） |

## 模块边界（各管一件事）

| 模块 | 职责 |
|---|---|
| `core.rs` | 两态状态机 + 规则生成（唯一实现） |
| `system_proxy.rs` | 代理写入/读回对账/关闭/脏地址复位/入口判定 |
| `dns_guard.rs` | DNS 体检、修复、外网连通验证 |
| `mihomo.rs` | 内核进程管理、配置生成、热重载 |
| `config.rs` | 配置读写/迁移/清空保护 |
| `lib.rs` | Tauri 命令薄壳 + 生命周期 + `--cli` |
| `apps.rs` / `ssh.rs` / `keychain.rs` / `updater.rs` | 独立功能 |

## 端口

| 端口 | 用途 |
|---|---|
| 7891 | 混合端口（按规则分流）；系统代理指向它 |
| 7892 | 无条件直连（给 AI/脚本用） |
| 7893 | 无条件走节点（给 AI/脚本用） |
| 19091 | mihomo 控制 API（secret 鉴权） |
| 1054 | 内核 DNS（仅在流量进内核后使用） |
| 19092 | MCP HTTP 桥（可选） |
