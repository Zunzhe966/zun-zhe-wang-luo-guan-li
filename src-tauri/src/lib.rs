mod apps;
mod core;
mod dns_guard;
// config / mihomo 对 bin 工具（dump_conf）公开
pub mod config;
mod keychain;
pub mod mihomo;
mod ssh;
mod system_proxy;
mod updater;

/// bin/dump_conf 用：规则生成的唯一实现（在 core.rs）
pub use crate::core::settings_to_app_rules;

/// 信号收尾标志：SIGTERM/SIGHUP 到达时置位，由信号线程执行退出收尾。
static TERM_SIGNAL_FLAG: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

extern "C" fn handle_term_signal(_: libc::c_int) {
    TERM_SIGNAL_FLAG.store(true, std::sync::atomic::Ordering::Relaxed);
}

use serde::{Deserialize, Serialize};
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};
use tauri::Manager;

use crate::config::AppConfig;
use crate::mihomo::{MihomoManager, MihomoStatus};

#[derive(Serialize, Deserialize, Clone)]
#[serde(rename_all = "camelCase")]
pub struct AppStatus {
    pub proxy_running: bool,
    pub proxy_pid: Option<u32>,
    pub proxy_port: u16,
    /// 入口是否生效（系统代理或旧版 PAC 残留开着）
    pub system_proxy: bool,
    pub apps_count: usize,
    pub nodes_count: usize,
    pub ssh: Option<crate::ssh::SshSession>,
    /// 一次性提示（启动时发现残留并已自动恢复正常网络）
    pub self_heal_notice: Option<String>,
}

struct AppState {
    config: AppConfig,
    mihomo: MihomoManager,
    /// 已安装 App 列表缓存（scan_apps 时更新，get_status 只读长度）
    apps_cache: Mutex<Vec<crate::apps::AppEntry>>,
    self_heal_notice: Arc<Mutex<Option<String>>>,
}

/// 当前状态（v0.5.0 精简）：内核状态 + 入口状态 + 数量。
#[tauri::command]
async fn get_status(
    state: tauri::State<'_, Arc<Mutex<AppState>>>,
    ssh: tauri::State<'_, crate::ssh::SshManager>,
) -> Result<AppStatus, String> {
    let (mihomo_state, apps_count, nodes_count, heal) = {
        let g = state.lock().unwrap();
        let mihomo = g.mihomo.clone();
        let apps_count = g.apps_cache.lock().unwrap().len();
        let nodes_count = g.config.nodes.len();
        let heal = g.self_heal_notice.lock().unwrap().take();
        (mihomo, apps_count, nodes_count, heal)
    };
    let ssh: crate::ssh::SshManager = ssh.inner().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let m = mihomo_state.status();
        AppStatus {
            proxy_running: m.running,
            proxy_pid: m.pid,
            proxy_port: m.port,
            system_proxy: system_proxy::entry_active(),
            apps_count,
            nodes_count,
            ssh: ssh.status(),
            self_heal_notice: heal,
        }
    })
    .await
    .map_err(|e| format!("get_status 线程异常: {e}"))
}

#[tauri::command]
async fn check_dns() -> Result<dns_guard::DnsHealth, String> {
    tauri::async_runtime::spawn_blocking(dns_guard::check)
        .await
        .map_err(|e| format!("DNS 体检线程异常: {e}"))
}

/// 【修复 DNS】把手工写死的 DNS 改回 `Empty`（重新继承 DHCP 下发）。
/// 只做这一件事、只改被写死的服务、并把原值回报给 UI——绝不静默改系统配置。
/// 改完立刻复检一次，把"修好了没有"如实告诉调用方。
#[tauri::command]
async fn repair_dns() -> Result<String, String> {
    let (done, before) = tauri::async_runtime::spawn_blocking(|| dns_guard::repair_to_dhcp(None))
        .await
        .map_err(|e| format!("修复 DNS 线程异常: {e}"))??;
    // 给 configd 一点时间重新下发（真机实测 300ms 足够，读回才有意义）
    std::thread::sleep(std::time::Duration::from_millis(300));
    let after = tauri::async_runtime::spawn_blocking(dns_guard::check)
        .await
        .map_err(|e| format!("复检线程异常: {e}"))?;
    if done.is_empty() {
        return Ok(format!(
            "没有检测到被手工写死的 DNS（{}）。当前解析状态：{}",
            "各服务均继承 DHCP",
            after.note
        ));
    }
    let detail = before
        .iter()
        .map(|(svc, old)| format!("{}（原值 {}）", svc, if old.is_empty() { "空".to_string() } else { old.join("/") }))
        .collect::<Vec<_>>()
        .join("、");
    Ok(format!(
        "已把 {} 的 DNS 改回 DHCP 自动获取。复检：{}",
        detail,
        if after.ok { format!("解析已恢复（{}）", after.servers.join("、")) } else { after.note }
    ))
}

#[tauri::command]
fn get_config(state: tauri::State<Arc<Mutex<AppState>>>) -> AppConfig {
    let mut cfg = state.lock().unwrap().config.clone();
    // 安全：apiSecret 绝不下发到前端 JS。前端不直接连 mihomo API，
    // 统一走 proxy_api 命令由 Rust 后端持有 secret 转发，防止 XSS 窃取控制密钥。
    cfg.api_secret = None;
    cfg
}

/// 前端通过本命令访问 mihomo 控制 API，secret 由后端持有并注入，
/// 前端 JS 永远拿不到 secret，也无法直接 fetch 19091（CSP 已限制）。
/// path 形如 "/connections" 或 "/proxies/<name>/delay?timeout=5000&url=..."。
/// method 目前支持 "GET"（默认）与 "PUT"。
/// 返回 (http_status, body_string)。
#[tauri::command]
async fn proxy_api(
    state: tauri::State<'_, Arc<Mutex<AppState>>>,
    path: String,
    method: Option<String>,
    body: Option<String>,
) -> Result<(u16, String), String> {
    // 同步命令会卡主线程：内部是 TCP 直连 mihomo API（read timeout 15s），
    // 且被前端高频调用（延迟测试/连接列表轮询）。改 async + 线程池。
    let secret = {
        let g = state.lock().unwrap();
        g.config.api_secret.clone().unwrap_or_default()
    };
    tauri::async_runtime::spawn_blocking(move || proxy_api_blocking(secret, path, method, body))
        .await
        .map_err(|e| format!("proxy_api 线程异常: {e}"))?
}

fn proxy_api_blocking(
    secret: String,
    path: String,
    method: Option<String>,
    body: Option<String>,
) -> Result<(u16, String), String> {
    // 路径必须以 / 开头，防止被拼成完整 URL（如 http://attacker.com）
    // 但 mihomo delay 接口的 query 参数 url=http://... 含 ://，必须放行：
    // 只检查问号前的路径段不含 ://，query 段允许含 ://。
    if !path.starts_with('/') {
        return Err("非法的 API 路径".to_string());
    }
    let path_part = path.split('?').next().unwrap_or("");
    if path_part.contains("://") {
        return Err("非法的 API 路径".to_string());
    }
    // 拒绝换行：path 直接拼进 HTTP 请求行，含 \r\n 会注入额外请求头/请求走私
    if path.contains('\r') || path.contains('\n') {
        return Err("非法的 API 路径".to_string());
    }
    // secret 由 async 包装从 state 读出后传入（见 proxy_api）
    let method = method.unwrap_or_else(|| "GET".to_string()).to_uppercase();
    if method != "GET" && method != "PUT" {
        return Err("不支持的方法".to_string());
    }
    let body = body.unwrap_or_default();
    // 通过 TcpStream 直连 127.0.0.1:19091 转发，secret 只在后端内存/本地传递
    let addr = ("127.0.0.1", crate::mihomo::API_PORT);
    let mut stream =
        std::net::TcpStream::connect(addr).map_err(|e| format!("无法连接代理控制 API：{e}"))?;
    stream
        .set_read_timeout(Some(std::time::Duration::from_secs(15)))
        .map_err(|e| e.to_string())?;

    let req = format!(
        "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {secret}\r\nConnection: close\r\nAccept: application/json\r\nContent-Type: application/json\r\nContent-Length: {len}\r\n\r\n{body}",
        method = method,
        path = path,
        port = crate::mihomo::API_PORT,
        secret = secret,
        len = body.len(),
        body = body,
    );
    use std::io::{Read, Write};
    stream
        .write_all(req.as_bytes())
        .map_err(|e| e.to_string())?;

    let mut resp = Vec::new();
    stream.read_to_end(&mut resp).map_err(|e| e.to_string())?;

    // 解析状态码与 body（按字节解析，避免 from_utf8_lossy 对非法字节的替换
    // 导致 chunked 长度切片错位）
    let (status, body_str) = parse_http_response(&resp);
    Ok((status, body_str))
}

/// 极简 HTTP 响应解析：返回 (状态码, body)。
/// 按字节解析，正确处理两种编码：
///   - Content-Length：按长度截取 body；
///   - Transfer-Encoding: chunked：逐个 chunk 块解码（mihomo 控制 API 对大响应
///     如 /connections 必然走 chunked，旧实现用 split("\r\n\r\n") 会把 chunk
///     长度块 25ca\r\n 混进 body，导致前端 JSON.parse 失败）。
/// body 仅在最后一步才从字节转 String（lossy），因此 chunk 长度按字节切分不会
/// 因中文字符或非法字节替换而错位。
fn parse_http_response(raw: &[u8]) -> (u16, String) {
    let status = raw
        .split(|&b| b == b'\n')
        .next()
        .and_then(|l| {
            let l = String::from_utf8_lossy(l);
            l.split_whitespace()
                .nth(1)
                .and_then(|s| s.parse::<u16>().ok())
        })
        .unwrap_or(0);

    // 拆出头与体（HTTP 头以 \r\n\r\n 结束；容忍 \n\n 的变体）
    let (head, body_raw): (&[u8], &[u8]) = if let Some(i) = find_subslice(raw, b"\r\n\r\n") {
        (&raw[..i], &raw[i + 4..])
    } else if let Some(i) = find_subslice(raw, b"\n\n") {
        (&raw[..i], &raw[i + 2..])
    } else {
        (&raw[..0], &raw[..0])
    };
    let head_lower = String::from_utf8_lossy(head).to_ascii_lowercase();

    // chunked 编码：逐块解码，块格式为 "<hex长度>\r\n<数据>\r\n"，以 "0\r\n\r\n" 结束
    if head_lower.contains("transfer-encoding: chunked") {
        let mut out: Vec<u8> = Vec::new();
        let mut rest = body_raw;
        loop {
            // 取长度行（十六进制，可能带 chunk 扩展，用分号分隔）
            let Some(nl) = find_subslice(rest, b"\r\n") else {
                break;
            };
            let size_str = String::from_utf8_lossy(&rest[..nl]);
            let size_str = size_str.split(';').next().unwrap_or("").trim();
            let Ok(size) = usize::from_str_radix(size_str, 16) else {
                break;
            };
            rest = &rest[nl + 2..];
            if size == 0 {
                break; // 终止块
            }
            if rest.len() < size {
                break;
            }
            out.extend_from_slice(&rest[..size]);
            rest = &rest[size..];
            // 跳过块尾的 \r\n
            if rest.starts_with(b"\r\n") {
                rest = &rest[2..];
            }
        }
        return (status, String::from_utf8_lossy(&out).to_string());
    }

    // Content-Length：按长度精确截取
    if let Some(cl) = head_lower
        .lines()
        .find(|l| l.trim_start().starts_with("content-length:"))
        .and_then(|l| l.split(':').nth(1))
        .and_then(|v| v.trim().parse::<usize>().ok())
    {
        let n = cl.min(body_raw.len());
        return (status, String::from_utf8_lossy(&body_raw[..n]).to_string());
    }

    // 兜底：无显式长度，直接返回整个 body
    (status, String::from_utf8_lossy(body_raw).to_string())
}

/// 在字节切片中查找子切片，返回起始索引。
fn find_subslice(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    if needle.is_empty() || haystack.len() < needle.len() {
        return None;
    }
    haystack.windows(needle.len()).position(|w| w == needle)
}

#[tauri::command]
async fn save_config(
    state: tauri::State<'_, Arc<Mutex<AppState>>>,
    config: AppConfig,
) -> Result<AppConfig, String> {
    let (api_secret, running, apps_cache) = {
        let g = state.lock().unwrap();
        let secret = g.config.api_secret.clone();
        let running = g.mihomo.status().running;
        let cache = g.apps_cache.lock().unwrap().clone();
        (secret, running, cache)
    };
    let mut config = config;
    // 前端拿不到 apiSecret（get_config 已置空），这里必须保留后端持有的原 secret
    let secret_missing = config.api_secret.as_deref().map(|s| s.is_empty()).unwrap_or(true);
    if secret_missing {
        config.api_secret = api_secret;
    }
    // 安全：SSH 明文密码/私钥内容绝不落盘 config.json
    config.ssh_password = None;
    if config.ssh_private_key.as_deref().map(|k| k.contains('\n')).unwrap_or(false) {
        config.ssh_private_key = None;
    }
    // 内核在跑 → 热更新规则（写完整 YAML → SIGHUP），不重启内核
    let reload_err = if running {
        let cfg_for_reload = config.clone();
        tauri::async_runtime::spawn_blocking(move || {
            let app_rules = core::effective_app_rules_with(&cfg_for_reload, Some(&apps_cache));
            let m = MihomoManager::new();
            m.reload_rules(&cfg_for_reload, &app_rules).err()
        })
        .await
        .map_err(|e| format!("save_config 线程异常: {e}"))?
    } else {
        None
    };
    state.lock().unwrap().config = config.clone();
    config::save(&config)?;
    if let Some(e) = reload_err {
        return Err(format!("配置已保存，但规则热更新失败：{}", e));
    }
    config.api_secret = None;
    Ok(config)
}

#[tauri::command]
async fn scan_apps(
    state: tauri::State<'_, Arc<Mutex<AppState>>>,
) -> Result<Vec<crate::apps::AppEntry>, String> {
    // 同步命令会卡主线程：全盘扫描 App + lsof（秒级）。改 async + 线程池。
    let settings = {
        let g = state.lock().unwrap();
        g.config.apps.clone()
    };
    let list = tauri::async_runtime::spawn_blocking(move || {
        let mut list = crate::apps::scan_macos_apps();
        for app in list.iter_mut() {
            if let Some(setting) = settings.iter().find(|s| s.id == app.id) {
                app.mode = setting.mode.clone();
                app.confirmed = setting.confirmed;
                app.node = setting.node.clone();
            }
        }
        list
    })
    .await
    .map_err(|e| format!("scan_apps 线程异常: {e}"))?;
    // 更新缓存，供 get_status 轻量读取数量 / start_proxy 复用
    state
        .lock()
        .unwrap()
        .apps_cache
        .lock()
        .unwrap()
        .clone_from(&list);
    Ok(list)
}

/// 开启分流：启动内核 + 系统代理指向 127.0.0.1:7891（逐服务核对；失败自动恢复）。
#[tauri::command]
async fn start_proxy() -> Result<MihomoStatus, String> {
    tauri::async_runtime::spawn_blocking(core::start)
        .await
        .map_err(|e| format!("start_proxy 线程异常: {e}"))?
}

/// 关闭分流：停内核 + 关闭系统代理（不改 DNS）。
#[tauri::command]
async fn stop_proxy() -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(core::stop)
        .await
        .map_err(|e| format!("stop_proxy 线程异常: {e}"))?
}

/// 恢复正常网络：停内核、关闭所有代理/PAC、清脏地址、修复被写死且不通的 DNS，
/// 并实际探测 DNS + 外网 443 是否可用。返回一句人话结论。
#[tauri::command]
async fn recover_network() -> Result<String, String> {
    tauri::async_runtime::spawn_blocking(core::recover)
        .await
        .map_err(|e| format!("recover_network 线程异常: {e}"))
}

#[tauri::command]
async fn fetch_subscription(url: String) -> Result<Vec<crate::config::ProxyNode>, String> {
    // 必须是 async：内部用 curl 拉订阅（最长 15 秒），同步命令会卡死主线程。
    tauri::async_runtime::spawn_blocking(move || fetch_subscription_blocking(url))
        .await
        .map_err(|e| format!("fetch_subscription 线程异常: {e}"))?
}

fn fetch_subscription_blocking(url: String) -> Result<Vec<crate::config::ProxyNode>, String> {
    // 只允许 http/https，防止 curl 访问 file:// 等本地协议造成敏感信息外泄
    let trimmed = url.trim();
    if !(trimmed.starts_with("http://") || trimmed.starts_with("https://")) {
        return Err("订阅地址必须是 http:// 或 https:// 链接".to_string());
    }
    // SSRF 防护：解析出 host 并拒绝回环/内网/链路本地/组播地址，
    // 防止恶意前端借本命令拉取内网内容（如 127.0.0.1 服务、192.168.x 设备）。
    if let Some(rest) = trimmed.split_once("://").map(|(_, r)| r) {
        let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
        let host = authority
            .rsplit_once('@') // 去掉 userinfo（user:pass@host）
            .map(|(_, h)| h)
            .unwrap_or(authority);
        if let Err(e) = crate::config::validate_public_host(host) {
            return Err(e);
        }
    }
    // 用系统 curl 拉取订阅内容
    let out = std::process::Command::new("/usr/bin/curl")
        .arg("-sL")
        .arg("--max-time")
        .arg("15")
        // 拉订阅必须走真实链路，不受环境代理变量（HTTP_PROXY 等）劫持
        .arg("--noproxy")
        .arg("*")
        .arg("-A")
        .arg("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)")
        .arg(trimmed)
        .output()
        .map_err(|e| format!("调用 curl 失败: {e}"))?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
        return Err(format!(
            "拉取订阅失败: {}",
            if err.is_empty() {
                "HTTP 错误".to_string()
            } else {
                err
            }
        ));
    }
    let text = String::from_utf8_lossy(&out.stdout).to_string();
    crate::config::parse_vless_subscription(&text)
}

#[tauri::command]
async fn ssh_connect(
    state: tauri::State<'_, Arc<Mutex<AppState>>>,
    ssh: tauri::State<'_, crate::ssh::SshManager>,
    host: String,
    port: u16,
    user: String,
    auth: String,
    password: Option<String>,
    key: Option<String>,
) -> Result<crate::ssh::SshSession, String> {
    // 连接+认证验证最长十余秒，同步命令会卡死主线程 → 改 async + spawn_blocking。
    // connect 内部已验证登录结果：认证失败会返回 Err，下面的 Keychain/配置写入不会执行，
    // 错误密码/私钥因此永远不会被存进 Keychain 污染后续连接。
    let session = {
        let (h, u, a, p, k) = (
            host.clone(),
            user.clone(),
            auth.clone(),
            password.clone(),
            key.clone(),
        );
        let ssh: crate::ssh::SshManager = ssh.inner().clone(); // clone 共享内部 Arc 状态
        tauri::async_runtime::spawn_blocking(move || ssh.connect(h, port, u, a, p, k))
            .await
            .map_err(|e| format!("ssh_connect 线程异常: {e}"))??
    };

    // 密码/私钥内容安全存入 Keychain，config 不落明文。
    // 注意：SSH 会话此时已经成功建立（ssh.connect 已通过认证）。
    // Keychain 存储是「持久化凭据」的副作用，不能让它把整个 ssh_connect 拉成 Err
    // ——否则用户会看到"连接失败"，但后台 session 已 live，下次 connect 才被 disconnect
    // 清理，期间会变成孤儿会话。Keychain 写失败时只标记 password_saved=false，
    // 让用户在 UI 上看到「已连接但凭据未保存」，而不是误报连接失败。
    let password_saved = if auth == "password" {
        match password {
            Some(p) if !p.trim().is_empty() => {
                match keychain::store(&crate::ssh::SshManager::password_account(&host, &user), &p) {
                    Ok(_) => true,
                    Err(e) => {
                        eprintln!("[ssh] 保存密码到 Keychain 失败（不影响本次连接）: {e}");
                        false
                    }
                }
            }
            _ => keychain::exists(&crate::ssh::SshManager::password_account(&host, &user)),
        }
    } else {
        false
    };
    let private_key_saved = if auth == "key" {
        match key.as_ref() {
            Some(k) if !k.trim().is_empty() => {
                // 如果是路径，不存内容；如果是私钥内容（多行），存 Keychain
                if k.contains('\n') {
                    match keychain::store(&crate::ssh::SshManager::key_account(&host, &user), k) {
                        Ok(_) => true,
                        Err(e) => {
                            eprintln!("[ssh] 保存私钥到 Keychain 失败（不影响本次连接）: {e}");
                            false
                        }
                    }
                } else {
                    false // 路径形式，直接引用路径
                }
            }
            _ => keychain::exists(&crate::ssh::SshManager::key_account(&host, &user)),
        }
    } else {
        false
    };

    // 更新 servers 列表
    let mut g = state.lock().unwrap();
    let id = format!("ssh-{}@{}", user, host);
    let info = crate::config::ServerInfo {
        id: id.clone(),
        name: host.clone(),
        host: host.clone(),
        port,
        user: user.clone(),
        auth: auth.clone(),
        password_saved,
        private_key_saved,
        key_path: key.as_ref().filter(|k| !k.contains('\n')).cloned(),
    };
    if let Some(existing) = g.config.servers.iter_mut().find(|s| s.id == id) {
        *existing = info.clone();
    } else {
        g.config.servers.push(info);
    }
    g.config.active_server_id = Some(id);

    // 兼容旧字段（不再存明文密码）
    g.config.ssh_host = Some(host);
    g.config.ssh_port = Some(port);
    g.config.ssh_user = Some(user);
    g.config.ssh_auth = Some(auth);
    g.config.ssh_password = None;
    g.config.ssh_private_key = None;
    // config 持久化失败不应让已成功的连接变成"失败"（session 已建立），
    // 但也不能静默吞掉——内存有服务器、磁盘没有，重启后消失且 Keychain 留孤儿凭据。
    if let Err(e) = config::save(&g.config) {
        eprintln!("[ssh_connect] config 持久化失败（不影响本次连接）: {e}");
    }
    Ok(session)
}

#[tauri::command]
fn select_ssh_server(
    state: tauri::State<Arc<Mutex<AppState>>>,
    server_id: String,
) -> Result<crate::config::ServerInfo, String> {
    let mut g = state.lock().unwrap();
    let server = g
        .config
        .servers
        .iter()
        .find(|s| s.id == server_id)
        .cloned()
        .ok_or("服务器不存在")?;
    g.config.active_server_id = Some(server.id.clone());
    g.config.ssh_host = Some(server.host.clone());
    g.config.ssh_port = Some(server.port);
    g.config.ssh_user = Some(server.user.clone());
    g.config.ssh_auth = Some(server.auth.clone());
    g.config.ssh_password = None;
    g.config.ssh_private_key = server.key_path.clone();
    config::save(&g.config)?;
    Ok(server)
}

#[tauri::command]
fn delete_ssh_server(
    state: tauri::State<Arc<Mutex<AppState>>>,
    ssh: tauri::State<crate::ssh::SshManager>,
    server_id: String,
) -> Result<(), String> {
    let mut g = state.lock().unwrap();
    let idx = g
        .config
        .servers
        .iter()
        .position(|s| s.id == server_id)
        .ok_or("服务器不存在")?;
    let server = g.config.servers.remove(idx);
    keychain::delete(&crate::ssh::SshManager::password_account(
        &server.host,
        &server.user,
    ));
    keychain::delete(&crate::ssh::SshManager::key_account(
        &server.host,
        &server.user,
    ));
    // 若删的正是当前激活服务器，且 SSH 交互式会话还连着它，必须同步断开——
    // 否则用户删完服务器在「控制台」页依然看到"已连接"，且底层 ssh 进程仍持有
    // 该服务器凭据的会话，与"已删除"语义矛盾，存在凭据残留风险。
    let is_active = g.config.active_server_id.as_deref() == Some(server.id.as_str());
    if is_active {
        // session.id 形如 "ssh-<user>@<host>"，与 server.id 同形，直接比对即可
        let sid = ssh.session.lock().unwrap().as_ref().map(|s| s.id.clone());
        if sid.as_deref() == Some(server.id.as_str()) {
            ssh.disconnect();
        }
    }
    if g.config.active_server_id.as_deref() == Some(server.id.as_str()) {
        if let Some(next) = g.config.servers.first().cloned() {
            g.config.active_server_id = Some(next.id.clone());
            g.config.ssh_host = Some(next.host);
            g.config.ssh_port = Some(next.port);
            g.config.ssh_user = Some(next.user);
            g.config.ssh_auth = Some(next.auth);
            g.config.ssh_password = None;
            g.config.ssh_private_key = next.key_path;
        } else {
            g.config.active_server_id = None;
            g.config.ssh_host = None;
            g.config.ssh_port = Some(22);
            g.config.ssh_user = Some("root".to_string());
            g.config.ssh_auth = Some("password".to_string());
            g.config.ssh_password = None;
            g.config.ssh_private_key = None;
        }
    }
    config::save(&g.config)?;
    Ok(())
}

#[tauri::command]
fn ssh_write(ssh: tauri::State<crate::ssh::SshManager>, data: Vec<u8>) -> Result<(), String> {
    ssh.write(data)
}

#[tauri::command]
fn ssh_read(ssh: tauri::State<crate::ssh::SshManager>) -> Result<Vec<u8>, String> {
    ssh.read()
}

#[tauri::command]
fn ssh_disconnect(ssh: tauri::State<crate::ssh::SshManager>) -> Result<(), String> {
    ssh.disconnect();
    Ok(())
}

/// 在「当前激活的云服务器」上非交互式执行一条命令，返回 (stdout, stderr, exit_code)。
/// 智能体 / 前端仪表盘用来远程探测服务器状态（CPU/内存/磁盘/带宽），不污染交互式终端。
///
/// 注意：必须是 async 命令。Tauri 的同步命令运行在主线程上，SSH 建立连接+执行
/// 最长可达数十秒，会卡死主线程 → macOS 显示"彩色转圈"（应用无响应）。
/// 这里用 spawn_blocking 把阻塞 IO 挪到线程池，主线程立即返回。
#[tauri::command]
async fn ssh_exec(
    state: tauri::State<'_, Arc<Mutex<AppState>>>,
    command: String,
    timeout_secs: Option<u64>,
) -> Result<(String, String, i32), String> {
    let (host, port, user, auth, key_path) = {
        let g = state.lock().unwrap();
        let s = g
            .config
            .active_server()
            .ok_or("尚未配置云服务器：请先在「云服务器」页添加 SSH 连接")?;
        (
            s.host.clone(),
            s.port,
            s.user.clone(),
            s.auth.clone(),
            s.key_path.clone(),
        )
    };
    let timeout = timeout_secs.unwrap_or(15).clamp(5, 60);
    // 阻塞 IO 放到独立线程，绝不占用主线程
    tauri::async_runtime::spawn_blocking(move || {
        let ssh = crate::ssh::SshManager::new();
        ssh.exec(host, port, user, auth, command, timeout, key_path)
    })
    .await
    .map_err(|e| format!("ssh_exec 线程异常: {e}"))?
}

/// 云服务器一键探针：采集 CPU、内存、磁盘、网络带宽、负载、在线时长。
/// 返回结构化 JSON 给前端仪表盘 / 智能体（MCP 也走同一逻辑）。
///
/// 注意：必须是 async 命令 + spawn_blocking。同步命令跑在主线程上，这个探针
/// 会 SSH 连服务器执行命令（最长 20 秒超时），期间主线程被占 → 点仪表盘时
/// macOS 显示"彩色转圈"（应用无响应）。挪到线程池后交互不再卡顿。
#[tauri::command]
async fn server_metrics(
    state: tauri::State<'_, Arc<Mutex<AppState>>>,
) -> Result<serde_json::Value, String> {
    let (server_name, host, port, user, auth, key_path) = {
        let g = state.lock().unwrap();
        let s = g.config.active_server().ok_or("尚未配置云服务器")?;
        (
            s.name.clone(),
            s.host.clone(),
            s.port,
            s.user.clone(),
            s.auth.clone(),
            s.key_path.clone(),
        )
    };
    let cmd = r#"
echo '---CPU---'; top -bn1 | grep 'Cpu(s)' || echo 'n/a'
echo '---MEM---'; free -m | grep -E 'Mem|内存' || echo 'n/a'
echo '---DISK---'; df -h / | tail -1 || echo 'n/a'
echo '---LOAD---'; cat /proc/loadavg 2>/dev/null || sysctl -n vm.loadavg 2>/dev/null || echo 'n/a'
echo '---UPTIME---'; uptime | sed 's/^ *//' || echo 'n/a'
echo '---NET---'; cat /proc/net/dev | grep -E 'eth0|ens|enp' | head -5 || echo 'n/a'
"#;
    tauri::async_runtime::spawn_blocking(move || {
        let ssh = crate::ssh::SshManager::new();
        let (out, err, code) = ssh.exec(
            host.clone(),
            port,
            user.clone(),
            auth,
            cmd.to_string(),
            20,
            key_path,
        )?;
        if code != 0 {
            return Err(format!("探针执行失败 (exit {code}): {err}"));
        }
        Ok(attach_server_identity(
            parse_server_metrics(&out),
            &server_name,
            &host,
            &user,
        ))
    })
    .await
    .map_err(|e| format!("server_metrics 线程异常: {e}"))?
}

/// 解析探针原始输出为结构化 JSON（前端/智能体直接消费）。
fn parse_server_metrics(raw: &str) -> serde_json::Value {
    use serde_json::json;
    let mut m = serde_json::Map::new();

    let mut section = "";
    for line in raw.lines() {
        let t = line.trim();
        if t.starts_with("---") && t.ends_with("---") {
            section = t.trim_matches('-').trim();
            continue;
        }
        match section {
            "CPU" => {
                // top: %Cpu(s):  us, sy, ni, id, wa...
                if t.starts_with("Cpu") || t.starts_with("%Cpu") || t.contains("us,") {
                    let id = extract_pct(t, "id");
                    m.insert("cpu_usage_pct".into(), json!(100.0 - id));
                }
            }
            "MEM" => {
                // free -m:  total used free shared buff/cache available
                let cols: Vec<&str> = t.split_whitespace().collect();
                if cols.len() >= 7 {
                    if let (Ok(total), Ok(used), Ok(avail)) = (
                        cols[1].parse::<f64>(),
                        cols[2].parse::<f64>(),
                        cols[6].parse::<f64>(),
                    ) {
                        m.insert("mem_total_mb".into(), json!(total));
                        m.insert("mem_used_mb".into(), json!(used));
                        m.insert("mem_avail_mb".into(), json!(avail));
                        m.insert(
                            "mem_usage_pct".into(),
                            json!((used / total * 100.0 * 10.0).round() / 10.0),
                        );
                    }
                }
            }
            "DISK" => {
                // df -h: Filesystem Size Used Avail Use% Mounted
                let cols: Vec<&str> = t.split_whitespace().collect();
                if cols.len() >= 5 {
                    m.insert("disk_size".into(), json!(cols[1]));
                    m.insert("disk_used".into(), json!(cols[2]));
                    m.insert("disk_avail".into(), json!(cols[3]));
                    m.insert(
                        "disk_usage_pct".into(),
                        json!(cols[4].trim_end_matches('%')),
                    );
                }
            }
            "LOAD" => {
                // loadavg: 0.12 0.09 0.08 1/123 456
                let cols: Vec<&str> = t.split_whitespace().collect();
                if cols.len() >= 3 {
                    m.insert("load_1m".into(), json!(cols[0]));
                    m.insert("load_5m".into(), json!(cols[1]));
                    m.insert("load_15m".into(), json!(cols[2]));
                }
            }
            "UPTIME" => {
                m.insert("uptime".into(), json!(t));
            }
            "NET" => {
                // eth0: 1234 5 0 0 0 0 0 0 5678 9 ...  (RX 累计字节在第1列，TX 在第9列)
                if let Some(colon) = t.find(':') {
                    let ifname = t[..colon].trim().to_string();
                    let nums: Vec<&str> = t[colon + 1..].split_whitespace().collect();
                    if nums.len() >= 10 {
                        let rx = nums[0].parse::<f64>().unwrap_or(0.0);
                        let tx = nums[8].parse::<f64>().unwrap_or(0.0);
                        m.insert(format!("net_{}_rx_bytes", ifname), json!(rx));
                        m.insert(format!("net_{}_tx_bytes", ifname), json!(tx));
                    }
                }
            }
            _ => {}
        }
    }
    m.insert("probe_ok".into(), json!(true));
    serde_json::Value::Object(m)
}

/// 前端/Python extension 的 server_metrics 契约都包含 server 身份对象。
/// 单独抽成纯函数，防止 Rust 侧只返回指标、仪表盘却永远进入不了服务器信息分支。
fn attach_server_identity(
    mut metrics: serde_json::Value,
    name: &str,
    host: &str,
    user: &str,
) -> serde_json::Value {
    if let Some(obj) = metrics.as_object_mut() {
        obj.insert(
            "server".to_string(),
            serde_json::json!({"name": name, "host": host, "user": user}),
        );
    }
    metrics
}

fn extract_pct(line: &str, key: &str) -> f64 {
    // top 的 CPU 行形如 "%Cpu(s):  5.2 us,  3.1 sy,  0.0 ni, 89.8 id,  1.9 wa"
    // 每段是 "<值> <字段名>"，字段名可能带尾逗号。抓 key 前紧邻的浮点数。
    for part in line.split(',') {
        let p = part.trim();
        let mut prev_val: Option<f64> = None;
        for w in p.split_whitespace() {
            let field = w.trim_end_matches(',');
            if field == key {
                if let Some(v) = prev_val {
                    return v;
                }
            }
            prev_val = w
                .trim_end_matches(',')
                .trim_end_matches('%')
                .parse::<f64>()
                .ok();
        }
    }
    0.0
}

#[tauri::command]
fn self_test(state: tauri::State<Arc<Mutex<AppState>>>) -> Result<String, String> {
    let g = state.lock().unwrap();
    let bin = g.mihomo.bin_path_for_test();
    let geo = g.mihomo.geo_dir_for_test();
    let mut lines = Vec::new();
    lines.push(format!("mihomo_bin: {}", bin.display()));
    lines.push(format!("mihomo_exists: {}", bin.exists()));
    lines.push(format!("geo_dir: {}", geo.display()));
    lines.push(format!("geo_dir_exists: {}", geo.exists()));
    Ok(lines.join("\n"))
}

/// 命令行探针用（magic_probe）：与 GUI 走同一套核心。
pub fn start_proxy_standalone() -> Result<MihomoStatus, String> {
    core::start()
}

pub fn stop_proxy_standalone() -> Result<(), String> {
    core::stop()
}

// ── 登录自愈（LaunchAgent `--selfheal`）────────────────────────────────────

/// 登录自愈 agent 的标签与路径
pub const SELFHEAL_LABEL: &str = "com.magic.agent.selfheal";

fn selfheal_plist_path() -> Option<std::path::PathBuf> {
    dirs::home_dir().map(|h| h.join("Library/LaunchAgents").join(format!("{SELFHEAL_LABEL}.plist")))
}

/// 登录自愈入口：清理"内核不在但入口还开着"的残留 + 修复被写死且不通的 DNS。
/// 不依赖用户打开 App —— 关机/重启后自动让网络回到正常。
pub fn selfheal() -> i32 {
    let msg = core::login_heal();
    eprintln!("[selfheal] {msg}");
    0
}

/// `--dns-check`：只读 DNS 体检，输出 JSON。
pub fn dns_check_json() -> String {
    let h = dns_guard::check();
    serde_json::to_string_pretty(&h).unwrap_or_else(|e| format!("{{\"error\":\"{e}\"}}"))
}

/// `--proxy-status`：只读报告当前状态（JSON）。
pub fn proxy_status_text() -> String {
    let st = core::status();
    let dns = dns_guard::check();
    serde_json::to_string_pretty(&serde_json::json!({
        "status": st,
        "dns": { "ok": dns.ok, "servers": dns.servers, "manualServices": dns.manual_services, "note": dns.note },
    }))
    .unwrap_or_else(|e| format!("{{\"error\":\"{e}\"}}"))
}

/// `--repair-dns`：把手工写死的 DNS 改回 DHCP 并复检。
pub fn dns_repair_text() -> String {
    match dns_guard::repair_to_dhcp(None) {
        Ok((done, before)) => {
            std::thread::sleep(std::time::Duration::from_millis(300));
            let after = dns_guard::check();
            if done.is_empty() {
                format!("没有手工写死的 DNS。当前：{}", after.note)
            } else {
                format!(
                    "已把 {} 改回 DHCP（原值 {:?}）。复检：{}",
                    done.join("、"),
                    before,
                    after.note
                )
            }
        }
        Err(e) => format!("修复失败: {e}"),
    }
}

/// 无界面命令行（给 MCP 适配层调用）：一套核心，GUI/CLI/AI 共用。
pub fn cli_main(args: &[String]) -> i32 {
    let cmd = args.first().map(|s| s.as_str()).unwrap_or("");
    let out = |v: serde_json::Value| println!("{}", v);
    match cmd {
        "status" => {
            println!("{}", core::status_json());
            0
        }
        "start" => match core::start() {
            Ok(_) => {
                out(serde_json::json!({"ok": true, "status": core::status()}));
                0
            }
            Err(e) => {
                out(serde_json::json!({"ok": false, "error": e}));
                1
            }
        },
        "stop" => match core::stop() {
            Ok(()) => {
                out(serde_json::json!({"ok": true, "status": core::status()}));
                0
            }
            Err(e) => {
                out(serde_json::json!({"ok": false, "error": e}));
                1
            }
        },
        "recover" => {
            let msg = core::recover();
            out(serde_json::json!({"ok": true, "message": msg, "status": core::status()}));
            0
        }
        "reload" => match core::reload_rules() {
            Ok(()) => {
                out(serde_json::json!({"ok": true}));
                0
            }
            Err(e) => {
                out(serde_json::json!({"ok": false, "error": e}));
                1
            }
        },
        _ => {
            out(serde_json::json!({"ok": false, "error": format!("unknown cli command: {cmd}")}));
            2
        }
    }
}

/// 安装（或刷新）登录自愈 LaunchAgent。幂等。
/// 只在本 App 自己的用户域运行，不写 /Library，不需要 root。
pub fn install_selfheal_agent() -> Result<String, String> {
    let exe = std::env::current_exe().map_err(|e| format!("取可执行路径失败: {e}"))?;
    let path = selfheal_plist_path().ok_or("取不到用户 home 目录")?;
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| format!("创建 LaunchAgents 目录失败: {e}"))?;
    }
    let plist = format!(
        r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{SELFHEAL_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{}</string>
    <string>--selfheal</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><false/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>/tmp/magic-agent-selfheal.log</string>
  <key>StandardErrorPath</key><string>/tmp/magic-agent-selfheal.log</string>
</dict>
</plist>
"#,
        exe.display()
    );
    std::fs::write(&path, plist).map_err(|e| format!("写 LaunchAgent 失败: {e}"))?;
    // 已加载则先卸载（内容变了需要重新读），忽略失败
    let uid = unsafe { libc::getuid() };
    let domain = format!("gui/{uid}");
    let _ = std::process::Command::new("/bin/launchctl")
        .args(["bootout", &domain, path.to_string_lossy().as_ref()])
        .output();
    let out = std::process::Command::new("/bin/launchctl")
        .args(["bootstrap", &domain, path.to_string_lossy().as_ref()])
        .output()
        .map_err(|e| format!("launchctl 调用失败: {e}"))?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
        // 已经加载过（EALREADY/5）不算失败
        if !err.contains("already") && !err.is_empty() {
            return Err(format!("launchctl bootstrap 失败: {err}"));
        }
    }
    Ok(path.display().to_string())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
/// 全局错误留痕：任何线程 panic 时把时间与原因追加到
/// `~/Library/Logs/magic-agent/panic.log`（>1MB 时滚动重置）。
/// 只写本地文件，不联网，不改变崩溃后的行为；用于“崩了之后能知道为什么”。
fn install_panic_logger() {
    let default_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        if let Some(home) = dirs::home_dir() {
            let dir = home.join("Library/Logs/magic-agent");
            let _ = std::fs::create_dir_all(&dir);
            let path = dir.join("panic.log");
            if let Ok(meta) = std::fs::metadata(&path) {
                if meta.len() > 1024 * 1024 {
                    let _ = std::fs::remove_file(&path);
                }
            }
            let secs = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_secs())
                .unwrap_or(0);
            if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
                use std::io::Write;
                let _ = writeln!(f, "ts={secs} panic: {info}");
            }
        }
        default_hook(info);
    }));
}

pub fn run() {
    install_panic_logger();
    #[cfg(unix)]
    unsafe {
        libc::signal(libc::SIGTERM, handle_term_signal as *const () as libc::sighandler_t);
        libc::signal(libc::SIGHUP, handle_term_signal as *const () as libc::sighandler_t);
    }
    let state = Arc::new(Mutex::new(AppState {
        config: config::load(),
        mihomo: MihomoManager::new(),
        apps_cache: Mutex::new(Vec::new()),
        self_heal_notice: Arc::new(Mutex::new(None)),
    }));

    // 信号收尾：停内核 + 关代理（与 RunEvent::Exit 同语义）
    let signal_state = state.clone();
    std::thread::spawn(move || loop {
        std::thread::sleep(std::time::Duration::from_millis(200));
        if !TERM_SIGNAL_FLAG.load(Ordering::Relaxed) {
            continue;
        }
        eprintln!("[magic-agent] 收到 SIGTERM/SIGHUP：执行退出收尾");
        let g = signal_state.lock().unwrap_or_else(|e| e.into_inner());
        g.mihomo.stop();
        let _ = system_proxy::disable_everything();
        std::process::exit(0);
    });

    // 登录自愈 agent：每次启动刷新一次（幂等）
    match install_selfheal_agent() {
        Ok(p) => eprintln!("[selfheal-agent] 已安装/刷新: {p}"),
        Err(e) => eprintln!("[selfheal-agent] WARN 安装失败（登录后自愈不可用）: {e}"),
    }

    // 启动兜底：上次异常退出留下"内核不在但入口还开着" → 立即恢复正常网络并提示
    if let Some(msg) = core::recover_if_stale() {
        eprintln!("[startup] {msg}");
        let slot = state.lock().unwrap().self_heal_notice.clone();
        *slot.lock().unwrap() = Some(msg);
    }

    // 看门狗：入口开着但内核不在了（崩溃/被杀）→ 立刻恢复正常网络。
    // 不再"强行重启内核"——用户没要求的接管一律不重新建立。
    std::thread::spawn(|| loop {
        std::thread::sleep(std::time::Duration::from_secs(15));
        if !system_proxy::entry_active() {
            continue;
        }
        if !MihomoManager::new().status().running {
            eprintln!("[watchdog] 入口开着但内核不在，恢复正常网络");
            let _ = core::recover();
        }
    });

    tauri::Builder::default()
        .manage(state)
        .manage(crate::ssh::SshManager::new())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_process::init())
        .invoke_handler(tauri::generate_handler![
            get_status,
            check_dns,
            repair_dns,
            get_config,
            save_config,
            scan_apps,
            start_proxy,
            stop_proxy,
            recover_network,
            ssh_connect,
            ssh_write,
            ssh_read,
            ssh_disconnect,
            ssh_exec,
            server_metrics,
            select_ssh_server,
            delete_ssh_server,
            self_test,
            fetch_subscription,
            proxy_api,
            updater::get_update_channel,
            updater::set_update_channel,
            updater::check_channel_update,
            updater::install_channel_update
        ])
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app, event| {
            if let tauri::RunEvent::Exit = event {
                eprintln!("[magic-agent] RunEvent::Exit：开始收尾（停内核+断SSH+关系统代理）");
                let state = app.state::<Arc<Mutex<AppState>>>();
                let g = state.lock().unwrap_or_else(|e| e.into_inner());
                g.mihomo.stop();
                app.state::<crate::ssh::SshManager>().disconnect();
                let errs = system_proxy::disable_everything();
                if !errs.is_empty() {
                    eprintln!("[magic-agent] 退出时关闭代理有失败项: {}", errs.join("；"));
                }
                eprintln!("[magic-agent] RunEvent::Exit：收尾完成");
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_http_response_chunked() {
        // mihomo /connections 实际返回：Transfer-Encoding: chunked
        // 注意：chunk 长度必须与实际数据字节数一致（这里 body 就是完整内容）
        let body_json = "{\"downloadTotal\":18428227,\"connections\":[]}";
        let size = format!("{:x}", body_json.len());
        let raw = format!(
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n{size}\r\n{body_json}\r\n0\r\n\r\n"
        );
        let (status, body) = parse_http_response(raw.as_bytes());
        assert_eq!(status, 200);
        // 关键：chunk 长度块与终止块都被剥掉，body 是纯 JSON
        assert!(!body.contains("\r\n0\r\n"), "终止块未被剥离");
        assert_eq!(body, body_json);
        // 可被 JSON 解析
        let _: serde_json::Value = serde_json::from_str(&body).expect("body 应是合法 JSON");
    }

    #[test]
    fn parse_http_response_content_length() {
        // mihomo 401 实际返回：body 含结尾换行，Content-Length 精确匹配
        let raw = "HTTP/1.1 401 Unauthorized\r\nContent-Type: application/json\r\nContent-Length: 27\r\n\r\n{\"message\":\"Unauthorized\"}\n";
        let (status, body) = parse_http_response(raw.as_bytes());
        assert_eq!(status, 401);
        assert_eq!(body, "{\"message\":\"Unauthorized\"}\n");
    }

    #[test]
    fn parse_http_response_multi_chunk() {
        // 多个 chunk 块拼接
        let raw = "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n\
                   5\r\nhello\r\n\
                   6\r\n world\r\n\
                   0\r\n\r\n";
        let (_, body) = parse_http_response(raw.as_bytes());
        assert_eq!(body, "hello world");
    }

    #[test]
    fn parse_http_response_chunked_with_utf8() {
        // chunk 内含多字节 UTF-8（中文），按字节切分不能错位
        let body_json = "{\"chains\":[\"示例节点2\",\"NODE-示例节点2\"]}";
        let size = format!("{:x}", body_json.len());
        let raw = format!(
            "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n{size}\r\n{body_json}\r\n0\r\n\r\n"
        );
        let (_, body) = parse_http_response(raw.as_bytes());
        assert_eq!(body, body_json);
        let _: serde_json::Value = serde_json::from_str(&body).expect("UTF-8 body 应可解析");
    }
}

#[cfg(test)]
mod server_metrics_tests {
    use super::*;

    #[test]
    fn parse_metrics_linux() {
        let raw = r#"---CPU---
%Cpu(s):  5.2 us,  3.1 sy,  0.0 ni, 89.8 id,  1.9 wa,  0.0 hi,  0.0 si,  0.0 st
---MEM---
              total        used        free      shared  buff/cache   available
Mem:            1986         823         214          42         948        1038
---DISK---
/dev/vda1        59G   28G   29G  50% /
---LOAD---
0.12 0.09 0.08 1/123 456
---UPTIME---
12:34:56 up 10 days,  3:04,  1 user,  load average: 0.12, 0.09, 0.08
---NET---
eth0: 1234567890 1000 0 0 0 0 0 0 9876543210 2000 0 0 0 0 0 0
"#;
        let m = parse_server_metrics(raw);
        assert_eq!(m["probe_ok"], true);
        assert!((m["cpu_usage_pct"].as_f64().unwrap() - 10.2).abs() < 0.01);
        assert_eq!(m["mem_total_mb"], 1986.0);
        assert_eq!(m["mem_used_mb"], 823.0);
        assert_eq!(m["disk_usage_pct"], "50");
        assert_eq!(m["load_1m"], "0.12");
        assert_eq!(m["net_eth0_rx_bytes"], 1234567890.0);
        assert_eq!(m["net_eth0_tx_bytes"], 9876543210.0);
    }

    #[test]
    fn parse_metrics_empty_sections() {
        let raw = "---CPU---\nn/a\n---MEM---\nn/a\n---DISK---\nn/a\n";
        let m = parse_server_metrics(raw);
        assert_eq!(m["probe_ok"], true);
        assert!(m.get("cpu_usage_pct").is_none());
    }

    #[test]
    fn metrics_include_server_identity_for_dashboard() {
        let m = attach_server_identity(
            serde_json::json!({"probe_ok": true}),
            "prod-1",
            "203.0.113.10",
            "root",
        );
        assert_eq!(m["server"]["name"], "prod-1");
        assert_eq!(m["server"]["host"], "203.0.113.10");
        assert_eq!(m["server"]["user"], "root");
    }

}
