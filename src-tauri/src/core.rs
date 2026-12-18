//! 核心状态机（v0.5.0）：只有两个状态 —— **正常** 与 **分流中**。
//!
//! - 正常：系统里没有任何本程序留下的代理/PAC；DNS 能解析、外网能连通。
//! - 分流中：mihomo 内核在跑 + 系统代理指向 127.0.0.1:7891（规则决定直连/服务器）。
//!
//! 「开启」「恢复正常网络」都只有这一套实现；GUI（Tauri 命令）、命令行（`--cli`）、
//! AI 的 MCP 适配层全部调用这里，不再各写一份。
//!
//! 设计铁律（用户真机事故教训）：
//! 1. 默认是正常状态，打开软件不自动接管系统网络。
//! 2. 恢复 = 回到已知的正常状态（关代理/PAC、DNS 修回自动），**不是**把某个
//!    可能已经坏掉的旧快照写回去。
//! 3. 成功与否以「真的能上网」为准（DNS 探测 + 外网 443 连通），不是命令返回 0。
//! 4. 内核不在而入口还开着 = 危险半套状态 → 任何入口发现都直接恢复正常。

use crate::config::{self, AppConfig};
use crate::dns_guard;
use crate::mihomo::{MihomoManager, MihomoStatus};
use crate::system_proxy;

/// 给前端/MCP 看的精简状态
#[derive(serde::Serialize, Clone)]
#[serde(rename_all = "camelCase")]
pub struct CoreStatus {
    pub running: bool,
    pub proxy_port: u16,
    pub nodes: usize,
    pub selected_node: Option<String>,
    /// 系统入口是否开着（系统代理或旧版 PAC 残留）
    pub system_proxy: bool,
}

/// 开启分流：内核起来 + 系统代理指向 127.0.0.1:7891，逐服务核对；失败回滚。
pub fn start() -> Result<MihomoStatus, String> {
    let cfg = config::load();
    if cfg.nodes.is_empty() {
        return Err("尚未添加任何代理节点，请先到「云服务器」页添加节点或拉取订阅".to_string());
    }
    // 要改系统代理之前先确认 DNS 可用；不可用就让人先点「恢复正常网络」。
    let dns = dns_guard::check();
    if !dns.ok {
        return Err(format!(
            "DNS 解析异常，已取消开启：{}。请先点「恢复正常网络」。",
            dns.note
        ));
    }
    let m = MihomoManager::new();
    if !m.status().running {
        let app_rules = effective_app_rules(&cfg);
        m.start(&cfg, &[], &app_rules)?;
    }
    // v0.5.2：改系统代理之前先实测当前节点。节点失效却把系统代理指过去 =
    // 用户点了“开启”反而上不了网（Texas 失效事故的教训）。
    if let Err(e) = check_current_node(&cfg, 5000) {
        let _ = m.stop();
        return Err(format!(
            "当前节点连不通（{e}）。请到「云服务器」页换一个可用节点，或更新订阅后再开启分流。"
        ));
    }
    let st = system_proxy::set_system_proxy(true, m.port)?;
    if !st.all_ok {
        // 半套状态比不开启更糟：停内核 + 恢复正常
        let _ = m.stop();
        let _ = system_proxy::disable_everything();
        return Err(format!(
            "设置系统代理未全部达标（{}），已自动恢复原状",
            if st.mismatched.is_empty() {
                "原因见日志".to_string()
            } else {
                st.mismatched.join("、")
            }
        ));
    }
    Ok(m.status())
}

/// 通过 mihomo 内核实测 PROXY 组当前节点到 gstatic 的延迟。
/// 成功 → Ok(延迟毫秒)；失败 → Err(原因)。纯函数解析部分可单测。
fn check_current_node(cfg: &AppConfig, timeout_ms: u64) -> Result<u32, String> {
    let secret = cfg.api_secret.clone().unwrap_or_default();
    let url = format!(
        "http://127.0.0.1:{}/proxies/PROXY/delay?timeout={timeout_ms}&url=https%3A%2F%2Fwww.gstatic.com%2Fgenerate_204",
        crate::mihomo::API_PORT
    );
    let mut cmd = std::process::Command::new("/usr/bin/curl");
    cmd.args(["-sS", "--max-time", "8"]);
    if !secret.is_empty() {
        cmd.args(["-H", &format!("Authorization: Bearer {secret}")]);
    }
    cmd.arg(&url);
    let out = cmd.output().map_err(|e| format!("无法发起节点测试: {e}"))?;
    let text = String::from_utf8_lossy(&out.stdout);
    parse_delay_response(&text)
}

fn parse_delay_response(text: &str) -> Result<u32, String> {
    match serde_json::from_str::<serde_json::Value>(text.trim()) {
        Ok(v) => {
            if let Some(d) = v.get("delay").and_then(|d| d.as_u64()) {
                Ok(d as u32)
            } else {
                let msg = v
                    .get("message")
                    .and_then(|m| m.as_str())
                    .unwrap_or("节点无应答");
                Err(msg.chars().take(120).collect())
            }
        }
        Err(_) => {
            let short: String = text.trim().chars().take(120).collect();
            Err(if short.is_empty() {
                "节点无应答".to_string()
            } else {
                short
            })
        }
    }
}

/// 关闭分流：停内核 + 关闭所有代理/PAC 入口（不碰 DNS —— 正常 DNS 不需要动）。
pub fn stop() -> Result<(), String> {
    let m = MihomoManager::new();
    m.stop();
    let errs = system_proxy::disable_everything();
    if errs.is_empty() {
        Ok(())
    } else {
        Err(errs.join("；"))
    }
}

/// 恢复正常网络：停内核、关一切代理/PAC 入口、清脏地址；
/// 若 DNS 解析不通且是手工写死的 DNS，把它改回自动获取；最后真实探测能否上网。
/// 返回一句人话结论。
pub fn recover() -> String {
    let m = MihomoManager::new();
    m.stop();
    let mut notes: Vec<String> = Vec::new();
    let errs = system_proxy::disable_everything();
    if !errs.is_empty() {
        notes.push(format!("关闭代理设置未完全成功：{}", errs.join("；")));
    }

    // DNS：只在"确认解析失败"且是手工 DNS 时才改回自动；
    // 用户本来配置正常的手工 DNS 不会被碰。
    let mut dns = dns_guard::check();
    let mut dns_fixed: Vec<String> = Vec::new();
    if !dns.ok {
        // 只在"像是被手工钉死"的情况下改回自动：解析器全不应答或为空，且确实存在手工 DNS。
        // 若只是 Wi-Fi 没连上/路由器没网，不乱改用户的 DNS 设置。
        let dns_pinned = dns.looked_pinned || dns.servers.is_empty();
        if !dns.manual_services.is_empty() && dns_pinned {
            match dns_guard::repair_to_dhcp(None) {
                Ok((done, before)) => {
                    dns_fixed = done.clone();
                    let detail = before
                        .iter()
                        .map(|(svc, old)| {
                            format!(
                                "{}（原 {}）",
                                svc,
                                if old.is_empty() {
                                    "自动".to_string()
                                } else {
                                    old.join("/")
                                }
                            )
                        })
                        .collect::<Vec<_>>()
                        .join("、");
                    notes.push(format!("DNS 曾被手工写死且解析不通，已改回自动获取：{detail}"));
                    std::thread::sleep(std::time::Duration::from_millis(300));
                    dns = dns_guard::check();
                }
                Err(e) => notes.push(format!("DNS 修复失败：{e}")),
            }
        } else {
            notes.push(format!(
                "DNS 解析不通（{}），且不是手工钉死的 DNS（多为 Wi-Fi/路由器/网络问题）",
                dns.note
            ));
        }
    }

    // 最终判定：DNS 能解析 + 能连上外网 443。不看配置，看结果。
    let net_ok = dns.ok && dns_guard::connectivity_ok();
    let dns_part = if dns_fixed.is_empty() {
        String::new()
    } else {
        format!("（已修复 DNS：{}）", dns_fixed.join("、"))
    };
    if net_ok {
        if notes.is_empty() {
            format!("网络已恢复正常：代理已全部关闭、DNS 正常、外网可连通{dns_part}")
        } else {
            format!("网络已恢复正常{dns_part}；另有提示：{}", notes.join("；"))
        }
    } else {
        format!(
            "已关闭代理并尝试修复，但外网测试仍不通：{}。请检查 Wi-Fi/网线是否连接正常，或重启路由器后再点一次「恢复正常网络」。",
            if notes.is_empty() { dns.note } else { notes.join("；") }
        )
    }
}

/// 启动/登录自愈：如果发现"内核不在但系统入口还开着"（断电/强退残留）→ 恢复正常网络。
/// 返回一句话说明；无需处理返回 None。
pub fn recover_if_stale() -> Option<String> {
    let kernel_up = MihomoManager::new().status().running;
    let entry = system_proxy::entry_active();
    if !kernel_up && entry {
        return Some(recover());
    }
    None
}

/// 登录自愈（LaunchAgent `--selfheal`）：清理残留入口 + 修复被写死且不通的 DNS。
pub fn login_heal() -> String {
    let mut parts: Vec<String> = Vec::new();
    if let Some(msg) = recover_if_stale() {
        parts.push(msg);
    }
    // DNS 兜底：即使没有代理残留，手工 DNS 不通也会导致"开机没网"
    let dns = dns_guard::check();
    if !dns.ok
        && !dns.manual_services.is_empty()
        && (dns.looked_pinned || dns.servers.is_empty())
    {
        match dns_guard::repair_to_dhcp(None) {
            Ok((done, _)) => parts.push(format!(
                "检测到手工 DNS 解析不通，已改回自动获取：{}",
                done.join("、")
            )),
            Err(e) => parts.push(format!("修复 DNS 失败：{e}")),
        }
    }
    if parts.is_empty() {
        "系统网络正常，无需处理".to_string()
    } else {
        parts.join("；")
    }
}

/// 配置变化后热更新内核规则（只在内核正在运行时）。
pub fn reload_rules() -> Result<(), String> {
    let m = MihomoManager::new();
    if !m.status().running {
        return Ok(());
    }
    let cfg = config::load();
    m.reload_rules(&cfg, &effective_app_rules(&cfg))
}

pub fn status() -> CoreStatus {
    let cfg = config::load();
    let m = MihomoManager::new();
    let st = m.status();
    CoreStatus {
        running: st.running,
        proxy_port: m.port,
        nodes: cfg.nodes.len(),
        selected_node: cfg.selected_node.clone(),
        system_proxy: system_proxy::entry_active(),
    }
}

pub fn status_json() -> String {
    serde_json::to_string(&status()).unwrap_or_else(|e| format!("{{\"error\":\"{e}\"}}"))
}

// ── 规则生成（原 lib.rs 内容，GUI / dump_conf / MCP 只有这一份）──────────────

pub fn effective_app_rules(config: &AppConfig) -> Vec<(Vec<String>, String)> {
    effective_app_rules_with(config, None)
}

pub fn effective_app_rules_with(
    config: &AppConfig,
    cached: Option<&[crate::apps::AppEntry]>,
) -> Vec<(Vec<String>, String)> {
    let mut by_id = std::collections::HashMap::new();
    match cached {
        Some(list) if !list.is_empty() => {
            for a in list {
                by_id.insert(a.id.clone(), a.rule_paths.clone());
            }
        }
        _ => {
            for a in crate::apps::scan_macos_apps() {
                by_id.insert(a.id, a.rule_paths);
            }
        }
    }
    let valid_nodes: std::collections::HashSet<String> =
        config.nodes.iter().map(|n| n.name.clone()).collect();
    settings_to_app_rules(&config.apps, &by_id, &valid_nodes)
}

pub fn settings_to_app_rules(
    settings: &[crate::config::AppSetting],
    path_lookup: &std::collections::HashMap<String, Vec<String>>,
    valid_nodes: &std::collections::HashSet<String>,
) -> Vec<(Vec<String>, String)> {
    let mut out = Vec::new();
    for setting in settings {
        if !setting.confirmed {
            continue;
        }
        let paths = if let Some(bin) = setting.id.strip_prefix("bin-") {
            vec![bin.to_string()]
        } else {
            match path_lookup.get(&setting.id) {
                Some(p) => p.clone(),
                None => continue,
            }
        };
        let target = if setting.mode == "proxy" {
            match &setting.node {
                Some(n) if !n.trim().is_empty() && valid_nodes.contains(n.trim()) => {
                    format!("NODE-{}", crate::mihomo::sanitize_node_name(n.trim()))
                }
                _ => "PROXY".to_string(),
            }
        } else {
            "DIRECT".to_string()
        };
        out.push((paths, target));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn delay_response_success_and_errors() {
        assert_eq!(parse_delay_response(r#"{"delay":1039}"#), Ok(1039));
        let e = parse_delay_response(r#"{"message":"An error occurred"}"#).unwrap_err();
        assert!(e.contains("error"));
        assert!(parse_delay_response("").is_err());
        assert!(parse_delay_response("<html>oops</html>").is_err());
    }
}
