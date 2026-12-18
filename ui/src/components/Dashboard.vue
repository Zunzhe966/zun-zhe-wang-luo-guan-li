<template>
  <div class="page">
    <header class="page-head">
      <div>
        <h1>总览</h1>
        <p>代理引擎与应用分流状态</p>
      </div>
      <div class="head-actions">
        <button v-if="!status?.proxyRunning" class="btn primary" :disabled="proxyBusy" @click="$emit('start')">{{ proxyBusy ? '正在启动…' : '启动代理' }}</button>
        <button v-else class="btn danger" :disabled="proxyBusy" @click="$emit('stop')">{{ proxyBusy ? '正在停止…' : '停止代理' }}</button>
        <!-- P1-4 一键还原：接管生效中（有未结账本）才可见，按账本把系统代理归还给接管前 -->
        <button v-if="status?.openLedger" class="btn" :disabled="restoring" @click="restoreNetwork" :title="'停止内核，并按接管账本把系统代理逐服务还原为接管前原值'">{{ restoring ? '正在还原…' : '一键还原' }}</button>
      </div>
      <div v-if="proxyError" class="proxy-error" role="alert">{{ proxyError }}</div>
    </header>
    <!-- v0.4.2 DNS 健康闸门：DNS 坏了就别谈分流。这是真机事故的教训——
         「Wi-Fi 已连接却打不开网页」绝大多数不是代理的问题，是 DNS 被钉死了。 -->
    <div v-if="dns && !dns.ok" class="dns-banner" role="alert">
      <div class="drift-text">
        <strong>DNS 解析异常：这不是代理的问题</strong>
        <span>{{ dns.note }}</span>
        <span v-if="dns.manualServices && dns.manualServices.length">
          被手工写死 DNS 的网络服务：{{ dns.manualServices.join('、') }}（改回「自动获取」即可恢复）
        </span>
        <span v-else>当前 DNS 服务器：{{ (dns.servers || []).join('、') || '无' }}</span>
      </div>
      <div class="drift-actions">
        <button class="btn small primary" :disabled="dnsBusy" @click="$emit('repair-dns')">{{ dnsBusy ? '处理中…' : '修复 DNS' }}</button>
        <button class="btn small" :disabled="dnsBusy" @click="$emit('check-dns')">重新检测</button>
      </div>
    </div>
    <!-- P1-4 漂移巡检黄条：接管期间系统代理被外部改动，处置权在用户 -->
    <div v-if="status?.drift" class="drift-banner" role="alert">
      <div class="drift-text">
        <strong>接管期间系统代理被外部改动</strong>
        <span>{{ status.drift.services.join('、') }} 已不再指向本程序端口（巡检约每 5 分钟一次）。</span>
      </div>
      <div class="drift-actions">
        <button class="btn small primary" :disabled="reapplying" @click="reapplyTakeover">{{ reapplying ? '归位中…' : '重新归位' }}</button>
        <button class="btn small" @click="acceptDrift">接受现状</button>
      </div>
    </div>
    <!-- 第三方代理清理：启动网络管理前，把系统里其他代理全部关掉，回到干净状态 -->
    <section class="panel" v-if="foreignProxies.length || cleanedNotice">
      <div class="panel-head">
        <h2>第三方代理</h2>
        <button class="btn small" :disabled="cleaning" @click="refreshForeign">{{ cleaning ? '清理中…' : '重新检测' }}</button>
      </div>
      <p class="muted" v-if="cleanedNotice">✓ {{ cleanedNotice }}</p>
      <template v-if="foreignProxies.length">
        <p class="muted">检测到以下第三方代理正在运行，启动时会自动关闭它们，让系统回到干净状态：</p>
        <ul class="foreign-list">
          <li v-for="(p, i) in foreignProxies" :key="i">{{ p }}</li>
        </ul>
        <button class="btn primary" :disabled="cleaning" @click="cleanNow">立即清理并恢复干净状态</button>
      </template>
    </section>
    <!-- v0.4.2 分流入口：说清"到底哪些流量会经过代理"，别再让用户以为整机被劫持 -->
    <section class="panel">
      <div class="panel-head">
        <h2>分流入口与网络健康</h2>
        <button class="btn small" :disabled="dnsBusy" @click="$emit('check-dns')">{{ dnsBusy ? '检测中…' : '重新检测' }}</button>
      </div>
      <div class="health-grid">
        <div class="health-item">
          <div class="stat-label">DNS 解析</div>
          <div class="stat-value" :class="dns ? (dns.ok ? 'good' : 'warn') : ''">
            {{ dnsBusy ? '检测中…' : (dns ? (dns.ok ? '正常' : '异常') : '未检测') }}
          </div>
          <div class="stat-sub">
            <template v-if="dns && dns.ok">服务器：{{ (dns.servers || []).join('、') || '—' }}</template>
            <template v-else-if="dns">域名无法解析，任何代理都救不了；先修 DNS</template>
            <template v-else>点「重新检测」查看能否把域名翻成 IP</template>
          </div>
          <button v-if="dns && !dns.ok" class="btn small danger" :disabled="dnsBusy" @click="$emit('repair-dns')">修复 DNS（改回自动获取）</button>
        </div>
        <div class="health-item">
          <div class="stat-label">流量入口（{{ entryModeLabel }}）</div>
          <template v-if="entryMode === 'off'">
            <div class="stat-value" :class="{ good: status?.proxyRunning }">{{ status?.proxyRunning ? '内核运行中' : '未启动' }}</div>
            <div class="stat-sub">
              不改任何系统网络设置：只开本地端口 7892（直连）/ 7893（节点）/ 7891（按规则）。
              空闲时想用代理，把请求主动指向这些端口即可。
            </div>
            <button class="btn small" @click="$emit('nav', 'settings')">切换入口模式</button>
          </template>
          <template v-else-if="entryMode === 'pac'">
            <div class="stat-value" :class="{ good: status?.systemProxy }">{{ status?.systemProxy ? '名单内走代理' : '未接管' }}</div>
            <div class="stat-sub">
              命中 {{ whitelistCount }} 个域名才进 127.0.0.1:7891，其余物理直连；代理不可用时自动回退直连（fail-open）。
              <span v-if="whitelistCount === 0" style="color: var(--orange);">白名单为空，请先在「域名分流」里添加目标为代理的规则。</span>
            </div>
            <button class="btn small" @click="$emit('nav', 'domain-rules')">配置白名单</button>
          </template>
          <template v-else>
            <div class="stat-value" :class="{ good: status?.systemProxy }">{{ status?.systemProxy ? '已接管' : '未接管' }}</div>
            <div class="stat-sub">
              全局系统代理指向 127.0.0.1:{{ status?.proxyPort ?? 7891 }}：所有走系统代理的流量进内核按规则分流。
              「按软件分流」依赖此模式。断电/崩溃残留由登录自愈清除。
            </div>
            <button class="btn small" @click="$emit('nav', 'settings')">切换入口模式</button>
          </template>
        </div>
      </div>
      <p class="muted" style="margin-top: 10px;">
        分不分流由入口模式决定：<strong>默认只开本地端口，不碰系统设置</strong>；仅在你选择「白名单 PAC」或「全局系统代理」时才写入系统网络设置。
      </p>
    </section>
    <!-- P1-1 网络体检：只读看清本机网络秩序现状，不改任何状态 -->
    <section class="panel">
      <div class="panel-head">
        <h2>网络体检</h2>
        <button class="btn small" :disabled="auditing" @click="runAudit">{{ auditing ? '体检中…' : '开始体检' }}</button>
      </div>
      <p class="muted">只读检查第三方代理、端口占用、崩溃残留、路由 / DNS / PAC，不会改动任何设置。</p>
      <template v-if="audit">
        <p class="muted">结论：<strong>{{ audit.summary }}</strong>（{{ auditTimeText }}）</p>
        <ul class="foreign-list" v-if="audit.foreignProcs?.length || audit.portConflicts?.length || audit.staleProxy?.detected || audit.ownPortLanExposed?.length || audit.pacEnabled === 'yes' || audit.openLedger">
          <li v-for="(p, i) in (audit.foreignProcs || [])" :key="'f' + i">第三方代理：{{ p }}</li>
          <li v-for="(c, i) in (audit.portConflicts || [])" :key="'c' + i">端口 {{ c.port }} 被 {{ c.holderCommand }} (PID {{ c.holderPid }}) 占用</li>
          <li v-for="(s, i) in (audit.ownPortLanExposed || [])" :key="'l' + i">端口 {{ s.port }} 对局域网暴露（{{ s.command }}）</li>
          <li v-if="audit.staleProxy?.detected">系统代理残留：{{ audit.staleProxy.detail }}</li>
          <li v-if="audit.pacEnabled === 'yes'">PAC 自动代理已启用</li>
          <li v-if="audit.openLedger">未结接管账本：{{ audit.openLedger.reason }}（{{ audit.openLedger.entries }} 项在册）</li>
        </ul>
        <p class="muted" v-if="audit.degraded?.length">⚠ 部分项目未能采集：{{ audit.degraded.join('、') }}</p>
      </template>
    </section>
    <div class="stat-grid">
      <div class="stat-card">
        <div class="stat-label">代理内核</div>
        <div class="stat-value" :class="{ good: status?.proxyRunning }">{{ status?.proxyRunning ? '运行中' : '已停止' }}</div>
        <div class="stat-sub">mihomo v1.19.29</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">混合端口</div>
        <div class="stat-value">{{ status?.proxyPort ?? '—' }}</div>
        <div class="stat-sub">HTTP / SOCKS5</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">流量入口</div>
        <div class="stat-value" :class="{ good: entryMode === 'off' ? status?.proxyRunning : status?.systemProxy }">
          {{ entryMode === 'off' ? (status?.proxyRunning ? '仅端口模式' : '未启动') : (status?.systemProxy ? '已接管' : '未接管') }}
        </div>
        <div class="stat-sub">{{ entryModeLabel }}</div>
        <button
          v-if="entryMode !== 'off'"
          class="btn small"
          :disabled="proxyBusy"
          @click="$emit('toggle-system-proxy', !status?.systemProxy)"
        >{{ status?.systemProxy ? '关闭分流入口' : '开启分流入口' }}</button>
        <button v-else class="btn small" @click="$emit('nav', 'settings')">切换入口模式</button>
      </div>
      <div class="stat-card">
        <div class="stat-label">已识别软件</div>
        <div class="stat-value">{{ status?.appsCount ?? '—' }}</div>
        <div class="stat-sub">/Applications 自动扫描</div>
      </div>
    </div>
    <section class="panel">
      <div class="panel-head">
        <h2>当前分流策略</h2>
        <div class="mode-pill">双路显式选择</div>
      </div>
      <div class="policy-row" v-if="config">
        <div class="policy-item">
          <div class="policy-dot green"></div>
          <div><strong>本机与内网</strong><span>银行、本地服务、内网、系统软件自动直连</span></div>
        </div>
        <div class="policy-item">
          <div class="policy-dot blue"></div>
          <div><strong>节点代理 / 本机直连</strong><span>端口 7893 全部走节点；端口 7892 全部本机直连</span></div>
        </div>
        <div class="policy-item">
          <div class="policy-dot orange"></div>
          <div><strong>显式软件/域名规则</strong><span>按软件、域名或指定节点精确分流</span></div>
        </div>
        <div class="policy-item">
          <div class="policy-dot blue"></div>
          <div><strong>入口：PAC 白名单</strong><span>只有名单内域名进 7891；未命中＝直连，内核故障不影响上网</span></div>
        </div>
      </div>
    </section>
  </div>
</template>
<script setup>
import { ref, computed, onMounted } from 'vue';
import { invoke } from '@tauri-apps/api/core';
import { toast } from '../toast.js';

const props = defineProps({
  status: Object,
  config: Object,
  proxyBusy: Boolean,
  proxyError: String,
  dns: Object,
  dnsBusy: Boolean,
});
const emit = defineEmits(['start', 'stop', 'toggle-system-proxy', 'check-dns', 'repair-dns', 'nav']);

// v0.4.3：入口模式与白名单计数。
// 白名单条数与后端 pac::proxy_domains_from_config 同口径：target !== 'direct' 的
// 域名规则才算"走代理"；v0.4.3 已移除后端"内置默认名单"兜底，所以这里也必须
// 如实显示 0（不再写死 12），否则前端会显示一个后端并不存在的名单。
const entryMode = computed(() => {
  const v = String(props.config?.entryMode || 'off').toLowerCase();
  return ['off', 'pac', 'system'].includes(v) ? v : 'off';
});
const entryModeLabel = computed(() => ({
  off: '仅端口模式（不改系统设置）',
  pac: '白名单分流（PAC）',
  system: '全局系统代理',
}[entryMode.value]));
const whitelistCount = computed(() => {
  const rules = props.config?.domainRules || [];
  return rules.filter((r) => r && r.target && r.target !== 'direct' && String(r.domain || '').trim()).length;
});

// 第三方代理检测与清理
const foreignProxies = ref([]);
const cleaning = ref(false);
const cleanedNotice = ref('');

async function refreshForeign() {
  try {
    foreignProxies.value = await invoke('list_foreign_proxies');
  } catch (e) {
    console.error('list foreign proxies failed', e);
  }
}
async function cleanNow() {
  if (cleaning.value) return;
  cleaning.value = true;
  try {
    const cleaned = await invoke('kill_foreign_proxies');
    cleanedNotice.value = cleaned.length
      ? `已关闭 ${cleaned.length} 个第三方代理进程，系统代理已恢复为未设置`
      : '未发现第三方代理，系统代理已恢复为未设置';
    toast(cleanedNotice.value, 'success');
    await refreshForeign();
  } catch (e) {
    toast('清理失败：' + e, 'error');
  } finally {
    cleaning.value = false;
  }
}
onMounted(refreshForeign);

// P1-1 网络体检（手动触发，内部最坏 ~10 秒）
const audit = ref(null);
const auditing = ref(false);
const auditTimeText = ref('');
async function runAudit() {
  if (auditing.value) return;
  auditing.value = true;
  try {
    audit.value = await invoke('audit_network');
    auditTimeText.value = new Date().toLocaleTimeString();
  } catch (e) {
    toast('体检失败：' + e, 'error');
  } finally {
    auditing.value = false;
  }
}

// ── P1-4 一键还原 / 漂移处置 ──────────────────────────────
const restoring = ref(false);
const reapplying = ref(false);

async function restoreNetwork() {
  if (restoring.value) return;
  restoring.value = true;
  try {
    const r = await invoke('restore_network');
    // 后端 message 已逐层如实（有账回放/失败项/不可逆项/无账局限），原样转达
    toast(r.message, r.errors.length ? 'warn' : 'success');
  } catch (e) {
    toast('还原失败：' + e, 'error');
  } finally {
    restoring.value = false;
  }
}

async function reapplyTakeover() {
  if (reapplying.value) return;
  reapplying.value = true;
  try {
    const r = await invoke('reapply_takeover');
    if (r.allOk) toast('系统代理已重新归位，全部服务达标', 'success');
    else toast(`归位不完全达标：${(r.mismatched || []).join('、') || '见日志'}`, 'warn');
    // 达标时 drift 已在后端清空；不达标保持黄条，用户可再次尝试或接受现状
  } catch (e) {
    toast('归位失败：' + e, 'error');
  } finally {
    reapplying.value = false;
  }
}

async function acceptDrift() {
  try {
    await invoke('accept_drift');
    toast('已接受外部改动，本次接管期间不再巡检提示', 'info');
  } catch (e) {
    toast('操作失败：' + e, 'error');
  }
}
</script>
