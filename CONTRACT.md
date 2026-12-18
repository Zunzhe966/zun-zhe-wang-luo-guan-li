# CONTRACT.md — 尊者网络管理项目宪法

> 代码合并顺序：改代码 → 更新本文件。本文件与其他文档冲突时，本文件优先。
> 产品定位与重构路线：`docs/设计.md`（一键归序五步闭环）、`docs/重构计划.md`（P0/P1/P2）。

## 冻结的正确状态（2026-09-03 起；2026-09-23 增补安全红线；2026-09-24 v0.4.1 内核用户态化；2026-12-18 v0.4.3 入口模式）

- 架构：Tauri 2 + mihomo 内核。组合根 = `src-tauri/src/lib.rs::run()`；内核管理 = `mihomo.rs::MihomoManager`（深模块，接口只增不删）。
- **内核用户态化红线（v0.4.1，2026-09-24）**：mihomo 以**普通用户态**运行（App/MCP 直接 spawn，stop 直接 kill），**任何路径都禁止恢复 sudoers 免密控制器 / osascript root 启动 / root 内核**。旧特权架构（`/etc/sudoers.d/magic-agent-mihomo` + `/usr/local/lib/magic-agent/mihomo-ctl.sh`）是系统后门级风险（脚本可被替换即免密 root 任意命令），已卸载入口 `remove_privileged_helper`（MCP）+ `scripts/uninstall-privileged-helper.sh`。
- 分流设计：TUN 已**彻底关闭**（`tun.enable: false`，红线冻结）；两条死锁端口 7893(无条件 PROXY)/7892(无条件 DIRECT)。
- **★ v0.4.3 入口模式红线（取代 v0.4.1 的「系统代理是唯一入口」）**：流量入口由 `config.entryMode` 三选一，**互斥**：
  | 模式 | 行为 | 改系统设置 |
  |---|---|---|
  | `off`（**默认**） | 只启动内核 + 本地端口 7892/7893/7891；不写系统代理/PAC/DNS，不杀第三方代理，不记账 | 否 |
  | `pac` | 白名单 PAC：只有「域名分流」target≠direct 的域名进 7891，`PROXY x; DIRECT` fail-open；白名单为空必须报错不得下发假 PAC | 是（只写 PAC） |
  | `system` | 全局 HTTP/HTTPS/SOCKS 代理 → 127.0.0.1:7891 | 是 |
  - **off 模式红线**：`start_proxy` 不得做任何系统网络写操作（不 `networksetup` 写、不杀第三方进程、不留账本）；App 启动 800ms 自动清理仅在非 off 模式执行；`get_status.systemProxy` 必须读 `system_proxy::entry_active()`（PAC 或全局代理任一开着；旧代码只看 HTTPEnable/SOCKSEnable 会在 PAC 下误报 false）。
  - **pac/system 接管红线**（原 P1-A 保留，适用于非 off 模式）：入口必须下发并对账达标，不看历史 systemProxy 意图；不达标 = 半套秩序 → 停内核 + 按账本回滚 + 结账。漂移归位按 entryMode 反查（off 模式不存在系统入口，reapply 直接拒绝）。
  - **DNS 闸门**：仅 `pac`/`system` 模式在 `start_proxy` 前要求 DNS 可解析（`dns_guard::check`）；off 模式不拦（不改系统设置，无需阻断）。
  - 三种模式互斥：切 `system` 前必须 `clear_pac()`；切 `pac` 前 apply_pac 会关闭并复位三条全局代理通道。
  - **Python 侧必须对齐**：`normalize_entry_mode` / `entry_mode_of` / `entry_active` / `apply_entry_mode` / `disable_entry`，start/stop/set_system_proxy/restore/reapply/status 全部按同一套语义（2026-12 整改前 MCP 仍写全局代理、与 Rust PAC 分裂）。
- **监听红线（2026-09-23）**：所有 `listeners` 条目必须显式 `listen: 127.0.0.1`。实测证伪两个旧假设：①`allow-lan: false` 管不到 listeners 段；②`bind-address` 字段对 listener 无效——缺 `listen:` 时内核绑 0.0.0.0，局域网可匿名白嫖节点出口。Rust 单测已锁死断言，升级 mihomo 版本后须重跑 docs/设计.md §七 验收实验。
- **日志权限红线（2026-09-23；v0.4.1 起为用户态日志）**：内核已用户态化后，日志为用户进程文件（受用户 umask 控制），不再存在 root 世界可读问题；启动路径仍须轮转超 10MB 日志（`.log.old`）。**禁止恢复 root 启动路径**（否则重新引入 0644 世界可读全机连接记录问题）。
- 回归基线：`cd src-tauri && cargo test` 全绿（含 `generated_conf_is_valid_mihomo_yaml` 用 `mihomo -t` 真校验配置）。

## 发版流程铁律（2026-09-19 起，**这是唯一正确的发布方式**）

**禁止手工 `cp` 覆盖 `/Applications` 来"发版"。** 必须走 `scripts/release.sh`：

```bash
cd /path/to/尊者网络管理 && bash scripts/release.sh <版本号>
```

它做三件事，缺一不可：
1. 同步三处版本号（`tauri.conf.json` / `Cargo.toml` / `ui/package.json`）——必须始终一致。
2. 构建 + 用 `~/.tauri/magic-agent.key` 签名，产出 `尊者网络管理.app.tar.gz` + `.sig`。
3. 生成 `scripts/updater-feed/latest.json`（updater 更新源）。

App 已内置 updater（`tauri.conf.json` → `plugins.updater.active=true`，endpoint `http://127.0.0.1:7878/latest.json`，`App.vue::checkForUpdateQuiet` 启动时静默检查）。**升级用户走自动更新，不重新下载安装包。**

本地更新源：`cd scripts/updater-feed && python3 -m http.server 7878 --bind 127.0.0.1`。

**改代码后的完整闭环**：改代码 → `cargo test` 全绿 → `release.sh <新版本>` → 部署验证 → `git commit`。三处版本号 + latest.json 版本必须指向同一版本。

## 2026-09-19 变更（v0.2.5 / 回归测试）

- **架构红线：MCP 与 Rust 是同一软件的两个入口，同一功能的行为（含副作用）必须一致。**
  - 原因：回归测试发现 MCP 侧 `start_proxy`/`stop_proxy` 不做系统代理联动，而 Rust 侧做 → 走 MCP 入口停代理后系统代理仍指向已关闭端口，用户断网。
  - 规则：任何改变系统级状态的命令（启停代理、改系统代理），两侧实现必须同步核对。
- **状态查询必须报「真实状态」，不能报「配置意图」。**
  - 反面教材：`status.systemProxy` 曾读 `config.json` 的字段（意图），App 重启后 config 仍 true 但实际已关 → 误导智能体。改为读 `scutil --proxy`（真实值）。
  - 用途：判断"代理是否在服务"用 `mihomo_running()`（进程**且** 控制 API 可响应），不要只看进程存在（孤儿内核会误判）。
- **MCP 工具入参必须当脏数据**：`arguments: null` / 数字 / 字符串混传都不能崩。用 `_str_arg()` 取字符串，`int()` 一律 try/except + 范围夹取。

## 2026-09-19 变更（v0.2.3）

- **架构红线：凡是可能阻塞的 IO，一律 `async fn` + `tauri::async_runtime::spawn_blocking`。**
  - 原因：Tauri 的 `#[tauri::command]` 默认**同步执行在主线程**，任何 SSH 连接、`lsof`/`ps` 扫描、`networksetup`、`curl` 都会冻住整个 UI → macOS 彩色转圈（应用无响应）。
  - 反面教材：点「云服务器仪表盘」触发 `server_metrics`（内部 SSH 最长 20s），界面直接卡死。
- 已 async 化的命令（改回同步 = 重演卡顿）：`get_status`、`server_metrics`、`ssh_exec`、`ssh_connect`、`fetch_subscription`、`start_proxy`、`stop_proxy`、`set_system_proxy`、`save_config`、`scan_apps`、`proxy_api`、`check_conflicts`、`kill_foreign_proxies`、`list_foreign_proxies`。
  - 特别注意 **`get_status`**：它被前端**每 5 秒轮询**，内部会 `TcpStream::connect` 探端口 + `scutil` 子进程；同步化 = 界面周期性微顿。这类「高频轮询命令」尤其不能阻塞主线程。
  - 注意：async 命令**必须返回 `Result`**（Tauri 硬性要求），如 `scan_apps -> Result<Vec<AppEntry>, String>`、`get_status -> Result<AppStatus, String>`。
- `SshManager` 已 `#[derive(Clone)]` + 内部字段全 `Arc<Mutex<..>>`：跨线程共享同一 SSH 会话。取共享实例用 `ssh.inner().clone()`（`State` Deref），不要用 `(*ssh).clone()`。
- `MihomoManager` 已 `#[derive(Clone)]` + `pid: Arc<Mutex<Option<u32>>>`：clone 出的是同一份共享 PID 状态，实例可 move 进阻塞线程池。
- `effective_app_rules_with(config, cached)` 复用 `apps_cache`，保存配置/启动代理时不再全盘扫描 App；`effective_app_rules(config)` 保留为无缓存便捷入口。

## 2026-09-19 变更（v0.2.2）

- **启动即清理第三方代理**：App 启动 800ms 后 + `start_proxy` 时，自动杀第三方代理进程（FlClash/Clash Verge/ClashX/V2Ray/Xray/Surge/sing-box 等）并关闭系统代理，让系统回到干净状态后再启动本程序代理。实现：`lib.rs::cleanup_foreign_proxies/find_foreign_proxies`，前端 `Dashboard.vue` 面板 + `kill_foreign_proxies/list_foreign_proxies` 命令。
  - **铁律**：只匹配可执行文件路径，**绝不匹配整个命令行**（否则 grep/编辑器里含 "clash" 字样会被误杀）；绝不匹配宽泛的 "proxy"/"mihomo"；跳过自身进程及 runtime 目录下自己的内核。
- **`start_proxy` 不再因端口冲突拒绝启动**，改为先清理再启动。
- **卡顿修复**：`apps.rs::scan_network_connections` 的 `lsof` 加 2.5s 硬超时；`App.vue::onMounted` 的 `refreshApps()` 改后台异步（不 await），首屏只拉轻量状态+配置。
- **MCP server**：`_active_server()` 增加从选中代理节点推导 SSH 主机（与 Rust 端 `config.rs::active_server` 对齐）；`ssh_exec` 密码分支 expect 脚本结尾加 `set rc [lindex [wait] 3]; exit $rc` 透传远端退出码。

## 2026-09-03 事故与修复（v0.1.1）

事故：App 关闭后 root mihomo 成为孤儿进程，以 TUN + 8 条切分路由接管全机流量，DIRECT 出站一天 1500+ 次 dial i/o timeout，WorkBuddy 等应用流量被劫持（ECONNRESET/502）。当日已手动处置：杀内核、清路由、MCP 自启项改名 .disabled。

三个根因与修复：

1. **App 无退出清理钩子** → `lib.rs::run()` 改为 `build()+run(callback)`，`RunEvent::Exit` 时调 `mihomo.stop()` + 关系统代理。铁律：**App 生命周期必须完整覆盖内核生命周期，关 App = 关代理**。
2. **stop() 杀不掉 root 进程时静默放弃** → 普通 kill 10 秒后仍存活（= root 内核），用 osascript 提权 kill 兜底，绝不留孤儿。
3. **auto-detect-interface 抓错接口致 DIRECT 超时** → build_conf 启动时探测默认路由接口（`/sbin/route -n get default`），钉死顶层 `interface-name`，探测失败回退 en0。
4. **MCP 守护 launchd KeepAlive 常驻** → 改为 KeepAlive=false（登录时启动、崩溃不自动复活）。

## 禁区

- 不得把 `tun.auto-route` 改回 true（会接管系统默认路由，重演劫持事故）。
- 不得删除/绕过 `PROTECTED_DIRECT_DOMAINS` 保命直连名单及其测试。
- 不得删除 `RunEvent::Exit` 收尾钩子。
- **不得把 mihomo 恢复为 root 运行 / 恢复 sudoers 免密控制器 / osascript root 启动**（v0.4.1 用户态化红线；内核零特权需求——TUN 关闭、全普通端口、DNS 走 127.0.0.1:1054）。
- 组名/规则引用必须同源 `sanitize_node_name`（有回归测试钉死）。
- 图标唯一母版必须是 `src-tauri/icons/source-icon.png`，全部尺寸只能通过 `scripts/make-icons.sh` 生成；禁止手工替换单个尺寸后直接发版。
- **不得给 listeners 缺省 `listen:` 字段或用 `bind-address` 替代**（见上方监听红线；违反 = 局域网裸奔）。
- **文档不得声称本项目有 SSH 端口转发/隧道功能**（全源码无 `-L`/tunnel；2026-09-23 曾出现排查误报，已澄清并作为能力边界明示，防止未来误加此表述）。
- **归序功能（P1）落地前，UI/文档不得宣称"一键还原/可回滚"**——清理第三方 ≠ 接管，报状态要如实。

## 已知待修缺陷（修复后移入 HISTORY）

- **`-getwebproxy` 的 `Enabled:` 字段语义在真机不可靠**（2026-09-23 MCP 实机实测，**v0.4.1 已修**）：
  `-set*state off` 后立刻读回显示 `Enabled: No`，但同一台机器另一时点出现
  scutil 全局 `HTTPEnable: 0` 而服务级仍回 `Enabled: Yes` 的矛盾态；
  `-get*state` 系列读命令真机又不存在（读写命令集不对称）。
  后果：`set_system_proxy(false)` 的对账可能虚报未达标（漏报方向安全但违反
  "状态如实"红线）。修法（已落地）：**达标口径改为"scutil 全局视图为准 + 服务级仅核对
  Server/Port 精确匹配"**，不再从服务级 Enabled 字段推断开关态；Rust 与 MCP
  两侧 verify_system_proxy 已同步改造并有回归覆盖（开=全局开且端口精确匹配；
  关=全局关且端口≠期望端口，残留指向本程序端口仍点名）。
- **MCP stop_proxy 会被 App 看门狗 30 秒内复活**（同轮实测，**v0.4.1 已修**）：App 在跑且
  should_run=true 时，MCP `stop_proxy` 杀掉内核后，App 看门狗按设计自动拉起
  （PID 变化 34747→40591 证实）。单看是"预期行为"，但从 AI 入口视角
  "我停了它又活了"= 失控。修法（已落地）：MCP stop/restore_network 与 Rust
  stop_proxy/restore_network 均落盘 `config.userStopped=true`，App 看门狗重启前
  读到即放弃复活并同步内存 should_run=false；start_proxy（含已运行分支）清回 false。
- **MCP add_domain_rule 域名入参无校验**（同轮实测，**v0.4.1 已修**）：`localhost` 与含换行的
  `evil.com\nallow-lan: true` 都返回"已保存"原样入库。配置生成器两侧都会把
  非法域名静默丢弃（dump_conf/generate_config 双验证未发生注入），但"保存成功
  却永不生效"就是静默失效。修法（已落地）：add 时即校验拒绝（长度 ≤253、无换行/逗号/引号、
  净化往返一致、拒绝 localhost）、明确报错。
- **MCP probe_route 无参数校验**（同轮实测，**v0.4.1 已修**）：url=`file:///etc/passwd` 被拼成
  `https://file:///etc/passwd` 照常发起探测；url 传数字 12345 被拼成
  `https://12345`。无注入风险但结果全是误导。修法（已落地）：scheme 白名单（仅 http/https），
  非 http(s) 直接拒绝，不再静默拼接。
- **SSH auth:key 缺私钥时退化为 10 秒 TCP 超时**（同轮实测）：Keychain 无对应
  私钥时未快速失败提示"缺凭据"，而是等 connect 超时报网络错误，误导排查方向。

## 2026-09-24 v0.4.1 审计修复记录（P2 工程项）

- **P2-9 硬编码例外 IP 文档化（已落地）**：`203.0.113.74` 属 RFC 5737 TEST-NET-3
  文档保留段（真实互联网不可路由），它是**保命直连哨兵**——保证第 0 层直连名单
  非空、规则可解析、回归测试锚点；真实 AI 中转站接入时替换/追加即可，切勿清空。
  已写入 mihomo.rs / server.py 双引擎注释（含与搬瓦工服务器 <REDACTED_SERVER_IP> 的语义区分：
  那是 SSH/节点服务器，走第 1 层"节点服务器流量直连"，信息只在本地 config 与
  `.workbuddy/memory`，代码无硬编码）。
- **P2-10 历史 App 名探测（核实为已消除/兼容保留）**：Rust `bin_path()` 只查
  runtime 常驻副本 → resources/bin/mihomo → /usr/local/bin/mihomo，**无任何 App 名
  探测**；MCP `_MIHOMO_RUNTIME_BIN` 同理。`scripts/magic-agent-mcp.sh` 探测历史
  目录名是**有意的向后兼容**（老安装目录仍可找到 server.py），注释已说明；
  `scripts/mihomo-ctl.sh` 属待卸载特权脚本（v0.4.1 起 MCP 不再调用），随
  uninstall-privileged-helper.sh 一并删除。
- **P2-11 订阅扩展 + 节点可用性预检（已落地）**：订阅解析由仅 vless 扩展为
  vless/vmess/trojan 三协议（Rust parse_subscription + MCP parse_vmess_uri_py/
  parse_trojan_uri_py），mihomo 配置生成器按 proto 分支（vmess：alterId/cipher/
  ws-opts；trojan：password/sni），双引擎同步 + 真实 `mihomo -t` 回归锁
  （multi_proto_proxies_generate_valid_mihomo_yaml）。**节点预检**：MCP
  fetch_subscription 拉取后直连 TCP 探测新节点可达性（并发 5、单节点 2s、上限 10），
  返回 reachable/probeMs 标记，不可用节点不会被误当出口。
- **P2-12 更新静默（已核实提示链完整 + 补可见态）**：`dialog:false` 只禁用
  updater 插件系统对话框；App 内提示链（ask 弹窗 + 设置页状态卡）一直存在，但
  发现新版本后从不置 `state=available`，设置页"新版本 X"文案永不显示（真缺口）。
  已修：updater.js 检查命中先置 available，设置页状态卡红色强调（warn 样式），
  弹窗/跳过/下载/重启链路不变。
- **P2-13 看门狗仅覆盖 App 运行期（记录边界，不改架构）**：看门狗在 App 主进程内
  （App 运行期间监视内核健康+30s 复活），MCP 启动的内核由 MCP 自己管理生命周期——
  这是用户态红线下的设计（无常驻系统服务）。组合覆盖：App 运行期=看门狗；
  App 退出=SIGTERM 信号收尾（#13）；MCP 停核=userStopped 仲裁（#14）。边界写入本
  记录，禁止为"全覆盖"重新引入 root 常驻服务。

## 状态如实红线（P0-1 修复后新增）

- 系统代理设置必须走逐服务读回对账（`verify_system_proxy`），返回值如实携带
  `allOk/services/mismatched`；**禁止重新引入 any_success 类"任一成功即整体成功"逻辑**。
- `set_system_proxy` 返回值里 `enabled` 字段在写后路径取期望值（权威是 services），
  轮询路径（`status()`）取 scutil 全局视图——两者语义已在函数 doc 注释钉死，不得混用。
- **v0.4.3 口径**：`status()` 仍是"全局代理三件套"判定（`verify_system_proxy` 依赖它）；
  对外报告的入口状态（AppStatus.systemProxy / MCP status.systemProxy）用
  `entry_active() = 全局代理开 OR PAC 开`。两者不可混用。
- **网络体检（P1-1）口径红线**：`auditor.rs` 与 MCP `audit_network` 是同一功能的两个入口，
  第三方名单、死端口表（7891/7892/7893）、内核在跑判定必须同源同口径；内核是否在跑
  **只能按内核进程判定（pgrep runtime 路径），绝不能用"own 端口有 LISTEN"**——
  第三方占用 7891 时会把真·死端口残留漏报（2026-09-23 回归测试抓出，两侧已修并有回归锁）。
  体检是纯只读：任何写系统状态的诉求走 start/stop，不许塞进 audit。
- **接管账本红线（P1-2 落地后新增）**：`ledger.json` 的 schema（camelCase 键集）
  两侧必须逐键一致，改字段名 = 破坏双引擎共账，两侧各有 schema 契约锁测试挡。
  **先记账后动手**：begin_takeover 必须在任何状态变更（杀进程/关系统代理）之前；
  已有 open 会话时 begin 幂等跳过，before 永远是【最初】原值。
  **启动清理 ≠ 接管**：App 启动 800ms 自动清理不记账（否则永远有"未结账本"假象），
  只有显式接管入口（start_proxy / UI 一键清理 / MCP start）留账。
  stop/exit 只结账**不回滚**——按账本回写系统代理是 restore_network（P1-4）的专属
  入口，结账路径（stop_proxy / RunEvent::Exit / settle）绝不偷加还原。
  损坏账本必须先保全 .corrupt 证据再从零继续，绝不静默丢证据。
- **还原红线（P1-3/P1-4 落地后新增）**：
  - 回放必须按账本 before【最初原值】逐服务恢复，恢复成"达标"不是还原。
  - 无账可回绝不瞎写：restore_network 无未结账本时只能退回"关系统代理回直连"，
    并如实说明"若接管前并非直连请手动恢复"，禁止假装还原成功。
  - 快照不完整/errors 非空的通道宁可不还原也要点名，禁止凭 unknown 瞎写网络配置。
  - 账本 process 项（被杀第三方进程）不可逆，还原结果必须如实列出，禁止空喊也禁止隐瞒。
  - reapply_takeover 双检前提：内核在跑 + 有未结账本，两者缺一律拒写（对死端口设代理=制造断网）。
- **漂移巡检红线（P1-4）**：巡检**只读只报绝不自动改写**——用户可能正手动调试网络，
  抢写比漂移更恶劣；处置权在用户（[重新归位]/[接受]）。内核未跑不巡检（崩溃处置权
  归 30s 看门狗，两线程不得抢方向）；无未结账本不巡检且必须解除遗留黄条。
  drift 是持续状态非一次性事件：get_status 读出不清空，显式处置（归位达标/接受/还原/再接管）才清。
  MCP 侧无常驻线程，status 惰性抽验必须自带守卫（有账且内核在跑），禁止无守卫放大 networksetup 开销。

## 回滚

- 代码：`git checkout a4106c4 -- <file>` 或整体 revert v0.1.1 提交。
- 应用：旧版备份于 `/Applications/魔法代理.app.bak-0.1.0`（替换前留）；v0.4.3 改造前基线见 git `674dca6`。
