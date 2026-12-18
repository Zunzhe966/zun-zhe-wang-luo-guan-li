# -*- coding: utf-8 -*-
"""v0.5.0 精简后的回归测试。

核心原则（用户真机事故教训）：
- 状态/启停/恢复只有一套核心（Rust core.rs）；MCP 只是适配层，必须委托给它，不能自己再实现一份。
- 工具表只保留用户真实需要的功能；账本、巡检、PAC、入口模式都已删除。
- HTTP 桥的安全边界不能丢（跨站必须拒绝，原生客户端保持兼容）。
"""
import importlib.util
import json
import pathlib
import sys
import threading
from http.client import HTTPConnection

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'mcp'))

spec = importlib.util.spec_from_file_location('magic_server', ROOT / 'mcp' / 'server.py')
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)


def test_server_metrics_include_identity_like_rust_consumer_expects(monkeypatch):
    monkeypatch.setattr(server, '_active_server', lambda: {
        'name': 'prod-1', 'host': '203.0.113.10', 'user': 'root', 'port': 22,
        'auth': 'password',
    })
    monkeypatch.setattr(server, 'ssh_exec', lambda cmd, timeout_secs=15: (
        '---CPU---\n%Cpu(s): 5.0 us, 95.0 id\n'
        '---MEM---\nMem: 1000 500 100 0 0 400\n'
        '---DISK---\n/dev/vda1 50G 20G 30G 40% /\n'
        '---LOAD---\n0.10 0.20 0.30 1/10 1\n'
        '---UPTIME---\nup 1 day\n'
        '---NET---\neth0: 1 0 0 0 0 0 0 0 2 0 0 0 0 0 0 0\n',
        '', 0,
    ))

    result = server.server_metrics({})

    assert result['server'] == {
        'name': 'prod-1', 'host': '203.0.113.10', 'user': 'root',
    }
    assert result['cpu_usage_pct'] == 5.0
    assert result['mem_usage_pct'] == 50.0
    assert result['disk_usage_pct'] == '40'
    assert result['net_eth0_tx_bytes'] == 2.0


def test_tools_expose_input_schema_for_mcp_clients():
    tools = {tool['name']: tool for tool in server.TOOLS}

    assert tools['switch_node']['inputSchema'] == {
        'type': 'object',
        'properties': {'name': {'type': 'string'}},
        'required': ['name'],
        'additionalProperties': False,
    }
    assert tools['ssh_exec']['inputSchema']['properties']['command']['type'] == 'string'
    assert tools['ssh_exec']['inputSchema']['properties']['timeout_secs']['type'] == 'integer'
    assert tools['server_metrics']['inputSchema'] == {
        'type': 'object', 'properties': {}, 'additionalProperties': False,
    }
    # 每个工具都必须有 schema，否则 MCP 客户端会拒收工具表
    for tool in server.TOOLS:
        assert 'inputSchema' in tool, tool['name']


def test_trimmed_tool_list_has_no_removed_features():
    names = {t['name'] for t in server.TOOLS}
    assert names == {
        'status', 'start_proxy', 'stop_proxy', 'list_nodes', 'switch_node',
        'list_apps', 'set_app_mode', 'check_network', 'check_update', 'apply_update',
        'list_domain_rules', 'add_domain_rule', 'remove_domain_rule',
        'fetch_subscription', 'test_node_delay', 'list_free_models', 'list_connections',
        'node_health', 'download_proxy', 'doctor', 'probe_route', 'server_metrics',
        'list_servers', 'select_server', 'ssh_exec', 'restore_network', 'guide',
    }
    for removed in ('audit_network', 'remove_privileged_helper', 'set_system_proxy',
                    'reapply_takeover'):
        assert removed not in names


def test_status_delegates_to_core_cli(monkeypatch):
    monkeypatch.setattr(server, 'app_status', lambda: {
        'running': True, 'proxyPort': 7891, 'nodes': 2,
        'selectedNode': 'n1', 'systemProxy': True,
    })
    monkeypatch.setattr(server, '_dns_check', lambda: {'ok': True, 'note': 'ok', 'servers': ['1.1.1.1']})

    result = server.call_tool('status', {})

    assert result['running'] is True
    assert result['systemProxy'] is True
    assert result['dnsOk'] is True
    assert 'openLedger' not in result and 'entryMode' not in result and 'drift' not in result


def test_start_and_stop_delegate_to_core(monkeypatch):
    calls = []

    def fake_cli(*args, **kwargs):
        calls.append(args)
        return {'ok': True, 'status': {'running': args[0] == 'start'}}

    monkeypatch.setattr(server, '_cli', fake_cli)

    started = server.call_tool('start_proxy', {})
    assert started['ok'] is True
    assert calls[-1] == ('start',)

    stopped = server.call_tool('stop_proxy', {})
    assert stopped['ok'] is True
    assert calls[-1] == ('stop',)


def test_start_proxy_surfaces_core_failure(monkeypatch):
    monkeypatch.setattr(server, '_cli', lambda *a, **k: {'ok': False, 'error': '没有节点'})

    result = server.call_tool('start_proxy', {})

    assert result['ok'] is False
    assert '没有节点' in result['message']


def test_restore_network_delegates_to_core_recover(monkeypatch):
    monkeypatch.setattr(server, '_cli', lambda *a, **k: {
        'ok': True, 'message': '网络已恢复正常', 'status': {'running': False},
    })

    result = server.call_tool('restore_network', {})

    assert result['ok'] is True
    assert '恢复正常' in result['message']


def test_rule_reload_uses_cli_reload(monkeypatch):
    monkeypatch.setattr(server, 'mihomo_running', lambda: False)
    assert server._rule_reload_result({}, '已保存')['ok'] is True

    monkeypatch.setattr(server, 'mihomo_running', lambda: True)
    monkeypatch.setattr(server, '_cli', lambda *a, **k: {'ok': True})
    assert server._rule_reload_result({}, '已保存')['ok'] is True

    monkeypatch.setattr(server, '_cli', lambda *a, **k: {'ok': False, 'error': 'boom'})
    r = server._rule_reload_result({}, '已保存')
    assert r['ok'] is False
    assert '热更新' in r['message']


def test_domain_rule_validation_and_persist(monkeypatch):
    cfg = {'nodes': [], 'selectedNode': None, 'apps': [], 'domainRules': []}
    monkeypatch.setattr(server, 'read_config', lambda: json.loads(json.dumps(cfg)))
    monkeypatch.setattr(server, 'mihomo_running', lambda: False)
    saved = {}

    def fake_write(value):
        saved['cfg'] = json.loads(json.dumps(value))

    monkeypatch.setattr(server, 'write_config', fake_write)

    bad = server.call_tool('add_domain_rule', {'domain': 'bad\n' + 'x', 'target': 'proxy'})
    assert 'error' in bad

    r = server.call_tool('add_domain_rule', {'domain': 'openai.com', 'target': 'proxy', 'reason': 'test'})
    assert r['ok'] is True
    assert saved['cfg']['domainRules'][0]['domain'] == 'openai.com'


def test_doctor_reports_problems(monkeypatch):
    monkeypatch.setattr(server, 'app_status', lambda: {
        'running': True, 'systemProxy': False, 'nodes': 1, 'selectedNode': 'n1',
    })
    monkeypatch.setattr(server, '_dns_check', lambda: {'ok': False, 'note': 'DNS 不通', 'servers': []})

    result = server.doctor()

    assert result['ok'] is False
    assert result['checks']['dnsOk'] is False
    assert any('DNS' in p for p in result['problems'])


# ── HTTP 桥安全边界（保留）────────────────────────────────────────────

def test_http_bridge_rejects_foreign_origin_and_requires_bearer_token(monkeypatch):
    token = 'a' * 64
    monkeypatch.setattr(server, 'HTTP_BRIDGE_TOKEN', token)
    httpd = server.create_http_server(0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]
    try:
        conn = HTTPConnection('127.0.0.1', port, timeout=5)
        body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).encode()
        conn.request('POST', '/extension', body=body, headers={
            'Content-Type': 'application/json',
            'Origin': 'https://evil.example',
            'Authorization': 'Bearer ' + token,
        })
        blocked = conn.getresponse()
        assert blocked.status == 403
        blocked.read()
        conn.close()

        conn = HTTPConnection('127.0.0.1', port, timeout=5)
        conn.request('POST', '/extension', body=body, headers={
            'Content-Type': 'application/json',
            'Origin': f'http://127.0.0.1:{port}',
        })
        denied = conn.getresponse()
        assert denied.status == 401
        denied.read()
        conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_http_bridge_allows_native_health_without_origin_or_token(monkeypatch):
    """Launcher 和原生客户端没有 Origin；/health 必须保持无鉴权可探测。"""
    monkeypatch.setattr(server, 'HTTP_BRIDGE_TOKEN', 'a' * 64)
    httpd = server.create_http_server(0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]
    try:
        conn = HTTPConnection('127.0.0.1', port, timeout=5)
        conn.request('GET', '/health')
        response = conn.getresponse()
        assert response.status == 200
        assert json.loads(response.read())['ok'] is True
        conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_http_bridge_requires_token_even_without_origin(monkeypatch):
    """v0.5.1 安全收紧：无 Origin 不再免鉴权（本机任意进程都能伪造无 Origin 请求）。"""
    token = 'a' * 64
    monkeypatch.setattr(server, 'HTTP_BRIDGE_TOKEN', token)
    httpd = server.create_http_server(0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]
    try:
        body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).encode()
        conn = HTTPConnection('127.0.0.1', port, timeout=5)
        conn.request('POST', '/extension', body=body, headers={'Content-Type': 'application/json'})
        denied = conn.getresponse()
        assert denied.status == 401
        denied.read()
        conn.close()

        conn = HTTPConnection('127.0.0.1', port, timeout=5)
        conn.request('POST', '/extension', body=body, headers={
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + token,
        })
        response = conn.getresponse()
        assert response.status == 200
        payload = json.loads(response.read())
        assert payload['result']['tools']
        conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_installed_app_version_reads_info_plist(monkeypatch, tmp_path):
    import plistlib
    bundle = tmp_path / '尊者网络管理.app' / 'Contents'
    bundle.mkdir(parents=True)
    with open(bundle / 'Info.plist', 'wb') as f:
        plistlib.dump({'CFBundleShortVersionString': '0.5.1'}, f)
    monkeypatch.setattr(server, '_APP_BUNDLES', [str(tmp_path / '尊者网络管理.app')])
    assert server.installed_app_version() == '0.5.1'


def test_check_update_compares_installed_version(monkeypatch):
    monkeypatch.setattr(server, 'read_config', lambda: {'updateChannel': 'github'})
    monkeypatch.setattr(server, 'installed_app_version', lambda: '0.5.0')
    monkeypatch.setattr(server, '_fetch_update_json', lambda url, channel, timeout=20: (
        {'version': '0.5.1', 'notes': 'fix'}, ''))
    r = server.call_tool('check_update', {})
    assert r['currentVersion'] == '0.5.0'
    assert r['available'] is True
    assert r['latestVersion'] == '0.5.1'

    monkeypatch.setattr(server, '_fetch_update_json', lambda url, channel, timeout=20: (
        {'version': '0.5.0', 'notes': ''}, ''))
    assert server.call_tool('check_update', {})['available'] is False


def test_update_download_openers_prefer_direct_then_proxy(monkeypatch):
    monkeypatch.setattr(server, 'mihomo_running', lambda: False)
    labels = [x[0] for x in server._update_openers()]
    assert labels == ['direct']
    monkeypatch.setattr(server, 'mihomo_running', lambda: True)
    labels = [x[0] for x in server._update_openers()]
    assert labels == ['direct', 'proxy']


def test_write_config_uses_cross_process_lock(monkeypatch, tmp_path):
    import fcntl
    cfg_path = tmp_path / 'config.json'
    monkeypatch.setattr(server, 'CONFIG_PATH', str(cfg_path))
    cfg = {'nodes': [], 'servers': [], 'apps': [], 'domainRules': []}
    server.write_config(cfg)
    assert (tmp_path / 'config.json.lock').exists()
    assert json.loads(cfg_path.read_text())['nodes'] == []

    held = open(str(cfg_path) + '.lock', 'a+')
    fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        try:
            server.write_config(cfg, lock_timeout=0.2)
            raise AssertionError('应当因锁被占用而失败')
        except RuntimeError as e:
            assert '写入' in str(e)
    finally:
        fcntl.flock(held.fileno(), fcntl.LOCK_UN)
        held.close()


def test_find_verify_python_returns_empty_when_no_candidate_has_cryptography(monkeypatch):
    """没有可用的 cryptography 时必须明确返回空，让 apply_update 安全取消而不是崩。"""
    class R:
        returncode = 1
    monkeypatch.setattr(server.subprocess, 'run', lambda *a, **k: R())
    assert server._find_verify_python() == ''
