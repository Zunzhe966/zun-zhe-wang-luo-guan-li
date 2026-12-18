# 05 · 脚本与工具

> 定位：构建/发布/图标/MCP 启动/更新 feed 的自动化。历史脚本（`check_parity.py`、`pac-failopen-proxy.sh`、`uninstall-privileged-helper.sh`、`mihomo-ctl.sh`）已随 v0.5.0 精简删除。

## 目录

```
scripts/
├── com.magic-agent.mcp.plist      MCP 常驻 HTTP 服务（19092）的 LaunchAgent 模板
├── magic-agent-mcp.sh             MCP 服务启停脚本（start/stop/status/logs）
├── make-icons.sh                  从 icon 源生成各尺寸图标
├── icon_build.py                  图标生成实现
├── openrouter_free_models.py      刷新 docs/free_models.json
├── release.sh                     构建 + 签名 + 更新 feed + 可选发布
├── updater-feed/                  本地更新 feed 目录（http.server 7878）
└── updater-feed-publish/          公开发布 feed 目录
```

## `release.sh <version> [--publish]`

1. 校验版本号格式；同步三处版本：`src-tauri/tauri.conf.json`、`src-tauri/Cargo.toml`、`ui/package.json`。
2. 重建图标（`make-icons.sh`）。
3. `cargo tauri build`（含签名，读取 `~/.tauri/magic-agent.key`）。
4. 生成本地/公开两份 `latest.json`（同一签名的更新包，仅下载地址不同）。
5. `--publish`：上传到 GitHub Release `v<version>`。

手工等价流程：构建 `.app` + `.app.tar.gz(.sig)`，上传 Release 资产 + `latest.json`。更新包 URL 形如：
`https://github.com/Zunzhe966/zun-zhe-wang-luo-guan-li/releases/download/v<ver>/magic-agent_<ver>_aarch64.app.tar.gz`

## 更新 feed（本地测试）

```bash
cd scripts/updater-feed && python3 -m http.server 7878 --bind 127.0.0.1
```
App 设置页把通道切到「本地开发测试」后检查更新。

## MCP 服务

```bash
scripts/magic-agent-mcp.sh start   # 后台启动（HTTP 19092）
scripts/magic-agent-mcp.sh status
scripts/magic-agent-mcp.sh stop
```
`mcp/server.py --http 19092`；LaunchAgent 模板见 `com.magic-agent.mcp.plist`，首次使用需替换其中的绝对路径。

## 图标

`make-icons.sh` 由源图生成 `AppIcon.icns` 等；发布前强制重建，避免缓存旧图。
