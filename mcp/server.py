#!/usr/bin/env python3
"""网络管理 MCP Server —— 让 AI 直接控制代理 App。

工具：
  status        查看代理状态
  start_proxy   启动代理
  stop_proxy    停止代理
  list_apps     列出扫描到的 App 与分流设置
  set_app_mode  设置某 App 的代理模式（proxy/direct）
  list_nodes    列出代理节点
  switch_node   切换当前节点
  check_network 测试国内外网站连通性
"""
import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import urllib.error

CONFIG_PATH = os.path.expanduser('~/Library/Application Support/magic-agent/config.json')

# ─────────────────────────────────────────────────────────────────────────────
# Server Instructions：给 LLM 的「整机用户手册」。
# MCP 协议 2025-06-18 引入的能力。客户端（WorkBuddy 等）会把这段文字注入系统提示词，
# 让智能体「一连上就天然知道」网络管理是干嘛的、什么时候该用、两条路怎么选，
# 而不需要用户额外解释。这是让智能体「根据自己抉择使用网络管理」的核心机制。
# 写作纪律（参考 MCP 官方博客 + agentpatterns 工具描述最佳实践）：
#   1) 讲「何时该用 / 何时不该用」，不只讲「能干嘛」；
#   2) 讲「两条路怎么选」（节点代理 7893 / 本机直连 7892），这是用户最在意的决策点；
#   3) 讲「与其他工具/软件的配合关系」；
#   4) 简洁、功能导向，不写营销话术。
# ─────────────────────────────────────────────────────────────────────────────
SERVER_INSTRUCTIONS = """你是「网络管理」这个本机代理软件的使用者。网络管理通过 MCP 工具暴露给你控制能力。请按下面的规则自己判断何时、如何使用它。

## 网络管理是什么
一个跑在本机（127.0.0.1）的代理网关，内核是 mihomo。它管理着一组代理节点（VLESS），并把本机网络流量分成两条「物理上分开的路」：
- 节点代理：http://127.0.0.1:7893 —— 流量从国外节点出去，用于访问被墙/国外网站（如 GitHub、Google、OpenAI、HuggingFace 等）。
- 本机直连：http://127.0.0.1:7892 —— 流量直接本机出去，用于访问国内网站（如百度、腾讯、阿里等）。

关键原则：网络管理**不替你自动判断**该走哪条路。决策权在你——你根据「要访问的目标是国内还是国外」自己拍板，然后把请求送进对应的端口。

## 什么时候用网络管理
- 你要下载/访问**国外**资源（GitHub 仓库、pip/npm 国外源、模型权重、国外 API、Google 等）→ 用 download_proxy 拿两条路地址，走节点代理端口 7893。
- 你要下载/访问**国内**资源 → 走本机直连端口 7892（或直接不用代理）。
- 你要排查「某个软件/域名到底走了代理还是直连」→ 用 list_connections 看实时连接、list_domain_rules 看分流规则。
- 你要切换节点、看节点延迟、测连通性 → 用 list_nodes / switch_node / test_node_delay / node_health / check_network。
- 你要实测「两条路到某个目标谁更快」→ 用 probe_route（返回两条路各自的延迟 + 下载速度对比 + 结论）。
- 你怀疑代理出问题了 → 先跑 doctor 一键自检。

## 什么时候不该用
- 访问本机回环服务（127.0.0.1、localhost）时，不要走代理端口。
- 访问 WorkBuddy 自己的中转站 / 模型接口时，不要套代理——这些是超长流式 JSON 请求，经过代理会损坏请求体。
- 纯本机文件操作、不涉及网络的活，跟网络管理无关。

## 两条路怎么选（核心决策）
1. 先调用 download_proxy（可选带 url 参数）拿到两条路地址和「建议」。
2. 拿不准、或这次下载很重要（大文件/模型/关键 API）→ 调 probe_route {"url":"目标地址"}，实测两条路到这个目标的真实延迟 + 下载吞吐，看数据拍板。别再凭「国内/国外」瞎猜：你的本机可能直连国外也通，也可能代理节点比直连还慢。
3. 建议/实测只是参考，最终由你判断：目标是国内 → 本机直连（7892）；目标是国外 → 节点代理（7893）。
4. 把下载/请求送进你选定的端口。送进去之后 mihomo 不会再二次判断，你选哪条就是哪条。

## 注意
- 默认是「正常上网」：系统代理关闭，用户电脑和没装这个软件一样。只有 start_proxy 才会开启分流；stop_proxy 关闭分流。
- 用户说「上不了网 / 网络坏了」时，第一件事是调用 restore_network：它会关掉所有代理、修复被写死且不通的 DNS，并真的探测能否上网，返回人话结论。不要自己去改系统设置。
- 改动会影响全局（切节点、改域名分流规则），操作前想清楚，改动后可以用 doctor 或 status 确认。"""


def _str_arg(args, key, default=''):
    """健壮地取字符串参数：兼容客户端传入非字符串（数字/None/dict 等）。
    直接 (args.get(k) or '').strip() 在遇到 int 时会 AttributeError。"""
    v = (args or {}).get(key, default)
    if v is None:
        return default
    return str(v).strip()


def _app_binary():
    """主程序可执行文件（与 App 同一个二进制，--cli 走同一套核心实现）。"""
    env = os.environ.get('MAGIC_AGENT_BIN')
    if env and os.path.isfile(env) and os.access(env, os.X_OK):
        return env
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [
        '/Applications/尊者网络管理.app/Contents/MacOS/magic-agent',
        '/Applications/尊者魔法代理.app/Contents/MacOS/magic-agent',
        '/Applications/魔法代理.app/Contents/MacOS/magic-agent',
        os.path.join(root, 'src-tauri', 'target', 'release', 'magic-agent'),
        os.path.join(root, 'src-tauri', 'target', 'debug', 'magic-agent'),
    ]
    for p in candidates:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return ''


def _run_bin(args, timeout=120):
    exe = _app_binary()
    if not exe:
        return None, '找不到主程序（尊者网络管理.app 未安装？）'
    try:
        p = subprocess.run([exe] + args, capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return None, str(e)
    out = (p.stdout or '').strip()
    try:
        return json.loads(out), ''
    except Exception:
        return None, out or (p.stderr or '').strip() or f'主程序返回码 {p.returncode}'


def _cli(*args, timeout=120):
    """调用核心命令行（一套核心；AI 与界面行为完全一致）。"""
    data, err = _run_bin(['--cli', *args], timeout=timeout)
    if data is None:
        return {'ok': False, 'error': err}
    return data


def _dns_check():
    data, err = _run_bin(['--dns-check'], timeout=30)
    if data is None:
        return {'ok': False, 'servers': [], 'manualServices': [], 'note': err}
    return data


def app_status():
    data, err = _run_bin(['--cli', 'status'], timeout=30)
    if data is None:
        return {'error': err}
    return data


def mihomo_running():
    st = app_status()
    return bool(st.get('running')) if 'error' not in st else False


API = 'http://127.0.0.1:19091'
# 本地 HTTP 桥接鉴权令牌。首次启动自动生成并持久化，避免任意网页通过
# localhost CSRF 直接调用代理控制工具。
HTTP_BRIDGE_TOKEN_PATH = os.path.expanduser('~/Library/Application Support/magic-agent/http-bridge.token')
HTTP_BRIDGE_TOKEN = ''


def load_http_bridge_token():
    """读取或生成 HTTP 桥接令牌（0600），返回当前令牌。"""
    global HTTP_BRIDGE_TOKEN
    try:
        with open(HTTP_BRIDGE_TOKEN_PATH) as f:
            token = f.read().strip()
    except OSError:
        token = ''
    if not token:
        import secrets
        token = secrets.token_hex(32)
        os.makedirs(os.path.dirname(HTTP_BRIDGE_TOKEN_PATH), exist_ok=True)
        with open(HTTP_BRIDGE_TOKEN_PATH, 'w') as f:
            f.write(token)
        os.chmod(HTTP_BRIDGE_TOKEN_PATH, 0o600)
    HTTP_BRIDGE_TOKEN = token
    return token

# 「两条路」端口（与 src-tauri/src/mihomo.rs 保持一致）：
#   7893 端口 → 无条件 PROXY；7892 端口 → 无条件 DIRECT。
# 决策权在智能体，mihomo 不做国内外自动分流。
PROXY_PORT = 7893
DIRECT_PORT = 7892

# 常见国内域名后缀（用于 download_proxy 的「建议」，仅建议不替智能体决定）。
# 用后缀匹配：host == d 或 host.endswith('.' + d) 都算国内。
CN_DOMAIN_SUFFIXES = (
    'baidu.com', 'qq.com', 'taobao.com', 'jd.com', '163.com', '126.com', 'weibo.com',
    'zhihu.com', 'bilibili.com', 'douyin.com', 'toutiao.com', 'aliyun.com', 'alibaba.com',
    'bytedance.com', 'meituan.com', 'dianping.com', 'ctrip.com', 'sina.com', 'sina.com.cn',
    'sohu.com', 'sogou.com', '360.cn', 'mi.com', 'huawei.com', 'oppo.com', 'vivo.com',
    'xiaomi.com', 'pinduoduo.com', 'cainiao.com', 'amap.com', 'autonavi.com', 'qcloud.com',
    'tencent.com', 'weixin.com', 'wechat.com', 'netease.com', 'douban.com', 'iqiyi.com',
    'youku.com', 'tudou.com', 'kuaishou.com', 'csdn.net', 'jianshu.com', 'juejin.cn',
    'gitee.com', 'oschina.net', 'cnblogs.com', 'ithome.com', '36kr.com', 'smzdm.com',
    'mgtv.com', 'suning.com', 'gome.com.cn', 'yhd.com', 'dangdang.com', 'vancl.com',
    'mogujie.com', 'meilishuo.com', 'vip.com', 'youzan.com', 'shopex.cn', 'baifendian.com',
    'tianya.cn', 'ifeng.com', 'people.com.cn', 'xinhuanet.com', 'cctv.com', 'cntv.cn',
    'chinanews.com', 'chinadaily.com.cn', 'gmw.cn', 'youth.cn', 'ce.cn', 'gov.cn',
    'edu.cn', 'mil.cn', 'org.cn', 'ac.cn', 'net.cn', 'com.cn',
)
# 关键防御：宿主环境（WorkBuddy/CI）会注入 HTTP_PROXY 等环境变量，
# 裸 urlopen 会把 127.0.0.1 的 mihomo API 请求转发给外部代理 → 502/误诊。
# 进程内清除代理变量 + 全部请求走无代理 opener，保证探测的是真实链路。
for _k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
    os.environ.pop(_k, None)
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
# 保命直连名单：这些目标永远走系统原生路由，绝不进 TUN/代理端口（与 Rust 侧一致）。
# 尤其 AI 助手访问的中转站——模型请求是超长流式 JSON，被应用层代理"拆-组"会损坏请求体。
# 保命直连哨兵（P2-9，v0.4.1）：203.0.113.74 属 RFC 5737 TEST-NET-3 文档保留段，
# 真实互联网不可路由。作用 = 保证第 0 层直连名单非空、规则可解析（与 Rust 侧
# PROTECTED_DIRECT_DOMAINS 一一对应，双引擎一致）。接入真实 AI 中转站时把真实
# 出口 IP 替换/追加在此；切勿清空最后一项。
PROTECTED_DIRECT_DOMAINS = ['203.0.113.74']


def api_get(path, timeout=5):
    try:
        req = urllib.request.Request(API + path)
        _add_auth(req)
        r = _OPENER.open(req, timeout=timeout)
        return json.loads(r.read().decode())
    except Exception as e:
        return {'error': str(e)}


def api_secret():
    """mihomo 控制 API 的鉴权 secret（与 Rust 侧共享，存 config.json apiSecret 字段）。
    首次调用时生成并持久化，防止本机任意进程/网页 CSRF 操控代理。"""
    import secrets as _secrets
    cfg = read_config()
    if 'error' in cfg:
        return ''
    s = cfg.get('apiSecret')
    if not s:
        s = _secrets.token_hex(16)
        cfg['apiSecret'] = s
        write_config(cfg)
    return s


def _add_auth(req):
    s = api_secret()
    if s:
        req.add_header('Authorization', 'Bearer ' + s)


def _snake_to_camel(s):
    """snake_case → camelCase，与 Rust config.rs 的 normalize_keys_to_camel 对齐。"""
    if '_' not in s:
        return s
    parts = s.split('_')
    return parts[0] + ''.join(p[:1].upper() + p[1:] for p in parts[1:])


def _normalize_keys(obj):
    """递归把 dict 的所有 snake_case 键规整为 camelCase。
    与 Rust 侧 load() 对齐：旧版 config 可能遗留 snake_case 键，
    不规整则 MCP 侧 cfg.get('apiSecret') 找不到、误生成新 secret，
    导致 config 同时出现 apiSecret/api_secret 两个键。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            nk = _snake_to_camel(k)
            # 若 camelCase 键已存在（混合配置），后出现的覆盖先出现的
            out[nk] = _normalize_keys(v)
        return out
    if isinstance(obj, list):
        return [_normalize_keys(i) for i in obj]
    return obj


def read_config():
    try:
        with open(CONFIG_PATH) as f:
            return _normalize_keys(json.load(f))
    except Exception as e:
        return {'error': str(e)}


def _config_write_lock(timeout=10):
    """跨进程配置写锁：与 Rust config.rs 的 ConfigWriteLock 用同一个 flock 文件。
    两边同时保存时串行化，避免「读-改-写」互相覆盖。"""
    lock_path = CONFIG_PATH + '.lock'
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    f = open(lock_path, 'a+')
    end = time.time() + timeout
    while True:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except (BlockingIOError, OSError):
            if time.time() > end:
                f.close()
                raise RuntimeError('配置文件正被其他程序写入（等待超时），请稍后重试')
            time.sleep(0.03)
    return f


def write_config(cfg, lock_timeout=10):
    lockf = _config_write_lock(lock_timeout)
    try:
        # 主线护栏（与 Rust config::save 同口径）：禁止把"有节点/服务器/订阅"的配置整份清成空。
        # 命中即先留快照再拒绝，避免智能体侧一次误写把用户节点抹掉。
        try:
            with open(CONFIG_PATH) as f:
                old = _normalize_keys(json.load(f))
            had = bool(old.get('nodes')) or bool(old.get('servers')) or bool(old.get('subscriptionUrl'))
            wiped = (not cfg.get('nodes')) and (not cfg.get('servers')) and (not cfg.get('subscriptionUrl'))
            if had and wiped:
                bak = f'{CONFIG_PATH}.bak.{int(time.time())}'
                shutil.copy2(CONFIG_PATH, bak)
                with open(f'{CONFIG_PATH}.audit.log', 'a') as f:
                    f.write(f'ts={int(time.time())} 拒绝清空写入(MCP) | 旧 nodes={len(old.get("nodes") or [])} '
                            f'subscription={bool(old.get("subscriptionUrl"))}\n')
                raise RuntimeError(f'拒绝清空写入：旧配置有节点/订阅，本次写入把它们全清空了；'
                                   f'旧配置已快照为 {bak}')
        except FileNotFoundError:
            pass

        # 原子写：临时文件+rename，防止与 Rust(App) 并发写时出现半截 JSON
        tmp = CONFIG_PATH + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            pass
    finally:
        try:
            fcntl.flock(lockf.fileno(), fcntl.LOCK_UN)
        finally:
            lockf.close()


def _yaml_quote(s):
    """把字符串安全嵌入 YAML 双引号，防止恶意订阅字段（含 " 或换行）注入配置行。"""
    return (s.replace('\\', '\\\\').replace('"', '\\"')
             .replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t'))


def _sanitize_rule_field(s):
    """净化规则字段（域名/IP），只保留合法字符；含非法字符返回与原值不同的结果，
    调用方据此丢弃恶意输入。域名/IP 本应只含 ASCII，非 ASCII 视为异常剔除是安全的。"""
    return ''.join(c for c in s if c.isalnum() or c in '.-_:*/#[]')


def _sanitize_node_name(s):
    """净化节点名（用于生成 NODE-<name> 组名及其规则引用）。

    与 Rust 侧 sanitize_node_name 语义一致：节点名用户可自定义（可含中文/空格），
    会同时出现在 proxy-group 的 name 与规则的 target 两处，必须用同一净化结果，
    否则组名与引用对不上、规则静默失效。

    只剔除会破坏规则结构的字符——逗号（字段分隔符）、换行/回车（行分隔符）及
    其他控制字符；其余可见字符（含 CJK、空格、字母数字、标点）一律保留。
    """
    return ''.join(c for c in s if c not in ',\r\n' and not (ord(c) < 0x20))


def _rule_reload_result(cfg, saved_message):
    """规则写入后的统一返回：保存成功但热更新失败必须明确暴露，不能假报 ok。"""
    if not mihomo_running():
        return {'ok': True, 'message': saved_message}
    r = _cli('reload')
    if r.get('ok'):
        return {'ok': True, 'message': saved_message}
    return {'ok': False, 'message': f'{saved_message}，但规则热更新失败：{r.get("error")}'}


def _is_private_or_reserved_ip(ip):
    """判断 IP 是否为回环/内网/链路本地/组播/保留等非公网地址（与 Rust 侧 is_private_or_reserved 对齐）。"""
    import ipaddress
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return (a.is_loopback or a.is_private or a.is_link_local or a.is_multicast
            or a.is_unspecified or a.is_reserved)


def validate_public_host_py(host):
    """校验订阅 URL 的 host 是否指向公网，返回 (ok, err_msg)。
    与 Rust 侧 validate_public_host 对齐：拦字面内网 IP + 域名解析到内网的情况，
    堵住「域名解析到内网」的 SSRF 绕过。"""
    import ipaddress
    from urllib.parse import urlparse
    h = (host or '').strip()
    if not h:
        return False, '订阅地址 host 为空'
    # 去端口/方括号：统一取 host 部分
    if h.startswith('['):
        end = h.find(']')
        host_only = h[1:end] if end > 0 else h
    elif h.count(':') > 1:
        host_only = h  # 裸 IPv6
    else:
        host_only = h.rsplit(':', 1)[0] if ':' in h and h.rsplit(':', 1)[1].isdigit() else h
    if not host_only:
        return False, '订阅地址 host 为空'
    # 字面 IP：直接判内网
    try:
        ip = ipaddress.ip_address(host_only)
        if _is_private_or_reserved_ip(ip):
            return False, f'订阅地址指向内网/保留地址 {ip}，已拦截'
        return True, ''
    except ValueError:
        pass
    # 域名：DNS 解析后校验，任一结果落内网即拦截
    try:
        import socket
        infos = socket.getaddrinfo(host_only, 443, type=socket.SOCK_STREAM)
        for info in infos:
            ip_str = info[4][0]
            ip = ipaddress.ip_address(ip_str)
            if _is_private_or_reserved_ip(ip):
                return False, f'订阅域名 {host_only} 解析到内网/保留地址 {ip_str}，已拦截'
    except Exception:
        # DNS 解析失败不阻断（可能离线/临时失败），由 curl 实际拉取时再报错
        pass
    return True, ''


def fetch_subscription_from_url(url):
    """拉取订阅并解析 VLESS 节点。"""
    import base64
    import re
    from urllib.parse import unquote, urlparse
    url = (url or '').strip()
    # 只允许 http/https，防止 curl 访问 file:// 等本地协议造成信息外泄
    if not (url.startswith('http://') or url.startswith('https://')):
        return {'error': '订阅地址必须是 http:// 或 https:// 链接'}
    # SSRF 防护（与 Rust 侧 fetch_subscription 对齐）：解析 host 并拒绝内网/回环/保留地址，
    # 防止恶意调用借本工具拉取内网内容（如 127.0.0.1 服务、192.168.x 设备、内网域名）。
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ''
        # hostname 可能带 userinfo 场景（urlparse 已剥离），这里 host 直接是纯 host
        ok, err = validate_public_host_py(host)
        if not ok:
            return {'error': err}
    except Exception as e:
        return {'error': f'订阅地址解析失败: {e}'}
    p = subprocess.run(['/usr/bin/curl', '-sL', '--max-time', '20',
                        '--noproxy', '*', '-A', 'Mozilla/5.0', url],
                       capture_output=True, text=True, timeout=30)
    if p.returncode != 0:
        return {'error': f'curl 拉取失败 rc={p.returncode}: {p.stderr[:100]}'}
    text = p.stdout
    if not any(x in text for x in ('vless://', 'vmess://', 'trojan://')):
        # 尝试 base64 解码
        try:
            decoded = base64.b64decode(text).decode('utf-8')
            if any(x in decoded for x in ('vless://', 'vmess://', 'trojan://')):
                text = decoded
        except Exception:
            pass
    nodes = []
    for line in text.splitlines():
        # 每行扫描任意协议前缀，取最早出现位置
        found = None
        for proto in ('vless://', 'vmess://', 'trojan://'):
            i = line.find(proto)
            if i >= 0 and (found is None or i < found[0]):
                found = (i, proto)
        if found is None:
            continue
        _idx, proto = found
        uri = line[_idx:].strip().split()[0]
        uri = uri.rstrip('\\"\'').rstrip(',')
        if proto == 'vmess://':
            node = parse_vmess_uri_py(uri[len('vmess://'):])
        elif proto == 'trojan://':
            node = parse_trojan_uri_py(uri[len('trojan://'):])
        else:
            node = parse_vless_uri_py(uri)
        if node:
            nodes.append(node)
    if not nodes:
        return {'error': '订阅中未解析到节点（支持 vless://、vmess://、trojan://）'}
    return nodes


def parse_vless_uri_py(uri):
    from urllib.parse import unquote, urlparse, parse_qs
    rest = uri[len('vless://'):]
    if '?' in rest:
        auth, after = rest.split('?', 1)
    else:
        auth, after = rest, ''
    if '#' in after:
        query, fragment = after.split('#', 1)
    else:
        query, fragment = after, ''
    if '@' not in auth:
        return None
    uuid, hostport = auth.rsplit('@', 1)
    if ':' not in hostport:
        return None
    host, port_str = hostport.rsplit(':', 1)
    try:
        port = int(port_str)
    except ValueError:
        return None
    params = {}
    for kv in query.split('&'):
        if '=' in kv:
            k, v = kv.split('=', 1)
            params[k] = unquote(v)
    return {
        'name': unquote(fragment) if fragment else host,
        'server': host,
        'port': port,
        'uuid': uuid,
        'flow': params.get('flow', ''),
        'network': params.get('type', 'tcp'),
        'tls': params.get('security', '') in ('reality', 'tls'),
        'udp': True,
        'fingerprint': params.get('fp', 'chrome'),
        'publicKey': params.get('pbk', ''),
        'shortId': params.get('sid', ''),
        'sni': params.get('sni', ''),
        'source': 'subscription',
        'region': '',
    }


def list_connections(limit=50):
    """实时连接快照：每条流的主机/命中规则/出口节点/流量。智能体看清流量的主入口。"""
    req = urllib.request.Request(API + '/connections')
    _add_auth(req)
    data = json.loads(_OPENER.open(req, timeout=8).read())
    conns = data.get('connections') or []
    out = []
    for c in conns:
        md = c.get('metadata', {})
        host = md.get('host') or md.get('destinationIP', '?')
        chains = c.get('chains') or []
        proc = (md.get('processPath') or '').split('/')[-1]
        out.append({
            'host': f"{host}:{md.get('destinationPort', '')}",
            'rule': f"{c.get('rule')}({c.get('rulePayload') or ''})",
            'node': chains[0] if chains else '?',
            'proc': proc,
            'up': c.get('upload', 0),
            'down': c.get('download', 0),
        })
    out.sort(key=lambda x: -x['down'])
    return {'total': len(conns), 'top': out[:limit]}


def node_health():
    """全部节点健康探测 + fallback 组当前状态"""
    cfg = read_config()
    if not mihomo_running():
        return {'error': '代理未运行'}
    results = {'nodes': [], 'fallback_group': None}
    for n in cfg.get('nodes', []):
        name = n['name']
        q = urllib.parse.quote(name, safe='')
        u = f'{API}/proxies/{q}/delay?timeout=5000&url=' + \
            urllib.parse.quote('https://www.gstatic.com/generate_204', safe='')
        req = urllib.request.Request(u)
        _add_auth(req)
        try:
            r = json.loads(_OPENER.open(req, timeout=10).read())
            results['nodes'].append({'node': name, 'ok': True, 'delay_ms': r.get('delay')})
        except Exception as e:
            results['nodes'].append({'node': name, 'ok': False, 'err': str(e)[:80]})
    try:
        req = urllib.request.Request(API + '/proxies/PROXY')
        _add_auth(req)
        g = json.loads(_OPENER.open(req, timeout=8).read())
        results['fallback_group'] = {'type': g.get('type'), 'using': g.get('now'), 'members': g.get('all')}
    except Exception as e:
        results['fallback_group'] = {'err': str(e)[:80]}
    return results


def download_proxy(args):
    """智能体下载前先看「两条路」并自己拍板，mihomo 不替它自动分流。

    返回两条物理上分开的入口（HTTP 代理地址）：
      - 节点代理：http://127.0.0.1:7893 —— 无条件走节点（PROXY）
      - 本机直连：http://127.0.0.1:7892 —— 进来的流量全部本机直连
    调用方（智能体）根据自己这次下载的目标自己决定走哪条，然后自行把请求
    送进对应端口。两条路是「死锁」的：进去后不再被 mihomo 二次判断国内外。

    可选参数 url：若给出，会返回该域名的「建议」（仅建议，不替智能体决定）：
      - 国内域名/IP → 建议直连（direct）
      - 其余 → 建议代理（proxy）
    """
    running = mihomo_running()
    if not running:
        return {'running': False, 'error': '代理未运行，两条路都不可用。请先 start_proxy'}
    resp = {
        'running': True,
        'proxy': f'http://127.0.0.1:{PROXY_PORT}',      # 节点代理：进来的流量全部走节点
        'direct': f'http://127.0.0.1:{DIRECT_PORT}',    # 本机直连：进来的流量全部本机直连
        'note': '两条路物理分开、死锁分流：proxy 端口进来的流量全部走节点，direct 端口进来的流量全部本机直连，'
                'mihomo 不做国内外自动判断。请自行决定本次下载走哪条。',
    }
    url = _str_arg(args, 'url')
    if url:
        # 仅给出「建议」，决策权仍在智能体
        try:
            host = urllib.parse.urlsplit(url).hostname or url
        except Exception:
            host = url
        suggestion = 'proxy'  # 默认建议走代理（保守：非国内域名的默认）
        if host:
            # 纯 IP 走 GEOIP 判断；域名走 GEOSITE 判断
            is_cn = False
            try:
                if host.replace('.', '').isdigit() or ':' in host:
                    # IP：查 mihomo GEOIP（CN）
                    req = urllib.request.Request(API + '/configs/geoip')
                    _add_auth(req)
                    # 简化：直接用内置判断——国内保留段粗略识别
                    import ipaddress
                    ip = ipaddress.ip_address(host)
                    is_cn = (ip.is_private or ip.is_loopback or ip.is_link_local
                             or _is_cn_ip(str(ip)))
                else:
                    # 域名：常见国内后缀 + 明确国内域名白名单（粗略，仅建议）
                    is_cn = host.endswith(('.cn', '.中国', '.公司', '.网络')) or \
                        any(host == d or host.endswith('.' + d) for d in CN_DOMAIN_SUFFIXES)
            except Exception:
                is_cn = False
            suggestion = 'direct' if is_cn else 'proxy'
        resp['suggestion'] = suggestion
        resp['suggestion_note'] = '仅建议，不替智能体决定：国内域名/IP 建议直连(direct)，其余建议代理(proxy)。'
    return resp


def _is_cn_ip(ip_str):
    """粗略判断 IP 是否为中国大陆段（仅用于 download_proxy 的「建议」，非权威）。"""
    import ipaddress
    ip = ipaddress.ip_address(ip_str)
    cn_ranges = [
        '1.0.1.0/24', '1.0.2.0/23', '1.0.8.0/21', '1.0.32.0/19', '1.1.0.0/24',
        '1.1.2.0/23', '1.1.4.0/22', '1.1.8.0/21', '1.1.16.0/20', '1.1.32.0/19',
        '14.0.0.0/22', '14.104.0.0/13', '27.8.0.0/13', '27.16.0.0/12', '27.36.0.0/14',
        '36.0.0.0/22', '36.4.0.0/14', '36.16.0.0/12', '36.32.0.0/14', '36.36.0.0/16',
        '36.37.0.0/19', '36.40.0.0/13', '36.48.0.0/15', '36.51.0.0/16', '36.56.0.0/13',
        '36.96.0.0/11', '36.128.0.0/10', '39.0.0.0/24', '39.64.0.0/11', '39.128.0.0/10',
        '42.0.0.0/22', '42.4.0.0/14', '42.48.0.0/13', '42.56.0.0/14', '42.62.0.0/17',
        '42.80.0.0/15', '42.83.0.0/17', '42.99.0.0/16', '42.100.0.0/14', '42.120.0.0/15',
        '42.122.0.0/16', '42.123.0.0/19', '42.128.0.0/12', '42.156.0.0/17', '42.160.0.0/12',
        '42.176.0.0/13', '42.184.0.0/15', '42.192.0.0/13', '42.200.0.0/12', '42.224.0.0/12',
        '49.4.0.0/14', '49.64.0.0/11', '49.112.0.0/13', '49.120.0.0/14', '49.128.0.0/24',
        '49.140.0.0/15', '49.152.0.0/14', '49.208.0.0/15', '49.220.0.0/14', '49.232.0.0/14',
        '49.239.0.0/18', '49.246.0.0/15', '54.222.0.0/15', '58.14.0.0/15', '58.16.0.0/13',
        '58.24.0.0/15', '58.30.0.0/15', '58.32.0.0/11', '58.64.0.0/13', '58.72.0.0/15',
        '58.100.0.0/15', '58.116.0.0/14', '58.128.0.0/13', '58.144.0.0/16', '58.208.0.0/12',
        '59.32.0.0/11', '59.64.0.0/12', '59.80.0.0/14', '59.107.0.0/16', '59.108.0.0/14',
        '59.151.0.0/17', '59.172.0.0/14', '59.191.0.0/17', '59.192.0.0/10', '60.0.0.0/11',
        '60.55.0.0/16', '60.63.0.0/16', '60.160.0.0/11', '60.194.0.0/15', '60.200.0.0/13',
        '60.208.0.0/12', '61.4.0.0/14', '61.48.0.0/13', '61.128.0.0/10', '61.232.0.0/14',
        '61.236.0.0/15', '61.240.0.0/14', '101.0.0.0/22', '101.16.0.0/12', '101.32.0.0/12',
        '101.48.0.0/15', '101.64.0.0/13', '101.72.0.0/14', '101.80.0.0/12', '101.96.0.0/11',
        '101.128.0.0/13', '101.224.0.0/13', '101.232.0.0/14', '101.236.0.0/14', '101.240.0.0/13',
        '103.1.0.0/22', '103.4.0.0/14', '103.8.0.0/13', '103.16.0.0/12', '103.32.0.0/14',
        '103.36.0.0/16', '103.40.0.0/13', '103.48.0.0/14', '103.52.0.0/14', '103.56.0.0/13',
        '103.96.0.0/11', '103.128.0.0/13', '103.192.0.0/14', '103.196.0.0/15', '103.224.0.0/14',
        '103.228.0.0/14', '103.232.0.0/13', '103.240.0.0/13', '103.248.0.0/14', '106.0.0.0/24',
        '106.0.2.0/23', '106.0.4.0/22', '106.0.8.0/21', '106.0.16.0/20', '106.0.64.0/18',
        '106.2.0.0/15', '106.4.0.0/14', '106.8.0.0/15', '106.11.0.0/16', '106.12.0.0/14',
        '106.16.0.0/12', '106.32.0.0/12', '106.48.0.0/15', '106.50.0.0/16', '106.52.0.0/14',
        '106.56.0.0/13', '106.74.0.0/15', '106.80.0.0/12', '106.108.0.0/14', '106.112.0.0/12',
        '106.224.0.0/12', '110.6.0.0/15', '110.16.0.0/14', '110.40.0.0/14', '110.48.0.0/16',
        '110.51.0.0/16', '110.52.0.0/15', '110.56.0.0/13', '110.64.0.0/15', '110.72.0.0/15',
        '110.75.0.0/16', '110.76.0.0/18', '110.80.0.0/13', '110.88.0.0/14', '110.96.0.0/11',
        '110.152.0.0/14', '110.156.0.0/15', '110.176.0.0/12', '110.192.0.0/11', '110.240.0.0/12',
        '111.0.0.0/10', '111.64.0.0/11', '111.96.0.0/14', '111.112.0.0/14', '111.116.0.0/15',
        '111.118.0.0/16', '111.119.0.0/19', '111.120.0.0/14', '111.124.0.0/16', '111.126.0.0/15',
        '111.128.0.0/11', '111.160.0.0/13', '111.170.0.0/16', '111.172.0.0/14', '111.176.0.0/13',
        '111.184.0.0/13', '111.192.0.0/12', '111.208.0.0/13', '111.224.0.0/13', '112.0.0.0/10',
        '112.64.0.0/14', '112.80.0.0/12', '112.96.0.0/13', '112.109.0.0/16', '112.111.0.0/16',
        '112.112.0.0/14', '112.116.0.0/15', '112.122.0.0/15', '112.124.0.0/14', '112.128.0.0/14',
        '112.132.0.0/16', '112.137.0.0/15', '112.192.0.0/14', '112.224.0.0/11', '113.0.0.0/13',
        '113.8.0.0/15', '113.11.0.0/16', '113.12.0.0/14', '113.16.0.0/15', '113.18.0.0/16',
        '113.24.0.0/14', '113.31.0.0/16', '113.44.0.0/14', '113.48.0.0/14', '113.52.0.0/15',
        '113.54.0.0/15', '113.56.0.0/15', '113.58.0.0/16', '113.59.0.0/17', '113.62.0.0/15',
        '113.64.0.0/10', '113.128.0.0/15', '113.130.0.0/16', '113.132.0.0/14', '113.136.0.0/13',
        '113.194.0.0/15', '113.200.0.0/15', '113.202.0.0/16', '113.204.0.0/14', '113.208.0.0/14',
        '113.212.0.0/18', '113.224.0.0/12', '114.28.0.0/16', '114.54.0.0/15', '114.60.0.0/14',
        '114.64.0.0/14', '114.68.0.0/16', '114.79.0.0/16', '114.80.0.0/12', '114.96.0.0/13',
        '114.104.0.0/14', '114.110.0.0/16', '114.112.0.0/14', '114.116.0.0/15', '114.118.0.0/16',
        '114.119.0.0/17', '114.119.192.0/18', '114.132.0.0/16', '114.135.0.0/16', '114.138.0.0/15',
        '114.215.0.0/16', '114.216.0.0/13', '114.224.0.0/11', '115.24.0.0/14', '115.28.0.0/15',
        '115.31.0.0/16', '115.32.0.0/14', '115.44.0.0/14', '115.48.0.0/12', '115.84.0.0/18',
        '115.100.0.0/14', '115.104.0.0/14', '115.120.0.0/14', '115.124.0.0/15', '115.148.0.0/14',
        '115.152.0.0/13', '115.168.0.0/13', '115.180.0.0/14', '115.192.0.0/11', '115.224.0.0/11',
        '116.0.0.0/12', '116.16.0.0/12', '116.32.0.0/14', '116.50.0.0/20', '116.52.0.0/14',
        '116.56.0.0/15', '116.58.0.0/16', '116.62.0.0/15', '116.66.0.0/17', '116.68.0.0/15',
        '116.76.0.0/14', '116.85.0.0/16', '116.89.0.0/17', '116.90.0.0/15', '116.95.0.0/16',
        '116.96.0.0/12', '116.112.0.0/14', '116.116.0.0/15', '116.128.0.0/10', '116.192.0.0/16',
        '116.193.0.0/16', '116.194.0.0/15', '116.196.0.0/12', '116.212.0.0/14', '116.216.0.0/14',
        '116.224.0.0/12', '116.242.0.0/15', '116.244.0.0/14', '116.248.0.0/15', '116.251.0.0/17',
        '116.252.0.0/15', '116.254.0.0/16', '117.8.0.0/13', '117.21.0.0/16', '117.22.0.0/15',
        '117.24.0.0/13', '117.32.0.0/13', '117.40.0.0/14', '117.44.0.0/15', '117.48.0.0/14',
        '117.53.0.0/17', '117.57.0.0/16', '117.58.0.0/17', '117.59.0.0/16', '117.60.0.0/14',
        '117.64.0.0/13', '117.72.0.0/15', '117.74.0.0/16', '117.79.0.0/16', '117.80.0.0/12',
        '117.96.0.0/14', '117.100.0.0/15', '117.103.0.0/16', '117.106.0.0/15', '117.112.0.0/13',
        '117.120.0.0/14', '117.124.0.0/14', '117.128.0.0/10', '118.24.0.0/13', '118.64.0.0/15',
        '118.66.0.0/16', '118.72.0.0/14', '118.80.0.0/15', '118.84.0.0/15', '118.88.0.0/13',
        '118.96.0.0/14', '118.100.0.0/15', '118.102.0.0/16', '118.112.0.0/13', '118.120.0.0/14',
        '118.124.0.0/15', '118.126.0.0/16', '118.127.0.0/19', '118.132.0.0/14', '118.144.0.0/14',
        '118.178.0.0/16', '118.180.0.0/14', '118.184.0.0/13', '118.192.0.0/13', '118.202.0.0/15',
        '118.204.0.0/14', '118.212.0.0/16', '118.213.0.0/16', '118.224.0.0/14', '118.228.0.0/15',
        '118.230.0.0/16', '118.239.0.0/16', '119.0.0.0/15', '119.2.0.0/19', '119.4.0.0/14',
        '119.8.0.0/15', '119.10.0.0/17', '119.15.0.0/16', '119.18.0.0/16', '119.28.0.0/15',
        '119.30.0.0/16', '119.32.0.0/14', '119.36.0.0/16', '119.38.0.0/16', '119.40.0.0/18',
        '119.44.0.0/15', '119.48.0.0/13', '119.57.0.0/16', '119.60.0.0/15', '119.62.0.0/16',
        '119.63.0.0/17', '119.80.0.0/15', '119.82.0.0/16', '119.84.0.0/14', '119.88.0.0/14',
        '119.96.0.0/13', '119.108.0.0/15', '119.112.0.0/12', '119.128.0.0/12', '119.144.0.0/14',
        '119.148.0.0/16', '119.151.0.0/16', '119.160.0.0/16', '119.161.0.0/19', '119.162.0.0/15',
        '119.164.0.0/14', '119.176.0.0/12', '119.232.0.0/15', '119.235.0.0/16', '119.248.0.0/14',
        '120.0.0.0/12', '120.24.0.0/14', '120.30.0.0/15', '120.32.0.0/12', '120.48.0.0/15',
        '120.52.0.0/14', '120.64.0.0/13', '120.72.0.0/15', '120.76.0.0/14', '120.80.0.0/13',
        '120.88.0.0/14', '120.92.0.0/16', '120.94.0.0/15', '120.128.0.0/13', '120.136.0.0/16',
        '120.137.0.0/17', '120.192.0.0/10', '121.0.0.0/16', '121.4.0.0/15', '121.8.0.0/13',
        '121.16.0.0/12', '121.32.0.0/14', '121.36.0.0/16', '121.37.0.0/16', '121.38.0.0/15',
        '121.40.0.0/14', '121.46.0.0/16', '121.48.0.0/15', '121.50.0.0/16', '121.51.0.0/16',
        '121.52.0.0/14', '121.56.0.0/14', '121.60.0.0/14', '121.68.0.0/14', '121.76.0.0/15',
        '121.79.0.0/16', '121.89.0.0/16', '121.100.0.0/16', '121.101.0.0/16', '121.192.0.0/13',
        '121.201.0.0/16', '121.204.0.0/14', '121.224.0.0/12', '121.248.0.0/14', '122.0.0.0/21',
        '122.4.0.0/14', '122.8.0.0/13', '122.48.0.0/15', '122.51.0.0/16', '122.64.0.0/11',
        '122.96.0.0/15', '122.102.0.0/20', '122.112.0.0/14', '122.119.0.0/16', '122.128.0.0/14',
        '122.136.0.0/13', '122.144.0.0/14', '122.152.0.0/14', '122.156.0.0/15', '122.188.0.0/14',
        '122.192.0.0/14', '122.200.0.0/13', '122.208.0.0/12', '122.224.0.0/12', '122.240.0.0/13',
        '122.248.0.0/14', '123.0.0.0/15', '123.4.0.0/14', '123.8.0.0/13', '123.49.0.0/16',
        '123.50.0.0/16', '123.52.0.0/14', '123.56.0.0/15', '123.58.0.0/16', '123.59.0.0/16',
        '123.60.0.0/15', '123.62.0.0/16', '123.64.0.0/11', '123.96.0.0/15', '123.98.0.0/17',
        '123.100.0.0/19', '123.101.0.0/16', '123.103.0.0/17', '123.108.0.0/15', '123.112.0.0/12',
        '123.128.0.0/13', '123.136.0.0/14', '123.160.0.0/12', '123.176.0.0/12', '123.196.0.0/15',
        '123.206.0.0/15', '123.232.0.0/14', '123.242.0.0/17', '123.244.0.0/14', '123.249.0.0/16',
        '124.42.0.0/16', '124.64.0.0/15', '124.66.0.0/16', '124.67.0.0/16', '124.68.0.0/14',
        '124.72.0.0/13', '124.88.0.0/13', '124.108.0.0/16', '124.112.0.0/13', '124.126.0.0/15',
        '124.128.0.0/13', '124.147.0.0/16', '124.151.0.0/16', '124.152.0.0/15', '124.160.0.0/13',
        '124.172.0.0/14', '124.192.0.0/15', '124.196.0.0/16', '124.200.0.0/13', '124.220.0.0/14',
        '124.224.0.0/12', '124.240.0.0/13', '124.248.0.0/15', '125.31.0.0/16', '125.32.0.0/12',
        '125.58.0.0/14', '125.62.0.0/15', '125.64.0.0/11', '125.96.0.0/13', '125.104.0.0/15',
        '125.112.0.0/12', '125.169.0.0/16', '125.171.0.0/16', '125.208.0.0/18', '125.216.0.0/13',
        '130.41.0.0/16', '139.9.0.0/16', '139.159.0.0/16', '139.217.0.0/16', '140.143.0.0/16',
        '144.0.0.0/16', '144.7.0.0/16', '144.12.0.0/16', '144.48.0.0/16', '144.52.0.0/16',
        '144.123.0.0/16', '144.255.0.0/16', '150.109.0.0/16', '150.129.0.0/16', '150.138.0.0/15',
        '150.158.0.0/16', '150.222.0.0/16', '150.223.0.0/16', '150.242.0.0/16', '150.248.0.0/16',
        '152.136.0.0/16', '153.0.0.0/16', '153.3.0.0/16', '153.34.0.0/15', '153.36.0.0/15',
        '153.99.0.0/16', '153.101.0.0/16', '153.118.0.0/15', '157.0.0.0/16', '157.61.0.0/16',
        '157.122.0.0/16', '157.148.0.0/16', '157.156.0.0/16', '157.255.0.0/16', '159.75.0.0/16',
        '159.226.0.0/16', '160.19.0.0/16', '160.20.0.0/16', '160.202.0.0/16', '160.238.0.0/16',
        '161.120.0.0/16', '161.189.0.0/16', '161.207.0.0/16', '162.14.0.0/16', '162.105.0.0/16',
        '163.0.0.0/16', '163.125.0.0/16', '163.142.0.0/16', '163.177.0.0/16', '163.179.0.0/16',
        '163.204.0.0/16', '166.111.0.0/16', '167.139.0.0/16', '168.160.0.0/16', '171.8.0.0/13',
        '171.34.0.0/15', '171.36.0.0/14', '171.40.0.0/13', '171.80.0.0/12', '171.104.0.0/13',
        '171.112.0.0/12', '171.208.0.0/12', '175.0.0.0/12', '175.16.0.0/13', '175.24.0.0/14',
        '175.30.0.0/15', '175.42.0.0/15', '175.44.0.0/16', '175.46.0.0/15', '175.48.0.0/12',
        '175.64.0.0/11', '175.102.0.0/16', '175.106.0.0/16', '175.146.0.0/15', '175.148.0.0/16',
        '175.152.0.0/14', '175.158.0.0/16', '175.160.0.0/13', '175.178.0.0/16', '175.184.0.0/16',
        '175.185.0.0/16', '175.186.0.0/16', '175.188.0.0/16', '180.76.0.0/15', '180.84.0.0/15',
        '180.86.0.0/16', '180.88.0.0/14', '180.94.0.0/15', '180.96.0.0/11', '180.129.0.0/16',
        '180.130.0.0/16', '180.136.0.0/14', '180.148.0.0/16', '180.149.0.0/16', '180.150.0.0/16',
        '180.152.0.0/13', '180.160.0.0/13', '180.178.0.0/15', '180.184.0.0/14', '180.188.0.0/17',
        '180.192.0.0/12', '180.208.0.0/14', '180.212.0.0/14', '180.224.0.0/13', '180.233.0.0/16',
        '180.235.0.0/16', '180.240.0.0/13', '180.248.0.0/15', '182.16.0.0/16', '182.18.0.0/16',
        '182.32.0.0/12', '182.48.0.0/14', '182.54.0.0/16', '182.61.0.0/16', '182.80.0.0/13',
        '182.88.0.0/14', '182.92.0.0/16', '182.96.0.0/11', '182.128.0.0/12', '182.144.0.0/13',
        '182.157.0.0/16', '182.160.0.0/13', '182.200.0.0/13', '182.236.0.0/15', '182.238.0.0/16',
        '182.239.0.0/19', '182.240.0.0/13', '182.254.0.0/16', '183.0.0.0/10', '183.64.0.0/13',
        '183.78.0.0/16', '183.81.0.0/16', '183.84.0.0/15', '183.91.0.0/19', '183.92.0.0/14',
        '183.128.0.0/11', '183.160.0.0/13', '183.168.0.0/15', '183.170.0.0/16', '183.172.0.0/14',
        '183.182.0.0/19', '183.184.0.0/13', '183.192.0.0/10', '202.0.0.0/16', '202.4.0.0/14',
        '202.8.0.0/15', '202.12.0.0/16', '202.14.0.0/16', '202.20.0.0/16', '202.38.0.0/16',
        '202.43.0.0/16', '202.45.0.0/16', '202.46.0.0/16', '202.47.0.0/16', '202.57.0.0/16',
        '202.60.0.0/16', '202.62.0.0/16', '202.63.0.0/16', '202.75.0.0/16', '202.76.0.0/16',
        '202.79.0.0/16', '202.84.0.0/16', '202.85.0.0/16', '202.86.0.0/16', '202.87.0.0/16',
        '202.90.0.0/16', '202.91.0.0/16', '202.96.0.0/12', '202.112.0.0/13', '202.120.0.0/15',
        '202.127.0.0/16', '202.130.0.0/16', '202.141.0.0/16', '202.142.0.0/16', '202.143.0.0/16',
        '202.152.0.0/16', '202.158.0.0/16', '202.160.0.0/16', '202.165.0.0/16', '202.170.0.0/16',
        '202.181.0.0/16', '202.182.0.0/16', '202.189.0.0/16', '202.192.0.0/12', '203.80.0.0/16',
        '203.86.0.0/16', '203.90.0.0/16', '203.91.0.0/16', '203.93.0.0/16', '203.94.0.0/16',
        '203.95.0.0/16', '203.100.0.0/16', '203.104.0.0/16', '203.105.0.0/16', '203.107.0.0/16',
        '203.110.0.0/16', '203.112.0.0/16', '203.114.0.0/16', '203.118.0.0/16', '203.119.0.0/16',
        '203.130.0.0/16', '203.132.0.0/16', '203.134.0.0/16', '203.135.0.0/16', '203.142.0.0/16',
        '203.148.0.0/16', '203.149.0.0/16', '203.160.0.0/16', '203.164.0.0/16', '203.175.0.0/16',
        '203.184.0.0/16', '203.187.0.0/16', '203.189.0.0/16', '203.191.0.0/16', '203.192.0.0/16',
        '203.195.0.0/16', '203.207.0.0/16', '203.208.0.0/16', '203.212.0.0/16', '203.217.0.0/16',
        '203.223.0.0/16', '210.5.0.0/16', '210.12.0.0/15', '210.14.0.0/15', '210.16.0.0/14',
        '210.21.0.0/16', '210.22.0.0/16', '210.32.0.0/12', '210.51.0.0/16', '210.52.0.0/15',
        '210.56.0.0/16', '210.72.0.0/14', '210.76.0.0/15', '210.78.0.0/16', '210.79.0.0/16',
        '210.82.0.0/16', '210.87.0.0/16', '210.192.0.0/14', '211.64.0.0/13', '211.80.0.0/12',
        '211.96.0.0/13', '211.136.0.0/13', '211.144.0.0/12', '211.160.0.0/13', '211.224.0.0/13',
        '218.0.0.0/11', '218.56.0.0/13', '218.64.0.0/11', '218.96.0.0/14', '218.100.0.0/16',
        '218.104.0.0/13', '218.185.0.0/16', '218.192.0.0/12', '218.240.0.0/13', '218.249.0.0/16',
        '219.72.0.0/16', '219.82.0.0/16', '219.128.0.0/11', '219.216.0.0/13', '219.232.0.0/15',
        '219.234.0.0/15', '219.236.0.0/15', '219.238.0.0/15', '220.101.0.0/16', '220.112.0.0/14',
        '220.152.0.0/14', '220.160.0.0/11', '220.192.0.0/12', '220.231.0.0/18', '220.232.0.0/15',
        '220.234.0.0/16', '220.242.0.0/16', '220.247.0.0/16', '220.248.0.0/14', '220.252.0.0/16',
        '221.0.0.0/13', '221.8.0.0/14', '221.12.0.0/17', '221.13.0.0/16', '221.14.0.0/15',
        '221.122.0.0/15', '221.128.0.0/15', '221.130.0.0/16', '221.131.0.0/16', '221.133.0.0/16',
        '221.136.0.0/15', '221.172.0.0/14', '221.176.0.0/13', '221.192.0.0/14', '221.196.0.0/15',
        '221.198.0.0/16', '221.199.0.0/16', '221.200.0.0/14', '221.203.0.0/16', '221.204.0.0/15',
        '221.206.0.0/16', '221.207.0.0/16', '221.208.0.0/12', '221.224.0.0/12', '222.16.0.0/12',
        '222.32.0.0/11', '222.64.0.0/11', '222.126.0.0/16', '222.128.0.0/12', '222.160.0.0/14',
        '222.168.0.0/13', '222.176.0.0/12', '222.192.0.0/11', '222.240.0.0/13', '222.248.0.0/15',
        '223.0.0.0/12', '223.20.0.0/15', '223.27.0.0/16', '223.64.0.0/10', '223.128.0.0/15',
        '223.144.0.0/12', '223.160.0.0/14', '223.166.0.0/16', '223.192.0.0/15', '223.198.0.0/16',
        '223.201.0.0/16', '223.202.0.0/16', '223.208.0.0/13', '223.220.0.0/15', '223.223.0.0/16',
        '223.240.0.0/13', '223.248.0.0/14', '223.252.0.0/16',
    ]
    return any(ip in net for net in (ipaddress.ip_network(r) for r in cn_ranges))


def _http_get_via(proxy_port, url, timeout=12, read_bytes=256 * 1024):
    """通过指定端口（7892 直连 / 7893 代理）访问 url，实测延迟与下载吞吐。

    返回 dict：{ok, status, latency_ms, tcp_ms, first_byte_ms, read_ms, bytes,
               speed_mbps, error}。
    - latency_ms：从发起到收到首字节的墙钟时间（含 TCP + TLS + 首包）
    - speed_mbps：读 read_bytes 字节的实测吞吐（单位兆比特/秒）
    """
    t0 = time.time()
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({'http': f'http://127.0.0.1:{proxy_port}',
                                         'https': f'http://127.0.0.1:{proxy_port}'}))
        req = urllib.request.Request(url, headers={'User-Agent': 'magic-agent/0.1'})
        # 用 read() 到指定字节数测吞吐，读完即断开（不整文件拉）
        resp = opener.open(req, timeout=timeout)
        status = getattr(resp, 'status', None)
        first_byte_ms = int((time.time() - t0) * 1000)
        chunk = resp.read(read_bytes)
        read_ms = max(1, (time.time() - t0) * 1000 - first_byte_ms)
        n = len(chunk)
        # 吞吐 = 字节 / 读取耗时，转 Mbps（×8/1e6，再 ×1000ms/s）
        speed_mbps = round(n * 8 / 1e6 / (read_ms / 1000.0), 2) if read_ms > 0 else 0.0
        return {'ok': True, 'status': status, 'latency_ms': first_byte_ms,
                'read_ms': int(read_ms), 'bytes': n, 'speed_mbps': speed_mbps}
    except Exception as e:
        # 友好化常见网络错误：原始 urllib/ssl 堆栈（如 "UNEXPECTED_EOF_WHILE_READING"）
        # 对调用者没有行动价值，翻译成结论性描述。
        raw = str(e)
        if 'UNEXPECTED_EOF' in raw or 'EOF occurred' in raw:
            msg = 'TLS 连接被中断（目标被墙/链路重置）'
        elif 'timed out' in raw or 'timeout' in raw.lower():
            msg = '连接超时'
        elif 'Connection refused' in raw:
            msg = '连接被拒绝（本机代理端口未监听？）'
        elif 'Name or service not known' in raw or 'nodename nor servname' in raw:
            msg = 'DNS 解析失败'
        else:
            msg = raw[:120]
        return {'ok': False, 'latency_ms': int((time.time() - t0) * 1000), 'error': msg}


def probe_route(args):
    """【拿不准走哪条路时先调这个】实测「本机直连(7892) vs 节点代理(7893)」
    到同一个目标 url 的真实延迟 + 下载吞吐，返回对比数据 + 一个明确结论。

    这是让两条路「变聪明」的核心：不再凭「国内/国外」规则猜，而是实测路况。
    - 目标国外站时：可能直连也通（你的本机本来就能上外网），但走代理更稳/更快；
    - 目标国内站时：直连几乎必然更快，走代理是绕远路。
    探完你就知道这次下载/访问该走代理还是直连，不用猜。

    参数 url 必填。可选 timeout（秒，默认 12）、read_bytes（测吞吐读的字节数，默认 256KB）。
    返回 example：{"url":..., "routes":[{"name":"本机直连 127.0.0.1:7892","port":7892,...},{"name":"节点代理 127.0.0.1:7893","port":7893,...}],
                  "conclusion":"..."}
    """
    url = _str_arg(args, 'url')
    if not url:
        return {'error': 'url 必填，如 probe_route {"url":"https://huggingface.co"}'}
    # 参数校验（P1-5）：只接受 http/https，其余 scheme（file://、ftp:// 等）直接拒绝——
    # 防探测器被诱导去请求本机/内网文件路径等非预期目标。
    if not url.startswith(('http://', 'https://')):
        return {'error': f'url 仅支持 http/https scheme（收到: {url[:80]}）'}
    # 拒绝把任何非 URL 文本静默拼成 https（旧行为会把 file:///etc/passwd 变成无意义探测）
    if not mihomo_running():
        return {'error': '代理未运行，两条路都不可用。请先 start_proxy'}
    try:
        timeout = int((args or {}).get('timeout', 12))
        read_bytes = int((args or {}).get('read_bytes', 256 * 1024))
    except (TypeError, ValueError):
        timeout, read_bytes = 12, 256 * 1024
    timeout = max(3, min(timeout, 60))          # 兜底：3~60 秒
    read_bytes = max(1024, min(read_bytes, 4 * 1024 * 1024))  # 兜底：1KB~4MB

    routes = []
    # 命名直白写清「做什么+地址端口」，不再只用比喻：直连（不经过任何节点）
    # vs 代理（流量从当前选中的国外节点出去）。
    for label, port in ((f'本机直连 127.0.0.1:{DIRECT_PORT}', DIRECT_PORT),
                        (f'节点代理 127.0.0.1:{PROXY_PORT}', PROXY_PORT)):
        r = _http_get_via(port, url, timeout=timeout, read_bytes=read_bytes)
        r['name'] = label
        r['port'] = port
        routes.append(r)

    # 生成结论（只陈述实测结果，不替智能体做「该走哪条」的强制命令）
    ok = [r for r in routes if r.get('ok')]
    if not ok:
        conclusion = '两条路都连不上该目标，可能目标本身不可达或网络异常。'
    elif len(ok) == 1:
        conclusion = f'只有「{ok[0]["name"]}」能连通，另一条路失败。'
    else:
        direct = routes[0]
        proxy = routes[1]
        faster = direct['name'] if (direct.get('speed_mbps') or 0) >= (proxy.get('speed_mbps') or 0) else proxy['name']
        conclusion = (f'两条路都通。实测吞吐：{direct["name"]} {direct.get("speed_mbps")} Mbps vs '
                      f'{proxy["name"]} {proxy.get("speed_mbps")} Mbps，{faster}更快。'
                      f'延迟：直连 {direct.get("latency_ms")}ms / 代理 {proxy.get("latency_ms")}ms。')
    return {'url': url, 'routes': routes, 'conclusion': conclusion}


# ============ 云服务器管理（SSH 探针） ============
# SSH 凭据与 App(Rust) 共用同一份：密码存 macOS Keychain（service=com.magic.agent，
# account=ssh-password-<user>@<host>），config.json 只存 host/port/user/auth 不存明文密码。
KEYCHAIN_SERVICE = 'com.magic.agent'


def _keychain_password(host, user):
    """从 macOS Keychain 读取 SSH 密码（与 App 的 keychain.rs 共用同一 account）。"""
    account = f'ssh-password-{user}@{host}'
    p = subprocess.run(['/usr/bin/security', 'find-generic-password',
                        '-s', KEYCHAIN_SERVICE, '-a', account, '-w'],
                       capture_output=True, text=True)
    if p.returncode != 0:
        return None
    return p.stdout.strip()


def _keychain_key(host, user):
    """从 macOS Keychain 读取 SSH 私钥内容（与 Rust 端 key_account 共用同一 account）。"""
    account = f'ssh-key-{user}@{host}'
    p = subprocess.run(['/usr/bin/security', 'find-generic-password',
                        '-s', KEYCHAIN_SERVICE, '-a', account, '-w'],
                       capture_output=True, text=True)
    if p.returncode != 0:
        return None
    return p.stdout


def _active_server():
    """读取当前激活的云服务器连接信息。返回 dict 或 None。"""
    cfg = read_config()
    if 'error' in cfg:
        return None
    servers = cfg.get('servers', [])
    active_id = cfg.get('activeServerId')
    if active_id:
        for s in servers:
            if s.get('id') == active_id:
                return s
    if servers:
        return servers[0]
    # 兼容旧字段
    host = cfg.get('sshHost')
    # 没有显式 SSH 配置时，从选中的代理节点推导主机——
    # 用户的代理节点就部署在云服务器上，SSH 和代理是同一台机器，
    # 不再要求用户在 SSH 页面重新填一遍服务器地址。
    if not host:
        selected = cfg.get('selectedNode')
        for n in cfg.get('nodes', []):
            if n.get('name') == selected:
                host = n.get('server')
                break
    if host:
        return {'id': f'ssh-{host}', 'name': host, 'host': host,
                'port': cfg.get('sshPort', 22), 'user': cfg.get('sshUser', 'root'),
                'auth': cfg.get('sshAuth', 'password')}
    return None


def _shell_quote(s):
    """给 expect spawn 的参数做单引号包裹（转义内部单引号），与 Rust 端 shell_quote 对齐。"""
    return "'" + s.replace("'", "'\\''") + "'"


def _tcl_escape(s):
    """把字符串安全地放进 Tcl 双引号字面量：转义反斜杠、双引号、美元符、反引号、方括号。"""
    return (s.replace('\\', '\\\\').replace('"', '\\"')
             .replace('$', '\\$').replace('`', '\\`')
             .replace('[', '\\[').replace(']', '\\]'))


def ssh_exec(command, timeout_secs=15):
    """在激活的云服务器上非交互式执行单条命令，返回 (stdout, stderr, exit_code)。
    供 server_metrics 等工具使用。密码从 Keychain 读取，不落盘。"""
    srv = _active_server()
    if not srv:
        return ('', '尚未配置云服务器：请先在 App「云服务器」页添加 SSH 连接', -1)
    host = srv.get('host', '')
    port = int(srv.get('port', 22))
    user = srv.get('user', 'root')
    auth = srv.get('auth', 'password')
    key_path = srv.get('keyPath') or srv.get('key_path') or srv.get('private_key')
    key_tmp = None
    if auth == 'key':
        if key_path:
            key_path = os.path.expanduser(str(key_path))
        else:
            key_content = _keychain_key(host, user)
            if key_content:
                import tempfile
                fd, key_tmp = tempfile.mkstemp(prefix='magic-ssh-key-')
                try:
                    os.write(fd, key_content.encode())
                finally:
                    os.close(fd)
                os.chmod(key_tmp, 0o600)
                key_path = key_tmp

    args = ['/usr/bin/ssh', '-o', 'StrictHostKeyChecking=accept-new',
            '-o', 'ConnectTimeout=10', '-o', 'BatchMode=no']
    if port != 22:
        args += ['-p', str(port)]
    # 密钥认证：显式指定 -i 密钥文件（不依赖 ~/.ssh/config 的 Host 别名匹配，
    # 因为这里用的是 host IP 而非别名）。展开 ~ 到绝对路径。
    if auth == 'key' and key_path:
        args += ['-i', key_path]
    args += [f'{user}@{host}', command]

    pw = _keychain_password(host, user) if auth == 'password' else None
    if pw:
        # 用 expect 喂密码（密码不进 argv，不落盘）。
        # 关键：spawn 的每个参数都要 shell 引号包裹，否则命令里的 ';' '|' 空格
        # 会被 expect 错误拆分，导致 server_metrics 探针命令根本无法执行。
        spawn_args = ' '.join(_shell_quote(a) for a in args)
        script = ('#!/usr/bin/expect -f\n'
                  'set timeout {t}\n'
                  'spawn {spawn_args}\n'
                  'expect {{\n'
                  '  -re "(?i)password:\\\\s*" {{ send "{pw}\\r" }}\n'
                  '  -re "Are you sure.*" {{ send "yes\\r"; exp_continue }}\n'
                  '  eof {{ exit 1 }}\n'
                  '}}\n'
                  'expect eof\n'
                  'set rc [lindex [wait] 3]\n'
                  'exit $rc\n'.format(
                      t=timeout_secs, spawn_args=spawn_args, pw=_tcl_escape(pw)))
        try:
            p = subprocess.run(['/usr/bin/expect', '-f', '-'], input=script,
                               capture_output=True, text=True, timeout=timeout_secs + 10)
        except subprocess.TimeoutExpired:
            return ('', f'SSH 执行超时（>{timeout_secs}s）', -1)
        except FileNotFoundError:
            return ('', '未找到 /usr/bin/expect，密码认证需要它。请改用密钥认证。', -1)
    else:
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=timeout_secs + 5)
        except subprocess.TimeoutExpired:
            return ('', f'SSH 执行超时（>{timeout_secs}s）', -1)
        except FileNotFoundError:
            return ('', '未找到 /usr/bin/ssh。', -1)
        finally:
            if key_tmp:
                try:
                    os.remove(key_tmp)
                except OSError:
                    pass
    return (p.stdout or '', p.stderr or '', p.returncode)


def server_metrics(args=None):
    """云服务器一键探针：采集 CPU/内存/磁盘/带宽/负载/在线时长，返回结构化 JSON。
    这是把云服务器纳入网络管理「可控范围」的核心——智能体能远程看清服务器状态，
    而不只是盲敲命令。"""
    srv = _active_server()
    if not srv:
        return {'error': '尚未配置云服务器。请在 App「云服务器」页添加 SSH 连接'
                         '（host/port/user/password），之后我就能远程查看它的状态。'}
    cmd = ("echo '---CPU---'; top -bn1 | grep 'Cpu(s)' || echo 'n/a'; "
           "echo '---MEM---'; free -m | grep 'Mem' || echo 'n/a'; "
           "echo '---DISK---'; df -h / | tail -1 || echo 'n/a'; "
           "echo '---LOAD---'; cat /proc/loadavg 2>/dev/null || sysctl -n vm.loadavg 2>/dev/null || echo 'n/a'; "
           "echo '---UPTIME---'; uptime | sed 's/^ *//' || echo 'n/a'; "
           "echo '---NET---'; cat /proc/net/dev | grep -E 'eth0|ens|enp' | head -5 || echo 'n/a'")
    out, err, code = ssh_exec(cmd, timeout_secs=20)
    if code != 0:
        return {'error': f'探针执行失败 (exit {code}): {err.strip()[:150]}'}
    metrics = _parse_server_metrics(out)
    metrics['server'] = {'name': srv.get('name', srv.get('host')),
                         'host': srv.get('host'), 'user': srv.get('user')}
    return metrics


def _parse_server_metrics(raw):
    """解析探针原始输出为 dict（与 Rust 端 parse_server_metrics 对齐）。"""
    m = {}
    section = ''
    for line in raw.splitlines():
        t = line.strip()
        if t.startswith('---') and t.endswith('---'):
            section = t.strip('-').strip()
            continue
        if section == 'CPU':
            if t.startswith('Cpu') or t.startswith('%Cpu') or 'us,' in t:
                m['cpu_usage_pct'] = round(100.0 - _extract_pct(t, 'id'), 1)
        elif section == 'MEM':
            cols = t.split()
            if len(cols) >= 7 and cols[0] == 'Mem:':
                try:
                    total = float(cols[1]); used = float(cols[2]); avail = float(cols[6])
                    m['mem_total_mb'] = total; m['mem_used_mb'] = used; m['mem_avail_mb'] = avail
                    m['mem_usage_pct'] = round(used / total * 100.0, 1)
                except ValueError:
                    pass
        elif section == 'DISK':
            cols = t.split()
            if len(cols) >= 5 and '/' in t:
                m['disk_size'] = cols[1]; m['disk_used'] = cols[2]
                m['disk_avail'] = cols[3]; m['disk_usage_pct'] = cols[4].rstrip('%')
        elif section == 'LOAD':
            cols = t.split()
            if len(cols) >= 3:
                m['load_1m'] = cols[0]; m['load_5m'] = cols[1]; m['load_15m'] = cols[2]
        elif section == 'UPTIME':
            m['uptime'] = t
        elif section == 'NET':
            if ':' in t:
                ifname = t.split(':')[0].strip()
                nums = t.split(':')[1].split()
                if len(nums) >= 10:
                    m[f'net_{ifname}_rx_bytes'] = float(nums[0])
                    m[f'net_{ifname}_tx_bytes'] = float(nums[8])
    m['probe_ok'] = True
    return m


def _extract_pct(line, key):
    """从 top 的 CPU 行抓字段值（"89.8 id" 形式，值在字段名前）。"""
    for part in line.split(','):
        words = part.split()
        prev = None
        for w in words:
            if w.rstrip(',') == key:
                if prev is not None:
                    return prev
            try:
                prev = float(w.rstrip(',%'))
            except ValueError:
                prev = None
    return 0.0


def doctor():
    """一键自检：状态、节点、DNS。数据全部来自核心（--cli status / --dns-check）。"""
    st = app_status()
    if 'error' in st:
        return {'ok': False, 'error': st['error']}
    dns = _dns_check()
    checks = {
        'running': bool(st.get('running')),
        'systemProxy': bool(st.get('systemProxy')),
        'nodes': st.get('nodes', 0),
        'selectedNode': st.get('selectedNode'),
        'dnsOk': bool(dns.get('ok')),
        'dnsServers': dns.get('servers', []),
    }
    problems = []
    if not checks['nodes']:
        problems.append('尚未配置代理节点')
    if not checks['dnsOk']:
        problems.append('DNS 解析异常：' + str(dns.get('note', '')))
    if checks['systemProxy'] and not checks['running']:
        problems.append('系统代理开着但内核未运行，请点「恢复正常网络」')
    if checks['running'] and not checks['systemProxy']:
        problems.append('内核在跑但系统代理未开启（点「开启分流」）')
    return {'ok': not problems, 'checks': checks, 'problems': problems}


_APP_BUNDLES = [
    '/Applications/尊者网络管理.app',
    '/Applications/尊者魔法代理.app',
    '/Applications/魔法代理.app',
]


def installed_app_version():
    """已安装 App 的版本号（/Applications 里的 Info.plist），用于更新判断。
    旧实现读源码 tauri.conf.json —— 当源码版本领先于已装 App 时会误报"已是最新"。
    找不到已安装 App（开发环境）才退回源码版本。"""
    import plistlib
    for bundle in _APP_BUNDLES:
        plist = os.path.join(bundle, 'Contents', 'Info.plist')
        try:
            with open(plist, 'rb') as f:
                v = plistlib.load(f).get('CFBundleShortVersionString')
            if v:
                return str(v).strip()
        except Exception:
            continue
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        with open(os.path.join(root, 'src-tauri', 'tauri.conf.json')) as f:
            return str(json.load(f)['version']).strip()
    except Exception:
        return ''


def _update_openers():
    """更新下载用的 opener 顺序：先直连；直连失败且内核在跑时再走节点代理 7893。"""
    out = [('direct', _OPENER)]
    try:
        if mihomo_running():
            ph = urllib.request.ProxyHandler(
                {'http': f'http://127.0.0.1:{PROXY_PORT}', 'https': f'http://127.0.0.1:{PROXY_PORT}'})
            out.append(('proxy', urllib.request.build_opener(ph)))
    except Exception:
        pass
    return out


def _fetch_update_json(url, channel, timeout=20):
    """拉 latest.json：local 只走本机直连；github 先直连、失败再走代理。"""
    openers = [('direct', _OPENER)] if channel == 'local' else _update_openers()
    last = None
    for label, op in openers:
        try:
            with op.open(url, timeout=timeout) as r:
                return json.loads(r.read()), ''
        except Exception as e:
            last = f'{label}: {e}'
    return None, last or 'unknown'


def _download_update_pkg(url, dest, channel, timeout=180):
    """下载更新包，直连失败且内核在跑时自动走代理重试。"""
    openers = [('direct', _OPENER)] if channel == 'local' else _update_openers()
    last = None
    for label, op in openers:
        try:
            with op.open(url, timeout=timeout) as r, open(dest, 'wb') as f:
                shutil.copyfileobj(r, f)
            if os.path.getsize(dest) > 0:
                return ''
            last = f'{label}: 空文件'
        except Exception as e:
            last = f'{label}: {e}'
    return last or 'unknown'


def check_update(args):
    """检查更新（只读，不下载）。按 config.updateChannel 选端点拉 latest.json，
    与**已安装 App** 的版本号（/Applications/.../Info.plist）比较。
    github 通道先直连，失败且内核在跑时走节点代理；local 通道直连本机 7878。"""
    cfg = read_config()
    if 'error' in cfg:
        return cfg
    channel = cfg.get('updateChannel') or 'github'
    if channel not in ('local', 'github'):
        channel = 'github'
    endpoint = ('http://127.0.0.1:7878/latest.json' if channel == 'local' else
                'https://github.com/Zunzhe966/zun-zhe-wang-luo-guan-li/releases/latest/download/latest.json')
    current = installed_app_version()
    if not current:
        return {'error': '读取已安装 App 版本失败（/Applications 下找不到 App）'}
    feed, err = _fetch_update_json(endpoint, channel, timeout=20)
    if feed is None:
        hint = ('（本地通道需先 cd scripts/updater-feed && python3 -m http.server 7878 --bind 127.0.0.1）'
                if channel == 'local' else '（GitHub 直连失败；可先点「开启分流」再试）')
        return {'error': f'检查更新失败: {err} {hint}', 'channel': channel, 'endpoint': endpoint}
    latest = feed.get('version', '')
    def _v(s):
        try:
            return tuple(int(x) for x in str(s).split('.'))
        except Exception:
            return (0,)
    return {'currentVersion': current, 'latestVersion': latest,
            'available': _v(latest) > _v(current),
            'channel': channel, 'endpoint': endpoint,
            'notes': feed.get('notes')}


# ── 更新验签（与 App 内置 updater 同一把 minisign ed25519 公钥）────────────────
# 私钥 ~/.tauri/magic-agent.key 绝不入库；公钥 32 字节 ed25519 可公开。
# 签名格式（minisign-verify 0.2.5）：文件 blake2b-512 预哈希后做 Ed25519。
_MAGIC_AGENT_PUB32_HEX = '503929e6ddaa360d140ee72797fedfcb875849527052382be605b87af79518fc'
_MAGIC_AGENT_KEYID_HEX = '74202349fc8d43f3'
_VERIFY_PYTHON = '/usr/local/bin/python3'  # 主进程只依赖标准库；验签子进程带 cryptography

_VERIFY_SCRIPT = r'''
import base64, sys, hashlib
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
tar_path, sig_text, pub32_hex = sys.argv[1], sys.argv[2], sys.argv[3]
data = open(tar_path, 'rb').read()
inner = base64.b64decode(sig_text.strip()).decode()
lines = inner.splitlines()
block = base64.b64decode(lines[1])
keyid, sig64 = block[2:10].hex(), block[10:74]
h = hashlib.blake2b(data, digest_size=64).digest()
Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub32_hex)).verify(sig64, h)
print(keyid)
'''


def _find_verify_python():
    """找一个带 cryptography 库的 Python 来做 Ed25519 验签。
    之前写死 /usr/local/bin/python3 —— 换机器 / Python 升级就失效。"""
    cands = []
    env = os.environ.get('MAGIC_AGENT_VERIFY_PYTHON')
    if env:
        cands.append(env)
    cands += [sys.executable, '/usr/local/bin/python3', '/opt/homebrew/bin/python3', '/usr/bin/python3']
    seen = set()
    for c in cands:
        if not c or c in seen or not os.path.exists(c):
            continue
        seen.add(c)
        try:
            r = subprocess.run([c, '-c', 'import cryptography'], capture_output=True, timeout=10)
            if r.returncode == 0:
                return c
        except Exception:
            pass
    return ''


def apply_update(args):
    """通过 MCP 触发 App 自更新（智能体可控的升级手段）。
    流程：拉 feed → 下载 darwin-aarch64 包与签名 → Blake2b-512+Ed25519 验签
    （硬门：验签不过绝不安装）→ 停运行中的旧 App → 解压覆盖 /Applications。
    args 可带 {"channel": "github"|"local"} 覆盖当前通道。"""
    import tempfile
    cfg = read_config()
    if 'error' in cfg:
        return cfg
    channel = _str_arg(args, 'channel') or cfg.get('updateChannel') or 'github'
    if channel not in ('local', 'github'):
        channel = 'github'
    feed_url = ('http://127.0.0.1:7878/latest.json' if channel == 'local' else
                'https://github.com/Zunzhe966/zun-zhe-wang-luo-guan-li/releases/latest/download/latest.json')
    feed, err = _fetch_update_json(feed_url, channel, timeout=20)
    if feed is None:
        hint = '（本地通道需先起 7878 测试源）' if channel == 'local' else '（GitHub 直连失败；可先点「开启分流」再试）'
        return {'error': f'拉取更新信息失败: {err} {hint}'}
    machine = os.uname().machine
    platform = 'darwin-aarch64' if machine in ('arm64', 'aarch64') else f'darwin-{machine}'
    plat = feed.get('platforms', {}).get(platform)
    if not plat or not plat.get('url') or not plat.get('signature'):
        return {'error': f'feed 缺少 {platform} 平台条目', 'feedVersion': feed.get('version')}
    pkg_url = plat['url']
    if channel == 'local':
        if not pkg_url.startswith('http://127.0.0.1:7878/'):
            return {'error': f'local 通道包 URL 不在 loopback: {pkg_url}'}
    elif not pkg_url.startswith('https://github.com/Zunzhe966/zun-zhe-wang-luo-guan-li/releases/download/'):
        return {'error': f'github 通道包 URL 不在允许域名: {pkg_url}'}
    tmpdir = tempfile.mkdtemp(prefix='magic-agent-update-')
    tar_path = os.path.join(tmpdir, 'update.tar.gz')
    dl_err = _download_update_pkg(pkg_url, tar_path, channel, timeout=180)
    if dl_err:
        return {'error': f'下载更新包失败: {dl_err}'}
    verify_py = _find_verify_python()
    if not verify_py:
        return {'error': '找不到带 cryptography 库的 Python，无法验签，已取消安装（请改用 App 设置页的检查更新）'}
    try:
        out = subprocess.run([verify_py, '-c', _VERIFY_SCRIPT, tar_path,
                              plat['signature'], _MAGIC_AGENT_PUB32_HEX],
                             capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            return {'error': f'验签失败，已拒绝安装: {(out.stderr or out.stdout).strip()}'}
        if out.stdout.strip() != _MAGIC_AGENT_KEYID_HEX:
            return {'error': f"签名 keyid 不匹配: {out.stdout.strip()}，拒绝安装"}
    except FileNotFoundError:
        return {'error': f'验签解释器不存在: {verify_py}（需 cryptography 库）'}
    extract_dir = os.path.join(tmpdir, 'extract')
    os.makedirs(extract_dir, exist_ok=True)
    subprocess.run(['tar', '-xzf', tar_path, '-C', extract_dir], check=True)
    app_path = None
    for root, dirs, _ in os.walk(extract_dir):
        for d in dirs:
            if d.endswith('.app'):
                app_path = os.path.join(root, d)
                break
        if app_path:
            break
    if not app_path:
        return {'error': '压缩包内未找到 .app'}
    app_name = os.path.basename(app_path)
    dest = os.path.join('/Applications', app_name)
    try:
        subprocess.run(['pkill', '-f', app_name], capture_output=True, timeout=10)
        time.sleep(1)
    except Exception:
        pass
    if os.path.exists(dest):
        shutil.rmtree(dest, ignore_errors=True)
    shutil.move(app_path, dest)
    # v0.5.2：装完自动重新打开 App（旧实现只留一句"请重新打开"，非技术用户不会操作）
    relaunched = False
    try:
        time.sleep(0.5)
        r = subprocess.run(['/usr/bin/open', '-a', dest], capture_output=True, timeout=15)
        relaunched = (r.returncode == 0)
    except Exception:
        pass
    return {'installed': True, 'version': feed.get('version'), 'appPath': dest,
            'channel': channel, 'relaunched': relaunched,
            'note': '已安装并重新打开 App' if relaunched else '已安装到 /Applications，请重新打开 App'}


def check_network():
    results = {}
    # baidu 直连测试
    try:
        req = urllib.request.Request('https://www.baidu.com', method='HEAD')
        _OPENER.open(req, timeout=8)
        results['baidu_direct'] = 'OK'
    except Exception as e:
        results['baidu_direct'] = f'FAIL ({e})'
    # google 走代理测试：用 mihomo API 对当前选中节点做端到端延迟探测。
    # 不能用 curl -x 7891 测——按三层漏斗设计，不在进程表的程序命中 MATCH,DIRECT
    # 直连出局（且 mihomo 对 CONNECT 乐观应答会造成假阳性），此路永远测不了代理。
    # API 延迟探测的流量从 mihomo 自身经节点隧道出站，才是真实的"代理可用"信号。
    try:
        cfg = read_config()
        sel = cfg.get('selectedNode')
        if not sel:
            results['google_proxy'] = 'FAIL (未选择节点)'
        elif not mihomo_running():
            results['google_proxy'] = 'FAIL (代理未运行)'
        else:
            q = urllib.parse.quote(sel, safe='')
            url = urllib.parse.quote('https://www.gstatic.com/generate_204', safe='')
            u = f'http://127.0.0.1:19091/proxies/{q}/delay?timeout=8000&url={url}'
            req = urllib.request.Request(u)
            _add_auth(req)
            r = json.loads(_OPENER.open(req, timeout=12).read())
            results['google_proxy'] = f"OK (经节点 {sel}，延迟 {r.get('delay')}ms)"
    except Exception as e:
        results['google_proxy'] = f'FAIL ({e})'
    return results


TOOLS = [
    {'name': 'status', 'description': '查看状态：是否在分流(running)、系统代理是否开启(systemProxy)、节点数量/当前节点。不确定状态时先调这个'},
    {'name': 'start_proxy', 'description': '开启分流：启动内核并把系统代理指向 127.0.0.1:7891；之后按软件/域名规则决定直连还是走服务器，其余全部直连'},
    {'name': 'stop_proxy', 'description': '关闭分流：停内核并关闭系统代理（不改 DNS）'},
    {'name': 'list_nodes', 'description': '列出代理节点'},
    {'name': 'switch_node', 'description': '切换当前节点，如 {"name":"节点名"}'},
    {'name': 'list_apps', 'description': '列出软件分流配置（哪些软件设为走代理/直连）'},
    {'name': 'set_app_mode', 'description': '设置某 App 走代理或直连，如 {"id":"app-Google Chrome","mode":"proxy"}'},
    {'name': 'check_network', 'description': '测试百度直连与当前节点到 Google 的连通性'},
    {'name': 'check_update', 'description': '检查新版本（只读）'},
    {'name': 'apply_update', 'description': '下载并安装更新（验签）'},
    {'name': 'list_domain_rules', 'description': '列出域名分流规则（哪些域名走代理/直连）'},
    {'name': 'add_domain_rule', 'description': '添加/更新域名分流规则，target 为 proxy / direct / 节点名'},
    {'name': 'remove_domain_rule', 'description': '删除域名分流规则'},
    {'name': 'fetch_subscription', 'description': '拉取订阅并添加节点'},
    {'name': 'test_node_delay', 'description': '测试某节点延迟'},
    {'name': 'list_free_models', 'description': '查看免费模型台账'},
    {'name': 'list_connections', 'description': '查看实时连接'},
    {'name': 'node_health', 'description': '查看全部节点延迟'},
    {'name': 'download_proxy', 'description': '给出两条固定出口地址 7892 直连 / 7893 节点'},
    {'name': 'doctor', 'description': '一键自检：内核/系统代理/节点/DNS'},
    {'name': 'probe_route', 'description': '实测 7892 与 7893 两条路到目标的延迟和速度'},
    {'name': 'server_metrics', 'description': '采集当前云服务器的 CPU/内存/磁盘/负载等'},
    {'name': 'list_servers', 'description': '列出云服务器'},
    {'name': 'select_server', 'description': '切换当前服务器'},
    {'name': 'ssh_exec', 'description': '在当前服务器执行命令'},
    {'name': 'restore_network', 'description': '恢复正常网络：停内核、关闭所有代理/PAC、清脏地址、修复被写死且不通的 DNS，并实际验证能否上网。任何时候都可调，用于"网络坏了"的一键恢复'},
    {'name': 'guide', 'description': '返回完整使用手册'},
]


def _tool_schema(properties=None, required=None):
    schema = {
        'type': 'object',
        'properties': properties or {},
        'additionalProperties': False,
    }
    if required:
        schema['required'] = list(required)
    return schema


_TOOL_SCHEMAS = {
    'status': _tool_schema(),
    'start_proxy': _tool_schema(),
    'stop_proxy': _tool_schema(),
    'list_nodes': _tool_schema(),
    'switch_node': _tool_schema({'name': {'type': 'string'}}, ['name']),
    'list_apps': _tool_schema(),
    'set_app_mode': _tool_schema({
        'id': {'type': 'string'},
        'mode': {'type': 'string', 'enum': ['proxy', 'direct']},
        'node': {'type': ['string', 'null']},
    }, ['id', 'mode']),
    'check_network': _tool_schema(),
    'check_update': _tool_schema(),
    'apply_update': _tool_schema({'channel': {'type': 'string', 'description': 'github 或 local；缺省读 App 当前通道'}}),
    'list_domain_rules': _tool_schema(),
    'add_domain_rule': _tool_schema({
        'domain': {'type': 'string'},
        'target': {'type': 'string'},
        'reason': {'type': 'string'},
    }, ['domain', 'target']),
    'remove_domain_rule': _tool_schema({'domain': {'type': 'string'}}, ['domain']),
    'fetch_subscription': _tool_schema({'url': {'type': 'string'}}, ['url']),
    'test_node_delay': _tool_schema({'name': {'type': 'string'}}, ['name']),
    'list_free_models': _tool_schema({'vendor': {'type': 'string'}}),
    'list_connections': _tool_schema({'limit': {'type': 'integer'}}),
    'node_health': _tool_schema(),
    'download_proxy': _tool_schema({'url': {'type': 'string'}}),
    'doctor': _tool_schema(),
    'probe_route': _tool_schema({
        'url': {'type': 'string'},
        'timeout': {'type': 'integer'},
        'read_bytes': {'type': 'integer'},
    }, ['url']),
    'server_metrics': _tool_schema(),
    'list_servers': _tool_schema(),
    'select_server': _tool_schema({'id': {'type': 'string'}}, ['id']),
    'ssh_exec': _tool_schema({
        'command': {'type': 'string'},
        'timeout_secs': {'type': 'integer'},
    }, ['command']),
    'restore_network': _tool_schema(),
    'guide': _tool_schema(),
}

for _tool in TOOLS:
    _tool['inputSchema'] = _TOOL_SCHEMAS[_tool['name']]


def call_tool(name, args):
    # 参数加严：多传的未知参数直接报错，不静默吞掉。
    # 教训：曾误传 policy='direct'（正确参数是 target），旧逻辑静默忽略并存成
    # 默认值 proxy，规则方向整个反了还不报错。
    schema = _TOOL_SCHEMAS.get(name)
    if schema is not None and isinstance(args, dict):
        allowed = set((schema.get('properties') or {}).keys())
        unknown = sorted(set(args.keys()) - allowed)
        if unknown:
            return {'error': f'未知参数: {unknown}。{name} 支持的参数: {sorted(allowed) or "（无参数）"}'}
    if name == 'status':
        st = app_status()
        if 'error' in st:
            return {'error': st['error']}
        dns = _dns_check()
        st['dnsOk'] = bool(dns.get('ok'))
        st['dnsNote'] = dns.get('note', '')
        return st
    elif name == 'start_proxy':
        r = _cli('start')
        if not r.get('ok'):
            return {'ok': False, 'message': r.get('error', '开启失败')}
        return {'ok': True, 'message': '已开启分流：指定软件/网站走服务器，其余直连', 'status': r.get('status')}
    elif name == 'stop_proxy':
        r = _cli('stop')
        if not r.get('ok'):
            return {'ok': False, 'message': r.get('error', '关闭失败')}
        return {'ok': True, 'message': '已关闭分流（系统代理已关闭，其余为正常网络）', 'status': r.get('status')}
    elif name == 'list_nodes':
        cfg = read_config()
        if 'error' in cfg:
            return cfg
        selected = cfg.get('selectedNode')
        return [{'name': n['name'], 'server': n['server'], 'port': n['port'],
                 'current': n['name'] == selected} for n in cfg.get('nodes', [])]
    elif name == 'switch_node':
        cfg = read_config()
        if 'error' in cfg:
            return cfg
        node_name = _str_arg(args, 'name')
        if not any(n['name'] == node_name for n in cfg.get('nodes', [])):
            return {'error': f'节点不存在: {node_name}'}
        cfg['selectedNode'] = node_name
        write_config(cfg)
        # 通过 mihomo API 直接切换 PROXY 组的选中节点，不重启、不弹授权框
        if mihomo_running():
            try:
                body = json.dumps({'name': node_name}).encode()
                req = urllib.request.Request('http://127.0.0.1:19091/proxies/PROXY', data=body, method='PUT')
                req.add_header('Content-Type', 'application/json')
                _add_auth(req)
                _OPENER.open(req, timeout=10)
            except Exception as e:
                return {'ok': False, 'message': f'配置已保存但切换失败: {e}'}
        return {'ok': True, 'message': f'已切换到节点 {node_name}'}
    elif name == 'list_apps':
        cfg = read_config()
        if 'error' in cfg:
            return cfg
        return [{'id': a['id'], 'mode': a.get('mode'), 'confirmed': a.get('confirmed')}
                for a in cfg.get('apps', [])]
    elif name == 'set_app_mode':
        cfg = read_config()
        if 'error' in cfg:
            return cfg
        app_id = _str_arg(args, 'id')
        mode = _str_arg(args, 'mode', 'direct')
        if not app_id:
            return {'error': '缺少 id 参数（要设置哪个 App）'}
        if mode not in ('proxy', 'direct'):
            return {'error': 'mode must be proxy or direct'}
        found = False
        for a in cfg.get('apps', []):
            if a['id'] == app_id:
                a['mode'] = mode
                a['confirmed'] = True
                found = True
        if not found:
            cfg['apps'].append({'id': app_id, 'mode': mode, 'confirmed': True, 'node': None})
        write_config(cfg)
        return _rule_reload_result(cfg, f'{app_id} -> {mode}')
    elif name == 'check_network':
        return check_network()
    elif name == 'check_update':
        return check_update(args)
    elif name == 'apply_update':
        return apply_update(args)
    elif name == 'list_domain_rules':
        cfg = read_config()
        if 'error' in cfg:
            return cfg
        return cfg.get('domainRules', [])
    elif name == 'add_domain_rule':
        cfg = read_config()
        if 'error' in cfg:
            return cfg
        domain = _str_arg(args, 'domain')
        target = _str_arg(args, 'target', 'proxy')
        if not domain:
            return {'error': 'domain is required'}
        # 参数校验（P1-5）：域名必须是合法域名/IP，且不含换行/逗号/引号等注入字符。
        # 旧实现不校验：localhost、含换行注入串都会"保存成功"（规则静默失效/注入）。
        if len(domain) > 253 or any(c in domain for c in '\n\r,"\''):
            return {'error': f'domain 含非法字符或过长（收到 {len(domain)} 字符）'}
        if _sanitize_rule_field(domain) != domain:
            return {'error': f'domain 含非法字符: {domain[:80]}（只允许字母数字和 .-_:*/#[]）'}
        if domain.lower() in ('localhost',) or domain.lower().endswith('.localhost'):
            return {'error': 'domain 不能是 localhost（本机回环不经过代理内核，规则无意义）'}
        # target 支持 proxy / direct / 节点名（走指定节点）
        if target not in ('proxy', 'direct'):
            node_names = [n.get('name') for n in cfg.get('nodes', [])]
            if target not in node_names:
                return {'error': f'target 必须是 proxy、direct 或已有节点名，现有节点：{node_names}'}
        rules = cfg.get('domainRules', [])
        reason = _str_arg(args, 'reason')
        for r in rules:
            if r['domain'] == domain:
                r['target'] = target
                if reason:
                    r['reason'] = reason
                break
        else:
            entry = {'domain': domain, 'target': target}
            if reason:
                entry['reason'] = reason
            rules.append(entry)
        cfg['domainRules'] = rules
        write_config(cfg)
        msg = f'域名规则已保存: {domain} -> {target}'
        if reason:
            msg += f'（{reason}）'
        return _rule_reload_result(cfg, msg)
    elif name == 'remove_domain_rule':
        cfg = read_config()
        if 'error' in cfg:
            return cfg
        domain = _str_arg(args, 'domain')
        rules = cfg.get('domainRules', [])
        cfg['domainRules'] = [r for r in rules if r['domain'] != domain]
        write_config(cfg)
        return _rule_reload_result(cfg, f'域名规则已删除: {domain}')
    elif name == 'fetch_subscription':
        url = _str_arg(args, 'url')
        if not url:
            return {'error': 'url is required'}
        nodes = fetch_subscription_from_url(url)
        if isinstance(nodes, dict) and 'error' in nodes:
            return nodes
        cfg = read_config()
        if 'error' in cfg:
            return cfg
        existing = cfg.get('nodes', [])
        seen = {n['server'] + ':' + str(n['port']) for n in existing}
        added = 0
        for n in nodes:
            key = n['server'] + ':' + str(n['port'])
            if key not in seen:
                existing.append(n)
                seen.add(key)
                added += 1
        cfg['nodes'] = existing
        if not cfg.get('selectedNode') and existing:
            cfg['selectedNode'] = existing[0]['name']
        write_config(cfg)
        return {'ok': True, 'message': f'订阅拉取成功，新增 {added} 个节点，共 {len(existing)} 个'}
    elif name == 'test_node_delay':
        node_name = _str_arg(args, 'name')
        if not node_name:
            return {'error': 'name is required'}
        try:
            body = json.dumps({'name': node_name}).encode()
            # 组名与规则引用都用 _sanitize_node_name，这里也必须一致，否则延迟测试找不到组
            gname = _sanitize_node_name(str(node_name))
            req = urllib.request.Request('http://127.0.0.1:19091/proxies/NODE-' + urllib.parse.quote(gname) + '/delay?timeout=5000&url=http://www.gstatic.com/generate_204',
                                          data=body, method='GET')
            _add_auth(req)
            r = _OPENER.open(req, timeout=8)
            resp = json.loads(r.read())
            return {'node': node_name, 'delay_ms': resp.get('delay')}
        except urllib.error.HTTPError as e:
            # mihomo API 对不存在的组返回 404；对超时节点返回 500/503。
            # 原始 "HTTP Error 404: Not Found" 对智能体不友好，转成可行动的描述。
            if e.code == 404:
                return {'node': node_name, 'error': f'节点不存在: {node_name}（用 list_nodes 看可用节点）'}
            return {'node': node_name, 'error': f'测延迟失败（HTTP {e.code}）：节点可能不可用'}
        except Exception as e:
            return {'node': node_name, 'error': f'测延迟失败: {e}'}
    elif name == 'list_free_models':
        return list_free_models_impl(args)
    elif name == 'list_connections':
        # 参数健壮化：limit 可能是字符串/null/非法值（智能体传参不可控），
        # 直接 int() 会抛异常。兜底为默认 50，再夹到 1~500 防止超大值拖慢。
        try:
            limit = int((args or {}).get('limit', 50))
        except (TypeError, ValueError):
            limit = 50
        limit = max(1, min(limit, 500))
        try:
            return list_connections(limit)
        except Exception as e:
            if mihomo_running():
                return {'error': f'读取连接失败: {e}'}
            return {'error': '代理未运行'}
    elif name == 'node_health':
        return node_health()
    elif name == 'download_proxy':
        return download_proxy(args)
    elif name == 'doctor':
        return doctor()
    elif name == 'probe_route':
        return probe_route(args)
    elif name == 'server_metrics':
        return server_metrics(args)
    elif name == 'list_servers':
        # 与 Rust AppConfig::active_server 对齐：activeServerId 优先，缺省取首项
        cfg = read_config()
        if 'error' in cfg:
            return {'error': cfg['error']}
        servers = cfg.get('servers', [])
        active_id = cfg.get('activeServerId') or (servers[0].get('id') if servers else None)
        return {'activeServerId': active_id,
                'servers': [{'id': s.get('id'), 'name': s.get('name'),
                             'host': s.get('host'), 'port': s.get('port'),
                             'user': s.get('user'), 'auth': s.get('auth'),
                             'active': s.get('id') == active_id} for s in servers]}
    elif name == 'select_server':
        # 与 Rust 侧 select_ssh_server 行为对齐：切 activeServerId 并同步 ssh* 旧字段
        sid = _str_arg(args, 'id')
        if not sid:
            return {'error': 'id is required（用 list_servers 看可用 id）'}
        cfg = read_config()
        if 'error' in cfg:
            return {'error': cfg['error']}
        target = next((s for s in cfg.get('servers', []) if s.get('id') == sid), None)
        if not target:
            return {'error': f'服务器不存在: {sid}（用 list_servers 看可用 id）'}
        cfg['activeServerId'] = target['id']
        cfg['sshHost'] = target.get('host')
        cfg['sshPort'] = target.get('port', 22)
        cfg['sshUser'] = target.get('user', 'root')
        cfg['sshAuth'] = target.get('auth', 'password')
        cfg['sshPrivateKey'] = target.get('keyPath')
        write_config(cfg)
        return {'ok': True, 'message': f'已切换到服务器 {target.get("name")}（{target.get("host")}）',
                'activeServerId': target['id']}
    elif name == 'restore_network':
        r = _cli('recover')
        return {'ok': True, 'message': r.get('message', '已执行恢复正常网络'), 'status': r.get('status')}
    elif name == 'ssh_exec':
        # 参数健壮化：timeout_secs 可能是字符串/非法值，直接 int() 会抛异常
        try:
            to = int((args or {}).get('timeout_secs', 15))
        except (TypeError, ValueError):
            to = 15
        to = max(1, min(to, 120))
        return ssh_exec(_str_arg(args, 'command'), to)
    elif name == 'guide':
        return {'guide': SERVER_INSTRUCTIONS}
    return {'error': f'unknown tool {name}'}


def list_free_models_impl(args):
    ledger = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          'docs', 'free_models.json')
    if not os.path.exists(ledger):
        return {'error': '台账不存在，请先运行 scripts/openrouter_free_models.py 刷新'}
    with open(ledger) as f:
        snap = json.load(f)
    vendor = _str_arg(args, 'vendor') or None
    models = [m for m in snap.get('models', [])
              if not vendor or m['vendor'].lower() == vendor.lower()]
    return {
        'updated_at': snap.get('updated_at'),
        'free_count': len(models),
        'total_models': snap.get('total_models'),
        'models': models,
    }


def handle_message(msg):
    """处理单条 JSON-RPC 消息，返回响应 dict（无 id 的通知返回 None）。"""
    method = msg.get('method', '')
    msg_id = msg.get('id')
    if method == 'initialize':
        return {'jsonrpc': '2.0', 'id': msg_id, 'result': {
            'protocolVersion': '2025-06-18',
            'capabilities': {'tools': {}, 'instructions': {}},
            'instructions': SERVER_INSTRUCTIONS,
            'serverInfo': {'name': 'magic-agent', 'version': '0.1.0'}}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': msg_id, 'result': {'tools': TOOLS}}
    if method == 'tools/call':
        params = msg.get('params', {})
        tool_name = params.get('name', '')
        # 统一兜底：客户端可能传 "arguments": null（key 存在但值为 None），
        # 此时 params.get('arguments', {}) 会返回 None，导致 call_tool 内 args.get 崩溃。
        tool_args = params.get('arguments')
        if not isinstance(tool_args, dict):
            tool_args = {}
        try:
            result = call_tool(tool_name, tool_args)
        except Exception as e:
            result = {'error': str(e)}
        return {'jsonrpc': '2.0', 'id': msg_id,
                'result': {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}]}}
    if method == 'notifications/initialized':
        return None
    return {'jsonrpc': '2.0', 'id': msg_id,
            'error': {'code': -32601, 'message': 'method not found'}}


def main():
    """入口：默认 stdio；`--http [port]` 启动本地 HTTP 桥接（供 WorkBuddy 等 HTTP MCP 客户端接入）。"""
    if '--http' in sys.argv:
        idx = sys.argv.index('--http')
        port = 19092
        if idx + 1 < len(sys.argv):
            try:
                port = int(sys.argv[idx + 1])
            except ValueError:
                pass
        serve_http(port)
        return
    # MCP stdio JSON-RPC 循环
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle_message(msg)
        if resp is not None:
            print(json.dumps(resp, ensure_ascii=False), flush=True)


def create_http_server(port=19092):
    """创建本地 HTTP 桥接服务器；端口可注入，便于测试。"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    token = HTTP_BRIDGE_TOKEN or load_http_bridge_token()
    bound_ports = [port]

    class Handler(BaseHTTPRequestHandler):
        server_version = 'magic-agent-extension/0.1'

        def _origin_allowed(self):
            origin = self.headers.get('Origin')
            if origin is None:
                return True
            return origin in (
                f'http://127.0.0.1:{bound_ports[0]}',
                f'http://localhost:{bound_ports[0]}',
                f'http://[::1]:{bound_ports[0]}',
            )

        def _authenticated(self):
            return self.headers.get('Authorization', '') == 'Bearer ' + token

        # v0.5.1 安全收紧：不再用「没有 Origin」当免鉴权理由——
        # 本机任意进程都可以发不带 Origin 的请求。除只读的 /health 外，
        # /extension 与 /rpc 一律要求 Bearer token（token 文件 0600）。

        def _send(self, code, body, ctype='application/json'):
            try:
                self.send_response(code)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(body)))
                origin = self.headers.get('Origin')
                if origin and self._origin_allowed():
                    self.send_header('Access-Control-Allow-Origin', origin)
                    self.send_header('Vary', 'Origin')
                    self.send_header('Access-Control-Allow-Headers', 'Content-Type, Authorization')
                    self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _read_body(self):
            try:
                length = int(self.headers.get('Content-Length', '0') or '0')
            except ValueError:
                return b''
            return self.rfile.read(length) if length > 0 else b''

        def do_OPTIONS(self):
            if not self._origin_allowed():
                self._send(403, b'forbidden origin', ctype='text/plain')
                return
            self._send(204, b'', ctype='text/plain')

        def do_GET(self):
            path = self.path.rstrip('/')
            # /health 只返回 {ok:true}，无任何信息/操作，保留给探活工具
            if path in ('', '/health'):
                self._send(200, json.dumps({'ok': True, 'server': 'magic-agent'}).encode())
                return
            if not self._authenticated():
                self._send(401, b'bearer token required', ctype='text/plain')
                return
            if path == '/extension':
                self._send(200, json.dumps({'ok': True, 'server': 'magic-agent'}).encode())
            else:
                self._send(404, b'not found', ctype='text/plain')

        def do_POST(self):
            if not self._origin_allowed():
                self._send(403, b'forbidden origin', ctype='text/plain')
                return
            if not self._authenticated():
                self._send(401, b'bearer token required', ctype='text/plain')
                return
            if self.path.rstrip('/') not in ('/extension', '/rpc'):
                self._send(404, b'not found', ctype='text/plain')
                return
            raw = self._read_body()
            try:
                msg = json.loads(raw.decode('utf-8'))
            except (json.JSONDecodeError, UnicodeDecodeError):
                self._send(400, b'invalid json', ctype='text/plain')
                return
            resp = handle_message(msg)
            if resp is None:
                self._send(202, b'', ctype='text/plain')
                return
            self._send(200, json.dumps(resp, ensure_ascii=False).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    bound_ports[0] = server.server_address[1]
    server.daemon_threads = True
    return server


def serve_http(port=19092):
    """本地 HTTP 桥接：把 HTTP 请求转成 JSON-RPC 调 handle_message。"""
    try:
        server = create_http_server(port)
    except OSError as e:
        print(f'[magic-agent-extension] 无法绑定 127.0.0.1:{port}: {e}', file=sys.stderr)
        sys.exit(1)
    print(f'[magic-agent-extension] HTTP bridge listening on http://127.0.0.1:{port}/extension', file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
