<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import AppIcon from "./AppIcon.vue";
import { THEMES, getThemeMeta } from "../utils/themes";
import { formatSpeed } from "../utils/format";

const props = defineProps({
  theme: { type: String, default: "arc" },
  connected: { type: Boolean, default: false },
  speed: { type: Number, default: 0 },
  globalLimit: { type: Number, default: 0 },
  updateInfo: { type: Object, default: null },
});
const emit = defineEmits(["update:theme", "update:global-limit", "open-update"]);

const updateBadge = computed(() => {
  const u = props.updateInfo;
  if (!u) return null;
  if (u.stage === "ready") return { text: `重启更新 v${u.target || u.latest || ""}`, tone: "ready" };
  if (u.stage === "downloading") return { text: `更新中 ${u.progress || 0}%`, tone: "busy" };
  if (u.stage === "available" && u.latest) return { text: `发现新版本 v${u.latest}`, tone: "avail" };
  return null;
});

const native = ref(false);
const maximized = ref(false);
const openMenu = ref(""); // '' | 'theme' | 'speed'

const activeTheme = computed(() => getThemeMeta(props.theme));

const SPEED_PRESETS = [
  { value: 0, label: "不限速" },
  { value: 512, label: "512 KB/s" },
  { value: 2048, label: "2 MB/s" },
  { value: 5120, label: "5 MB/s" },
  { value: 10240, label: "10 MB/s" },
];

const limitLabel = computed(() => {
  const v = Number(props.globalLimit) || 0;
  if (!v) return "不限速";
  return v >= 1024 ? `限 ${(v / 1024).toFixed(v % 1024 === 0 ? 0 : 1)} MB/s` : `限 ${v} KB/s`;
});

function toggleMenu(name) {
  openMenu.value = openMenu.value === name ? "" : name;
}

function pickTheme(id) {
  emit("update:theme", id);
  openMenu.value = "";
}

function pickSpeed(val) {
  emit("update:global-limit", val);
  openMenu.value = "";
}

function onDocClick(ev) {
  if (!ev.target.closest(".tb-menu-wrap")) openMenu.value = "";
}

function onKey(ev) {
  if (ev.key === "Escape") openMenu.value = "";
}

onMounted(() => {
  if (window.pywebview) native.value = true;
  window.addEventListener("pywebviewready", () => {
    native.value = true;
  });
  window.addEventListener("click", onDocClick);
  window.addEventListener("keydown", onKey);
});

onBeforeUnmount(() => {
  window.removeEventListener("click", onDocClick);
  window.removeEventListener("keydown", onKey);
});

function onDragStart(ev) {
  if (ev.target.closest("button, .tb-popover")) return;
  window.pywebview?.api?.drag_window?.();
}

async function invoke(action) {
  const api = window.pywebview?.api;
  if (!api) return;
  api.debug_log?.(`btn click: ${action}`);
  try {
    if (action === "min") await api.minimize();
    else if (action === "close") await api.close();
    else maximized.value = await api.toggle_maximize();
  } catch (error) {
    api.debug_log?.(`invoke ${action} failed: ${error?.message || error}`);
  }
}
</script>

<template>
  <header class="titlebar" @mousedown.left="onDragStart" @dblclick="invoke('max')">
    <div class="brand">
      <span class="mark"><AppIcon name="download" :size="12" /></span>
      <span class="name">FERRY</span>
      <span class="hint mono">{{ activeTheme.tag }}</span>
    </div>

    <div class="spacer" />

    <!-- 自动检测到新版本时的醒目更新胶囊 -->
    <button
      v-if="updateBadge"
      class="tb-pill update-pill"
      :data-tone="updateBadge.tone"
      type="button"
      title="点击查看更新详情并升级"
      @dblclick.stop
      @click="emit('open-update')"
    >
      <AppIcon name="refresh" :size="12" />
      <span>{{ updateBadge.text }}</span>
    </button>

    <!-- 皮肤切换器 -->
    <div class="tb-menu-wrap" @dblclick.stop>
      <button
        class="tb-pill"
        :class="{ active: openMenu === 'theme' }"
        type="button"
        title="切换界面皮肤"
        @click="toggleMenu('theme')"
      >
        <span class="swatch-dot" :style="{ background: activeTheme.swatch }" />
        <span>{{ activeTheme.name }}</span>
      </button>

      <div v-if="openMenu === 'theme'" class="tb-popover theme-pop">
        <div class="pop-head">
          <span>外观皮肤</span>
          <span class="mono sub">5 套预设</span>
        </div>
        <div class="theme-list">
          <button
            v-for="item in THEMES"
            :key="item.id"
            class="theme-opt"
            :class="{ on: item.id === theme }"
            type="button"
            @click="pickTheme(item.id)"
          >
            <span class="opt-swatch" :style="{ background: item.swatch }" />
            <span class="opt-text">
              <b>{{ item.name }}</b>
              <small>{{ item.desc }}</small>
            </span>
            <AppIcon v-if="item.id === theme" name="check" :size="14" class="opt-check" />
          </button>
        </div>
      </div>
    </div>

    <!-- 快捷限速 -->
    <div class="tb-menu-wrap" @dblclick.stop>
      <button
        class="tb-pill mono"
        :class="{ limited: globalLimit > 0, active: openMenu === 'speed' }"
        type="button"
        title="快捷调整全局限速"
        @click="toggleMenu('speed')"
      >
        <AppIcon name="speed" :size="12" />
        <span>{{ limitLabel }}</span>
      </button>

      <div v-if="openMenu === 'speed'" class="tb-popover speed-pop">
        <div class="pop-head">
          <span>全局限速</span>
          <span class="mono sub">即时生效</span>
        </div>
        <div class="speed-grid">
          <button
            v-for="opt in SPEED_PRESETS"
            :key="opt.value"
            class="speed-chip"
            :class="{ on: Number(globalLimit || 0) === opt.value }"
            type="button"
            @click="pickSpeed(opt.value)"
          >
            {{ opt.label }}
          </button>
        </div>
      </div>
    </div>

    <!-- SSE 实时状态灯 + 速率 -->
    <span class="tb-pill live mono" :class="{ on: connected }" :title="connected ? '实时同步已连接' : '正在重连'">
      <i class="lamp" />
      <span>{{ speed > 0 ? formatSpeed(speed) : connected ? "LIVE" : "RECONNECT" }}</span>
    </span>

    <div v-if="native" class="controls" @dblclick.stop>
      <button type="button" aria-label="最小化" @click="invoke('min')"><i class="glyph min" /></button>
      <button type="button" aria-label="最大化" @click="invoke('max')">
        <i class="glyph" :class="maximized ? 'restore' : 'max'" />
      </button>
      <button class="close" type="button" aria-label="关闭" @click="invoke('close')">
        <i class="glyph close" />
      </button>
    </div>
  </header>
</template>

<style scoped>
.titlebar {
  display: flex;
  align-items: center;
  gap: 8px;
  height: 42px;
  padding: 0 6px;
  background: transparent;
  user-select: none;
  flex: none;
  position: relative;
  z-index: 30;
}
.brand {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-left: 4px;
}
.mark {
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  border-radius: 7px;
  background: var(--accent);
  color: #ffffff;
  box-shadow: 0 4px 12px -3px var(--accent);
  flex: none;
}
.name {
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.06em;
  color: var(--text);
}
.hint {
  font-size: 10px;
  letter-spacing: 0.12em;
  color: var(--text-3);
  padding: 2px 7px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--glass);
}
.spacer {
  flex: 1;
}

.tb-menu-wrap {
  position: relative;
}
.tb-pill {
  height: 27px;
  padding: 0 10px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--glass);
  backdrop-filter: blur(12px);
  color: var(--text-2);
  font-size: 11.5px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  transition: all 0.15s ease;
}
.tb-pill:hover,
.tb-pill.active {
  border-color: var(--line-strong);
  color: var(--text);
  background: var(--panel);
}
.tb-pill.limited {
  border-color: var(--warn);
  color: var(--warn);
  background: var(--warn-soft);
}
.update-pill {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent-ink);
  font-weight: 600;
}
.update-pill:hover {
  background: var(--accent);
  color: #ffffff;
}
.update-pill[data-tone="ready"] {
  border-color: var(--ok);
  background: var(--ok-soft);
  color: var(--ok);
}
.update-pill[data-tone="ready"]:hover {
  background: var(--ok);
  color: #ffffff;
}
.swatch-dot {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  border: 1px solid rgba(128, 128, 128, 0.35);
  flex: none;
}

.live {
  cursor: default;
}
.lamp {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-4);
}
.live.on .lamp {
  background: var(--ok);
  box-shadow: 0 0 8px var(--ok);
}

.tb-popover {
  position: absolute;
  top: 34px;
  right: 0;
  padding: 10px;
  border-radius: 14px;
  border: 1px solid var(--line-strong);
  background: var(--panel);
  box-shadow: var(--shadow-lg);
  z-index: 60;
}
.theme-pop {
  width: 266px;
}
.speed-pop {
  width: 230px;
}
.pop-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
  margin-bottom: 8px;
  padding: 0 4px;
}
.pop-head .sub {
  font-size: 10.5px;
  font-weight: 400;
  color: var(--text-3);
}

.theme-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.theme-opt {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 7px 9px;
  border-radius: 10px;
  border: 1px solid transparent;
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: all 0.14s ease;
}
.theme-opt:hover {
  background: var(--panel-2);
}
.theme-opt.on {
  background: var(--accent-soft);
  border-color: var(--accent);
}
.opt-swatch {
  width: 24px;
  height: 24px;
  border-radius: 8px;
  border: 1px solid var(--line-strong);
  flex: none;
}
.opt-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  flex: 1;
}
.opt-text b {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text);
  line-height: 1.25;
}
.opt-text small {
  font-size: 11px;
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.opt-check {
  color: var(--accent);
  flex: none;
}

.speed-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.speed-chip {
  height: 28px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--text-2);
  font-size: 12px;
  cursor: pointer;
  transition: all 0.14s ease;
}
.speed-chip:hover {
  border-color: var(--line-strong);
  color: var(--text);
}
.speed-chip.on {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent-ink);
  font-weight: 600;
}

.controls {
  display: flex;
  align-items: center;
  gap: 4px;
  margin-left: 4px;
}
.controls button {
  width: 32px;
  height: 28px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  transition: background 0.12s ease, color 0.12s ease;
}
.controls button:hover {
  background: var(--line);
  color: var(--text);
}
.controls button.close:hover {
  background: #e11d48;
  color: #ffffff;
}
.glyph {
  position: relative;
  display: block;
  width: 10px;
  height: 10px;
}
.glyph.min::before {
  content: "";
  position: absolute;
  left: 0;
  right: 0;
  top: 5px;
  height: 1.3px;
  background: currentColor;
}
.glyph.max::before {
  content: "";
  position: absolute;
  inset: 0.5px;
  border: 1.25px solid currentColor;
  border-radius: 1.5px;
}
.glyph.restore::before,
.glyph.restore::after {
  content: "";
  position: absolute;
  width: 7px;
  height: 7px;
  border: 1.2px solid currentColor;
  border-radius: 1px;
}
.glyph.restore::before {
  left: 0;
  bottom: 0;
}
.glyph.restore::after {
  right: 0;
  top: 0;
  border-left: 0;
  border-bottom: 0;
}
.glyph.close::before,
.glyph.close::after {
  content: "";
  position: absolute;
  left: 4.5px;
  top: -1px;
  width: 1.3px;
  height: 12px;
  background: currentColor;
}
.glyph.close::before {
  transform: rotate(45deg);
}
.glyph.close::after {
  transform: rotate(-45deg);
}

@media (max-width: 760px) {
  .hint {
    display: none;
  }
}
</style>
