import { onBeforeUnmount, onMounted, ref } from "vue";
import { api } from "../api";
import { applyTheme, getThemeMeta, loadStoredTheme, normalizeTheme } from "../utils/themes";

export function useDownloader() {
  const tasks = ref([]);
  const stats = ref({ speed: 0, active: 0, queued: 0, done: 0, paused: 0, error: 0, total: 0 });
  const settings = ref({});
  const overview = ref(null);
  const connected = ref(false);
  const toasts = ref([]);
  const subscriptions = ref([]);
  const subBusy = ref("");
  const speedHistory = ref([]);
  const theme = ref(applyTheme(loadStoredTheme()));
  const updateInfo = ref(null);

  let source = null;
  let seq = 0;
  let diskTimer = null;
  let lastDoneCount = -1;
  let lastDownloadDir = "";
  let themeSynced = false;
  let notifiedUpdateVersion = "";

  function notify(message, tone = "info") {
    const id = ++seq;
    // 合并连续相同提示并控制最多显示 3 条，避免快速操作时堆栈过高
    const next = toasts.value.filter((item) => item.message !== message).slice(-2);
    toasts.value = [...next, { id, message, tone }];
    window.setTimeout(() => {
      toasts.value = toasts.value.filter((item) => item.id !== id);
    }, 3400);
  }

  function applySnapshot(data) {
    tasks.value = data.tasks || [];
    stats.value = data.stats || stats.value;
    if (data.settings) {
      settings.value = data.settings;
      if (!themeSynced && data.settings.ui_theme) {
        themeSynced = true;
        let targetTheme = normalizeTheme(data.settings.ui_theme);
        try {
          if (!window.localStorage.getItem("ferry_v3_theme_migrated")) {
            window.localStorage.setItem("ferry_v3_theme_migrated", "1");
            if (targetTheme === "arc") {
              targetTheme = "obsidian";
              api.patchSettings({ ui_theme: "obsidian" }).catch(() => {});
            }
          }
        } catch {
          /* ignore */
        }
        theme.value = applyTheme(targetTheme);
      }
      if (data.settings.download_dir && data.settings.download_dir !== lastDownloadDir) {
        lastDownloadDir = data.settings.download_dir;
        refreshOverview();
      }
    }
    const doneNow = Number(data.stats?.done) || 0;
    if (lastDoneCount >= 0 && doneNow > lastDoneCount) {
      refreshOverview();
    }
    lastDoneCount = doneNow;

    const sample = Number(data.stats?.speed) || 0;
    speedHistory.value = [...speedHistory.value.slice(-27), sample];

    if (data.update) {
      updateInfo.value = data.update;
      const latest = data.update.latest || data.update.target || "";
      if (data.update.stage === "available" && latest && latest !== notifiedUpdateVersion) {
        notifiedUpdateVersion = latest;
        notify(`发现新版本 v${latest}，点击顶部更新按钮可一键升级`, "ok");
      }
    }
  }

  function connect() {
    if (source) source.close();
    source = new EventSource("/api/events");
    source.onopen = () => {
      connected.value = true;
    };
    source.onmessage = (event) => {
      connected.value = true;
      try {
        applySnapshot(JSON.parse(event.data));
      } catch {
        /* 忽略单帧解析失败，下一帧自愈 */
      }
    };
    source.onerror = () => {
      connected.value = false;
    };
  }

  async function guard(action, successMessage) {
    try {
      const result = await action();
      if (successMessage) notify(successMessage, "ok");
      return result;
    } catch (error) {
      notify(error.message || "操作失败", "bad");
      return null;
    }
  }

  async function refreshOverview() {
    try {
      overview.value = await api.overview();
    } catch {
      overview.value = null;
    }
  }

  async function createTask(payload) {
    return api.create(payload);
  }

  async function setTheme(nextId, silent = false) {
    const applied = applyTheme(nextId);
    theme.value = applied;
    themeSynced = true;
    try {
      const next = await api.patchSettings({ ui_theme: applied });
      if (next) settings.value = next;
    } catch {
      /* 离线或初始化期间仅保留本地皮肤生效 */
    }
    if (!silent) {
      const meta = getThemeMeta(applied);
      notify(`已切换皮肤：${meta.name}`, "ok");
    }
  }

  async function setGlobalSpeedLimit(limitKbps) {
    const val = Math.max(0, Math.round(Number(limitKbps) || 0));
    const next = await guard(() => api.patchSettings({ global_speed_limit: val }));
    if (next) {
      settings.value = next;
      notify(val > 0 ? `全局限速已设为 ${val >= 1024 ? `${(val / 1024).toFixed(1)} MB/s` : `${val} KB/s`}` : "已取消全局限速", "ok");
    }
    return next;
  }

  const controls = {
    pause: (id) => guard(() => api.pause(id)),
    resume: (id) => guard(() => api.resume(id)),
    cancel: (id) => guard(() => api.cancel(id), "已取消"),
    remove: (id, deleteFile) => guard(() => api.remove(id, deleteFile), "任务已移除"),
    reveal: (path) => guard(() => api.reveal(path)),
    openFile: (path) => guard(() => api.openFile(path)),
    pickFolder: (initial) => guard(() => api.pickFolder(initial)),
    patchTask: (id, patch, msg) => guard(() => api.patchTask(id, patch), msg),
    reprobe: async (id) => {
      const res = await guard(() => api.reprobeTask(id));
      if (res) notify("已重新探测来源与分段信息", "ok");
      return res;
    },
    pauseAll: async () => {
      const res = await guard(() => api.pauseAll());
      if (res) notify(res.count ? `已暂停 ${res.count} 个任务` : "当前没有进行中的任务", res.count ? "ok" : "info");
    },
    resumeAll: async () => {
      const res = await guard(() => api.resumeAll());
      if (res) notify(res.count ? `已恢复 ${res.count} 个任务` : "没有可恢复的暂停任务", res.count ? "ok" : "info");
    },
    retryFailed: async () => {
      const res = await guard(() => api.retryFailed());
      if (res) notify(res.count ? `已重试 ${res.count} 个失败任务` : "当前没有失败任务", res.count ? "ok" : "info");
    },
    clearDone: async (deleteFiles = false) => {
      const res = await guard(() => api.clearDone(deleteFiles));
      if (res) notify(res.count ? `已清理 ${res.count} 条已完成记录` : "没有可清理的已完成任务", res.count ? "ok" : "info");
    },
  };

  async function loadSubscriptions() {
    try {
      subscriptions.value = await api.subscriptions();
    } catch {
      subscriptions.value = [];
    }
  }

  async function createSubscription(payload) {
    const sub = await guard(() => api.createSubscription(payload), "订阅已创建");
    await loadSubscriptions();
    return sub;
  }

  async function checkSubscription(id) {
    subBusy.value = id;
    try {
      const result = await api.checkSubscription(id);
      notify(result.created ? `发现 ${result.created} 个新条目` : "没有新条目", result.created ? "ok" : "info");
      await loadSubscriptions();
    } catch (error) {
      notify(error.message || "检查失败", "bad");
    } finally {
      subBusy.value = "";
    }
  }

  async function toggleSubscription({ id, enabled }) {
    await guard(() => api.updateSubscription(id, { enabled }));
    await loadSubscriptions();
  }

  async function removeSubscription(id) {
    await guard(() => api.deleteSubscription(id), "订阅已删除");
    await loadSubscriptions();
  }

  async function saveSettings(patch) {
    const next = await guard(() => api.patchSettings(patch), "设置已更新");
    if (next) {
      settings.value = next;
      if (next.ui_theme) {
        theme.value = applyTheme(normalizeTheme(next.ui_theme));
      }
      refreshOverview();
    }
    return next;
  }

  onMounted(() => {
    connect();
    refreshOverview();
    loadSubscriptions();
    diskTimer = window.setInterval(() => {
      if (stats.value.active > 0) refreshOverview();
    }, 20000);
  });

  onBeforeUnmount(() => {
    if (source) source.close();
    if (diskTimer) window.clearInterval(diskTimer);
  });

  return {
    tasks, stats, settings, overview, connected, toasts,
    subscriptions, subBusy, speedHistory, theme, updateInfo,
    notify, createTask, controls, saveSettings, refreshOverview,
    setTheme, setGlobalSpeedLimit,
    createSubscription, checkSubscription, toggleSubscription, removeSubscription,
  };
}
