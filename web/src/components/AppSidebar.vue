<script setup>
import { computed } from "vue";
import AppIcon from "./AppIcon.vue";
import { formatBytes, formatSpeed } from "../utils/format";

const props = defineProps({
  filter: { type: String, default: "all" },
  view: { type: String, default: "tasks" },
  stats: { type: Object, default: () => ({}) },
  overview: { type: Object, default: null },
  connected: { type: Boolean, default: false },
  subsCount: { type: Number, default: 0 },
  history: { type: Array, default: () => [] },
});
const emit = defineEmits(["update:filter", "update:view", "open-settings"]);

const items = computed(() => [
  { key: "all", label: "全部任务", icon: "layers", count: props.stats.total || 0 },
  { key: "active", label: "下载中", icon: "download", count: (props.stats.active || 0) + (props.stats.queued || 0) },
  { key: "done", label: "已完成", icon: "check", count: props.stats.done || 0 },
  { key: "paused", label: "已暂停", icon: "pause", count: props.stats.paused || 0 },
  { key: "error", label: "失败", icon: "alert", count: props.stats.error || 0 },
]);

const pad = (index) => String(index).padStart(2, "0");

const bars = computed(() => {
  const samples = props.history.slice(-26);
  const peak = Math.max(...samples, 1);
  return samples.map((value) => Math.max(12, Math.round((value / peak) * 100)));
});

const freeText = computed(() => {
  const free = props.overview?.disk?.free;
  return free ? `${formatBytes(free, 0)} 可用` : "磁盘 —";
});
</script>

<template>
  <aside class="rail">
    <nav class="nav">
      <p class="micro group">任务 / Queue</p>
      <button
        v-for="(item, index) in items"
        :key="item.key"
        class="nav-item"
        type="button"
        :class="{ active: view === 'tasks' && filter === item.key }"
        @click="emit('update:view', 'tasks'); emit('update:filter', item.key)"
      >
        <AppIcon class="ico" :name="item.icon" :size="15" />
        <span class="idx">{{ pad(index + 1) }}</span>
        <span class="label">{{ item.label }}</span>
        <span class="count">{{ item.count }}</span>
      </button>

      <p class="micro group second">追新 / Feed</p>
      <button
        class="nav-item"
        type="button"
        :class="{ active: view === 'subs' }"
        @click="emit('update:view', 'subs')"
      >
        <AppIcon class="ico" name="rss" :size="15" />
        <span class="idx">{{ pad(items.length + 1) }}</span>
        <span class="label">订阅</span>
        <span class="count">{{ subsCount }}</span>
      </button>
    </nav>

    <div class="spacer" />

    <div class="meter">
      <div class="meter-top">
        <span class="micro">吞吐 / Rate</span>
        <span class="meter-value">{{ formatSpeed(stats.speed) }}</span>
      </div>
      <div class="spark" :data-idle="!(stats.speed > 0)">
        <span
          v-for="(height, index) in bars"
          :key="index"
          :style="{ height: `${height}%` }"
          :class="{ last: index === bars.length - 1 }"
        />
      </div>
      <div class="meter-foot micro">
        <span>{{ freeText }}</span>
        <span :class="{ live: connected }">{{ connected ? "ONLINE" : "OFFLINE" }}</span>
      </div>
    </div>

    <button class="settings" type="button" @click="emit('open-settings')">
      <AppIcon name="settings" :size="15" />
      <span class="label">偏好设置</span>
    </button>
  </aside>
</template>

<style scoped>
.rail {
  display: flex;
  flex-direction: column;
  gap: 18px;
  padding: 8px 14px 16px;
  background: transparent;
}
.nav {
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.group {
  margin: 0 0 6px;
  padding: 0 8px;
}
.group.second {
  margin: 16px 0 6px;
}
.nav-item {
  display: flex;
  align-items: center;
  gap: 9px;
  height: var(--h-md);
  padding: 0 10px;
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: var(--fs-md);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}
.nav-item:hover {
  background: rgba(23, 24, 26, 0.045);
  color: var(--text);
}
.ico {
  display: none;
}
.idx {
  font-family: var(--mono);
  font-size: var(--fs-micro);
  letter-spacing: 0.06em;
  color: var(--text-4);
  width: 16px;
  flex: none;
  transition: color 0.15s ease;
}
.label {
  flex: 1;
  text-align: left;
}
.count {
  font-family: var(--mono);
  font-size: var(--fs-xs);
  color: var(--text-3);
  transition: color 0.15s ease;
}
.nav-item.active {
  background: var(--text);
  color: var(--panel);
}
.nav-item.active .idx {
  color: rgba(255, 253, 247, 0.55);
}
.nav-item.active .count {
  color: rgba(255, 253, 247, 0.8);
}

.spacer {
  flex: 1;
}

.meter {
  margin: 0 4px;
  padding: 10px 11px 9px;
  border: 1px solid var(--line);
  border-radius: var(--r-md);
  background: var(--panel-2);
}
.meter-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}
.meter-value {
  font-family: var(--mono);
  font-size: var(--fs-sm);
  color: var(--text);
  letter-spacing: 0.02em;
}
.spark {
  display: flex;
  align-items: flex-end;
  gap: 2px;
  height: 26px;
  margin: 9px 0 8px;
  transition: height 0.3s ease, opacity 0.3s ease;
}
/* 空闲时压成一条基线，把视觉重量还给内容 */
.spark[data-idle="true"] {
  height: 8px;
  opacity: 0.55;
}
.spark span {
  flex: 1;
  min-width: 1px;
  background: rgba(23, 24, 26, 0.26);
  transition: height 0.4s ease, background 0.3s ease;
}
.spark[data-idle="false"] span {
  background: rgba(36, 64, 210, 0.42);
}
.spark span.last {
  background: var(--accent);
}
.meter-foot {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: var(--fs-micro);
  letter-spacing: 0.1em;
}
.meter-foot .live {
  color: var(--ok-ink);
}

.settings {
  display: flex;
  align-items: center;
  gap: 9px;
  height: var(--h-md);
  padding: 0 10px;
  border: 0;
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: var(--fs-md);
  cursor: pointer;
  transition: color 0.15s ease;
}
.settings:hover {
  color: var(--text);
}
.settings .label {
  flex: 1;
  text-align: left;
}

@media (max-width: 1180px) {
  .rail {
    align-items: center;
    padding: 10px 8px 14px;
    gap: 12px;
  }
  .group,
  .nav-item .label,
  .settings .label,
  .meter {
    display: none;
  }
  .nav-item,
  .settings {
    justify-content: center;
    width: 40px;
    padding: 0;
  }
  .idx,
  .count {
    display: none;
  }
  .ico {
    display: block;
  }
  .settings {
    border-top: 0;
  }
}
</style>
