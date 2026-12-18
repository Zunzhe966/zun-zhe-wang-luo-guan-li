# 尊者网络管理（Network Manager）

> macOS 桌面网络管理工具：**默认就是正常电脑的上网状态**；点「开启分流」后，只有你指定的软件和网站走服务器，其余全部直连；点「恢复正常网络」一键回到正常。

---

## 一、它解决什么问题

很多代理软件会把整台电脑的网络都改道，一旦软件崩了、关机了，系统里留下指向死端口的代理或写死的 DNS，整机就上不了网，还不懂电脑的话基本救不回来。

这个软件的原则反过来：

1. **默认什么都不碰**。不安装、不开启时，电脑网络和没装这个软件一样。
2. **只有一个开关**：「开启分流」把系统代理指向本机内核（127.0.0.1:7891），按规则分流；「恢复正常网络」关掉所有代理、修掉写死且不通的 DNS，并真的探测能否上网。
3. **任何异常都回到正常**：软件崩溃、被强杀、关机重启、点退出——系统代理都会被关掉；开机登录时还有一个自愈小程序兜底（清理残留 + 修复被写死且不通的 DNS）。
4. **打开软件不会自动接管**：只有你点「开启分流」才会改系统网络。

>>> 简而言之：**你不需要懂网络。出问题就点「恢复正常网络」。**

---

## 二、怎么用

| 操作 | 在哪里 | 做什么 |
|---|---|---|
| **开启分流** | 总览页 | 启动内核 + 系统代理指向 127.0.0.1:7891；之后按软件/域名规则决定走服务器还是直连 |
| **恢复正常网络** | 总览页（任何时候可点） | 停内核、关所有代理和旧版 PAC、清脏地址、修复被写死且不通的 DNS、实际探测上网是否恢复（DNS 解析 + 外网 443） |
| **哪些软件走代理** | 软件分流页 | 每个 App 设为「走代理」或「直连」；未列出的全部直连 |
| **哪些网站走代理** | 域名分流页 | 每个域名目标设为「代理」「直连」或某节点；未列出的全部直连 |
| **换节点 / 订阅 / 延迟** | 云服务器页、MCP | 节点列表、切换、订阅拉取、延迟探测 |
| **更新** | 设置页 | 检查更新（GitHub 公开发布 / 本地测试通道），Ed25519 验签后安装 |

**分流规则**：未命中的流量（国内、内网、本机、没列出的软件）一律直连（`MATCH,DIRECT`）；只有明确列出的软件/域名走代理。另有 7892（无条件直连）和 7893（无条件走节点）两个固定出口给 AI/脚本按需使用，决策权在调用方。

---

## 三、状态只有两个

| 状态 | 系统网络 | 内核 |
|---|---|---|
| **正常上网（默认）** | 不写代理、不写 PAC、不改 DNS（除非检测到被写死且不通的 DNS，在点「恢复正常网络」或登录自愈时修回自动） | 可停可开，不影响系统 |
| **分流中** | 系统代理 → 127.0.0.1:7891 | 运行中（规则分流） |

没有「入口模式」「账本」「体检」「漂移巡检」这些层了：状态就是"代理开着没开着"。v0.4.3 的 `entryMode`（off/pac/system）、PAC、账本、网络体检、第三方代理清理、接管确认、漂移归位已在 v0.5.0 全部删除。

**自动兜底（不需要用户操作）**：
- 退出 / Cmd+Q / SIGTERM / SIGHUP：停内核 + 关系统代理。
- 看门狗（App 打开时每 15 秒）：系统代理还开着但内核不在了 → 立即恢复正常。
- 启动自检：上一次强杀/断电留下"入口开着、内核没跑" → 立即恢复正常并提示。
- 登录自愈 LaunchAgent（`com.magic.agent.selfheal`，`--selfheal`）：关掉残留入口 + 修复被写死且不通的 DNS。**开机后不必先打开 App**。
- 设置系统代理失败：停内核、关入口、报错，绝不留下半套状态。

---

## 四、AI 控制（MCP）

`mcp/server.py` 暴露 **27 个工具**。状态、开启、关闭、恢复网络全部委托给主程序的 `--cli`（和界面同一套核心实现，不再有第二份 Python 引擎）：

- 状态/开关：`status`、`start_proxy`、`stop_proxy`、`restore_network`（一键恢复正常网络）
- 分流：`list_apps`、`set_app_mode`、`list_domain_rules`、`add_domain_rule`、`remove_domain_rule`、`list_nodes`、`switch_node`、`test_node_delay`、`node_health`、`fetch_subscription`
- 连通性：`check_network`、`download_proxy`、`probe_route`、`list_connections`
- 自检/更新：`doctor`、`check_update`、`apply_update`、`list_free_models`、`guide`
- 云服务器：`list_servers`、`select_server`、`server_metrics`、`ssh_exec`

HTTP 桥（`/extension`、`/rpc`）一律需要 Bearer token（不再因"没有 Origin"放行）；`/health` 只读免鉴权；跨站 Origin 一律 403。token 在 `~/Library/Application Support/magic-agent/http-bridge.token`（0600）。安装向导见 `mcp/README.md`。

**给 AI 的约定**：用户说"上不了网/网络坏了"时，先调 `restore_network`，它会关代理、修 DNS、并实际测试联网结果，返回人话结论；不要自行改系统设置。

---

## 五、技术栈

| 层 | 选型 |
|---|---|
| 桌面壳 | Tauri 2（Rust + Vue 3） |
| 代理内核 | mihomo（外部独立进程，用户态，无需 root） |
| 协议 | VLESS + Reality + XTLS Vision（配置解析） |
| SSH | 系统 ssh + expect（密码/私钥存 macOS Keychain，不落盘） |
| 更新 | Tauri updater（Ed25519 签名，GitHub Release） |

**安全默认**：内核端口全部 127.0.0.1；控制 API 有 secret；`mihomo.yaml` 0600；日志 0600；系统代理修改逐服务写后读回对账，失败自动恢复。

---

## 六、已知边界（如实说明）

- macOS 没有"按软件设置系统代理"的接口。本软件是靠**系统代理 + 内核规则**实现分流的：开启后所有遵守系统代理的流量会先进入本机内核，再由规则放行直连或走节点。"其他流量直连"是内核规则保证的。不遵守系统代理的软件（部分游戏/命令行工具）不受管。
- 不提供 TUN / 虚拟网卡 / 透明代理，不需要 root 权限，也不会修改系统 DNS 为公共 DNS（只有检测到手工写死且不通时才改回自动）。
- 只支持 macOS（arm64）。
- 按软件分流只在开启分流时生效；关闭后一切直连。
- 不杀第三方代理进程，不清理其他软件的设置；`entry_active` 只认本程序端口 7891 或旧版本地 PAC（18080/18090）。

---

## 七、目录

```
src-tauri/src/
  core.rs           核心状态机：start / stop / recover / status / 规则生成（GUI、CLI、MCP 共用）
  lib.rs            轻量 Tauri 命令薄壳（配置、SSH、状态）
  system_proxy.rs   系统代理读写 + 对账 + 清脏地址
  dns_guard.rs      DNS 体检 + 修复 + 外网连通验证
  mihomo.rs         内核进程与配置生成
  apps.rs           本机 App 扫描与进程规则
  config.rs         配置读写（含清空保护）
  ssh.rs keychain.rs 云服务器 SSH
  updater.rs        自更新
  main.rs           入口（GUI / --cli / --selfheal / --dns-check / --repair-dns / --proxy-status）
ui/src/             Vue 3 界面（总览、实时连接、软件分流、域名分流、云服务器、仪表盘、控制台、设置）
mcp/server.py       MCP 适配层（27 工具；核心委托 --cli）
```

## 八、开发与发布

```bash
cd src-tauri && cargo test --offline      # Rust 单测
python3 -m pytest tests/test_regressions.py -q
cd ui && pnpm build
cd src-tauri && cargo tauri build
./scripts/release.sh 0.5.0                # 构建 + 签名 + 更新 feed
```

版本号三处同步：`src-tauri/tauri.conf.json`、`src-tauri/Cargo.toml`、`ui/package.json`。
更新 feed：GitHub Release 的 `latest.json` + `magic-agent_<version>_aarch64.app.tar.gz(.sig)`。
