<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import AppIcon from "./components/AppIcon.vue";
import TitleBar from "./components/TitleBar.vue";
import UrlComposer from "./components/UrlComposer.vue";
import TaskList from "./components/TaskList.vue";
import TaskDetail from "./components/TaskDetail.vue";
import SettingsDialog from "./components/SettingsDialog.vue";
import SubscriptionsPanel from "./components/SubscriptionsPanel.vue";
import ToastStack from "./components/ToastStack.vue";
import { useDownloader } from "./composables/useDownloader";
import { formatBytes, formatSpeed } from "./utils/format";

const {
  tasks, stats, settings, overview, connected, toasts,
  subscriptions, subBusy, speedHistory, theme, updateInfo,
  notify, controls, saveSettings, createTask, setTheme, setGlobalSpeedLimit,
  createSubscription, checkSubscription, toggleSubscription, removeSubscription,
} = useDownloader();

const view = ref("tasks");
const filter = ref("all");
const selectedId = ref(null);
const settingsOpen = ref(false);
const settingsFocusUpdate = ref(false);
const taskListRef = ref(null);

function openSettings(focusUpdate = false) {
  settingsFocusUpdate.value = Boolean(focusUpdate);
  settingsOpen.value = true;
}
const isMaximized = ref(false);

function syncMaxState() {
  isMaximized.value =
    window.outerWidth >= window.screen.availWidth - 4 &&
    window.outerHeight >= window.screen.availHeight - 4;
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
  all: { title: "全部任务", sub: "分段、多源、断点续传" },
  active: { title: "下载中", sub: "多连接并行拉取" },
  done: { title: "已完成", sub: "合并校验后归档" },
  paused: { title: "已暂停", sub: "断点切片随时续传" },
  error: { title: "失败任务", sub: "排查后原地重试" },
};

const filtered = computed(() => tasks.value.filter(MATCHERS[filter.value] || MATCHERS.all));
const selected = computed(() => tasks.value.find((task) => task.id === selectedId.value) || null);
const heading = computed(() =>
  view.value === "subs"
    ? { title: "RSS 订阅", sub: "定时追新，命中关键词自动建任务" }
    : HEADINGS[filter.value] || HEADINGS.all,
);

const freeText = computed(() => {
  const free = overview.value?.disk?.free;
  return free ? formatBytes(free, 0) : "—";
});

const diskUsedPct = computed(() => {
  const total = overview.value?.disk?.total || 0;
  const free = overview.value?.disk?.free || 0;
  if (!total) return 0;
  return Math.min(100, Math.max(4, Math.round(((total - free) / total) * 100)));
});

const totalLandedText = computed(() => {
  const bytes = tasks.value.reduce((sum, t) => sum + (t.status === "done" ? t.total : t.downloaded), 0);
  return formatBytes(bytes, 1);
});

const sparkPaths = computed(() => {
  const samples = speedHistory.value.slice(-22);
  const pts = samples.length >= 2 ? samples : [0, ...samples, 0];
  const w = 132;
  const h = 42;
  const peak = Math.max(...pts, 1024);
  const coords = pts.map((v, i) => {
    const x = (i / Math.max(pts.length - 1, 1)) * w;
    const y = h - 4 - (v / peak) * (h - 9);
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  const line = `M${coords.join(" L")}`;
  const area = `${line} L${w},${h} L0,${h} Z`;
  return { line, area };
});

async function onCreate(payloads) {
  const list = Array.isArray(payloads) ? payloads : [payloads];
  let ok = 0;
  for (const payload of list) {
    try {
      const task = await createTask(payload);
      ok += 1;
      if (list.length === 1) notify(`已加入队列：${task.filename}`, "ok");
    } catch (error) {
      notify(error.message || "创建任务失败", "bad");
    }
  }
  if (list.length > 1 && ok) notify(`已创建 ${ok} 个任务`, "ok");
}

function onSelect(id) {
  selectedId.value = selectedId.value === id ? null : id;
}

async function onRemove(payload) {
  const id = typeof payload === "string" ? payload : payload?.id;
  const deleteFile = typeof payload === "string" ? false : Boolean(payload?.deleteFile);
  if (!id) return;
  if (selectedId.value === id) selectedId.value = null;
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
    selectedId.value = task.id;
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

function onKey(event) {
  const tag = document.activeElement?.tagName;
  const typing = ["INPUT", "TEXTAREA", "SELECT"].includes(tag);
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    view.value = "tasks";
    taskListRef.value?.focusSearch?.();
    return;
  }
  if ((event.ctrlKey || event.metaKey) && event.key === ",") {
    event.preventDefault();
    settingsOpen.value = true;
    return;
  }
  if (event.key === "Escape") {
    closeContext();
    if (!settingsOpen.value) selectedId.value = null;
    return;
  }
  if (typing || settingsOpen.value) return;
  if (event.key === "/") {
    event.preventDefault();
    view.value = "tasks";
    taskListRef.value?.focusSearch?.();
  } else if (event.key === " " && selected.value) {
    event.preventDefault();
    const t = selected.value;
    if (["downloading", "merging", "probing", "queued"].includes(t.status)) controls.pause(t.id);
    else if (t.status !== "done") controls.resume(t.id);
  }
}

onMounted(() => {
  syncMaxState();
  window.addEventListener("resize", syncMaxState);
  window.addEventListener("keydown", onKey);
  window.addEventListener("click", closeContext);
});
onBeforeUnmount(() => {
  window.removeEventListener("resize", syncMaxState);
  window.removeEventListener("keydown", onKey);
  window.removeEventListener("click", closeContext);
});
</script>

<template>
  <div class="shell" :class="{ maximized: isMaximized }">
    <TitleBar
      :theme="theme"
      :connected="connected"
      :speed="stats.speed || 0"
      :global-limit="settings.global_speed_limit || 0"
      :update-info="updateInfo"
      @update:theme="setTheme"
      @update:global-limit="setGlobalSpeedLimit"
      @open-update="openSettings(true)"
    />

    <!-- Arc Studio Bento 悬浮圆角主画布 -->
    <div class="workspace-card">
      <!-- 顶部胶囊导航条 -->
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

      <!-- 主内容区 + 右侧滑出检查器 -->
      <div class="stage">
        <main class="main">
          <!-- 4 格实时 Bento 遥测条 -->
          <section v-if="view === 'tasks'" class="bento-strip" aria-label="实时状态概览">
            <div class="kpi-card wide">
              <div class="kpi-info">
                <span class="kpi-k">实时总吞吐</span>
                <strong class="kpi-v mono">{{ stats.speed > 0 ? formatSpeed(stats.speed) : "0 KB/s" }}</strong>
                <span class="kpi-sub">{{ stats.active ? `${stats.active} 个活跃任务并行拉取` : "当前空闲 · 等待任务" }}</span>
              </div>
              <svg class="spark" viewBox="0 0 132 42" aria-hidden="true">
                <defs>
                  <linearGradient id="ferrySparkGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stop-color="var(--accent)" stop-opacity="0.35" />
                    <stop offset="100%" stop-color="var(--accent)" stop-opacity="0" />
                  </linearGradient>
                </defs>
                <path :d="sparkPaths.area" fill="url(#ferrySparkGrad)" />
                <path :d="sparkPaths.line" fill="none" stroke="var(--accent)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </div>

            <div class="kpi-card">
              <span class="kpi-k">活跃队列</span>
              <strong class="kpi-v mono">{{ stats.active || 0 }} / {{ stats.total || 0 }}</strong>
              <span class="kpi-sub">并发上限 {{ settings.max_concurrent_tasks || 3 }} · 排队 {{ stats.queued || 0 }}</span>
            </div>

            <div class="kpi-card">
              <span class="kpi-k">已完成归档</span>
              <strong class="kpi-v mono">{{ stats.done || 0 }} 项</strong>
              <span class="kpi-sub">累计已落地 {{ totalLandedText }}</span>
            </div>

            <div
              class="kpi-card clickable"
              :title="overview?.download_dir ? `点击打开：${overview.download_dir}` : '存储目录'"
              @click="overview?.download_dir && controls.reveal(overview.download_dir)"
            >
              <div class="kpi-disk-head">
                <span class="kpi-k">存储余量</span>
                <span class="mono kpi-pct">{{ diskUsedPct }}% 已用</span>
              </div>
              <strong class="kpi-v mono">{{ freeText }}</strong>
              <div class="disk-track"><span class="disk-fill" :style="{ width: `${diskUsedPct}%` }" /></div>
            </div>
          </section>

          <div class="content">
            <template v-if="view === 'tasks'">
              <UrlComposer :settings="settings" @created="onCreate" @notify="notify" />
              <TaskList
                ref="taskListRef"
                :tasks="filtered"
                :filter="filter"
                :selected-id="selectedId"
                @select="onSelect"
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
            </template>

            <SubscriptionsPanel
              v-else
              :subscriptions="subscriptions"
              :settings="settings"
              :busy="subBusy"
              @create="createSubscription"
              @check="checkSubscription"
              @toggle="toggleSubscription"
              @remove="removeSubscription"
            />
          </div>

          <footer class="page-foot micro">
            <span>FERRY · ARC BENTO · LOCAL 127.0.0.1</span>
            <span>快捷键：Ctrl+K 搜索 · Ctrl+, 设置 · Space 暂停/继续 · 右键任务呼出菜单</span>
          </footer>
        </main>

        <Transition name="slide">
          <div v-if="selected" class="aside" @mousedown.self="selectedId = null">
            <TaskDetail
              :task="selected"
              @close="selectedId = null"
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
  display: flex;
  flex-direction: column;
  height: 100vh;
  padding: 0 10px 10px;
  overflow: hidden;
  border-radius: 12px;
  box-shadow: inset 0 0 0 1px var(--canvas-border);
}
.shell.maximized {
  border-radius: 0;
  box-shadow: none;
}

.workspace-card {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  border-radius: 16px;
  background: var(--canvas-bg);
  backdrop-filter: blur(24px);
  border: 1px solid var(--canvas-border);
  box-shadow: var(--canvas-shadow);
  overflow: hidden;
}

.arc-topbar {
  flex: none;
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 10px 18px;
  border-bottom: 1px solid var(--line);
  background: var(--glass);
}

.nav-pills {
  display: inline-flex;
  padding: 3px;
  border-radius: 11px;
  background: var(--panel-2);
  border: 1px solid var(--line);
  gap: 2px;
}
.nav-item {
  height: 30px;
  padding: 0 11px;
  border-radius: 8px;
  border: 0;
  background: transparent;
  color: var(--text-2);
  font-size: 12.5px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  transition: all 0.14s ease;
  white-space: nowrap;
}
.nav-item:hover {
  color: var(--text);
}
.nav-item.active {
  background: var(--panel);
  color: var(--accent-ink);
  font-weight: 600;
  box-shadow: 0 2px 8px -2px rgba(0, 0, 0, 0.14);
}
.nav-item b {
  font-size: 11px;
  font-weight: 500;
  opacity: 0.72;
}

.masthead {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
  margin-left: 4px;
}
.masthead h1 {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--text);
  white-space: nowrap;
}
.mh-sub {
  font-size: 12px;
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.top-right {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}
.top-action {
  height: 32px;
  padding: 0 12px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--text-2);
  font-size: 12.5px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  transition: all 0.14s ease;
}
.top-action:hover {
  border-color: var(--line-strong);
  color: var(--text);
  background: var(--panel-hover);
}
.top-action.active {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent-ink);
}

.stage {
  flex: 1;
  min-height: 0;
  position: relative;
  display: flex;
  overflow: hidden;
}

.main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  padding: 14px 20px 10px;
  gap: 12px;
  overflow-y: auto;
}

.bento-strip {
  display: grid;
  grid-template-columns: 1.55fr 1fr 1fr 1fr;
  gap: 12px;
  flex: none;
}
.kpi-card {
  padding: 12px 15px;
  border-radius: 13px;
  border: 1px solid var(--line);
  background: var(--panel);
  box-shadow: var(--shadow);
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 3px;
  min-width: 0;
}
.kpi-card.wide {
  flex-direction: row;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.kpi-card.clickable {
  cursor: pointer;
  transition: border-color 0.14s ease, background 0.14s ease;
}
.kpi-card.clickable:hover {
  border-color: var(--line-strong);
  background: var(--panel-hover);
}
.kpi-info {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.kpi-k {
  font-size: 11px;
  color: var(--text-3);
}
.kpi-v {
  font-size: 18px;
  font-weight: 700;
  letter-spacing: -0.02em;
  color: var(--text);
  line-height: 1.2;
}
.kpi-sub {
  font-size: 11px;
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.spark {
  width: 124px;
  height: 40px;
  flex: none;
  overflow: visible;
}
.kpi-disk-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.kpi-pct {
  font-size: 10.5px;
  color: var(--text-3);
}
.disk-track {
  margin-top: 4px;
  height: 5px;
  border-radius: 99px;
  background: var(--line);
  overflow: hidden;
}
.disk-fill {
  display: block;
  height: 100%;
  border-radius: 99px;
  background: var(--accent);
}

.content {
  display: flex;
  flex-direction: column;
  gap: 12px;
  flex: 1;
  min-height: 0;
}

.page-foot {
  flex: none;
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding-top: 8px;
  border-top: 1px solid var(--rule);
  font-size: 10px;
  color: var(--text-4);
}

.aside {
  position: absolute;
  inset: 0;
  z-index: 40;
  display: flex;
  justify-content: flex-end;
  background: var(--scrim);
  backdrop-filter: blur(4px);
}

.slide-enter-active,
.slide-leave-active {
  transition: opacity 0.14s ease;
}
.slide-enter-from,
.slide-leave-to {
  opacity: 0;
}

/* 右键快捷菜单 */
.ctx-menu {
  position: fixed;
  width: 192px;
  padding: 6px;
  border-radius: 12px;
  border: 1px solid var(--line-strong);
  background: var(--panel);
  box-shadow: var(--shadow-lg);
  z-index: 95;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.ctx-item {
  height: 32px;
  padding: 0 10px;
  border-radius: 8px;
  border: 0;
  background: transparent;
  color: var(--text);
  font-size: 12.5px;
  display: flex;
  align-items: center;
  gap: 8px;
  text-align: left;
  cursor: pointer;
}
.ctx-item:hover {
  background: var(--accent-soft);
  color: var(--accent-ink);
}
.ctx-item.danger:hover {
  background: var(--bad-soft);
  color: var(--bad);
}
.ctx-sep {
  height: 1px;
  background: var(--line);
  margin: 4px 6px;
}

@media (max-width: 1120px) {
  .masthead .mh-sub {
    display: none;
  }
  .bento-strip {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 780px) {
  .arc-topbar {
    flex-wrap: wrap;
    gap: 8px;
  }
  .masthead {
    display: none;
  }
  .page-foot {
    flex-direction: column;
    align-items: flex-start;
    gap: 4px;
  }
}
</style>
