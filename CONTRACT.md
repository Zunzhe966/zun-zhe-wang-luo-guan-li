# CONTRACT.md — 尊者网络管理项目宪法

> 改代码 → 更新本文件。本文件与其他文档冲突时，本文件优先。
> 当前版本：**v0.5.0（2026-12-18）「剪复杂」**。历史约束保留在 git 与 HISTORY.md。

## 一、产品定位（唯一标准）

1. **默认 = 正常电脑上网**：不写代理、不写 PAC、不改 DNS、不杀第三方进程。
2. **开启分流** = 用户明确点击后：启动 mihomo 内核 + 系统代理 → 127.0.0.1:7891；由规则决定直连/走节点，**未命中规则一律直连**。
3. **恢复正常网络** = 回到已知的正常状态（不是回放旧快照）：
   - 停内核；
   - 关闭所有网络服务的 HTTP/HTTPS/SOCKS 代理 + 旧版 PAC + 复位脏服务器地址；
   - 仅在"DNS 解析失败且像是被手工钉死"时，把手工 DNS 改回自动获取；
   - **实际探测**（DNS 解析 + 外网 443 连通）并把结论说成人话；
   - 成功标准是"真的能上网"，不是命令返回 0。
4. **AI 入口（MCP）只是适配层**：状态/开启/关闭/恢复委托主程序 `--cli`，与 GUI 同一套核心实现。

## 二、状态模型与红线

**状态只有两个：正常 / 分流中。**

- 默认打开 App **不得**自动启动代理、不得自动改系统设置；只允许只读检查 + 对残留的自动恢复。
- `start_proxy`：先确认节点非空 + DNS 可解析；启动内核；**用内核实测当前节点延迟（不通就停内核并拒绝开启，说清原因）**；设置系统代理并逐服务对账；**任一步失败 → 停内核 + 关闭入口 + 报错**，绝不留半套状态。
- `stop_proxy`：停内核 + 关系统代理，不改 DNS。
- `recover_network`（MCP `restore_network`）：见上，任何时候可调用。
- **入口判定只认本程序的端口**：`system_proxy::entry_active()` = 系统代理指向 127.0.0.1:7891，或旧版本地 PAC（127.0.0.1:18080/18090）。**绝不允许**把用户自己或其他软件的代理/PAC 当成我们的入口去清掉。
- **删除的功能不得复活**（除非修订本宪法）：接管账本（ledger）、快照回放、漂移巡检/归位、网络体检（auditor）、第三方代理进程清杀、接管确认、PAC 模式、`entryMode` 三选一、TUN、sudo/root 内核、特权控制器。

## 三、生命周期兜底（必须存在且不得改坏）

- 退出（RunEvent::Exit / SIGTERM / SIGHUP）：停内核 + 关系统代理。
- 看门狗（App 运行中每 15s）：入口还开着但内核不在 → 恢复正常。
- 启动自检：入口开着但内核不在（上次强杀/断电残留）→ 恢复正常并提示（一次性）。
- 登录自愈 LaunchAgent `com.magic.agent.selfheal` → `--selfheal`：清理我们的残留入口 + 修复被手工写死且不通的 DNS。**开机后不需要先打开 App，也不需要用户懂电脑。**
- DNS：只在 `dns_guard::check()` 失败（服务器全不应答或为空）且存在手工 DNS 时改回自动；DNS 只是路由网络故障（Wi-Fi 没连/路由器没网）时不动 DNS，只如实报告。

## 四、模块边界（各管一件事，不互相塞逻辑）

| 模块 | 只负责 |
|---|---|
| `core.rs` | 两态状态机 + 规则生成（GUI/CLI/MCP 唯一实现） |
| `system_proxy.rs` | 系统代理写入/对账/关闭/脏地址复位；不认 PAC 模式 |
| `dns_guard.rs` | DNS 体检、修复、外网连通验证 |
| `mihomo.rs` | 内核进程、配置生成、热重载 |
| `config.rs` | 配置读写（含清空保护）与兼容迁移 |
| `lib.rs` | 轻量 Tauri 命令薄壳；生命周期收尾；`--cli` |
| `apps.rs` `ssh.rs` `keychain.rs` `updater.rs` | 各自独立功能 |
| `mcp/server.py` | MCP 协议/工具表/HTTP 桥/SSH/更新；核心动作全部调用 `--cli` |

## 五、安全红线（保留）

- 崩溃/异常须留本地痕迹：全局 panic hook 写 `~/Library/Logs/magic-agent/panic.log`（只写本地文件）。

- 内核用户态运行；禁止恢复 sudo/root 启动、osascript 提权、特权控制器脚本。
- TUN 关闭（`tun.enable: false`）；所有监听端口绑定 127.0.0.1。
- `mihomo.yaml` 与日志权限 0600；API secret 不返回给前端；SSH 明文不落盘。
- HTTP 桥：跨站 Origin 必须 403；`/extension`、`/rpc` **一律**要求 Bearer token（无 Origin 不等于可信，本机任意进程都可发无 Origin 请求）；仅 `/health` 只读免鉴权。
- 配置写入禁止"把有节点/服务器/订阅的配置整份清空"（Rust 与 Python 同口径）；`config::save` 原子写（tmp+rename）；Rust 与 Python 用同一把 flock 文件锁（`config.json.lock`）串行化写。
- 更新：App 启动时静默检查（可在对话框跳过该版本）；MCP `check_update` 以**已安装 App** 的 Info.plist 版本为准；GitHub 通道直连失败且内核在跑时自动走代理重试。
- 更新包必须 Ed25519 验签（Blake2b-512 摘要）。

## 六、回归基线

```bash
cd src-tauri && cargo test --offline      # Rust 单测
python3 -m pytest tests/test_regressions.py -q
cd ui && pnpm build
```

发版走 `scripts/release.sh <version>`（或等价手工步骤：三处版本号统一 → 构建 + 签名 → 上传 Release + `latest.json`）。版本号：`src-tauri/tauri.conf.json`、`src-tauri/Cargo.toml`、`ui/package.json`。
