<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import Modal from "./ui/Modal.vue";
import Stepper from "./ui/Stepper.vue";
import Toggle from "./ui/Toggle.vue";
import AppIcon from "./AppIcon.vue";
import { api } from "../api";
import { THEMES } from "../utils/themes";

const props = defineProps({
  settings: { type: Object, default: () => ({}) },
  theme: { type: String, default: "arc" },
  focusUpdate: { type: Boolean, default: false },
});
const emit = defineEmits(["close", "save", "update:theme", "notify"]);
const updateSectionRef = ref(null);

const draft = reactive({
  download_dir: props.settings.download_dir || "",
  max_concurrent_tasks: props.settings.max_concurrent_tasks || 3,
  connections: props.settings.connections || 8,
  global_speed_limit: props.settings.global_speed_limit || 0,
  task_speed_limit: props.settings.task_speed_limit || 0,
  checksum_type: props.settings.checksum_type || "sha256",
  user_agent: props.settings.user_agent || "",
  open_folder_when_done: Boolean(props.settings.open_folder_when_done),
  auto_start: Boolean(props.settings.auto_start),
  bt_port: props.settings.bt_port || 6881,
  bt_upload_limit: props.settings.bt_upload_limit ?? 500,
  update_source: props.settings.update_source || "",
  cookie_browser: props.settings.cookie_browser || "",
  cookie_file: props.settings.cookie_file || "",
  quark_cookie: props.settings.quark_cookie || "",
  youtube_guest: props.settings.youtube_guest ?? true,
  proxy: props.settings.proxy || "",
  ui_theme: props.theme || props.settings.ui_theme || "obsidian",
});

function pickTheme(id) {
  draft.ui_theme = id;
  emit("update:theme", id);
}


const picking = ref(false);
const pickingCookie = ref(false);
const detectingProxy = ref(false);
const detectedProxy = ref(null);
const importing = ref(false);
const quarkStatus = ref({ logged_in: false, cookie_present: false, source: "", nickname: "", message: "", loading: true });
const quarkBusy = ref(false);
const quarkQr = ref(null);
const quarkImportBrowser = ref(draft.cookie_browser && draft.cookie_browser !== "" ? draft.cookie_browser : "edge");
const quarkBrowserOptions = [
  { value: "edge", label: "Edge" },
  { value: "chrome", label: "Chrome" },
  { value: "firefox", label: "Firefox" },
  { value: "brave", label: "Brave" },
];
const showManualQuark = ref(false);
let quarkPollTimer = null;
let quarkPolling = false;

function stopQuarkPoll() {
  if (quarkPollTimer) {
    window.clearInterval(quarkPollTimer);
    quarkPollTimer = null;
  }
}

async function refreshQuarkStatus() {
  try {
    const res = await api.quarkStatus();
    quarkStatus.value = { ...(res || {}), logged_in: Boolean(res?.logged_in), loading: false };
  } catch (error) {
    quarkStatus.value = { ...quarkStatus.value, loading: false, message: error.message || "夸克登录状态检测失败" };
  }
}

async function syncQuarkCookie() {
  try {
    const fresh = await api.settings();
    draft.quark_cookie = fresh?.quark_cookie || "";
  } catch {
    /* 状态刷新失败时保留当前值 */
  }
}

async function startQuarkLogin() {
  if (quarkBusy.value) return;
  quarkBusy.value = true;
  stopQuarkPoll();
  try {
    const res = await api.quarkQrStart();
    quarkQr.value = {
      sessionId: res.session_id,
      image: res.image,
      message: res.message || "请使用夸克 App 扫码登录",
      status: "waiting",
    };
    quarkPollTimer = window.setInterval(pollQuarkLogin, 1800);
  } catch (error) {
    quarkBusy.value = false;
    emit("notify", error.message || "获取二维码失败", "bad");
  }
}

async function pollQuarkLogin() {
  if (!quarkQr.value || quarkPolling) return;
  quarkPolling = true;
  try {
    const res = await api.quarkQrPoll(quarkQr.value.sessionId);
    if (res.status === "success") {
      stopQuarkPoll();
      quarkQr.value = null;
      quarkBusy.value = false;
      await syncQuarkCookie();
      await refreshQuarkStatus();
      emit("notify", res.nickname ? `夸克登录成功：${res.nickname}` : "夸克登录成功，登录态已保存", "ok");
      return;
    }
    if (quarkQr.value) {
      quarkQr.value = { ...quarkQr.value, message: res.message || quarkQr.value.message, status: res.status || "waiting" };
    }
    if (res.status === "expired" || res.status === "error") {
      stopQuarkPoll();
      quarkBusy.value = false;
    }
  } catch (error) {
    if (quarkQr.value) {
      quarkQr.value = { ...quarkQr.value, message: error.message || "查询登录状态失败，稍后自动重试" };
    }
  } finally {
    quarkPolling = false;
  }
}

function cancelQuarkLogin() {
  stopQuarkPoll();
  quarkQr.value = null;
  quarkBusy.value = false;
}

async function importQuarkBrowser() {
  if (quarkBusy.value) return;
  quarkBusy.value = true;
  try {
    const res = await api.quarkImport(quarkImportBrowser.value);
    await syncQuarkCookie();
    await refreshQuarkStatus();
    if (!draft.cookie_browser) draft.cookie_browser = quarkImportBrowser.value;
    emit("notify", res.message || "已导入夸克登录态", "ok");
  } catch (error) {
    emit("notify", error.message || "导入浏览器 Cookie 失败", "bad");
  } finally {
    quarkBusy.value = false;
  }
}

async function logoutQuark() {
  if (quarkBusy.value) return;
  quarkBusy.value = true;
  try {
    await api.quarkLogout();
    draft.quark_cookie = "";
    quarkQr.value = null;
    stopQuarkPoll();
    await refreshQuarkStatus();
    emit("notify", "已清除夸克登录态", "ok");
  } catch (error) {
    emit("notify", error.message || "清除登录态失败", "bad");
  } finally {
    quarkBusy.value = false;
  }
}

onBeforeUnmount(() => {
  stopQuarkPoll();
  stopPoll();
});


const proxyHint = computed(() => {
  if (draft.proxy.trim()) return "已手动指定代理；留空可恢复每台电脑自动识别";
  if (detectedProxy.value?.proxy) {
    const src = detectedProxy.value.source === "system" ? "系统代理" : "本地端口";
    return `自动识别已启用（${src}）：${detectedProxy.value.proxy}`;
  }
  return "留空即自动识别本机代理；开启梯子后点击「自动识别」即可";
});

async function runDetectProxy(notifyUser = false) {
  detectingProxy.value = true;
  try {
    const res = await api.detectProxy();
    detectedProxy.value = res;
    if (notifyUser) {
      if (res?.proxy) {
        draft.proxy = "";
        emit("notify", `已自动识别本机代理：${res.proxy}（留空即自动生效）`, "ok");
      } else {
        emit("notify", "未检测到系统代理或常见本地端口，请确认梯子已开启或手动填写", "info");
      }
    }
  } catch (error) {
    if (notifyUser) emit("notify", error.message || "代理检测失败", "bad");
  } finally {
    detectingProxy.value = false;
  }
}

// 每次打开时同步一次最新设置并拉取更新状态
onMounted(async () => {
  Object.assign(draft, {
    update_source: props.settings.update_source || draft.update_source,
  });
  runDetectProxy(false);
  refreshQuarkStatus();
  await refreshUpdate();
  pickedVersion.value = upd.value?.target || upd.value?.latest || "";
  if (props.focusUpdate && updateSectionRef.value) {
    updateSectionRef.value.scrollIntoView({ behavior: "smooth", block: "center" });
  }
});
watch(
  () => props.settings.update_source,
  (value) => {
    if (value && value !== draft.update_source) draft.update_source = value;
  },
);
const upd = ref(null);
const updBusy = ref("");
const pickedVersion = ref("");
let pollTimer = null;
const checksumOptions = [
  { value: "sha256", label: "SHA-256" },
  { value: "md5", label: "MD5" },
  { value: "none", label: "不校验" },
];
const cookieBrowserOptions = [
  { value: "", label: "不读取" },
  { value: "edge", label: "Edge" },
  { value: "chrome", label: "Chrome" },
  { value: "firefox", label: "Firefox" },
  { value: "brave", label: "Brave" },
];

const speedHint = computed(() =>
  draft.global_speed_limit > 0 ? `当前限制 ${draft.global_speed_limit} KB/s` : "不限制总带宽",
);

async function pickFolder() {
  picking.value = true;
  try {
    let result = null;
    const bridge = window.pywebview?.api;
    if (bridge) {
      // 桌面版：用 WebView2 原生对话框
      result = await bridge.pick_folder(draft.download_dir || "");
    } else {
      // 浏览器模式：走后端 tkinter（若可用）
      result = await api.pickFolder(draft.download_dir);
    }
    if (result && result.path) draft.download_dir = result.path;
  } catch (error) {
    emit("notify", error.message || "无法打开选择窗口", "bad");
  } finally {
    picking.value = false;
  }
}

async function pickCookieFile() {
  pickingCookie.value = true;
  try {
    let result = null;
    const bridge = window.pywebview?.api;
    if (bridge?.pick_file) {
      result = await bridge.pick_file(draft.cookie_file || "", "*.txt");
    } else {
      result = await api.pickFile(draft.cookie_file || "", "*.txt");
    }
    if (result && result.path) draft.cookie_file = result.path;
  } catch (error) {
    emit("notify", error.message || "无法打开文件选择窗口", "bad");
  } finally {
    pickingCookie.value = false;
  }
}

async function refreshUpdate() {
  try {
    upd.value = await api.updateStatus();
  } catch {
    upd.value = null;
  }
}

async function updateAction(kind) {
  updBusy.value = kind;
  try {
    if (kind === "check") {
      // 直接把当前输入框里的更新源发给后端并同步保存，不必先点「保存设置」再检查
      upd.value = await api.updateCheck(draft.update_source.trim());
      pickedVersion.value = upd.value?.target || upd.value?.latest || "";
      if (upd.value?.error) {
        emit("notify", upd.value.error, "bad");
      } else if (upd.value?.stage === "available") {
        emit("notify", `发现新版本 v${upd.value.latest}，点击下载即可升级`, "ok");
      } else if (upd.value?.latest) {
        emit("notify", `检查完成：当前已是最新版本（v${upd.value.current}）`, "info");
      } else {
        emit("notify", "未在更新源中发现可用版本", "info");
      }
    } else if (kind === "download") {
      upd.value = await api.updateDownload(pickedVersion.value || undefined);
      if (upd.value?.error) emit("notify", upd.value.error, "bad");
    } else {
      upd.value = await api.updateDownload();
    }
  } catch (error) {
    emit("notify", error.message || "操作失败", "bad");
  } finally {
    updBusy.value = "";
  }
  if (upd.value?.stage === "downloading") startPoll();
}

function startPoll() {
  stopPoll();
  pollTimer = window.setInterval(async () => {
    try {
      upd.value = await api.updateStatus();
    } catch {
      /* 忽略轮询失败 */
    }
    if (!["downloading", "checking"].includes(upd.value?.stage)) stopPoll();
  }, 700);
}

function stopPoll() {
  if (pollTimer) {
    window.clearInterval(pollTimer);
    pollTimer = null;
  }
}

async function importSource() {
  importing.value = true;
  try {
    const bridge = window.pywebview?.api;
    if (!bridge?.pick_file) {
      emit("notify", "请在桌面版中使用导入按钮，或直接把 manifest 路径粘贴到更新源一栏", "bad");
      return;
    }
    const chosen = await bridge.pick_file(draft.update_source || "", "*.json;*.txt");
    if (!chosen?.path) return;
    const result = await api.updateImport(chosen.path);
    if (!result.ok) {
      emit("notify", result.error || "导入失败", "bad");
      return;
    }
    draft.update_source = result.path;
    emit("notify", `已导入更新源：${result.latest}（共 ${result.versions.length} 个版本）`, "ok");
    updBusy.value = "check";
    upd.value = await api.updateCheck();
    pickedVersion.value = upd.value?.target || upd.value?.latest || "";
    updBusy.value = "";
  } catch (error) {
    emit("notify", error.message || "导入失败", "bad");
  } finally {
    importing.value = false;
  }
}

async function onVersionChange() {
  const version = pickedVersion.value;
  if (!version) return;
  try {
    upd.value = await api.updatePick(version);
  } catch {
    const row = (upd.value?.versions || []).find((item) => item.version === version);
    if (row) upd.value = { ...upd.value, target: row.version, notes: row.notes };
  }
}

const versionOptions = computed(() => upd.value?.versions || []);
const isOlder = computed(() => {
  const target = pickedVersion.value;
  const current = upd.value?.current;
  if (!target || !current || target === current) return false;
  const a = target.split(".").map((n) => parseInt(n, 10) || 0);
  const b = String(current).split(".").map((n) => parseInt(n, 10) || 0);
  for (let i = 0; i < 3; i += 1) {
    if ((a[i] || 0) < (b[i] || 0)) return true;
    if ((a[i] || 0) > (b[i] || 0)) return false;
  }
  return false;
});

async function applyUpdate() {
  updBusy.value = "apply";
  try {
    const result = await api.updateApply();
    upd.value = result;
    if (result?.stage !== "applying") {
      // 开发模式 / 更新包异常时不会进入 applying，此时绝不能退出软件
      emit("notify", result?.error || "更新尚未就绪，无法重启安装", "bad");
      updBusy.value = "";
      return;
    }
    await api.quit();
  } catch (error) {
    emit("notify", error.message || "应用更新失败", "bad");
    updBusy.value = "";
  }
}

const updateStageText = computed(() => {
  const stage = upd.value?.stage;
  if (stage === "checking") return "正在检查更新";
  if (stage === "downloading") return `正在下载 ${upd.value.progress || 0}%`;
  if (stage === "available") {
    return isOlder.value
      ? `将回退到旧版本 ${pickedVersion.value}`
      : `发现新版本 ${upd.value.latest}，可下载安装`;
  }
  if (stage === "ready") {
    return `版本 ${upd.value.target || upd.value.latest} 已就绪，点击「重启并更新」完成安装`;
  }
  if (stage === "applying") return "正在应用更新，软件即将重启";
  if (upd.value?.error) return upd.value.error;
  if (upd.value?.latest) {
    const current = upd.value.current;
    const latest = upd.value.latest;
    if (!current || current === latest) return `已是最新版本（${latest}）`;
    const older = current.localeCompare(latest, undefined, { numeric: true }) < 0;
    return older
      ? `本机 ${current} · 清单最新 ${latest}，可更新`
      : `本机 ${current} · 清单最新 ${latest}（清单版本较旧）`;
  }
  if (!draft.update_source) return "尚未配置更新源，请在更新源一栏填写 manifest 地址";
  return "点击「检查更新」获取最新状态";
});

function save() {
  emit("save", {
    download_dir: draft.download_dir,
    max_concurrent_tasks: Number(draft.max_concurrent_tasks) || 1,
    connections: Number(draft.connections) || 8,
    global_speed_limit: Math.max(0, Number(draft.global_speed_limit) || 0),
    task_speed_limit: Math.max(0, Number(draft.task_speed_limit) || 0),
    checksum_type: draft.checksum_type,
    user_agent: draft.user_agent,
    open_folder_when_done: draft.open_folder_when_done,
    auto_start: draft.auto_start,
    update_source: draft.update_source,
    bt_port: Number(draft.bt_port) || 6881,
    bt_upload_limit: Math.max(0, Number(draft.bt_upload_limit) || 0),
    cookie_browser: draft.cookie_browser,
    cookie_file: draft.cookie_file.trim(),
    quark_cookie: draft.quark_cookie.trim(),
    youtube_guest: Boolean(draft.youtube_guest),
    proxy: draft.proxy.trim(),
    ui_theme: draft.ui_theme,
  });
}
</script>

<template>
  <Modal title="偏好设置" subtitle="改动即时生效，无需重启" :width="640" @close="emit('close')">
    <div class="sections">
      <section>
        <h3 class="sec-title">外观与皮肤 / Appearance</h3>
        <div class="skin-grid">
          <button
            v-for="item in THEMES"
            :key="item.id"
            class="skin-card"
            :class="{ on: draft.ui_theme === item.id }"
            type="button"
            @click="pickTheme(item.id)"
          >
            <span class="skin-swatch" :style="{ background: item.swatch }" />
            <span class="skin-name">{{ item.name }}</span>
            <small class="skin-en">{{ item.en }}</small>
          </button>
        </div>
      </section>

      <section>
        <h3 class="sec-title">存储</h3>
        <div class="row">
          <div class="label">
            <span>默认保存目录</span>
            <small>新任务默认落到这里</small>
          </div>
          <div class="control wide">
            <input v-model="draft.download_dir" class="text" spellcheck="false" :title="draft.download_dir" />
            <button class="mini" type="button" :disabled="picking" @click="pickFolder">
              <AppIcon name="folder" :size="14" />{{ picking ? "选择中" : "选择" }}
            </button>
          </div>
        </div>
        <div class="row">
          <div class="label">
            <span>完成后打开目录</span>
            <small>任务结束自动定位到文件</small>
          </div>
          <div class="control">
            <Toggle v-model="draft.open_folder_when_done" />
          </div>
        </div>
      </section>

      <section>
        <h3 class="sec-title">并发</h3>
        <div class="row">
          <div class="label">
            <span>同时下载任务数</span>
            <small>多任务之间的并发上限</small>
          </div>
          <div class="control"><Stepper v-model="draft.max_concurrent_tasks" :min="1" :max="10" /></div>
        </div>
        <div class="row">
          <div class="label">
            <span>每任务连接数</span>
            <small>单文件并行切片数，1–32</small>
          </div>
          <div class="control"><Stepper v-model="draft.connections" :min="1" :max="32" /></div>
        </div>
        <div class="row">
          <div class="label">
            <span>新建任务自动开始</span>
            <small>关闭后仅入队，手动启动</small>
          </div>
          <div class="control"><Toggle v-model="draft.auto_start" /></div>
        </div>
      </section>

      <section ref="updateSectionRef">
        <h3 class="sec-title">软件更新 / Update</h3>
        <div class="row">
          <div class="label">
            <span>本机版本</span>
            <small>当前安装的版本号，不依赖联网检查</small>
          </div>
          <div class="control">
            <span class="ver-badge mono">v{{ upd?.current || "—" }}</span>
          </div>
        </div>
        <div class="row">
          <div class="label">
            <span>更新源</span>
            <small>指向 manifest.json 的地址</small>
          </div>
          <div class="control wide inline">
            <input v-model="draft.update_source" class="text" spellcheck="false" />
            <button class="mini" type="button" :disabled="importing" @click="importSource">
              <AppIcon name="file" :size="13" />{{ importing ? "选择中" : "导入" }}
            </button>
          </div>
        </div>
        <div v-if="versionOptions.length" class="row">
          <div class="label">
            <span>目标版本</span>
            <small v-if="isOlder" class="upd-err">将回退到旧版本，可用于更新测试</small>
            <small v-else>从清单中挑选要安装的版本</small>
          </div>
          <div class="control">
            <select v-model="pickedVersion" class="text sel" @change="onVersionChange">
              <option v-for="item in versionOptions" :key="item.version" :value="item.version">
                {{ item.version }}{{ item.version === upd?.current ? "（当前）" : "" }}
              </option>
            </select>
          </div>
        </div>
        <div class="row">
          <div class="label">
            <span>状态</span>
            <small v-if="upd?.error" class="upd-err">{{ upd.error }}</small>
            <small v-else>{{ updateStageText }}</small>
          </div>
          <div class="control">
            <button class="mini" type="button" :disabled="updBusy !== ''" @click="updateAction('check')">
              <AppIcon name="refresh" :size="13" />{{ updBusy === "check" ? "检查中" : "检查更新" }}
            </button>
            <button
              v-if="upd?.stage === 'available' || (upd?.stage === 'error' && (pickedVersion || upd?.url))"
              class="mini hot"
              type="button"
              :disabled="updBusy !== ''"
              @click="updateAction('download')"
            >
              {{
                updBusy === "download"
                  ? "下载中"
                  : `${upd?.stage === "error" ? "重试下载" : "下载"} ${pickedVersion || upd?.latest || ""}`
              }}
            </button>
            <button v-if="upd?.stage === 'ready'" class="mini hot" type="button" :disabled="updBusy !== ''" @click="applyUpdate">
              重启并更新
            </button>
          </div>
        </div>
        <div v-if="upd?.stage === 'downloading'" class="upd-bar">
          <div class="upd-fill" :style="{ width: `${upd.progress || 0}%` }" />
        </div>
        <p v-if="upd?.notes" class="upd-notes">{{ upd.notes }}</p>
      </section>

      <section>
        <h3 class="sec-title">BitTorrent</h3>
        <div class="row">
          <div class="label">
            <span>监听端口</span>
            <small>改动需重启软件生效</small>
          </div>
          <div class="control">
            <div class="unit">
              <input v-model.number="draft.bt_port" class="text small" type="number" min="1024" max="65535" />
            </div>
          </div>
        </div>
        <div class="row">
          <div class="label">
            <span>上传限速</span>
            <small>做种与回传的总上限</small>
          </div>
          <div class="control">
            <div class="unit">
              <input v-model.number="draft.bt_upload_limit" class="text small" type="number" min="0" />
              <span>KB/s</span>
            </div>
          </div>
        </div>
      </section>

      <section>
        <h3 class="sec-title">带宽与校验</h3>
        <div class="row">
          <div class="label">
            <span>全局限速</span>
            <small>{{ speedHint }}</small>
          </div>
          <div class="control">
            <div class="unit">
              <input v-model.number="draft.global_speed_limit" class="text small" type="number" min="0" />
              <span>KB/s</span>
            </div>
          </div>
        </div>
        <div class="row">
          <div class="label">
            <span>单任务限速</span>
            <small>0 表示跟随全局</small>
          </div>
          <div class="control">
            <div class="unit">
              <input v-model.number="draft.task_speed_limit" class="text small" type="number" min="0" />
              <span>KB/s</span>
            </div>
          </div>
        </div>
        <div class="row">
          <div class="label">
            <span>完成校验</span>
            <small>边合并边计算摘要</small>
          </div>
          <div class="control">
            <div class="segmented">
              <button
                v-for="option in checksumOptions"
                :key="option.value"
                type="button"
                :class="{ on: draft.checksum_type === option.value }"
                @click="draft.checksum_type = option.value"
              >
                {{ option.label }}
              </button>
            </div>
          </div>
        </div>
        <div class="row">
          <div class="label">
            <span>User-Agent</span>
            <small>部分站点会按 UA 拒绝请求</small>
          </div>
          <div class="control wide">
            <input v-model="draft.user_agent" class="text" spellcheck="false" />
          </div>
        </div>
        <div class="row">
          <div class="label">
            <span>YouTube 免登录模式</span>
            <small>优先使用免登录多客户端解析公开视频，无需账号；仅在年龄/会员受限时回退 Cookie</small>
          </div>
          <div class="control">
            <Toggle v-model="draft.youtube_guest" />
          </div>
        </div>
        <div class="row">
          <div class="label">
            <span>浏览器 Cookie</span>
            <small>复用登录态解锁大会员/会员高码率</small>
          </div>
          <div class="control">
            <div class="segmented">
              <button
                v-for="option in cookieBrowserOptions"
                :key="option.value"
                type="button"
                :class="{ on: draft.cookie_browser === option.value }"
                @click="draft.cookie_browser = option.value"
              >
                {{ option.label }}
              </button>
            </div>
          </div>
        </div>
        <div class="row">
          <div class="label">
            <span>Cookies 文件</span>
            <small>可选：Netscape 格式 cookies.txt，优先级高于浏览器读取</small>
          </div>
          <div class="control wide" style="display: flex; gap: 6px; align-items: center;">
            <input
              v-model="draft.cookie_file"
              class="text"
              spellcheck="false"
              placeholder="可选：选择本地 cookies.txt 文件路径"
            />
            <button type="button" class="ghost" style="flex: none;" :disabled="pickingCookie" @click="pickCookieFile">
              {{ pickingCookie ? "…" : "选择" }}
            </button>
          </div>
        </div>
        <div class="row quark-row">
          <div class="label">
            <span>夸克网盘</span>
            <small>扫码登录或复用本机浏览器会话；解析分享链接后可展开文件夹、批量勾选加入下载</small>
          </div>
          <div class="control wide quark-actions">
            <div class="quark-status" :class="{ on: quarkStatus.logged_in }">
              <span class="quark-dot" />
              <span>{{ quarkStatus.loading ? "检测中…" : quarkStatus.logged_in ? `已登录${quarkStatus.nickname ? " · " + quarkStatus.nickname : ""}` : "未登录" }}</span>
            </div>
            <div class="quark-btns">
              <button type="button" class="mini hot" :disabled="quarkBusy" @click="startQuarkLogin">{{ quarkQr ? "等待扫码…" : quarkBusy ? "准备中…" : "一键登录夸克" }}</button>
              <select v-model="quarkImportBrowser" class="text sel quark-sel" :disabled="quarkBusy" aria-label="选择要导入 Cookie 的浏览器">
                <option v-for="opt in quarkBrowserOptions" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
              </select>
              <button type="button" class="mini" :disabled="quarkBusy" @click="importQuarkBrowser">导入浏览器 Cookie</button>
              <button v-if="quarkStatus.logged_in || draft.quark_cookie" type="button" class="ghost mini-ghost" :disabled="quarkBusy" @click="logoutQuark">清除登录态</button>
            </div>
          </div>
        </div>
        <p v-if="quarkStatus.message && !quarkQr" class="quark-hint micro">{{ quarkStatus.message }}</p>
        <div v-if="quarkQr" class="quark-qr-box">
          <img class="quark-qr" :src="quarkQr.image" alt="夸克登录二维码" />
          <div class="quark-qr-info">
            <strong>用夸克 App 扫码登录</strong>
            <p>{{ quarkQr.message }}</p>
            <p class="micro">二维码约 5 分钟内有效；扫码确认后自动保存到本机，不需要手动复制 Cookie。</p>
            <button type="button" class="ghost" @click="cancelQuarkLogin">关闭二维码</button>
          </div>
        </div>
        <div class="row quark-manual-row">
          <div class="label">
            <span>手动填写 Cookie（可选）</span>
            <small>{{ draft.quark_cookie ? "当前已有登录态，可在下方替换或清除" : "不使用扫码，或需要手工替换登录态时填写" }}</small>
          </div>
          <div class="control wide">
            <button type="button" class="ghost" @click="showManualQuark = !showManualQuark">{{ showManualQuark ? "收起" : "展开" }}</button>
          </div>
        </div>
        <div v-if="showManualQuark" class="row quark-manual">
          <div class="label">
            <span>夸克网盘 Cookie</span>
            <small>浏览器登录 pan.quark.cn 后复制的 Cookie 字符串（与上方扫码登录二选一即可）</small>
          </div>
          <div class="control wide">
            <input v-model="draft.quark_cookie" class="text" type="password" autocomplete="off" spellcheck="false" placeholder="可选：填入 pan.quark.cn 的 Cookie 字符串" />
          </div>
        </div>
        <div class="row">
          <div class="label">
            <span>代理</span>
            <small>{{ proxyHint }}</small>
          </div>
          <div class="control wide" style="display: flex; gap: 6px; align-items: center;">
            <input
              v-model="draft.proxy"
              class="text"
              spellcheck="false"
              :placeholder="detectedProxy?.proxy ? `自动识别：${detectedProxy.proxy}（留空即可）` : '留空自动识别，或手动填写 http://127.0.0.1:7890'"
            />
            <button
              type="button"
              class="ghost"
              style="flex: none;"
              :disabled="detectingProxy"
              @click="runDetectProxy(true)"
            >
              {{ detectingProxy ? "识别中…" : "自动识别" }}
            </button>
          </div>
        </div>
      </section>
    </div>

    <template #footer>
      <button class="ghost" type="button" @click="emit('close')">取消</button>
      <button class="primary" type="button" @click="save">保存设置</button>
    </template>
  </Modal>
</template>

<style scoped>
.sections {
  display: flex;
  flex-direction: column;
  gap: 22px;
}
.skin-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
  padding-top: 8px;
}
.skin-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 5px;
  padding: 9px 6px;
  border-radius: 11px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  cursor: pointer;
  transition: all 0.14s ease;
}
.skin-card:hover {
  border-color: var(--line-strong);
  background: var(--panel-hover);
}
.skin-card.on {
  border-color: var(--accent);
  background: var(--accent-soft);
  box-shadow: 0 0 0 1px var(--accent);
}
.skin-swatch {
  width: 100%;
  height: 24px;
  border-radius: 7px;
  border: 1px solid var(--line-strong);
}
.skin-name {
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
}
.skin-en {
  font-size: 10px;
  color: var(--text-3);
}
.sec-title {
  margin: 0 0 4px;
  font-family: var(--mono);
  font-size: var(--fs-xs);
  font-weight: 600;
  letter-spacing: 0.16em;
  color: var(--text-2);
  text-transform: uppercase;
  padding-bottom: 7px;
  border-bottom: 1px solid var(--rule);
}
.row {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 9px 0;
  border-bottom: 1px solid var(--rule);
}
.row:last-child {
  border-bottom: 0;
}
.label {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.label span {
  font-size: var(--fs-md);
  color: var(--text);
}
.label small {
  font-size: var(--fs-xs);
  color: var(--text-3);
}
.control {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
}
.control.wide {
  flex: 2;
  min-width: 260px;
  justify-content: flex-end;
}
.text {
  width: 100%;
  height: var(--h-md);
  padding: 0 10px;
  border: 1px solid var(--line-strong);
  border-radius: var(--r-sm);
  background: var(--panel);
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--text);
}
.text.small {
  width: 84px;
  text-align: right;
}
.text:focus {
  outline: none;
  border-color: var(--accent);
}
.unit {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-xs);
  color: var(--text-3);
}
.mini {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: var(--h-md);
  padding: 0 12px;
  border: 1px solid var(--line-strong);
  border-radius: var(--r-sm);
  background: var(--panel);
  color: var(--text-2);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
  white-space: nowrap;
}
.mini:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--text);
}
.segmented {
  display: inline-flex;
  padding: 2px;
  border: 1px solid var(--line-strong);
  border-radius: var(--r-sm);
  background: var(--panel-2);
}
.segmented button {
  height: var(--h-sm);
  padding: 0 11px;
  border: 0;
  border-radius: var(--r-xs);
  background: transparent;
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--text-2);
  cursor: pointer;
  transition: background 0.16s ease, color 0.16s ease;
}
.segmented button.on {
  background: var(--btn-bg);
  color: var(--btn-fg);
}
.mini.hot {
  border-color: transparent;
  background: var(--btn-bg);
  color: var(--btn-fg);
}
.mini.hot:hover:not(:disabled) {
  background: var(--btn-bg-hover);
  color: var(--btn-fg);
}
.upd-err {
  color: var(--bad);
}
.ver-badge {
  display: inline-flex;
  align-items: center;
  height: var(--h-md);
  padding: 0 12px;
  border: 1px solid var(--line);
  border-radius: var(--r-sm);
  background: var(--panel-2);
  font-size: var(--fs-sm);
  color: var(--text);
  letter-spacing: 0.04em;
}
.control.inline {
  display: flex;
  align-items: center;
  gap: 8px;
}
.sel {
  min-width: 180px;
  padding-right: 6px;
}
.mini:disabled {
  opacity: 0.55;
  cursor: default;
}
.upd-bar {
  height: 4px;
  border-radius: 99px;
  background: var(--line);
  overflow: hidden;
}
.upd-fill {
  height: 100%;
  border-radius: 99px;
  background: var(--accent);
  transition: width 0.4s ease;
}
.upd-notes {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-3);
  white-space: pre-line;
}
.ghost {
  height: var(--h-md);
  padding: 0 16px;
  border: 1px solid var(--line-strong);
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--text-2);
  font: inherit;
  font-size: var(--fs-sm);
  cursor: pointer;
}
.ghost:hover {
  border-color: var(--accent);
  color: var(--text);
}
.primary {
  height: var(--h-md);
  padding: 0 18px;
  border: 0;
  border-radius: var(--r-sm);
  background: var(--btn-bg);
  color: var(--btn-fg);
  font: inherit;
  font-size: var(--fs-sm);
  font-weight: 600;
  letter-spacing: 0.02em;
  cursor: pointer;
}
.primary:hover {
  background: var(--btn-bg-hover);
}

.quark-actions {
  flex-direction: column;
  align-items: flex-end;
  gap: 6px;
}
.quark-status {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-xs);
  color: var(--text-3);
  white-space: nowrap;
}
.quark-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--text-4, #999);
  flex: none;
}
.quark-status.on {
  color: var(--ok, #15803d);
}
.quark-status.on .quark-dot {
  background: var(--ok, #22c55e);
}
.quark-btns {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  justify-content: flex-end;
}
.quark-sel {
  min-width: 86px;
  width: auto;
  padding-right: 6px;
}
.mini-ghost {
  height: var(--h-md);
  padding: 0 10px;
  font-size: var(--fs-xs);
}
.quark-hint {
  margin: 0;
  padding: 4px 0 8px;
  color: var(--text-3);
  border-bottom: 1px solid var(--rule);
}
.quark-qr-box {
  display: flex;
  align-items: center;
  gap: 16px;
  padding: 12px 0;
  border-bottom: 1px solid var(--rule);
}
.quark-qr {
  width: 168px;
  height: 168px;
  flex: none;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: #fffdf7;
}
.quark-qr-info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  align-items: flex-start;
}
.quark-qr-info strong {
  font-size: var(--fs-md);
  color: var(--text);
}
.quark-qr-info p {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--text-2);
  line-height: 1.6;
}
.quark-qr-info .ghost {
  margin-top: 4px;
}
.quark-manual-row {
  border-bottom: 1px solid var(--rule);
}
.quark-manual {
  border-bottom: 0;
}
</style>
