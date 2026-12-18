<template>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="brand">
        <div class="brand-mark"></div>
        <div>
          <div class="brand-name">尊者网络管理</div>
          <div class="brand-sub">Network Manager</div>
        </div>
      </div>
      <nav class="nav">
        <button v-for="item in navs" :key="item.id" class="nav-item" :class="{ active: view === item.id }" @click="view = item.id">
          <span class="nav-icon">{{ item.icon }}</span>
          <span>{{ item.label }}</span>
        </button>
      </nav>
      <div class="sidebar-status">
        <div class="dot" :class="{ on: status?.proxyRunning }"></div>
        <div>
          <div class="sidebar-status-title">{{ status?.proxyRunning ? '代理运行中' : '代理已停止' }}</div>
          <div class="sidebar-status-sub">{{ status && status.proxyRunning ? `端口 ${status.proxyPort}` : '未启动' }}</div>
        </div>
      </div>
    </aside>
    <main class="main">
      <Dashboard v-if="view === 'dashboard'" :status="status" :config="config" :proxy-busy="proxyBusy" :proxy-error="proxyError" :dns="dns" :dns-busy="dnsBusy" @start="startProxy" @recover="recoverNetwork" @check-dns="checkDns" @repair-dns="repairDns" @nav="view = $event" />
      <AppsView v-else-if="view === 'apps'" :apps="apps" :nodes="config?.nodes || []" @change="applyApps" @refresh="refreshApps" />
      <ServersView v-else-if="view === 'servers'" :config="config" @update="saveConfig" @select-server="selectSshServer" @delete-server="deleteSshServer" @nav="view = 'ssh'" />
      <ServerDashboard v-else-if="view === 'server-dashboard'" :config="config" @goto-servers="view = 'servers'" />
      <DomainRulesView v-else-if="view === 'domain-rules'" :config="config" @update="saveDomainRules" />
      <ConnectionsView v-else-if="view === 'connections'" :config="config" />
      <SshView v-else-if="view === 'ssh'" :config="config" @saved="onSshSaved" />
      <SettingsView v-else-if="view === 'settings'" :config="config" @update="saveConfig" />
    </main>
  </div>
</template>
<script setup>
import { ref, onMounted, onUnmounted } from 'vue';
import { invoke } from '@tauri-apps/api/core';
import { toast } from './toast.js';
import { checkUpdate as checkAppUpdate } from './updater.js';

import Dashboard from './components/Dashboard.vue';
import AppsView from './components/AppsView.vue';
import ServersView from './components/ServersView.vue';
import ServerDashboard from './components/ServerDashboard.vue';
import DomainRulesView from './components/DomainRulesView.vue';
import ConnectionsView from './components/ConnectionsView.vue';
import SshView from './components/SshView.vue';
import SettingsView from './components/SettingsView.vue';

const view = ref('dashboard');
const status = ref(null);
const config = ref(null);
const apps = ref([]);
const proxyBusy = ref(false);
const proxyError = ref('');
// v0.4.2 DNS 健康：App 侧持有唯一一份状态，Dashboard 只读展示 + 触发。
// 为什么放在 App 而不是 Dashboard：自动启动代理前要先确认 DNS 能用，
// 这一步必须在 App 层做（否则每次开 App 都会先接管再报错）。
const dns = ref(null);
const dnsBusy = ref(false);
const navs = [
  { id: 'dashboard', label: '总览', icon: '⌂' },
  { id: 'connections', label: '实时连接', icon: '⇅' },
  { id: 'apps', label: '软件分流', icon: '◎' },
  { id: 'domain-rules', label: '域名分流', icon: '⇄' },
  { id: 'servers', label: '云服务器', icon: '⛁' },
  { id: 'server-dashboard', label: '服务器仪表盘', icon: '▤' },
  { id: 'ssh', label: '控制台', icon: '❯' },
  { id: 'settings', label: '设置', icon: '⚙' },
];

async function refresh() {
  // 轻量刷新：只拉状态和配置，不扫描 App（scan_apps 是重操作，放 refreshApps 单独做）
  try {
    const [s, c] = await Promise.all([invoke('get_status'), invoke('get_config')]);
    status.value = s;
    config.value = c;
    // P0-4 崩溃自愈提示：后端一次性下发（读取即清空），toast 告知用户
    if (s.selfHealNotice) {
      toast(s.selfHealNotice, 'warn');
    }
  } catch (e) {
    console.error('refresh failed', e);
  }
}
async function refreshApps() {
  try {
    const fresh = await invoke('scan_apps');
    // 只刷新运行状态，保留用户正在编辑但尚未保存的 mode/node/confirmed，
    // 避免 5 秒轮询把用户刚切换的下拉框值冲回旧值
    const byId = new Map(apps.value.map(a => [a.id, a]));
    apps.value = fresh.map(f => {
      const old = byId.get(f.id);
      if (old) {
        f.mode = old.mode;
        f.node = old.node;
        f.confirmed = old.confirmed;
      }
      return f;
    });
  } catch (e) {
    console.error('scan apps failed', e);
  }
}
async function startProxy() {
  if (proxyBusy.value) return;
  proxyBusy.value = true;
  proxyError.value = '';
  try {
    await invoke('start_proxy');
    await refresh();
    toast('已开启分流', 'success');
  } catch (e) {
    proxyError.value = '开启失败：' + String(e);
    console.error('start proxy failed', e);
  } finally {
    proxyBusy.value = false;
  }
}
// v0.5.0：恢复正常网络 —— 任何时候可点；关代理、清 PAC、修 DNS，并真实探测能否上网。
async function recoverNetwork() {
  if (proxyBusy.value) return;
  proxyBusy.value = true;
  proxyError.value = '';
  try {
    const msg = await invoke('recover_network');
    toast(msg, 'success');
  } catch (e) {
    proxyError.value = '恢复失败：' + String(e);
    console.error('recover network failed', e);
  } finally {
    proxyBusy.value = false;
  }
  await refresh();
  await checkDns();
}
async function checkDns() {
  if (dnsBusy.value) return;
  dnsBusy.value = true;
  try {
    dns.value = await invoke('check_dns');
  } catch (e) {
    console.error('check dns failed', e);
    dns.value = { ok: false, servers: [], failing: [], note: '检测失败：' + e, lookedPinned: false, manualServices: [] };
  } finally {
    dnsBusy.value = false;
  }
}

async function repairDns() {
  if (dnsBusy.value) return;
  dnsBusy.value = true;
  try {
    const msg = await invoke('repair_dns');
    toast(msg, 'success');
  } catch (e) {
    toast('修复 DNS 失败：' + e, 'error');
  } finally {
    dnsBusy.value = false;
  }
  await checkDns();
  await refresh();
}

async function applyApps(list) {
  if (!config.value) return;
  // 只把"用户明确设为代理"的软件标记为已确认；直连的保持原有 confirmed 状态，
  // 避免一次"保存并应用"把所有未设置的软件都误标为 confirmed，导致规则表爆炸。
  const prevConfirmed = new Set((config.value.apps || []).filter(a => a.confirmed).map(a => a.id));
  config.value.apps = list.map(a => ({
    id: a.id,
    mode: a.mode,
    confirmed: a.mode === 'proxy' || prevConfirmed.has(a.id),
    node: a.node || null,
  }));
  try {
    await invoke('save_config', { config: config.value });
    toast('已保存并应用分流规则');
  } catch (e) {
    toast('保存失败：' + e, 'error');
  }
  await refresh();
}
async function saveConfig(patch) {
  if (!config.value) return;
  const previous = config.value;
  config.value = { ...config.value, ...patch };
  try {
    await invoke('save_config', { config: config.value });
    return true;
  } catch (e) {
    // 后端返回 Err（如规则热更新失败）必须让用户看到，否则用户以为已保存
    config.value = previous;
    toast('保存失败：' + e, 'error');
    return false;
  }
}

async function saveDomainRules(patch) {
  const ok = await saveConfig(patch);
  if (ok) await refresh();
  return ok;
}
function onSshSaved(next) {
  config.value = { ...config.value, ...next };
}
let timer;
async function selectSshServer(serverId) {
  try {
    const server = await invoke('select_ssh_server', { serverId });
    config.value = {
      ...config.value,
      activeServerId: server.id,
      sshHost: server.host,
      sshPort: server.port,
      sshUser: server.user,
      sshAuth: server.auth,
      sshPassword: null,
      sshPrivateKey: server.keyPath || null,
    };
    view.value = 'ssh';
  } catch (e) {
    toast('选择服务器失败：' + e, 'error');
  }
}
async function deleteSshServer(serverId) {
  try {
    await invoke('delete_ssh_server', { serverId });
    await refresh();
  } catch (e) {
    toast('删除服务器失败：' + e, 'error');
  }
}
// 启动时不自动检查更新：检查更新只在设置页手动触发，避免一开就查本地/GitHub。

onMounted(async () => {
  // 先拉轻量数据（状态+配置），界面立即可用。
  await refresh();
  // v0.4.2：先做 DNS 体检——DNS 坏了就谈不上网，更不能"自动接管"把故障叠起来。
  await checkDns();

  // v0.5.0：打开 App 只做只读检查 —— 绝不自动开启代理、不自动改系统网络。
  // 如果上次异常退出留下"内核不在但系统代理还开着"，后端会在启动时自动恢复正常并提示。

  // App 扫描放后台异步跑，不阻塞首屏
  refreshApps();
  // v0.5.1：启动时静默检查更新（有新版本才弹一次确认；用户点"否"会跳过该版本，不再打扰）
  setTimeout(() => {
    checkAppUpdate({ manual: false }).catch((e) => console.error('auto update check failed', e));
  }, 3000);
  // 定时器只做轻量状态轮询；只有停留在软件分流页时才刷新 App 运行状态
  let tick = 0;
  timer = setInterval(() => {
    refresh();
    if (view.value === 'apps') refreshApps();
    // DNS 每 ~60 秒复检一次：网络切换（换个 Wi-Fi / 拔网线）后能及时发现
    if (++tick % 12 === 0) checkDns();
  }, 5000);
});
onUnmounted(() => clearInterval(timer));
</script>
