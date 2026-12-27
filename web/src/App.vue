<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import AppIcon from "./components/AppIcon.vue";
import TitleBar from "./components/TitleBar.vue";
import ParticleOrbitStage from "./components/ParticleOrbitStage.vue";
import TelemetryDock from "./components/TelemetryDock.vue";
import UrlComposer from "./components/UrlComposer.vue";
import TaskList from "./components/TaskList.vue";
import TaskDetail from "./components/TaskDetail.vue";
import SettingsDialog from "./components/SettingsDialog.vue";
import SubscriptionsPanel from "./components/SubscriptionsPanel.vue";
import ToastStack from "./components/ToastStack.vue";
import { useDownloader } from "./composables/useDownloader";
import { formatBytes, formatSpeed } from "./utils/format";
import {
  SPHERE_MODES,
  SPHERE_TONES,
  loadSphereMode,
  loadSphereTone,
  loadStageMode,
  saveSphereMode,
  saveSphereTone,
  saveStageMode,
} from "./utils/themes";

const {
  tasks, stats, settings, overview, connected, toasts,
  subscriptions, subBusy, speedHistory, theme, updateInfo,
  notify, controls, saveSettings, createTask, setTheme, setGlobalSpeedLimit,
  createSubscription, checkSubscription, toggleSubscription, removeSubscription,
} = useDownloader();

const view = ref("tasks"); // 'tasks' | 'subs'
const stageMode = ref(loadStageMode()); // 'orbit' | 'list'
const sphereMode = ref(loadSphereMode()); // 'globe' | 'crystal' | 'ferro'
const sphereTone = ref(loadSphereTone()); // 'platinum' | 'champagne' | 'glacier'

const filter = ref("all");
const focusedId = ref(null); // Highlighted in 3D orbit & right TelemetryDock
const drawerId = ref(null);  // Opens full TaskDetail .drawer slide-over
const settingsOpen = ref(false);
const settingsFocusUpdate = ref(false);
const taskListRef = ref(null);
const orbitRef = ref(null);
const dockRef = ref(null);

function setStageMode(next) {
  view.value = "tasks";
  stageMode.value = next;
  saveStageMode(next);
}

function setSphereMode(next) {
  sphereMode.value = next;
  saveSphereMode(next);
}

function setSphereTone(next) {
  sphereTone.value = next;
  saveSphereTone(next);
}

function openSettings(focusUpdate = false) {
  settingsFocusUpdate.value = Boolean(focusUpdate);
  settingsOpen.value = true;
}

const ctxMenu = ref({ open: false, x: 0, y: 0, task: null });

const MATCHERS = {
  all: () => true,
  active: (task) => ["downloading", "queued", "probing", "merging"].includes(task.status),
  done: (task) => task.status === "done",
  paused: (task) => ["paused", "cancelled"].includes(task.status),
  error: (task) => task.status === "error",
};

const NAV_ITEMS = computed(() => [
  { key: "all", label: "全部任务", count: stats.value.total || 0 },
  { key: "active", label: "下载中", count: (stats.value.active || 0) + (stats.value.queued || 0) },
  { key: "done", label: "已完成", count: stats.value.done || 0 },
  { key: "paused", label: "已暂停", count: stats.value.paused || 0 },
  { key: "error", label: "失败", count: stats.value.error || 0 },
]);

const HEADINGS = {
  all: { title: "全部任务", sub: "3D 粒子星核 · 32 切片并行" },
  active: { title: "下载中", sub: "多连接并行拉取" },
  done: { title: "已完成", sub: "合并校验后归档" },
  paused: { title: "已暂停", sub: "断点切片随时续传" },
  error: { title: "失败任务", sub: "排查后原地重试" },
};

const filtered = computed(() => tasks.value.filter(MATCHERS[filter.value] || MATCHERS.all));
const drawerTask = computed(() => tasks.value.find((task) => task.id === drawerId.value) || null);
const activeToneObj = computed(() => SPHERE_TONES.find((t) => t.id === sphereTone.value) || SPHERE_TONES[0]);

const heading = computed(() =>
  view.value === "subs"
    ? { title: "RSS 订阅", sub: "定时追新，命中关键词自动建任务" }
    : HEADINGS[filter.value] || HEADINGS.all,
);

const freeText = computed(() => {
  const free = overview.value?.disk?.free;
  return free ? formatBytes(free, 0) : "—";
});

async function onCreate(payloads) {
  const list = Array.isArray(payloads) ? payloads : [payloads];
  let ok = 0;
  let lastTask = null;
  for (const payload of list) {
    try {
      const task = await createTask(payload);
      lastTask = task;
      ok += 1;
      if (list.length === 1) notify(`已加入队列：${task.filename}`, "ok");
    } catch (error) {
      notify(error.message || "创建任务失败", "bad");
    }
  }
  if (list.length > 1 && ok) notify(`已创建 ${ok} 个任务`, "ok");
  if (ok) {
    orbitRef.value?.triggerPulse?.(1.3);
    if (lastTask?.id) focusedId.value = lastTask.id;
  }
}

function onFocusOrbit(id) {
  focusedId.value = id;
}

function onInspectTask(id) {
  focusedId.value = id;
  drawerId.value = drawerId.value === id ? null : id;
}

async function onRemove(payload) {
  const id = typeof payload === "string" ? payload : payload?.id;
  const deleteFile = typeof payload === "string" ? false : Boolean(payload?.deleteFile);
  if (!id) return;
  if (drawerId.value === id) drawerId.value = null;
  if (focusedId.value === id) focusedId.value = null;
  await controls.remove(id, deleteFile);
}

async function onSaveSettings(patch) {
  const next = await saveSettings(patch);
  if (next) settingsOpen.value = false;
}

function onContext({ event, task }) {
  ctxMenu.value = {
    open: true,
    x: Math.min(event.clientX, window.innerWidth - 210),
    y: Math.min(event.clientY, window.innerHeight - 230),
    task,
  };
}

function closeContext() {
  ctxMenu.value.open = false;
}

async function runCtx(action) {
  const task = ctxMenu.value.task;
  closeContext();
  if (!task) return;
  const active = ["downloading", "merging", "probing", "queued"].includes(task.status);
  if (action === "toggle") {
    if (active) await controls.pause(task.id);
    else if (task.status !== "done") await controls.resume(task.id);
  } else if (action === "inspect") {
    focusedId.value = task.id;
    drawerId.value = task.id;
  } else if (action === "reprobe") {
    await controls.reprobe(task.id);
  } else if (action === "copy") {
    try {
      await navigator.clipboard.writeText(task.url);
      notify("链接已复制", "ok");
    } catch {
      notify("复制失败", "bad");
    }
  } else if (action === "reveal" && task.path) {
    await controls.reveal(task.path);
  } else if (action === "remove") {
    await onRemove(task.id);
  }
}

// Floating Magnification Dock physics
function onDockMove(e) {
  const el = dockRef.value;
  if (!el) return;
  const items = el.querySelectorAll(".mag-item");
  items.forEach((item) => {
    const r = item.getBoundingClientRect();
    const dist = Math.abs(e.clientX - (r.left + r.width / 2));
    const scale = 1 + Math.max(0, 1 - dist / 86) * 0.36;
    item.style.transform = `translateY(${-(scale - 1) * 12}px) scale(${scale.toFixed(3)})`;
  });
}
function onDockLeave() {
  const el = dockRef.value;
  if (!el) return;
  el.querySelectorAll(".mag-item").forEach((item) => {
    item.style.transform = "";
  });
}

function onKey(event) {
  const tag = document.activeElement?.tagName;
  const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(tag);
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    setStageMode("list");
    window.setTimeout(() => taskListRef.value?.focusSearch?.(), 40);
    return;
  }
  if ((event.ctrlKey || event.metaKey) && event.key === ",") {
    event.preventDefault();
    settingsOpen.value = true;
    return;
  }
  if (event.key === "Escape") {
    closeContext();
    if (!settingsOpen.value) drawerId.value = null;
    return;
  }
  if (typing || settingsOpen.value) return;
  if (event.key === "/") {
    event.preventDefault();
    setStageMode("list");
    window.setTimeout(() => taskListRef.value?.focusSearch?.(), 40);
  } else if (event.key === " " && (drawerTask.value || focusedId.value)) {
    const t = drawerTask.value || tasks.value.find((item) => item.id === focusedId.value);
    if (!t) return;
    event.preventDefault();
    if (["downloading", "merging", "probing", "queued"].includes(t.status)) controls.pause(t.id);
    else if (t.status !== "done") controls.resume(t.id);
  }
}

const isDesktop = ref(
  typeof document !== "undefined" && document.documentElement.dataset.desktop === "1",
);
const isMaximized = ref(false);

function syncDesktopFlags() {
  isDesktop.value = document.documentElement.dataset.desktop === "1" || Boolean(window.pywebview);
  isMaximized.value = document.documentElement.dataset.maximized === "1";
}

function startResize(edge) {
  window.pywebview?.api?.resize_window?.(edge);
}

onMounted(() => {
  syncDesktopFlags();
  window.addEventListener("pywebviewready", syncDesktopFlags);
  window.addEventListener("resize", syncDesktopFlags);
  window.addEventListener("ferry-max-change", syncDesktopFlags);
  window.addEventListener("keydown", onKey);
  window.addEventListener("click", closeContext);
});
onBeforeUnmount(() => {
  window.removeEventListener("pywebviewready", syncDesktopFlags);
  window.removeEventListener("resize", syncDesktopFlags);
  window.removeEventListener("ferry-max-change", syncDesktopFlags);
  window.removeEventListener("keydown", onKey);
  window.removeEventListener("click", closeContext);
});
</script>

<template>
  <div class="shell" :class="{ 'desktop-frame': isDesktop && !isMaximized }">
    <!-- 桌面无边框 8 向平滑缩放热区（不依赖 WS_THICKFRAME，彻底零白边零锯齿） -->
    <template v-if="isDesktop && !isMaximized">
      <i class="rz rz-n" @mousedown.left.prevent="startResize('n')" />
      <i class="rz rz-s" @mousedown.left.prevent="startResize('s')" />
      <i class="rz rz-e" @mousedown.left.prevent="startResize('e')" />
      <i class="rz rz-w" @mousedown.left.prevent="startResize('w')" />
      <i class="rz rz-nw" @mousedown.left.prevent="startResize('nw')" />
      <i class="rz rz-ne" @mousedown.left.prevent="startResize('ne')" />
      <i class="rz rz-sw" @mousedown.left.prevent="startResize('sw')" />
      <i class="rz rz-se" @mousedown.left.prevent="startResize('se')" />
    </template>

    <TitleBar
      :theme="theme"
      :connected="connected"
      :speed="stats.speed || 0"
      :active-count="(stats.active || 0) + (stats.queued || 0)"
      :total-count="stats.total || 0"
      :global-limit="settings.global_speed_limit || 0"
      :max-concurrent="settings.max_concurrent_tasks || 3"
      :update-info="updateInfo"
      :sphere-mode="sphereMode"
      :sphere-tone="sphereTone"
      @update:theme="setTheme"
      @update:global-limit="setGlobalSpeedLimit"
      @update:sphere-mode="setSphereMode"
      @update:sphere-tone="setSphereTone"
      @open-update="openSettings(true)"
      @pulse="orbitRef?.triggerPulse?.(1.35)"
    />

    <!-- Ferry v3.0 粒子星核悬浮主画布 -->
    <div class="workspace-card">
      <!-- 顶部胶囊导航与粒子质感快切条 -->
      <header class="arc-topbar">
        <nav class="nav-pills" aria-label="任务视图导航">
          <button
            v-for="item in NAV_ITEMS"
            :key="item.key"
            class="nav-item"
            :class="{ active: view === 'tasks' && filter === item.key }"
            type="button"
            @click="view = 'tasks'; filter = item.key"
          >
            <span>{{ item.label }}</span>
            <b class="mono">{{ item.count }}</b>
          </button>
        </nav>

        <div class="masthead">
          <h1>{{ heading.title }}</h1>
          <span class="mh-sub">{{ heading.sub }}</span>
        </div>

        <div class="top-right">
          <!-- 3 种粒子球质感快切胶囊 -->
          <div class="sphere-seg" role="group" aria-label="粒子球质感">
            <button
              v-for="m in SPHERE_MODES"
              :key="m.id"
              type="button"
              class="seg-btn"
              :class="{ active: sphereMode === m.id }"
              :title="m.desc"
              @click="setSphereMode(m.id)"
            >
              {{ m.short }}
            </button>
          </div>

          <button
            class="nav-item top-action"
            :class="{ active: view === 'subs' }"
            type="button"
            @click="view = 'subs'"
          >
            <AppIcon name="rss" :size="13" />
            <span>订阅</span>
            <b class="mono">{{ subscriptions.length }}</b>
          </button>

          <button class="settings top-action" type="button" title="偏好设置 (Ctrl+,)" @click="openSettings(false)">
            <AppIcon name="settings" :size="14" />
            <span>偏好设置</span>
          </button>
        </div>
      </header>

      <!-- 主空间舞台：左侧 3D 粒子星核舞台 + 右侧高定遥测与实时队列舱 -->
      <div class="stage">
        <main class="orbit-main">
          <!-- Full-Bleed 60fps 3D Optical Particle Sphere Stage -->
          <ParticleOrbitStage
            ref="orbitRef"
            :tasks="filtered"
            :selected-id="focusedId || drawerId"
            :sphere-mode="sphereMode"
            :sphere-tone="sphereTone"
            :theme="theme"
            :dimmed="view === 'subs' || stageMode === 'list'"
            @select="onFocusOrbit"
          />

          <!-- 极速列表全屏玻璃浮层（点击 Dock 列表图标或 Ctrl+K 呼出） -->
          <Transition name="fade-up">
            <div v-if="view === 'tasks' && stageMode === 'list'" class="glass-overlay">
              <div class="overlay-head">
                <span class="overlay-title">极速列表视图</span>
                <button type="button" class="back-orbit-btn" @click="setStageMode('orbit')">
                  返回 3D 粒子星图
                </button>
              </div>
              <div class="overlay-body">
                <TaskList
                  ref="taskListRef"
                  :tasks="filtered"
                  :filter="filter"
                  :selected-id="drawerId || focusedId"
                  @select="onInspectTask"
                  @pause="controls.pause"
                  @resume="controls.resume"
                  @remove="onRemove"
                  @reveal="controls.reveal"
                  @open="controls.openFile"
                  @pause-all="controls.pauseAll"
                  @resume-all="controls.resumeAll"
                  @retry-failed="controls.retryFailed"
                  @clear-done="controls.clearDone(false)"
                  @context="onContext"
                />
              </div>
            </div>
          </Transition>

          <!-- RSS 订阅玻璃浮层 -->
          <Transition name="fade-up">
            <div v-if="view === 'subs'" class="glass-overlay subs-overlay">
              <SubscriptionsPanel
                :subscriptions="subscriptions"
                :settings="settings"
                :busy="subBusy"
                @create="createSubscription"
                @check="checkSubscription"
                @toggle="toggleSubscription"
                @remove="removeSubscription"
              />
            </div>
          </Transition>

          <!-- 底部零遮挡指令栈：实时遥测胶囊 + UrlComposer + 磁吸悬浮 Dock -->
          <div class="bottom-command-stack">
            <!-- 极简遥测胶囊（完全位于星轨下方，0 遮挡） -->
            <div v-if="view === 'tasks' && stageMode === 'orbit'" class="telemetry-strip mono">
              <span class="ts-item">
                <em>吞吐</em>
                <strong>{{ stats.speed > 0 ? formatSpeed(stats.speed) : "0 KB/s" }}</strong>
              </span>
              <i class="ts-sep" />
              <span class="ts-item">
                <em>队列</em>
                <strong>{{ stats.active || 0 }} / {{ stats.total || 0 }}</strong>
              </span>
              <i class="ts-sep" />
              <button
                type="button"
                class="ts-item clickable"
                :title="overview?.download_dir ? `打开存储目录：${overview.download_dir}` : '存储余量'"
                @click="overview?.download_dir && controls.reveal(overview.download_dir)"
              >
                <em>余量</em>
                <strong>{{ freeText }}</strong>
              </button>
              <i class="ts-sep hide-sm" />
              <span class="ts-hint hide-sm">拖拽旋转 3D 粒子球 · 点击星核查看遥测</span>
            </div>

            <!-- 真实全功能链接解析与目录选择框 -->
            <div v-if="view === 'tasks'" class="composer-shell">
              <UrlComposer :settings="settings" @created="onCreate" @notify="notify" />
            </div>

            <!-- Aceternity / React Bits 磁吸悬浮 Dock -->
            <nav
              ref="dockRef"
              class="mag-dock"
              aria-label="主视图快速切换"
              @mousemove="onDockMove"
              @mouseleave="onDockLeave"
            >
              <button
                type="button"
                class="mag-item"
                :class="{ active: view === 'tasks' && stageMode === 'orbit' }"
                title="3D 粒子星图"
                @click="setStageMode('orbit')"
              >
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9">
                  <circle cx="12" cy="12" r="2.8" />
                  <circle cx="12" cy="12" r="9" stroke-dasharray="2.5 3" />
                </svg>
              </button>
              <button
                type="button"
                class="mag-item"
                :class="{ active: view === 'tasks' && stageMode === 'list' }"
                title="极速列表视图 (Ctrl+K)"
                @click="setStageMode('list')"
              >
                <AppIcon name="layers" :size="16" />
              </button>
              <button
                type="button"
                class="mag-item"
                :class="{ active: view === 'subs' }"
                title="RSS 订阅追新"
                @click="view = 'subs'"
              >
                <AppIcon name="rss" :size="16" />
              </button>
              <span class="dock-sep" />
              <button
                type="button"
                class="mag-item"
                title="偏好设置 (Ctrl+,)"
                @click="openSettings(false)"
              >
                <AppIcon name="settings" :size="16" />
              </button>
            </nav>
          </div>
        </main>

        <!-- 右侧高定遥测仪表舱 + 实时任务队列（Orbit 模式下常驻显示） -->
        <TelemetryDock
          v-if="view === 'tasks' && stageMode === 'orbit'"
          :tasks="filtered"
          :all-tasks="tasks"
          :selected-id="drawerId || focusedId"
          :speed-history="speedHistory"
          :accent-color="activeToneObj.accentHex"
          @select="onFocusOrbit"
          @inspect="onInspectTask"
          @pause="controls.pause"
          @resume="controls.resume"
          @remove="onRemove"
          @reveal="controls.reveal"
          @open="controls.openFile"
          @context="onContext"
        />

        <!-- 完整分段详情侧滑抽屉（点击任意任务行或“分段详情”呼出） -->
        <Transition name="slide">
          <div v-if="drawerTask" class="aside" @mousedown.self="drawerId = null">
            <TaskDetail
              :task="drawerTask"
              @close="drawerId = null"
              @pause="controls.pause"
              @resume="controls.resume"
              @remove="onRemove"
              @reveal="controls.reveal"
              @open="controls.openFile"
              @patch="({ id, patch, msg }) => controls.patchTask(id, patch, msg)"
              @reprobe="controls.reprobe"
              @notify="notify"
            />
          </div>
        </Transition>
      </div>
    </div>

    <!-- 右键快捷菜单 -->
    <Teleport to="body">
      <div
        v-if="ctxMenu.open && ctxMenu.task"
        class="ctx-menu"
        :style="{ left: `${ctxMenu.x}px`, top: `${ctxMenu.y}px` }"
        @click.stop
      >
        <button v-if="ctxMenu.task.status !== 'done'" class="ctx-item" type="button" @click="runCtx('toggle')">
          <AppIcon :name="['downloading', 'merging', 'probing', 'queued'].includes(ctxMenu.task.status) ? 'pause' : 'play'" :size="13" />
          <span>{{ ["downloading", "merging", "probing", "queued"].includes(ctxMenu.task.status) ? "暂停任务" : "继续 / 重试" }}</span>
        </button>
        <button class="ctx-item" type="button" @click="runCtx('inspect')">
          <AppIcon name="layers" :size="13" />
          <span>查看详情与分段</span>
        </button>
        <button class="ctx-item" type="button" @click="runCtx('reprobe')">
          <AppIcon name="refresh" :size="13" />
          <span>重新探测来源</span>
        </button>
        <button class="ctx-item" type="button" @click="runCtx('copy')">
          <AppIcon name="link" :size="13" />
          <span>复制下载链接</span>
        </button>
        <button v-if="ctxMenu.task.path" class="ctx-item" type="button" @click="runCtx('reveal')">
          <AppIcon name="folder" :size="13" />
          <span>打开所在目录</span>
        </button>
        <div class="ctx-sep" />
        <button class="ctx-item danger" type="button" @click="runCtx('remove')">
          <AppIcon name="trash" :size="13" />
          <span>移除任务记录</span>
        </button>
      </div>
    </Teleport>

    <SettingsDialog
      v-if="settingsOpen"
      :settings="settings"
      :theme="theme"
      :focus-update="settingsFocusUpdate"
      @close="settingsOpen = false; settingsFocusUpdate = false"
      @save="onSaveSettings"
      @update:theme="setTheme($event, true)"
      @notify="notify"
    />
    <ToastStack :items="toasts" />
  </div>
</template>

<style scoped>
.shell {
  position: relative;
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  overflow: hidden;
  background: var(--canvas-bg);
}

/* 与「账号管理器」完全一致的单层高定抗锯齿外框：10px 圆角 + 1px 细腻描边 + 无截断 GPU 悬浮柔影 */
.shell.desktop-frame {
  border-radius: 10px;
  border: 1px solid rgba(255, 255, 255, 0.16);
  box-shadow:
    0 5px 14px -3px rgba(0, 0, 0, 0.42),
    0 2px 5px -1px rgba(0, 0, 0, 0.28);
}

.workspace-card {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: transparent;
  overflow: hidden;
}

/* 8 向无感缩放热区 */
.rz {
  position: absolute;
  z-index: 90;
}
.rz-n { top: 0; left: 10px; right: 10px; height: 5px; cursor: ns-resize; }
.rz-s { bottom: 0; left: 10px; right: 10px; height: 5px; cursor: ns-resize; }
.rz-w { left: 0; top: 10px; bottom: 10px; width: 5px; cursor: ew-resize; }
.rz-e { right: 0; top: 10px; bottom: 10px; width: 5px; cursor: ew-resize; }
.rz-nw { top: 0; left: 0; width: 10px; height: 10px; cursor: nwse-resize; z-index: 91; }
.rz-se { bottom: 0; right: 0; width: 10px; height: 10px; cursor: nwse-resize; z-index: 91; }
.rz-ne { top: 0; right: 0; width: 10px; height: 10px; cursor: nesw-resize; z-index: 91; }
.rz-sw { bottom: 0; left: 0; width: 10px; height: 10px; cursor: nesw-resize; z-index: 91; }

/* 顶部胶囊导航条 */
.arc-topbar {
  position: relative;
  z-index: 25;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 10px 16px;
  border-bottom: 1px solid var(--rule);
  background: var(--glass);
  backdrop-filter: blur(20px);
  -webkit-backdrop-filter: blur(20px);
  flex: none;
}

.nav-pills {
  display: flex;
  align-items: center;
  gap: 3px;
  padding: 3px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--panel-2);
}

.nav-item {
  height: 28px;
  padding: 0 11px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: transparent;
  color: var(--text-2);
  font-size: 12px;
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  transition: all 0.15s ease;
  white-space: nowrap;
}
.nav-item b {
  font-size: 10.5px;
  font-weight: 600;
  color: var(--text-3);
}
.nav-item:hover {
  color: var(--text);
}
.nav-item.active {
  background: var(--panel);
  border-color: var(--line-strong);
  color: var(--text);
  font-weight: 600;
  box-shadow: 0 1px 0 rgba(255, 255, 255, 0.08) inset;
}
.nav-item.active b {
  color: var(--accent-ink);
}

.masthead {
  display: flex;
  align-items: baseline;
  gap: 9px;
  min-width: 0;
  flex: 1;
}
.masthead h1 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
  white-space: nowrap;
}
.mh-sub {
  font-size: 11.5px;
  color: var(--text-3);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.top-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.sphere-seg {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  border-radius: 11px;
  border: 1px solid var(--line);
  background: var(--panel-2);
}
.seg-btn {
  height: 24px;
  padding: 0 9px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--text-3);
  font-size: 11px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.16s ease;
}
.seg-btn:hover {
  color: var(--text);
}
.seg-btn.active {
  background: var(--panel-hover);
  color: var(--text);
  font-weight: 600;
  box-shadow: 0 1px 0 rgba(255, 255, 255, 0.1) inset;
}

.top-action {
  height: 30px;
  padding: 0 11px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--text-2);
  font-size: 12px;
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  transition: all 0.15s ease;
}
.top-action:hover {
  border-color: var(--line-strong);
  color: var(--text);
  background: var(--panel-hover);
}
.top-action.active {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent-ink);
}

/* 主空间舞台 */
.stage {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
  gap: 12px;
  padding: 12px;
  overflow: hidden;
}

.orbit-main {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  border-radius: 18px;
  overflow: hidden;
}

/* 玻璃浮层（极速列表 / RSS 订阅） */
.glass-overlay {
  position: absolute;
  inset: 0 0 176px 0;
  z-index: 20;
  border-radius: 18px;
  border: 1px solid var(--line);
  background: var(--glass);
  backdrop-filter: blur(26px);
  -webkit-backdrop-filter: blur(26px);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-shadow: var(--shadow-lg);
}
.subs-overlay {
  inset: 0 0 64px 0;
  padding: 16px;
  overflow-y: auto;
}
.overlay-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--rule);
  flex: none;
}
.overlay-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
}
.back-orbit-btn {
  height: 27px;
  padding: 0 11px;
  border-radius: 999px;
  border: 1px solid var(--line-strong);
  background: var(--panel-2);
  color: var(--text);
  font-size: 11.5px;
  cursor: pointer;
  transition: all 0.15s ease;
}
.back-orbit-btn:hover {
  background: var(--btn-bg);
  color: var(--btn-fg);
}
.overlay-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 14px 16px;
}

/* 底部零遮挡指令栈 */
.bottom-command-stack {
  position: relative;
  z-index: 24;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 0 10px 4px;
  pointer-events: none;
}
.bottom-command-stack > * {
  pointer-events: auto;
}

.telemetry-strip {
  display: inline-flex;
  align-items: center;
  gap: 12px;
  padding: 6px 15px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--glass);
  backdrop-filter: blur(18px);
  -webkit-backdrop-filter: blur(18px);
  box-shadow: 0 10px 28px -12px rgba(0, 0, 0, 0.55), 0 1px 0 rgba(255, 255, 255, 0.08) inset;
  font-size: 11px;
  color: var(--text-2);
}
.ts-item {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  background: transparent;
  border: 0;
  padding: 0;
  color: inherit;
  font: inherit;
}
.ts-item.clickable {
  cursor: pointer;
}
.ts-item.clickable:hover strong {
  color: var(--accent-ink);
}
.ts-item em {
  font-style: normal;
  font-size: 10px;
  color: var(--text-3);
}
.ts-item strong {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text);
}
.ts-sep {
  width: 1px;
  height: 12px;
  background: var(--line-strong);
}
.ts-hint {
  font-size: 10px;
  color: var(--text-3);
}

.composer-shell {
  width: 100%;
  max-width: 720px;
}

/* 磁吸悬浮 Dock */
.mag-dock {
  display: inline-flex;
  align-items: flex-end;
  gap: 7px;
  padding: 6px 10px;
  border-radius: 16px;
  border: 1px solid var(--line);
  background: var(--glass);
  backdrop-filter: blur(22px);
  -webkit-backdrop-filter: blur(22px);
  box-shadow: 0 16px 38px -14px rgba(0, 0, 0, 0.65), 0 1px 0 rgba(255, 255, 255, 0.09) inset;
}
.mag-item {
  width: 34px;
  height: 34px;
  border-radius: 10px;
  border: 1px solid transparent;
  background: var(--panel-2);
  color: var(--text-2);
  display: grid;
  place-items: center;
  cursor: pointer;
  transform-origin: bottom center;
  transition: transform 0.18s cubic-bezier(0.22, 1, 0.36, 1), background-color 0.18s ease, color 0.18s ease;
}
.mag-item:hover {
  color: var(--text);
  background: var(--panel-hover);
  border-color: var(--line-strong);
}
.mag-item.active {
  background: var(--btn-bg);
  color: var(--btn-fg);
  box-shadow: 0 6px 16px -6px rgba(0, 0, 0, 0.5);
}
.dock-sep {
  width: 1px;
  height: 18px;
  background: var(--line);
  align-self: center;
  margin: 0 2px;
}

/* 侧滑详情抽屉 */
.aside {
  position: absolute;
  inset: 0;
  z-index: 50;
  display: flex;
  justify-content: flex-end;
  background: var(--scrim);
  backdrop-filter: blur(4px);
}
.slide-enter-active,
.slide-leave-active {
  transition: opacity 0.2s ease;
}
.slide-enter-active :deep(.drawer),
.slide-leave-active :deep(.drawer) {
  transition: transform 0.24s cubic-bezier(0.22, 1, 0.36, 1);
}
.slide-enter-from,
.slide-leave-to {
  opacity: 0;
}
.slide-enter-from :deep(.drawer),
.slide-leave-to :deep(.drawer) {
  transform: translateX(36px);
}

.fade-up-enter-active,
.fade-up-leave-active {
  transition: opacity 0.22s ease, transform 0.24s cubic-bezier(0.22, 1, 0.36, 1);
}
.fade-up-enter-from,
.fade-up-leave-to {
  opacity: 0;
  transform: translateY(10px);
}

/* 右键快捷菜单 */
.ctx-menu {
  position: fixed;
  z-index: 120;
  width: 196px;
  padding: 6px;
  border-radius: 13px;
  border: 1px solid var(--line-strong);
  background: var(--panel);
  backdrop-filter: blur(22px);
  box-shadow: var(--shadow-lg);
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.ctx-item {
  height: 32px;
  padding: 0 10px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--text);
  font-size: 12.5px;
  display: flex;
  align-items: center;
  gap: 9px;
  cursor: pointer;
  text-align: left;
  transition: background 0.12s ease;
}
.ctx-item:hover {
  background: var(--panel-2);
}
.ctx-item.danger {
  color: var(--bad);
}
.ctx-item.danger:hover {
  background: var(--bad-soft);
}
.ctx-sep {
  height: 1px;
  margin: 4px 6px;
  background: var(--rule);
}

@media (max-width: 1180px) {
  .mh-sub,
  .hide-sm {
    display: none;
  }
}
@media (max-width: 980px) {
  .sphere-seg {
    display: none;
  }
}
</style>
