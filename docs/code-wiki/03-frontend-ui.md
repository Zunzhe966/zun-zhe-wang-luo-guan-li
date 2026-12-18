# 03 · 前端（Vue 3）

## 页面（8 个）

| 页面 | 组件 | 职责 |
|---|---|---|
| 总览 | `Dashboard.vue` | **只有两个主按钮**：开启分流 / 恢复正常网络；显示状态、DNS、规则数量、端口 |
| 实时连接 | `ConnectionsView.vue` | 通过 `proxy_api` 读内核连接 |
| 软件分流 | `AppsView.vue` | 扫描 App，设置走代理/直连 |
| 域名分流 | `DomainRulesView.vue` | 域名规则列表与编辑 |
| 云服务器 | `ServersView.vue` | 服务器列表/添加/删除/选中 |
| 服务器仪表盘 | `ServerDashboard.vue` | CPU/内存/磁盘/负载采集 |
| 控制台 | `SshView.vue` | xterm SSH 会话 |
| 设置 | `SettingsView.vue` | 版本、更新通道（本地/GitHub）、检查更新 |

## App.vue 要点

- `onMounted`：只做 `refresh()`（状态+配置）、`checkDns()`、`refreshApps()`；**绝不自动开启代理**。
- 每 5 秒刷新状态；每 60 秒复检 DNS。
- `startProxy()` → `invoke('start_proxy')`；`recoverNetwork()` → `invoke('recover_network')`，显示后端返回的人话结论，然后刷新状态与 DNS。
- 旧代码里的确认弹窗（`ask`）、`toggleSystemProxy`、漂移归位等已全部删除。

## 总览页

- 顶部按钮：`开启分流`（primary，已分流时禁用）、`恢复正常网络`（danger，任何时刻可点）。
- DNS 异常条：提示 + 「恢复正常网络」+「重新检测」。
- 四张状态卡：当前状态（分流中/正常上网）、DNS 解析、走代理的规则条数（已确认 proxy 软件 + 非 direct 域名）、混合端口/内核。
- 分流规则说明：其他所有流量直连；列出软件/域名规则数量。
- 没有账本/体检/第三方代理/漂移面板。

## 设置页

- 当前版本、更新状态、检查更新、下载进度。
- 更新通道：本地 `127.0.0.1:7878/latest.json` / GitHub Releases `latest.json`。
- 已删除「流量入口模式」「接管方式（确认模式）」两个面板。

## 构建

```bash
cd ui && pnpm build   # 产物 dist/，被 Tauri frontendDist 引用
```
