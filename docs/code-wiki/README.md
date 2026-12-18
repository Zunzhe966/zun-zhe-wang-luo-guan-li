# 尊者网络管理 · 代码 Wiki（v0.5.0）

> 以**当前代码**为准。历史版本说明见 [HISTORY.md](../../HISTORY.md)，红线见 [CONTRACT.md](../../CONTRACT.md)。

## 产品是什么

一个 macOS 网络管理工具：**默认什么都不改**；点「开启分流」才把系统代理指向本机 mihomo（127.0.0.1:7891），由规则把少数软件/网站送进服务器，其余全部直连；点「恢复正常网络」回到已知正常状态并**实际验证能上网**。

## 规模（v0.5.0）

| 部分 | 行数 | 说明 |
|---|---|---|
| Rust 后端 | 约 6,758 行（11 个 `.rs` + 2 个 bin） | 核心状态机 + 内核/系统代理/DNS/SSH/更新 |
| MCP 适配层 | 约 1,859 行 | 27 个工具；核心动作调用 `--cli` |
| Vue 前端 | 约 1,740 行（Vue+JS+CSS） | 8 个页面 |

## 目录

| 文档 | 内容 |
|---|---|
| [01-architecture.md](./01-architecture.md) | 两态状态机、模块边界、进程/生命周期、文件位置 |
| [02-backend-rust.md](./02-backend-rust.md) | 每个 Rust 模块、Tauri 命令、CLI 开关 |
| [03-frontend-ui.md](./03-frontend-ui.md) | 8 个页面、总览为什么只有两个按钮 |
| [04-mcp-server.md](./04-mcp-server.md) | 27 工具、瘦适配层、HTTP 桥 |
| [05-scripts-and-tooling.md](./05-scripts-and-tooling.md) | 发版/图标/MCP 启动/更新 feed 脚本 |

## 三条铁律

1. **默认正常**：打开 App 不自动开启代理、不改系统网络。
2. **恢复 = 回到正常并验证**：不依赖账本/快照；DNS 能解析 + 外网 443 通才算成功。
3. **一套核心**：GUI、`--cli`、MCP 都走 `core.rs`；MCP 不再有第二份引擎。
