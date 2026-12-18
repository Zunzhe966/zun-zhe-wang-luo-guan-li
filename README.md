# 尊者网络管理（Network Manager）

> macOS 桌面软件，定位是**本机网络的管理员**：**一键归序** + **按软件精确分流** + **云服务器 SSH 控制台** + **AI 客户端（MCP）控制入口**。
> （产品更名「尊者网络管理」在重构 P2 阶段落地，路线见 [docs/重构计划.md](./docs/重构计划.md)；设计立场见 [docs/设计.md](./docs/设计.md)。）

---

## 一、这是什么

一个跑在 macOS 上的网络管理工具，核心理念与现有代理软件（Clash Verge / FlClash / Surge 等）**完全不同**：

**现有工具的痛点**：TUN 全接管 + `MATCH` 全局代理，整台电脑几乎所有流量都进隧道；多个代理软件互抢端口和系统代理，崩了就留下指向死端口的半套配置，全机莫名断网。

**本软件的做法**：开启即接管——审计本机网络混乱源（竞品进程、端口残留、系统代理逐服务状态），把出口收敛到两条物理隔离的确定路径，每个联网软件独立指定走代理/直连；关闭或还原时按账本回到接管前。（审计/账本/回滚闭环已于 v0.3.0 交付：只读体检 + 接管账本 + 对账不达标自动回滚 + 一键还原 + 漂移巡检；产品更名「网络管理」在 P2，进度如实标注于 docs/重构计划.md。）

---

## 二、核心能力

### 1. 按软件分流（最大差异化）

- 扫描本机 App（`/Applications`、`/System/Applications`）和常驻后台进程，列出 Chrome、Safari、微信、QQ、Telegram 等。
- 每个软件独立设置：**走代理 / 直连**。
- 精确到「Chrome 走云服务器、Safari 走本机、微信直连、Telegram 走节点」这种粒度。
- 支持「裸二进制白名单」：非 `.app` 的可执行文件（如自建监控 daemon）也能按进程路径精确分流。

### 2. 双路出口（决策权在你，不在软件）

软件**不替你做国内外自动分流**，而是给你两条物理上分开的「路」（均只绑 `127.0.0.1`，局域网不可达）：

| 路 | 端口 | 行为 |
|---|---|---|
| 本机直连 | `127.0.0.1:7892` | 进来的流量全部本机直连，绝不碰节点 |
| 节点代理 | `127.0.0.1:7893` | 进来的流量全部走节点，连国内域名也强制走 |

你（或 AI 智能体）看清目标后自己拍板走哪条，进去后不再被二次判断。配套 `probe_route` 工具可以实测两条路到同一目标的延迟和吞吐，用数据说话。

### 3. 流量入口模式（v0.4.3，默认不碰系统设置）

> **v0.4.3 重大变更**：默认入口模式改为 **`off`（不改系统网络设置）**。

| 模式 | 行为 | 系统设置被改动？ |
|---|---|---|
| `off`（默认） | 只启动内核、开本地端口：7892 无条件直连、7893 无条件走节点、7891 按规则分流 | **否**（不写代理/PAC/DNS） |
| `pac` | 白名单 PAC：只有「域名分流」里目标不是「直连」的域名才进 7891，其余物理直连；代理不可用时自动回退直连（fail-open） | 是（只写 PAC，且名单为空时拒绝下发） |
| `system` | 全局系统 HTTP/HTTPS/SOCKS 代理指向 127.0.0.1:7891 | 是（按软件分流依赖它） |

**为什么默认 off**：2026-11 真机事故——系统代理残留指向死端口 + `Server: off` 脏值 + DNS 被钉死，叠成整机断网三天。只要软件写系统设置，就有"它死了网络也死了"的单点。off 模式把故障半径降到 0：**软件跑了就提供端口，没跑/崩了/卸载了，系统网络完全不受影响**。
在设置页切换入口模式；`pac`/`system` 模式仍然保留完整的接管账本、失败自动回滚与登录自愈兜底。
关机/断电/崩溃后，登录自愈 LaunchAgent（`com.magic.agent.selfheal`）会检测"内核不在但入口还在"并清除。

### 4. 启动即清理混乱源（仅 pac/system 接管模式下）

> v0.4.3 起：**`off` 模式启动时不会杀任何第三方代理，也不会清任何系统代理设置**。只有用户显式选择 `pac`/`system` 接管模式，App 启动（各 800ms 后）与每次启动代理时才会清理第三方代理进程（FlClash/Clash Verge/sing-box 等 24+12 个名单，只匹配可执行文件路径防误杀）。清理行为不记账（CONTRACT：启动清理 ≠ 接管），显式接管入口才记账。

App 启动与每次开启代理时，自动检测并清理第三方代理软件进程（FlClash/Clash Verge/sing-box 等 24+12 个名单，只匹配可执行文件路径防误杀），让系统回到干净状态再建立自己的秩序。v0.3.0 已升级为「审计 → 记账 → 接管 → 对账不达标自动回滚 → 一键还原」的完整闭环：接管前可选逐项确认（设置页开关），接管中漂移巡检提示，还原按账本回到接管前原值。

### 5. 云服务器控制台

- 添加/保存多台服务器（主机、端口、用户名、密钥/密码、备注）。
- 内置 SSH 终端（xterm.js），像 FinalShell 一样直接在软件里敲命令。
- 一键探针：远程采集 CPU / 内存 / 磁盘 / 带宽 / 负载 / 在线时长。
- 连接状态实时显示、快捷命令。
- 注意：SSH 能力 = 交互终端 + 非交互执行，**不含端口转发/隧道**（-L）。本项目从未实现过该功能，如在其他渠道见到相反描述，以本 README 为准。

### 6. AI 客户端控制入口（MCP）

`mcp/server.py` 暴露 **31 个工具**，让 Claude / Codex / WorkBuddy 等 AI 客户端能直接：

- 控制代理（启停、切节点、拉订阅、测延迟、看实时连接、开关系统代理）
- 归序闭环（`audit_network` 网络体检、`restore_network` 一键还原、`reapply_takeover` 漂移归位）
- 实测路由（`probe_route` 双路对比、`download_proxy` 拿双路入口）
- 远程管服务器（`ssh_exec`、`server_metrics`、`list_servers`、`select_server`）
- 一键自检（`doctor`）、查免费模型台账（`list_free_models`）、使用手册（`guide`）

> 这让「AI 需要联网/连服务器时」不再靠猜，而是通过工具拿到真实路况后自主决策。

---

## 三、技术栈与协议（最严格档）

| 层 | 选型 | 理由 |
|---|---|---|
| 桌面壳 | **Tauri 2**（Rust 后端 + Vue3 前端） | 体积 2~10MB、空闲内存 30~50MB，适合 24h 常驻的代理工具（Electron 体积/内存是硬伤） |
| 代理内核 | **mihomo v1.19.29**（外部独立进程调用，一行代码不进工程） | 只做「转发到 VLESS 节点」一件事，协议用别人验证过的成熟实现 |
| 协议 | **VLESS + Reality + XTLS Vision** | 见下 |
| SSH | 系统 ssh + expect | 零重依赖取舍，交互 PTY + 命令执行 |
| 密钥存储 | macOS Keychain | 密码/私钥不落明文 |

> 内核用别人的 ≠ 问题出在内核。listener 曾对局域网裸奔，是我们生成的配置缺 `listen:` 字段——对第三方配置语义的理解错误才是根因（实测记录见 docs/设计.md §七）。

### 协议：为什么说是「最严格」的一档

```
type: vless
encryption: none          # VLESS 本身已内建认证，无需二次加密
security: reality         # Reality：无证书、无域名、握手即伪装成正常 TLS 流量
flow: xtls-rprx-vision    # XTLS Vision：流量特征伪装，抗主动探测
client-fingerprint: chrome # 指纹伪装成 Chrome 浏览器
```

配套的隐私加固：

- **DNS 全加密**：国内 DoH（阿里/腾讯）、境外 DoT（8.8.8.8 / 1.1.1.1），本机不发起任何明文 DNS 查询。
- **配置文件收紧 `0600`**：`mihomo.yaml` 内含节点 UUID、Reality 公钥、控制 API secret，权限 0600 防止本机其他用户读取。
- **日志同样 `0600`**：root 启动路径强制 `umask 077` 并对存量日志收权（2026-09-23 修复），全机连接记录不再世界可读。
- **所有监听端口钉死回环**：mixed-port 与两条 listener 全部 `127.0.0.1`，单测锁死（2026-09-23 修复）。
- **控制 API 带 secret**：`external-controller` 只监听 `127.0.0.1:19091`，且必须带鉴权 secret。
- **密钥走 Keychain**：SSH 密码/私钥存 macOS Keychain，值经 stdin 传递不进进程 argv。

---

## 四、开发

```bash
cd ui && pnpm install        # 前端依赖
pnpm dev                     # 终端 1：Vite dev server
cargo tauri dev              # 终端 2：Tauri 应用（在 src-tauri 目录）
```

## 五、构建 .app（唯一正确方式）

```bash
bash scripts/release.sh <版本号>            # 本地测试通道
bash scripts/release.sh <版本号> --publish  # 同时发布 GitHub Release
```

禁止手工 `cp` 覆盖 `/Applications`（铁律，见 CONTRACT.md）。产物与 feed 细节见 docs/code-wiki/05。

## 六、自检

```bash
cd src-tauri && cargo test                  # Rust 单元测试（含配置真校验）
python3 scripts/check_parity.py             # 双引擎规则一致性
python3 -m pytest tests/test_regressions.py # Python 侧回归
cargo run --bin magic_probe                 # 起 8 秒停，验证 mihomo 可用
```

---

## 七、目录结构

```
ui/             Vue3 前端（Vite + xterm.js）
mcp/            Python MCP server（server.py，AI 控制入口，31 个工具）
scripts/        部署/守护/自检脚本（mcp 守护、mihomo 控制、订阅解析、发版）
docs/           设计、重构计划、免费模型调研、code-wiki
src-tauri/      Rust 后端（Tauri 2）
  src/
    lib.rs          Tauri command 注册、冲突检测、代理启停
    mihomo.rs       mihomo 配置生成与进程管理
    apps.rs         macOS App 扫描与分类
    ssh.rs          SSH 会话（系统 ssh + expect / key）
    keychain.rs     macOS Keychain 封装（密码/私钥安全存储）
    config.rs       配置持久化、VLESS/VMess/Trojan 订阅解析、entryMode
    system_proxy.rs 系统入口（PAC/全局代理）读写、逐服务对账、脏值复位
    pac.rs          PAC 白名单生成 + 本地 PAC 服务（v0.4.2）
    dns_guard.rs    DNS 健康体检与"改回 DHCP"修复（v0.4.2）
    ledger.rs       接管账本（先记账后动手、还原）
    auditor.rs      只读网络体检
    updater.rs      双通道更新（local/github）
  resources/
    bin/mihomo      代理内核
    geo/            geoip/geosite 数据
```

---

## 八、分流模型

**三层漏斗规则引擎**（mihomo 规则首条命中生效，顺序即优先级）：

1. **进程级（谁进隧道）**：防卷优先——节点服务器自身流量永远直连（`IP-CIDR,<server>/32,DIRECT,no-resolve`）
2. **域名级（去了哪）**：显式域名规则（target 支持 `direct`/`proxy`/节点名）→ 国内清单直连（`GEOSITE,cn` + `GEOIP,CN`）
3. **节点级（谁来送）**：进程规则把该软件剩余流量交给指定节点（`PROCESS-PATH-REGEX`），最后 `MATCH,DIRECT` 兜底

**统一本地端口：7891**。所有需要显式指定出站代理的外部程序都应指向此端口，流量进入 mihomo 后仍按域名级分流裁决。

---

## 九、已知边界（诚实说明）

- macOS 上「强制某软件 100% 走/绕代理」做不到绝对，系统代理只对遵守系统代理的软件生效；部分游戏/命令行工具需要额外手段。
- 「一键归序」闭环（体检审计 → 接管记账 → 对账不达标自动回滚 → 一键还原 → 漂移巡检）已在 v0.3.0（P1-1~P1-4）交付；异常退出残留由启动自检兜底恢复直连。五场景人工验收（P1-5）为发布前最后一步，清单见 docs/重构计划.md。
- 系统代理设置为**逐服务读回对账**（v0.2.11 起）：部分网络服务没设上时如实点名（UI 黄色提示 + 日志），不再"任一成功即报成功"。
- 崩溃自愈：v0.2.11 起 App 启动时检测"系统代理指向死端口"；v0.4.2 起增加登录自愈 LaunchAgent（内核不在但 PAC/代理还在 → 自动清除）；v0.4.2 起启动时先做 DNS 体检（DNS 解析不了时拒绝在 pac/system 模式下接管）。
- 流量入口默认 `off`（v0.4.3）：默认不改任何系统网络设置；`pac` 白名单来自「域名分流」规则，无内置默认名单；`system` 全局代理才支持「按软件分流」。
- `pac`/`system` 模式仍为单点：内核崩溃后入口失效由登录自愈（App 下次启动/登录时）兜底，不是毫秒级。
- 未做 Developer ID 签名与公证（ad-hoc），Gatekeeper 会拦，首次打开需右键放行；补签在重构 P0-5。
- `pac` 白名单为空时拒绝下发 PAC（不会偷偷代理默认站点）；需先在「域名分流」配置目标非"直连"的规则。
- 「按软件分流」依赖 mihomo 的 `PROCESS-PATH-REGEX`，只在 `system`（全局代理）模式下对所有流量生效；`pac` 模式下只有白名单域名会进入内核。
- 当前仅支持 macOS。

---

## 十、安全与隐私

- 所有敏感信息（真实 IP、VLESS 凭据、用户名）在仓库中均已脱敏为占位值。
- 本地配置存 `~/Library/Application Support/magic-agent/`（config.json 0600、runtime 日志 0600），不上传任何云端。
- 详细设计见 `docs/设计.md`；重构路线见 `docs/重构计划.md`；架构红线见 `CONTRACT.md`；版本历史见 `HISTORY.md`。
- 开源/私密资产边界见 [`OPEN_SOURCE_INVENTORY.md`](./OPEN_SOURCE_INVENTORY.md)。

---

## 十一、开源协议

本项目自研代码以 **MIT License** 发布，详见根目录 [`LICENSE`](./LICENSE)。

**为什么选 MIT**：本项目定位是「工具型桌面软件」，希望别人能自由使用、学习、修改、二次开发，
MIT 是最简洁、限制最少、兼容性最好的选择，也便于与上下游生态（Tauri / Vue 等均为 MIT）保持一致。

### 协议兼容性说明

| 依赖 | 许可证 | 与本项目 MIT 的关系 |
|---|---|---|
| mihomo（代理内核） | **GPL-3.0** + 附加命名条款 | ⚠️ **以独立进程方式调用，不做源码链接**，因此不传染本项目代码；但分发其二进制时须随附 GPL-3.0 许可证。其附加条款要求下游项目名不含 "mihomo" 字样（本项目已满足） |
| geoip / geosite / ASN 数据 | **GPL-3.0**（含 MaxMind 数据条款） | 作为**数据文件**随包分发，非代码链接；MaxMind GeoLite2 部分另受其 EULA 约束 |
| Tauri 系 | **Apache-2.0 OR MIT**（双许可） | ✅ 本项目选 MIT 分支，完全兼容 |
| Vue / Vite / xterm 等 | MIT | ✅ 完全兼容 |
| XTLS/REALITY | MPL-2.0 | ✅ 仅采用协议设计，未复制源码 |
| MCP 规范 | Apache-2.0 / CC-BY-4.0 / MIT（过渡态） | ✅ 仅实现协议，未复制代码或文档 |

---

## 十二、致谢（站在巨人的肩膀上）

本软件不是从零造轮子，而是把优秀开源项目组装成解决具体问题的工具。特别感谢：

- **[mihomo](https://github.com/MetaCubeX/mihomo)**（MetaCubeX）—— 稳定强大的代理内核，本项目只写「配置生成 + 进程管理」，把转发交给久经考验的实现
- **[Tauri](https://tauri.app/)**（Tauri Apps）—— 让 Rust + WebView 的轻量桌面应用成为可能
- **[Vue.js](https://vuejs.org/)** / **[Vite](https://vitejs.dev/)** —— 前端框架与构建工具
- **[xterm.js](https://xtermjs.dev/)** —— 内置 SSH 终端的终端模拟器
- **[MetaCubeX/meta-rules-dat](https://github.com/MetaCubeX/meta-rules-dat)** / **[v2fly/domain-list-community](https://github.com/v2fly/domain-list-community)** —— 国内域名与 IP 清单
- **[XTLS / REALITY](https://github.com/XTLS/REALITY)** —— VLESS + Reality 协议方案
- **[Model Context Protocol](https://modelcontextprotocol.io/)**（Anthropic）—— 让 AI 客户端能标准化地控制本软件

完整清单与许可证见 [`THIRD_PARTY.md`](./THIRD_PARTY.md)。
