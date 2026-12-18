<template>
  <div class="page">
    <header class="page-head">
      <div>
        <h1>总览</h1>
        <p>默认是正常上网；点「开启分流」后，只有你指定的软件和网站走服务器。</p>
      </div>
      <div class="head-actions">
        <button class="btn primary" :disabled="proxyBusy || status?.proxyRunning" @click="$emit('start')">
          {{ proxyBusy ? '处理中…' : '开启分流' }}
        </button>
        <button class="btn danger" :disabled="proxyBusy" @click="$emit('recover')">
          {{ proxyBusy ? '处理中…' : '恢复正常网络' }}
        </button>
      </div>
      <div v-if="proxyError" class="proxy-error" role="alert">{{ proxyError }}</div>
    </header>

    <!-- DNS 异常提示：DNS 坏了任何代理都救不了，一键恢复正常 -->
    <div v-if="dns && !dns.ok" class="dns-banner" role="alert">
      <div class="drift-text">
        <strong>DNS 解析异常（电脑上不了网）</strong>
        <span>{{ dns.note }}</span>
        <span v-if="dns.manualServices && dns.manualServices.length">
          被手工写死 DNS 的网络服务：{{ dns.manualServices.join('、') }}
        </span>
      </div>
      <div class="drift-actions">
        <button class="btn small primary" :disabled="proxyBusy" @click="$emit('recover')">恢复正常网络</button>
        <button class="btn small" :disabled="dnsBusy" @click="$emit('check-dns')">重新检测</button>
      </div>
    </div>

    <div class="stat-grid">
      <div class="stat-card">
        <div class="stat-label">当前状态</div>
        <div class="stat-value" :class="{ good: status?.proxyRunning && status?.systemProxy }">
          {{ status?.proxyRunning && status?.systemProxy ? '分流中' : '正常上网' }}
        </div>
        <div class="stat-sub">{{ status?.proxyRunning && status?.systemProxy ? '指定软件/网站走服务器，其余直连' : '没有使用分流，和正常电脑一样' }}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">DNS 解析</div>
        <div class="stat-value" :class="dns ? (dns.ok ? 'good' : 'warn') : ''">
          {{ dnsBusy ? '检测中…' : (dns ? (dns.ok ? '正常' : '异常') : '未检测') }}
        </div>
        <div class="stat-sub">{{ dns && dns.ok ? ((dns.servers || []).join('、') || '自动获取') : '异常时点「恢复正常网络」' }}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">走代理的规则</div>
        <div class="stat-value">{{ appProxyCount + domainRuleCount }}</div>
        <div class="stat-sub">软件 {{ appProxyCount }} 条 · 域名 {{ domainRuleCount }} 条</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">混合端口</div>
        <div class="stat-value">{{ status?.proxyPort ?? '—' }}</div>
        <div class="stat-sub">内核{{ status?.proxyRunning ? '运行中' : '已停止' }}</div>
      </div>
    </div>

    <section class="panel">
      <div class="panel-head">
        <h2>分流规则（哪些走服务器）</h2>
        <div class="mode-pill">其余全部直连</div>
      </div>
      <div class="policy-row" v-if="config">
        <div class="policy-item">
          <div class="policy-dot green"></div>
          <div><strong>其他所有流量</strong><span>国内网站、内网、本机、没列入名单的软件——都走正常网络</span></div>
        </div>
        <div class="policy-item">
          <div class="policy-dot orange"></div>
          <div>
            <strong>指定软件：{{ appProxyCount }} 条</strong>
            <span>在「软件分流」里设为"走代理"并在已确认列表里的软件</span>
          </div>
        </div>
        <div class="policy-item">
          <div class="policy-dot blue"></div>
          <div>
            <strong>指定网站：{{ domainRuleCount }} 条</strong>
            <span>在「域名分流」里目标为"代理"或某个节点的域名</span>
          </div>
        </div>
      </div>
      <p class="muted" style="margin-top: 10px;">
        开启分流时：系统代理指向本机 {{ status?.proxyPort ?? 7891 }}，由内核按上面规则决定直连还是走服务器。
        任何异常（软件崩溃、关机重启、点「恢复正常网络」）都会自动恢复成正常电脑的网络。
      </p>
    </section>
  </div>
</template>
<script setup>
import { computed } from 'vue';

const props = defineProps({
  status: Object,
  config: Object,
  proxyBusy: Boolean,
  proxyError: String,
  dns: Object,
  dnsBusy: Boolean,
});
const emit = defineEmits(['start', 'recover', 'check-dns', 'nav']);

// 走代理的软件数：已确认且模式为 proxy
const appProxyCount = computed(() => {
  const apps = props.config?.apps || [];
  return apps.filter((a) => a && a.confirmed && a.mode === 'proxy').length;
});
// 走代理的域名规则数：target 不是 direct 的
const domainRuleCount = computed(() => {
  const rules = props.config?.domainRules || [];
  return rules.filter((r) => r && r.target && r.target !== 'direct' && String(r.domain || '').trim()).length;
});
</script>
