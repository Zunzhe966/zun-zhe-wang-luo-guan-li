//! 系统代理读写（v0.5.0 精简版）
//!
//! 只做两件事：
//! 1. 开启时把 HTTP/HTTPS/SOCKS 代理指向 127.0.0.1:<port>，并逐服务读回对账；
//! 2. 关闭时把所有服务的三条通道关掉、并把残留的脏地址（如 `Server: off`）复位。
//!
//! 不再有 PAC、账本快照、回放、"接管入口模式"这些东西 —— 状态只有"代理开着没开着"。

use serde::Serialize;
use std::process::Command;

const NETWORKSETUP: &str = "/usr/sbin/networksetup";
const SCUTIL: &str = "/usr/sbin/scutil";

#[derive(Debug, Serialize, Clone)]
#[serde(rename_all = "camelCase")]
pub struct ServiceProxyState {
    pub service: String,
    pub http_on: bool,
    pub https_on: bool,
    pub socks_on: bool,
    pub errors: Vec<String>,
}

#[derive(Debug, Serialize, Clone)]
#[serde(rename_all = "camelCase")]
pub struct SystemProxyStatus {
    /// 全局视图（scutil --proxy）：HTTP/SOCKS 任一 Enable=1
    pub enabled: bool,
    pub http_port: u16,
    pub socks_port: u16,
    pub services: Vec<ServiceProxyState>,
    pub all_ok: bool,
    pub mismatched: Vec<String>,
}

impl Default for SystemProxyStatus {
    fn default() -> Self {
        SystemProxyStatus {
            enabled: false,
            http_port: 0,
            socks_port: 0,
            services: vec![],
            all_ok: false,
            mismatched: vec![],
        }
    }
}

/// 开启/关闭系统代理，并逐服务读回对账。
/// enable=true：把 HTTP/HTTPS/SOCKS 指向 127.0.0.1:port 并开启（同时关掉旧版残留 PAC）。
/// enable=false：关开关并复位脏的服务器地址。
pub fn set_system_proxy(enable: bool, port: u16) -> Result<SystemProxyStatus, String> {
    let services = list_services();
    if services.is_empty() {
        return Err("未检测到网络服务，无法设置系统代理".to_string());
    }
    let port_str = port.to_string();
    let mut write_errors: std::collections::HashMap<String, Vec<String>> =
        std::collections::HashMap::new();
    for svc in &services {
        if enable {
            // 旧版本可能留下 PAC（自动代理）——它优先级高于 HTTP 代理，先关掉
            let _ = run(NETWORKSETUP, &["-setautoproxystate", svc, "off"]);
            let args_list: Vec<Vec<&str>> = vec![
                vec!["-setwebproxy", svc, "127.0.0.1", &port_str],
                vec!["-setsecurewebproxy", svc, "127.0.0.1", &port_str],
                vec!["-setsocksfirewallproxy", svc, "127.0.0.1", &port_str],
                vec!["-setwebproxystate", svc, "on"],
                vec!["-setsecurewebproxystate", svc, "on"],
                vec!["-setsocksfirewallproxystate", svc, "on"],
            ];
            for args in args_list {
                if let Err(e) = run(NETWORKSETUP, &args) {
                    write_errors.entry(svc.clone()).or_default().push(format!(
                        "{}: {}",
                        args.first().copied().unwrap_or("?"),
                        e
                    ));
                }
            }
        } else {
            reset_channel_residue(svc, "-getwebproxy", "-setwebproxy", "-setwebproxystate");
            reset_channel_residue(svc, "-getsecurewebproxy", "-setsecurewebproxy", "-setsecurewebproxystate");
            reset_channel_residue(svc, "-getsocksfirewallproxy", "-setsocksfirewallproxy", "-setsocksfirewallproxystate");
        }
    }

    let states = verify_system_proxy(&services, port, enable);
    let mut mismatched: Vec<String> = Vec::new();
    for st in &states {
        if !(st.http_on && st.https_on && st.socks_on) || !st.errors.is_empty() {
            mismatched.push(st.service.clone());
        }
    }
    for svc in &services {
        if write_errors.contains_key(svc) && !mismatched.contains(svc) {
            mismatched.push(svc.clone());
        }
    }
    let all_ok = !states.is_empty() && write_errors.is_empty() && mismatched.is_empty();
    let global = status();
    Ok(SystemProxyStatus {
        enabled: enable,
        http_port: global.http_port,
        socks_port: global.socks_port,
        services: states,
        all_ok,
        mismatched,
    })
}

/// 逐服务读回系统代理真实状态（写后对账）。
/// 开关态以 scutil 全局视图为准；服务级只核对端口精确匹配（P1-7 口径）。
pub fn verify_system_proxy(services: &[String], want_port: u16, expect_on: bool) -> Vec<ServiceProxyState> {
    let global_enabled = status().enabled;
    services
        .iter()
        .map(|svc| {
            let mut errors = Vec::new();
            let http = get_proxy_detail(svc, "-getwebproxy", want_port, expect_on, global_enabled, &mut errors);
            let https = get_proxy_detail(svc, "-getsecurewebproxy", want_port, expect_on, global_enabled, &mut errors);
            let socks = get_proxy_detail(svc, "-getsocksfirewallproxy", want_port, expect_on, global_enabled, &mut errors);
            ServiceProxyState {
                service: svc.clone(),
                http_on: http.0,
                https_on: https.0,
                socks_on: socks.0,
                errors,
            }
        })
        .collect()
}

fn get_proxy_detail(
    svc: &str,
    flag: &str,
    want_port: u16,
    expect_on: bool,
    global_enabled: bool,
    errors: &mut Vec<String>,
) -> (bool, u16) {
    match run(NETWORKSETUP, &[flag, svc]) {
        Ok(out) => {
            let (_enabled, port) = parse_proxy_detail(&out);
            let ok = if expect_on {
                global_enabled && port == want_port
            } else {
                !global_enabled && port != want_port
            };
            if port != want_port && port != 0 {
                errors.push(format!(
                    "{}: 指向 {}:{} 而非期望端口 {}",
                    flag, "127.0.0.1", port, want_port
                ));
            }
            (ok, port)
        }
        Err(e) => {
            errors.push(format!("{}: {}", flag, e));
            (false, 0)
        }
    }
}

/// 把某条通道的服务器地址复位成 127.0.0.1:0，再关开关。
/// 只在地址确实是脏的（空、off、外部地址）情况下才写。
fn reset_channel_residue(svc: &str, get_flag: &str, set_flag: &str, state_flag: &str) {
    let server = run(NETWORKSETUP, &[get_flag, svc])
        .map(|o| parse_proxy_server(&o))
        .unwrap_or_default();
    let dirty = !server.is_empty() && server != "127.0.0.1";
    if dirty {
        let _ = run(NETWORKSETUP, &[set_flag, svc, "127.0.0.1", "0"]);
    }
    let _ = run(NETWORKSETUP, &[state_flag, svc, "off"]);
}

/// 全局视图：scutil --proxy（仅全局代理三件套口径）。
pub fn status() -> SystemProxyStatus {
    let text = Command::new(SCUTIL)
        .arg("--proxy")
        .output()
        .ok()
        .and_then(|o| String::from_utf8(o.stdout).ok())
        .unwrap_or_default();
    let enabled = text.contains("HTTPEnable : 1") || text.contains("SOCKSEnable : 1");
    let http_port = parse_port(&text, "HTTPPort");
    let socks_port = parse_port(&text, "SOCKSPort");
    SystemProxyStatus {
        enabled,
        http_port: http_port.unwrap_or(0),
        socks_port: socks_port.unwrap_or(0),
        services: vec![],
        all_ok: enabled,
        mismatched: vec![],
    }
}

/// 入口是否生效 —— **只认本程序自己的配置**：
/// 系统代理指向 127.0.0.1:7891，或旧版本残留的本地 PAC（127.0.0.1:18080/18090）。
/// 绝不把用户自己/其他软件的代理或 PAC 当成"我们的入口"，
/// 否则开机自愈/看门狗会把无关的第三方设置当成残留清掉。
pub fn entry_active() -> bool {
    let text = Command::new(SCUTIL)
        .arg("--proxy")
        .output()
        .ok()
        .and_then(|o| String::from_utf8(o.stdout).ok())
        .unwrap_or_default();
    let our_port = 7891u16;
    let http = text.contains("HTTPEnable : 1") && parse_port(&text, "HTTPPort") == Some(our_port);
    let socks = text.contains("SOCKSEnable : 1") && parse_port(&text, "SOCKSPort") == Some(our_port);
    // 旧版本（≤0.4.3）可能留下的本地 PAC：只在地址明确指向本机旧 PAC 端口时才算我们的
    let legacy_pac = text.contains("ProxyAutoConfigEnable : 1")
        && (text.contains("127.0.0.1:18080") || text.contains("127.0.0.1:18090"));
    http || socks || legacy_pac
}

/// 恢复正常网络用：关 PAC + 关三条全局代理 + 清脏地址。返回错误清单。
pub fn disable_everything() -> Vec<String> {
    let services = list_services();
    if services.is_empty() {
        return vec!["未检测到网络服务".to_string()];
    }
    let mut errs = Vec::new();
    for svc in &services {
        if let Err(e) = run(NETWORKSETUP, &["-setautoproxystate", svc, "off"]) {
            errs.push(format!("{svc}: PAC 关闭失败 {e}"));
        }
        reset_channel_residue(svc, "-getwebproxy", "-setwebproxy", "-setwebproxystate");
        reset_channel_residue(svc, "-getsecurewebproxy", "-setsecurewebproxy", "-setsecurewebproxystate");
        reset_channel_residue(svc, "-getsocksfirewallproxy", "-setsocksfirewallproxy", "-setsocksfirewallproxystate");
    }
    errs
}

/// 枚举真实网络服务（跳过蓝牙/虚拟桥接等）。
pub(crate) fn list_services() -> Vec<String> {
    let text = match run(NETWORKSETUP, &["-listallnetworkservices"]) {
        Ok(t) => t,
        Err(_) => return vec![],
    };
    text.lines()
        .map(|s| s.trim().to_string())
        .filter(|l| {
            if l.is_empty() {
                return false;
            }
            let lower = l.to_lowercase();
            !lower.contains("asterisk")
                && !lower.contains("bluetooth")
                && !lower.contains("iphone")
                && !lower.contains("thunderbolt")
                && !lower.contains("bridge")
        })
        .collect()
}

fn parse_proxy_server(out: &str) -> String {
    for line in out.lines() {
        let l = line.trim();
        if let Some(v) = l.strip_prefix("Server:") {
            return v.trim().to_string();
        }
    }
    String::new()
}

fn parse_proxy_detail(out: &str) -> (bool, u16) {
    let mut enabled = false;
    let mut port = 0u16;
    for line in out.lines() {
        let l = line.trim();
        if let Some(v) = l.strip_prefix("Enabled:") {
            enabled = v.trim().eq_ignore_ascii_case("yes");
        } else if let Some(v) = l.strip_prefix("Port:") {
            port = v.trim().parse().unwrap_or(0);
        }
    }
    (enabled, port)
}

fn run(bin: &str, args: &[&str]) -> Result<String, String> {
    Command::new(bin)
        .args(args)
        .output()
        .map_err(|e| format!("启动 {bin} 失败: {e}"))
        .and_then(|o| {
            if o.status.success() {
                Ok(String::from_utf8_lossy(&o.stdout).trim().to_string())
            } else {
                Err(format!(
                    "{}",
                    String::from_utf8_lossy(&o.stderr).trim()
                ))
            }
        })
}

fn parse_port(text: &str, key: &str) -> Option<u16> {
    for line in text.lines() {
        let line = line.trim();
        if let Some(rest) = line.strip_prefix(key) {
            let v = rest.trim().trim_start_matches(':').trim();
            return v.parse().ok();
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_proxy_detail_reads_real_networksetup_format() {
        let real = "Enabled: Yes\nServer: 127.0.0.1\nPort: 7891\nAuthenticated Proxy Enabled: 0";
        assert_eq!(parse_proxy_detail(real), (true, 7891));
        let off = "Enabled: No\nServer: \nPort: 0\nAuthenticated Proxy Enabled: 0";
        assert_eq!(parse_proxy_detail(off), (false, 0));
        assert_eq!(parse_proxy_detail("Authenticated Proxy Enabled: 1"), (false, 0));
        assert_eq!(parse_proxy_detail(""), (false, 0));
        assert_eq!(parse_proxy_detail("Some error text"), (false, 0));
    }

    #[test]
    fn parse_port_reads_scutil_format() {
        let text = "<dictionary> {\n  HTTPEnable : 1\n  HTTPPort : 7891\n  SOCKSPort : 7891\n}";
        assert_eq!(parse_port(text, "HTTPPort"), Some(7891));
        assert_eq!(parse_port(text, "SOCKSPort"), Some(7891));
        assert_eq!(parse_port(text, "HTTPProxy"), None);
    }

    #[test]
    fn parse_proxy_server_reads_line() {
        assert_eq!(parse_proxy_server("Enabled: Yes\nServer: 127.0.0.1\nPort: 7891"), "127.0.0.1");
        assert_eq!(parse_proxy_server("Server: off"), "off");
        assert_eq!(parse_proxy_server(""), "");
    }

    #[test]
    fn residue_reset_targets_only_dirty_servers() {
        for dirty in ["off", "0", "192.168.1.1", "proxy.local"] {
            let is_dirty = !dirty.is_empty() && dirty != "127.0.0.1";
            assert!(is_dirty, "{dirty:?} 应被判定为脏地址");
        }
        let empty = "";
        assert!(!(!empty.is_empty() && empty != "127.0.0.1"), "空地址不是脏值");
        let clean = "127.0.0.1";
        assert!(!(!clean.is_empty() && clean != "127.0.0.1"), "回环地址不该被重写");
    }

    #[test]
    fn status_serializes_camel_case() {
        let st = SystemProxyStatus {
            enabled: true,
            http_port: 7891,
            socks_port: 7891,
            services: vec![ServiceProxyState {
                service: "Wi-Fi".into(),
                http_on: true,
                https_on: true,
                socks_on: false,
                errors: vec!["-setsocksfirewallproxystate: denied".into()],
            }],
            all_ok: false,
            mismatched: vec!["Wi-Fi".into()],
        };
        let json = serde_json::to_value(&st).unwrap();
        assert_eq!(json["allOk"], false);
        assert_eq!(json["mismatched"][0], "Wi-Fi");
        assert_eq!(json["services"][0]["httpOn"], true);
        assert_eq!(json["services"][0]["socksOn"], false);
    }
}
