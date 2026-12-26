<script setup>
import { computed, nextTick, ref, watch } from "vue";
import AppIcon from "./AppIcon.vue";
import AdvancedOptions from "./AdvancedOptions.vue";
import Stepper from "./ui/Stepper.vue";
import { api } from "../api";
import { extractQuarkPasscode, extractUrls, formatBytes, formatDuration, formatSpeed, isQuarkShareUrl, kindMeta } from "../utils/format";

const props = defineProps({
  settings: { type: Object, default: () => ({}) },
});
const emit = defineEmits(["created", "notify"]);

const text = ref("");
const inputEl = ref(null);
const probing = ref(false);
const submitting = ref(false);
const dragging = ref(false);
const result = ref(null);
const error = ref("");
const advanced = ref(false);
const connections = ref(8);
const customName = ref("");
const checksum = ref("");
const referer = ref("");
const cookie = ref("");
const quality = ref("best");
const quarkShare = ref(null);
const quarkSourceUrl = ref("");
const quarkPasscode = ref("");
const quarkHistory = ref([]);
const quarkSelected = ref({});
const quarkLoading = ref(false);

const urls = computed(() => extractUrls(text.value));
const isQuarkShare = computed(() => isQuarkShareUrl(urls.value[0]));

const detectedKind = computed(() => {
  const first = urls.value[0];
  if (!first) return "http";
  const lowered = first.toLowerCase();
  if (lowered.startsWith("magnet:?")) return "torrent";
  const path = lowered.split("?")[0].split("#")[0];
  if (path.endsWith(".m3u8") || path.endsWith(".m3u")) return "hls";
  if (path.endsWith(".torrent")) return "torrent";
  return "http";
});
const kindLabel = computed(() => (isQuarkShare.value ? "夸克分享" : kindMeta(detectedKind.value).label));

const quarkPath = computed(() => {
  const path = [{ fid: "0", name: "分享根目录" }];
  for (const item of quarkHistory.value) path.push({ fid: item.fid, name: item.name });
  return path;
});
const quarkSelectedList = computed(() => Object.values(quarkSelected.value));
const quarkSelectedCount = computed(() => quarkSelectedList.value.length);
const quarkSelectedSize = computed(() =>
  quarkSelectedList.value.reduce((sum, item) => sum + (item.is_dir ? 0 : Number(item.size) || 0), 0),
);
const quarkAllSelected = computed(() => {
  const items = quarkShare.value?.items || [];
  return items.length > 0 && items.every((item) => Boolean(quarkSelected.value[quarkKey(item)]));
});

function quarkKey(item) {
  return `${item.parent_fid || "0"}:${item.fid}`;
}

function clearQuark() {
  quarkShare.value = null;
  quarkSourceUrl.value = "";
  quarkPasscode.value = "";
  quarkHistory.value = [];
  quarkSelected.value = {};
}

async function loadQuarkDir(fid, history) {
  quarkLoading.value = true;
  try {
    const data = await api.quarkList({
      url: quarkSourceUrl.value,
      passcode: quarkPasscode.value,
      pdir_fid: fid,
    });
    quarkShare.value = data;
    quarkHistory.value = history;
  } catch (err) {
    emit("notify", err.message || "打开夸克文件夹失败", "bad");
  } finally {
    quarkLoading.value = false;
  }
}

async function probeQuark() {
  const url = urls.value[0];
  if (!url) return null;
  probing.value = true;
  error.value = "";
  result.value = null;
  clearQuark();
  quarkSourceUrl.value = url;
  quarkPasscode.value = extractQuarkPasscode(text.value, url);
  try {
    const data = await api.quarkList({ url, passcode: quarkPasscode.value, pdir_fid: "0" });
    quarkSelected.value = {};
    connections.value = Math.min(Number(props.settings.connections) || 8, 32);
    // 分享根目录只有一个文件夹时直接展开，粘贴链接后立刻看到里面的文件清单
    const onlyFolder = data.items?.length === 1 && data.items[0].is_dir ? data.items[0] : null;
    if (onlyFolder) {
      try {
        const sub = await api.quarkList({
          url,
          passcode: quarkPasscode.value,
          pdir_fid: onlyFolder.fid,
        });
        quarkShare.value = sub;
        quarkHistory.value = [{ fid: onlyFolder.fid, name: onlyFolder.name }];
        return sub;
      } catch {
        /* 子目录读取失败时仍保留根目录条目供重试 */
      }
    }
    quarkShare.value = data;
    quarkHistory.value = [];
    return data;
  } catch (err) {
    error.value = err.message || "夸克分享解析失败";
    return null;
  } finally {
    probing.value = false;
  }
}

async function openQuarkFolder(item) {
  if (quarkLoading.value) return;
  await loadQuarkDir(item.fid, [...quarkHistory.value, { fid: item.fid, name: item.name }]);
}

async function goQuarkCrumb(index) {
  if (quarkLoading.value) return;
  const target = quarkPath.value[index];
  if (!target) return;
  const nextHistory = index === 0 ? [] : quarkHistory.value.slice(0, index);
  await loadQuarkDir(target.fid, nextHistory);
}

function toggleQuarkItem(item) {
  const next = { ...quarkSelected.value };
  const key = quarkKey(item);
  if (next[key]) delete next[key];
  else next[key] = item;
  quarkSelected.value = next;
}

function toggleQuarkAll() {
  const next = { ...quarkSelected.value };
  const items = quarkShare.value?.items || [];
  if (quarkAllSelected.value) {
    for (const item of items) delete next[quarkKey(item)];
  } else {
    for (const item of items) next[quarkKey(item)] = item;
  }
  quarkSelected.value = next;
}

async function downloadQuarkSelected() {
  if (submitting.value) return;
  const items = quarkSelectedList.value;
  if (!items.length) {
    emit("notify", "请先勾选要下载的文件或文件夹", "info");
    return;
  }
  submitting.value = true;
  try {
    const res = await api.quarkDownload({
      url: quarkSourceUrl.value,
      passcode: quarkPasscode.value,
      items: items.map((item) => ({
        fid: item.fid,
        parent_fid: item.parent_fid || "0",
        is_dir: Boolean(item.is_dir),
      })),
      directory: effectiveDir.value || undefined,
      connections: connections.value,
      start: true,
    });
    if (res?.created?.length) {
      emit("notify", res.message || `已加入 ${res.created.length} 个下载任务`, "ok");
      if (effectiveDir.value) rememberDir(effectiveDir.value);
    } else {
      emit("notify", res?.message || "未创建下载任务", "bad");
    }
    if (res?.errors?.length) emit("notify", res.errors[0], "bad");
    quarkSelected.value = {};
  } catch (err) {
    emit("notify", err.message || "加入下载失败", "bad");
  } finally {
    submitting.value = false;
  }
}

const sourceList = computed(() =>
  (result.value?.mirrors || []).filter(
    (item) => item.ok && result.value.ranges && item.total === result.value.total,
  ),
);

const grouping = computed(() => {
  if (!result.value || urls.value.length <= 1 || detectedKind.value !== "http") return null;
  const total = urls.value.length;
  const same = sourceList.value.length;
  if (same + 1 >= total) {
    return { kind: "mirror", text: `${total} 个链接指向同一文件，合并为 ${total} 源并行拉取` };
  }
  return {
    kind: "multi",
    text: `${total} 个链接识别为 ${total - same} 个文件，将分别建立任务`,
  };
});

function buildTargets() {
  const list = urls.value;
  if (list.length <= 1 || !result.value || detectedKind.value !== "http") {
    return [{ url: list[0], mirrors: [] }];
  }
  const same = sourceList.value.map((item) => item.url);
  const others = list.slice(1).filter((url) => !same.includes(url));
  return [{ url: list[0], mirrors: same }, ...others.map((url) => ({ url, mirrors: [] }))];
}

watch(
  () => props.settings.connections,
  (value) => {
    if (value && !result.value) connections.value = value;
  },
  { immediate: true },
);

async function probe() {
  const list = urls.value;
  if (!list.length) {
    error.value = "请先粘贴 http / https / 磁力链接";
    return null;
  }
  if (isQuarkShareUrl(list[0])) {
    return probeQuark();
  }
  probing.value = true;
  error.value = "";
  result.value = null;
  try {
    const data = await api.probe({
      url: list[0],
      mirrors: list.slice(1),
      headers: collectHeaders(),
    });
    result.value = data;
    quality.value = "best";
    connections.value = data.ranges
      ? Math.min(Number(props.settings.connections) || 8, data.suggested_connections || 8)
      : 1;
    if (!customName.value) customName.value = "";
    return data;
  } catch (err) {
    error.value = err.message || "解析失败";
    return null;
  } finally {
    probing.value = false;
  }
}

function collectHeaders() {
  const headers = {};
  if (referer.value.trim()) headers.Referer = referer.value.trim();
  if (cookie.value.trim()) headers.Cookie = cookie.value.trim();
  return headers;
}

async function submit() {
  if (submitting.value) return;
  if (isQuarkShare.value || quarkShare.value) {
    if (!quarkShare.value) {
      // 首次回车只解析并展开文件列表，由用户在面板里勾选后再点下载
      await probe();
      return;
    }
    await downloadQuarkSelected();
    return;
  }
  if (!result.value) {
    await probe();
    return;
  }
  submitting.value = true;
  try {
    const base = {
      connections: connections.value,
      headers: collectHeaders(),
      start: true,
    };
    if (effectiveDir.value) {
      base.directory = effectiveDir.value;
      rememberDir(effectiveDir.value);
    }
    if (result.value?.kind === "video" || result.value?.is_youtube) {
      base.quality = quality.value;
    }
    if (customName.value.trim()) base.filename = customName.value.trim();
    if (checksum.value.trim()) {
      base.checksum_type = "sha256";
      base.checksum = checksum.value.trim();
    }
    emit("created", buildTargets().map((target) => ({ ...base, ...target })));
    reset();
  } finally {
    submitting.value = false;
  }
}

function reset() {
  text.value = "";
  result.value = null;
  clearQuark();
  quality.value = "best";
  customName.value = "";
  checksum.value = "";
  referer.value = "";
  cookie.value = "";
  advanced.value = false;
  error.value = "";
}

async function pasteClipboard() {
  try {
    let raw = "";
    const bridge = window.pywebview?.api;
    if (bridge?.read_clipboard) {
      const res = await bridge.read_clipboard();
      raw = res?.text || "";
    }
    if (!raw) {
      try {
        const res = await api.readClipboard();
        raw = res?.text || "";
      } catch {
        raw = "";
      }
    }
    if (!raw && navigator.clipboard?.readText) {
      raw = await navigator.clipboard.readText();
    }
    const found = extractUrls(raw);
    if (!found.length) {
      emit("notify", "剪贴板里没有识别到有效下载链接", "info");
      return;
    }
    text.value = found.join("\n");
    await nextTick();
    await probe();
  } catch {
    inputEl.value?.focus();
    emit("notify", "浏览器限制读取剪贴板，请直接按 Ctrl+V 粘贴", "info");
  }
}

async function onDrop(ev) {
  dragging.value = false;
  const files = [...(ev.dataTransfer?.files || [])];
  if (files.length) {
    const txtFile = files.find((f) => /\.(txt|lst|urls?)$/i.test(f.name) || f.type.startsWith("text/"));
    if (txtFile) {
      const content = await txtFile.text();
      const found = extractUrls(content);
      if (found.length) {
        text.value = found.join("\n");
        emit("notify", `已从 ${txtFile.name} 导入 ${found.length} 条链接`, "ok");
        await nextTick();
        await probe();
        return;
      }
    }
    emit("notify", "支持拖入包含链接的 .txt 清单或直接拖入网址文本", "info");
    return;
  }
  const droppedText = ev.dataTransfer?.getData("text/uri-list") || ev.dataTransfer?.getData("text/plain") || "";
  const found = extractUrls(droppedText);
  if (found.length) {
    text.value = found.join("\n");
    await nextTick();
    await probe();
  }
}

watch(text, (value) => {
  if (error.value) error.value = "";
  if (result.value && !value.trim()) result.value = null;
  if (quarkShare.value && (!value.trim() || urls.value[0] !== quarkSourceUrl.value)) clearQuark();
  resizeInput();
});

function resizeInput() {
  nextTick(() => {
    const element = inputEl.value;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${Math.min(element.scrollHeight, 76)}px`;
    element.scrollTop = 0;
  });
}

function onPaste() {
  nextTick(() => {
    if (urls.value.length) probe();
  });
}

function onKeydown(event) {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    submit();
  }
}

const mirrorLine = computed(() => {
  if (!result.value) return "";
  if (result.value.kind === "hls") return "分片合并";
  if (result.value.kind === "torrent") return "P2P 下载";
  if (!sourceList.value.length) return "单源";
  return `${sourceList.value.length + 1} 源并行`;
});

const SAVE_DIR_KEY = "ferry.save_dir";
const RECENT_DIRS_KEY = "ferry.recent_dirs";
const directory = ref(localStorage.getItem(SAVE_DIR_KEY) || "");
const picking = ref(false);

function loadRecentDirs() {
  try {
    const raw = JSON.parse(localStorage.getItem(RECENT_DIRS_KEY) || "[]");
    return Array.isArray(raw) ? raw.filter((item) => typeof item === "string" && item.trim()).slice(0, 4) : [];
  } catch {
    return [];
  }
}
const recentDirs = ref(loadRecentDirs());
const effectiveDir = computed(() => directory.value || props.settings.download_dir || "");

function rememberDir(path) {
  const clean = String(path || "").trim();
  if (!clean) return;
  const next = [clean, ...recentDirs.value.filter((item) => item !== clean)].slice(0, 4);
  recentDirs.value = next;
  localStorage.setItem(RECENT_DIRS_KEY, JSON.stringify(next));
}

function selectDir(path) {
  const clean = String(path || "").trim();
  if (!clean) return;
  directory.value = clean;
  localStorage.setItem(SAVE_DIR_KEY, clean);
  rememberDir(clean);
}

function dirLeaf(path) {
  const clean = String(path || "").replace(/[\\/]+$/, "");
  if (!clean) return "默认目录";
  const parts = clean.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || clean;
}

watch(
  () => props.settings.download_dir,
  (value) => {
    if (value && !directory.value) directory.value = value;
  },
  { immediate: true },
);

async function pickFolder() {
  if (picking.value) return;
  picking.value = true;
  try {
    let picked = null;
    const bridge = window.pywebview?.api;
    if (bridge?.pick_folder) {
      picked = await bridge.pick_folder(effectiveDir.value);
    } else {
      picked = await api.pickFolder(effectiveDir.value);
    }
    if (picked && picked.path) {
      selectDir(picked.path);
    }
  } catch (err) {
    emit("notify", err.message || "无法打开选择窗口", "bad");
  } finally {
    picking.value = false;
  }
}

async function openSaveDir() {
  if (!effectiveDir.value) return;
  try {
    await api.reveal(effectiveDir.value);
  } catch (err) {
    emit("notify", err.message || "无法打开保存目录", "bad");
  }
}

const qualityOptions = computed(() => {
  const info = result.value;
  if (!info || (info.kind !== "video" && !info.is_youtube)) return [];
  const opts = [{ value: "best", label: "最佳画质" }];
  const list = Array.isArray(info.qualities) && info.qualities.length ? info.qualities : [2160, 1080, 720];
  for (const h of list) {
    const label = h >= 2160 ? "4K" : h >= 1440 ? "2K" : `${h}P`;
    opts.push({ value: String(h), label });
  }
  opts.push({ value: "audio", label: "仅音频" });
  return opts;
});

const sizeText = computed(() => {
  const info = result.value;
  if (!info) return "";
  if (info.kind === "video") return info.duration ? formatDuration(info.duration) : "音视频合并";
  if (info.kind === "hls") return `${info.total} 片 · ${formatDuration(info.duration)}`;
  if (info.kind === "torrent") return "开始后解析";
  return info.total ? formatBytes(info.total) : "未知大小";
});

const segmentLine = computed(() => {
  const info = result.value;
  if (!info) return "";
  if (info.kind === "video") return info.uploader || (info.is_youtube ? "YouTube" : "视频直下");
  if (info.kind === "hls") return "逐片下载后无损拼接";
  if (info.kind === "torrent") return "磁力 / 种子";
  return info.ranges ? "支持分段" : "不支持分段，将单连接下载";
});

defineExpose({
  focus: () => inputEl.value?.focus(),
});
</script>

<template>
  <section
    class="composer"
    :data-armed="Boolean(result || quarkShare)"
    :class="{ dragging }"
    @dragover.prevent="dragging = true"
    @dragleave.self="dragging = false"
    @drop.prevent="onDrop"
  >
    <div class="field">
      <span class="lead" :data-kind="detectedKind" :class="{ busy: probing }">
        <AppIcon :name="detectedKind === 'torrent' ? 'magnet' : detectedKind === 'hls' ? 'video' : 'link'" :size="16" />
      </span>
      <textarea
        ref="inputEl"
        v-model="text"
        class="input"
        rows="1"
        spellcheck="false"
        placeholder="粘贴直链 / m3u8 / 磁力链接 / 视频网址，或拖入 .txt 链接清单，回车解析…"
        @paste="onPaste"
        @keydown="onKeydown"
      />
      <span v-if="urls.length" class="kchip micro">{{ kindLabel }}</span>
      <button v-if="!result && !text" class="paste-btn" type="button" title="从剪贴板读取链接并解析" @click="pasteClipboard">
        <AppIcon name="clipboard" :size="13" />
        <span>剪贴板快贴</span>
      </button>
      <button v-if="result" class="paste-btn" type="button" @click="reset">清空</button>
      <button class="submit" type="button" :disabled="probing || submitting" @click="submit">
        <span v-if="probing || submitting" class="spin" />
        <template v-else>{{ result ? "开始下载" : quarkShare ? `下载选中${quarkSelectedCount ? ` (${quarkSelectedCount})` : ""}` : "解析" }}</template>
      </button>
    </div>

    <div class="save-bar">
      <span class="save-label">
        <AppIcon name="folder" :size="12" />
        <span>保存到</span>
      </span>
      <button
        type="button"
        class="save-path mono"
        :title="effectiveDir || '点击选择保存目录'"
        @click="pickFolder"
      >
        {{ effectiveDir || "默认下载目录" }}
      </button>
      <div v-if="recentDirs.length" class="recent-dirs">
        <button
          v-for="dir in recentDirs"
          :key="dir"
          type="button"
          class="recent-chip"
          :class="{ on: effectiveDir === dir }"
          :title="dir"
          @click="selectDir(dir)"
        >
          {{ dirLeaf(dir) }}
        </button>
      </div>
      <div class="save-actions">
        <button type="button" class="save-btn" :disabled="picking" @click="pickFolder">
          {{ picking ? "选择中…" : "选择位置" }}
        </button>
        <button
          v-if="effectiveDir"
          type="button"
          class="save-btn subtle"
          title="在资源管理器中打开保存位置"
          @click="openSaveDir"
        >
          打开
        </button>
      </div>
    </div>

    <p v-if="dragging" class="drop-hint">
      <AppIcon name="upload" :size="13" />松开即可导入链接或 .txt 清单并自动解析
    </p>

    <p v-if="error" class="error"><AppIcon name="alert" :size="12" />{{ error }}</p>

    <div v-if="quarkShare" class="quark-panel">
      <div class="quark-head">
        <div class="quark-title">
          <AppIcon name="folder" :size="15" />
          <strong :title="quarkShare.title">{{ quarkShare.title || "夸克分享" }}</strong>
          <span class="micro">{{ quarkShare.items.length }} 项</span>
        </div>
        <div class="quark-head-actions">
          <span class="micro">已选 {{ quarkSelectedCount }} 项<template v-if="quarkSelectedSize"> · {{ formatBytes(quarkSelectedSize) }}</template></span>
          <button type="button" class="ghost micro" @click="toggleQuarkAll">{{ quarkAllSelected ? "取消全选" : "全选当前" }}</button>
        </div>
      </div>
      <div class="quark-crumbs">
        <button
          v-for="(crumb, idx) in quarkPath"
          :key="crumb.fid + idx"
          type="button"
          class="crumb"
          :class="{ current: idx === quarkPath.length - 1 }"
          @click="goQuarkCrumb(idx)"
        >
          {{ crumb.name }}
        </button>
      </div>
      <div class="quark-list" :class="{ loading: quarkLoading || probing }">
        <div v-for="item in quarkShare.items" :key="item.fid" class="quark-item">
          <input
            type="checkbox"
            :checked="Boolean(quarkSelected[quarkKey(item)])"
            :aria-label="`选择 ${item.name}`"
            @change="toggleQuarkItem(item)"
          />
          <button
            v-if="item.is_dir"
            type="button"
            class="quark-name folder"
            :title="item.name"
            @click="openQuarkFolder(item)"
          >
            <AppIcon name="folder" :size="14" />
            <span>{{ item.name }}</span>
          </button>
          <span v-else class="quark-name" :title="item.name">
            <AppIcon name="file" :size="14" />
            <span>{{ item.name }}</span>
          </span>
          <span class="quark-size mono">{{ item.is_dir ? "文件夹" : formatBytes(item.size) }}</span>
        </div>
        <p v-if="!quarkShare.items.length" class="quark-empty">此文件夹为空</p>
      </div>
      <div class="quark-foot">
        <span class="micro">
          {{ quarkShare.truncated ? "条目较多，仅显示前 10000 项" : "勾选文件或文件夹后加入 Ferry 下载队列；文件夹会自动展开，转存到你的夸克网盘根目录" }}
        </span>
        <div class="conns">
          <span class="micro">每任务连接</span>
          <Stepper v-model="connections" :min="1" :max="32" />
        </div>
      </div>
    </div>

    <Transition name="reveal">
      <div v-if="result" class="preview">
        <div class="ticket-head">
          <img
            v-if="result.thumbnail"
            :src="result.thumbnail"
            alt=""
            class="thumb"
            referrerpolicy="no-referrer"
          />
          <div class="file-main">
            <p class="name" :title="result.filename">{{ customName || result.filename }}</p>
            <p class="meta mono">
              <span>{{ sizeText }}</span>
              <em>·</em>
              <span>{{ segmentLine }}</span>
              <template v-if="result.used_guest">
                <em>·</em>
                <span class="guest-tag">免登录直下</span>
              </template>
              <template v-if="result.kind === 'http'">
                <em>·</em>
                <span>{{ mirrorLine }}</span>
              </template>
            </p>
          </div>
          <div v-if="result.kind !== 'torrent'" class="conns">
            <span class="micro">连接</span>
            <Stepper v-model="connections" :min="1" :max="32" />
          </div>
        </div>

        <div v-if="qualityOptions.length" class="quality-bar">
          <span class="micro q-label">清晰度</span>
          <div class="q-pills">
            <button
              v-for="opt in qualityOptions"
              :key="opt.value"
              type="button"
              class="q-pill"
              :class="{ on: quality === opt.value }"
              @click="quality = opt.value"
            >
              {{ opt.label }}
            </button>
          </div>
        </div>

        <div v-if="sourceList.length" class="sources">
          <div v-for="mirror in sourceList" :key="mirror.url" class="source mono">
            <span class="dot-mark" />
            <span class="source-url" :title="mirror.url">{{ mirror.url }}</span>
            <span class="source-speed">{{ formatSpeed(mirror.speed) }}</span>
          </div>
        </div>

        <p v-if="result.note" class="note">{{ result.note }}</p>

        <p v-if="grouping" class="grouping" :data-kind="grouping.kind">
          <AppIcon :name="grouping.kind === 'mirror' ? 'source' : 'layers'" :size="12" />{{ grouping.text }}
        </p>

        <div class="foot">
          <button class="ghost micro" type="button" @click="advanced = !advanced">
            {{ advanced ? "— 收起选项" : "+ 更多选项" }}
          </button>
          <span class="dest mono" :title="effectiveDir || '点击选择保存目录'" @click="pickFolder">
            <AppIcon name="folder" :size="12" />{{ picking ? "选择中…" : effectiveDir || "选择保存目录" }}
          </span>
        </div>

        <AdvancedOptions
          v-if="advanced"
          v-model:filename="customName"
          v-model:checksum="checksum"
          v-model:referer="referer"
          v-model:cookie="cookie"
        />
      </div>
    </Transition>
  </section>
</template>

<style scoped>
.composer {
  background: var(--glass);
  backdrop-filter: blur(24px) saturate(1.15);
  -webkit-backdrop-filter: blur(24px) saturate(1.15);
  border: 1px solid var(--line-strong);
  border-radius: 16px;
  box-shadow: var(--shadow), 0 1px 0 rgba(255, 255, 255, 0.08) inset;
  transition: border-color 0.18s ease, box-shadow 0.18s ease, background 0.18s ease;
}
.composer:focus-within,
.composer[data-armed="true"] {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft), var(--shadow);
}
.composer.dragging {
  border-color: var(--accent);
  border-style: dashed;
  background: var(--accent-soft);
}

.field {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 10px 8px 14px;
}
.lead {
  color: var(--accent);
  display: grid;
  place-items: center;
  flex: none;
  transition: transform 0.2s ease;
}
.lead.busy {
  animation: pulse 1.1s ease-in-out infinite;
}
@keyframes pulse {
  50% { opacity: 0.4; }
}

.input {
  flex: 1;
  min-width: 0;
  border: 0;
  background: transparent;
  resize: none;
  font-size: 13.5px;
  line-height: 1.5;
  padding: 4px 0;
  color: var(--text);
  overflow-y: auto;
}
.input:focus {
  outline: none;
}
.input::placeholder {
  color: var(--text-3);
}

.kchip {
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--accent-soft);
  color: var(--accent-ink);
  flex: none;
}

.paste-btn {
  height: 30px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--text-2);
  font-size: 12px;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  cursor: pointer;
  flex: none;
  transition: all 0.14s ease;
}
.paste-btn:hover {
  border-color: var(--line-strong);
  color: var(--text);
  background: var(--panel-hover);
}

.submit {
  height: 34px;
  min-width: 78px;
  padding: 0 16px;
  border: 0;
  border-radius: 9px;
  background: var(--btn-bg);
  color: var(--btn-fg);
  font-size: 12.5px;
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  cursor: pointer;
  flex: none;
  transition: opacity 0.14s ease, transform 0.12s ease;
}
.submit:hover:not(:disabled) {
  background: var(--btn-bg-hover);
  opacity: 0.94;
}
.submit:active:not(:disabled) {
  transform: translateY(1px);
}
.submit:disabled {
  opacity: 0.55;
  cursor: default;
}

.spin {
  width: 14px;
  height: 14px;
  border: 2px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: spin 0.7s linear infinite;
}
@keyframes spin {
  to { transform: rotate(360deg); }
}

.drop-hint {
  margin: 0;
  padding: 0 14px 10px;
  font-size: 12px;
  color: var(--accent-ink);
  display: flex;
  align-items: center;
  gap: 6px;
}

.error {
  margin: 0;
  padding: 0 14px 10px;
  font-size: 12px;
  color: var(--bad);
  display: flex;
  align-items: center;
  gap: 6px;
}

.preview {
  border-top: 1px solid var(--line);
  padding: 13px 15px 14px;
  background: var(--panel-2);
  border-radius: 0 0 16px 16px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 290px;
  overflow-y: auto;
}
.ticket-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
}
.file-main {
  min-width: 0;
}
.name {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.meta {
  margin: 3px 0 0;
  font-size: 11.5px;
  color: var(--text-2);
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.meta em {
  font-style: normal;
  color: var(--text-4);
}
.conns {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
}

.sources {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.source {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 100%;
  padding: 4px 9px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--panel);
  font-size: 11px;
}
.dot-mark {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--ok);
  flex: none;
}
.source-url {
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-2);
}
.source-speed {
  color: var(--ok);
  font-weight: 600;
  flex: none;
}

.note,
.grouping {
  margin: 0;
  font-size: 12px;
  color: var(--text-2);
  display: flex;
  align-items: center;
  gap: 6px;
}
.grouping[data-kind="mirror"] {
  color: var(--ok);
}

.foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-top: 2px;
}
.ghost {
  border: 0;
  background: transparent;
  padding: 0;
  color: var(--text-3);
  cursor: pointer;
}
.ghost:hover {
  color: var(--accent);
}
.dest {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 340px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11.5px;
  color: var(--text-2);
  cursor: pointer;
  padding: 3px 8px;
  border-radius: 7px;
  border: 1px solid transparent;
  transition: all 0.14s ease;
}
.dest:hover {
  border-color: var(--line);
  background: var(--panel);
  color: var(--text);
}

.save-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 14px 8px;
  border-top: 1px dashed var(--line);
  flex-wrap: wrap;
}
.save-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  color: var(--text-3);
  flex: none;
}
.save-path {
  border: 1px solid var(--line);
  background: var(--bg);
  color: var(--text-2);
  border-radius: 7px;
  padding: 3px 9px;
  font-size: 11.5px;
  max-width: 280px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  transition: border-color 0.14s ease, color 0.14s ease;
}
.save-path:hover {
  border-color: var(--accent);
  color: var(--text);
}
.recent-dirs {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
}
.recent-chip {
  border: 1px solid var(--line);
  background: transparent;
  color: var(--text-3);
  border-radius: 999px;
  padding: 2px 8px;
  font-size: 11px;
  cursor: pointer;
  transition: all 0.14s ease;
}
.recent-chip:hover {
  border-color: var(--line-strong);
  color: var(--text);
}
.recent-chip.on {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}
.save-actions {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.save-btn {
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--text);
  border-radius: 7px;
  padding: 3px 10px;
  font-size: 11.5px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.14s ease;
}
.save-btn:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}
.save-btn.subtle {
  color: var(--text-2);
  background: transparent;
}
.thumb {
  width: 96px;
  height: 54px;
  border-radius: 8px;
  object-fit: cover;
  flex: none;
  border: 1px solid var(--line);
  background: var(--bg);
}
.guest-tag {
  color: var(--ok);
  font-weight: 600;
}
.quality-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.q-label {
  color: var(--text-3);
  flex: none;
}
.q-pills {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.q-pill {
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--text-2);
  border-radius: 999px;
  padding: 3px 11px;
  font-size: 11.5px;
  cursor: pointer;
  transition: all 0.14s ease;
}
.q-pill:hover {
  border-color: var(--line-strong);
  color: var(--text);
}
.q-pill.on {
  border-color: var(--accent);
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}

.reveal-enter-active,
.reveal-leave-active {
  transition: opacity 0.18s ease, transform 0.18s ease;
}
.reveal-enter-from,
.reveal-leave-to {
  opacity: 0;
  transform: translateY(-4px);
}

/* 夸克分享文件浏览 */
.quark-panel {
  border-top: 1px solid var(--line);
  padding: 12px 14px 12px;
  background: var(--panel-2);
  border-radius: 0 0 16px 16px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 310px;
  overflow-y: auto;
}
.quark-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}
.quark-title {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  flex: 1;
}
.quark-title strong {
  font-size: 13.5px;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.quark-head-actions {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  flex: none;
}
.quark-crumbs {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
  font-size: 11.5px;
}
.quark-crumbs .crumb {
  border: 0;
  background: transparent;
  padding: 2px 4px;
  border-radius: 5px;
  color: var(--text-3);
  cursor: pointer;
  max-width: 220px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.quark-crumbs .crumb:hover {
  color: var(--accent);
  background: var(--accent-soft);
}
.quark-crumbs .crumb.current {
  color: var(--text);
  font-weight: 600;
}
.quark-crumbs .crumb + .crumb::before {
  content: "/";
  margin-right: 4px;
  color: var(--text-4);
  font-weight: 400;
}
.quark-list {
  max-height: 270px;
  overflow-y: auto;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--panel);
}
.quark-list.loading {
  opacity: 0.55;
  pointer-events: none;
}
.quark-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--line);
  font-size: 12.5px;
}
.quark-item:last-child {
  border-bottom: 0;
}
.quark-item:hover {
  background: var(--panel-hover);
}
.quark-item input[type="checkbox"] {
  flex: none;
  accent-color: var(--accent);
  cursor: pointer;
}
.quark-name {
  flex: 1;
  min-width: 0;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--text);
  text-align: left;
}
.quark-name span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.quark-name.folder {
  border: 0;
  padding: 0;
  background: transparent;
  cursor: pointer;
  color: var(--accent-ink);
  font-weight: 550;
}
.quark-name.folder:hover span {
  text-decoration: underline;
}
.quark-size {
  flex: none;
  color: var(--text-3);
  font-size: 11px;
}
.quark-empty {
  margin: 0;
  padding: 16px 12px;
  text-align: center;
  font-size: 12px;
  color: var(--text-3);
}
.quark-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  color: var(--text-3);
}
.quark-foot > .micro {
  flex: 1;
  min-width: 200px;
}
</style>
