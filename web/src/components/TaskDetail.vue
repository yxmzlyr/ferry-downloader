<script setup>
import { computed, ref } from "vue";
import AppIcon from "./AppIcon.vue";
import SegmentMap from "./SegmentMap.vue";
import {
  formatDuration, formatEta, formatSpeed, kindMeta, percentOf, progressText, statusMeta,
} from "../utils/format";

const props = defineProps({ task: { type: Object, required: true } });
const emit = defineEmits(["close", "pause", "resume", "remove", "reveal", "open", "patch", "reprobe", "notify"]);

const confirming = ref(false);
const reprobing = ref(false);

const meta = computed(() => statusMeta(props.task.status));
const kindInfo = computed(() => kindMeta(props.task.kind));
const kindIcon = computed(() => kindInfo.value.icon);
const kindLabel = computed(() => kindInfo.value.label);
const percent = computed(() => percentOf(props.task));
const active = computed(() => ["downloading", "merging", "probing", "queued"].includes(props.task.status));
const done = computed(() => props.task.status === "done");

const LIMIT_OPTIONS = [
  { value: null, label: "跟随全局" },
  { value: 512, label: "512 KB/s" },
  { value: 2048, label: "2 MB/s" },
  { value: 5120, label: "5 MB/s" },
  { value: 10240, label: "10 MB/s" },
];

const integrity = computed(() => {
  if (props.task.kind === "torrent") return "由分片哈希校验保证";
  if (props.task.kind === "hls") return "按顺序无损拼接";
  return props.task.checksum_type && props.task.checksum_type !== "none"
    ? props.task.checksum_type.toUpperCase()
    : "未启用";
});

const created = computed(() => {
  if (!props.task.created_at) return "—";
  return new Date(props.task.created_at * 1000).toLocaleString("zh-CN", { hour12: false });
});

async function copyUrl() {
  try {
    await navigator.clipboard.writeText(props.task.url);
    emit("notify", "链接已复制", "ok");
  } catch {
    emit("notify", "复制失败，请手动选择", "bad");
  }
}

function setLimit(val) {
  const patch = val === null ? { reset_speed_limit: true } : { speed_limit: val };
  const msg = val === null ? "已恢复跟随全局限速" : `单任务限速已设为 ${val >= 1024 ? `${val / 1024} MB/s` : `${val} KB/s`}`;
  emit("patch", { id: props.task.id, patch, msg });
}

async function doReprobe() {
  if (active.value || reprobing.value) return;
  reprobing.value = true;
  try {
    emit("reprobe", props.task.id);
  } finally {
    window.setTimeout(() => {
      reprobing.value = false;
    }, 600);
  }
}

function remove(withFile) {
  emit("remove", { id: props.task.id, deleteFile: withFile });
  confirming.value = false;
}
</script>

<template>
  <aside class="drawer">
    <header class="head">
      <span class="badge"><AppIcon :name="kindIcon" :size="16" /></span>
      <div class="title-block">
        <p class="name" :title="task.filename">{{ task.filename }}</p>
        <div class="chips">
          <span class="chip" :data-tone="meta.tone">{{ meta.label }}</span>
          <span class="chip kind">{{ kindLabel }}</span>
          <span v-if="task.connections" class="chip mono">{{ task.connections }} 线程</span>
        </div>
      </div>
      <button class="close" type="button" aria-label="收起" @click="emit('close')">
        <AppIcon name="close" :size="16" />
      </button>
    </header>

    <div class="scroll">
      <section class="progress">
        <div class="big">
          <span class="pct mono">{{ task.total ? percent.toFixed(percent >= 10 ? 0 : 1) : "—" }}<i>%</i></span>
          <div class="numbers mono">
            <p class="line">{{ progressText(task) }}</p>
            <p class="line sub">
              <span>{{ formatSpeed(task.speed) }}</span>
              <template v-if="task.eta">
                <i class="dot" />
                <span>剩余 {{ formatEta(task.eta) }}</span>
              </template>
            </p>
          </div>
        </div>
        <div class="track"><div class="fill" :style="{ width: `${percent}%` }" :data-done="done" /></div>
      </section>

      <section v-if="task.kind !== 'torrent'" class="block">
        <h3 class="block-title">分段进度</h3>
        <SegmentMap v-if="task.segments && task.segments.length" :segments="task.segments" :height="14" :tone="done ? 'ok' : 'active'" />
        <p v-else class="hint">
          {{ done ? "已完成合并，切片临时文件已清理" : "任务开始后显示每条连接的实时进度。" }}
        </p>
      </section>

      <section v-else class="block">
        <h3 class="block-title">P2P 连接</h3>
        <div class="peers">
          <div class="peer">
            <span class="peer-value mono">{{ task.meta?.seeds ?? 0 }}</span>
            <span class="peer-label">种子</span>
          </div>
          <div class="peer">
            <span class="peer-value mono">{{ task.meta?.peers ?? 0 }}</span>
            <span class="peer-label">连接</span>
          </div>
          <div class="peer">
            <span class="peer-value mono">{{ formatSpeed(task.meta?.upload_rate) }}</span>
            <span class="peer-label">上传</span>
          </div>
        </div>
        <p v-if="task.meta?.stage === 'metadata'" class="hint">正在通过 DHT / Tracker 获取元数据，热门资源通常几秒内完成。</p>
      </section>

      <section v-if="!done" class="block">
        <h3 class="block-title">单任务限速</h3>
        <div class="limit-pills">
          <button
            v-for="opt in LIMIT_OPTIONS"
            :key="String(opt.value)"
            class="limit-pill"
            :class="{ on: (task.speed_limit ?? null) === opt.value }"
            type="button"
            @click="setLimit(opt.value)"
          >
            {{ opt.label }}
          </button>
        </div>
      </section>

      <section class="block">
        <h3 class="block-title">来源</h3>
        <div class="kv">
          <span class="k">主链接</span>
          <div class="v url">
            <span class="mono" :title="task.url">{{ task.url }}</span>
            <button class="copy" type="button" title="复制" @click="copyUrl">
              <AppIcon name="link" :size="13" />
            </button>
          </div>
        </div>
        <div v-if="task.mirrors && task.mirrors.length" class="kv">
          <span class="k">镜像源</span>
          <span class="v">{{ task.mirrors.length }} 个镜像参与分段，慢源自动让位</span>
        </div>
        <div v-else class="kv">
          <span class="k">镜像源</span>
          <span class="v">单源下载</span>
        </div>
      </section>

      <section class="block">
        <h3 class="block-title">详情</h3>
        <div class="kv">
          <span class="k">保存位置</span>
          <div class="v path">
            <span class="mono" :title="task.directory">{{ task.directory }}</span>
            <button class="copy" type="button" title="打开目录" @click="emit('reveal', task.directory)">
              <AppIcon name="folder" :size="13" />
            </button>
          </div>
        </div>
        <div class="kv">
          <span class="k">类型</span>
          <span class="v">{{ kindLabel }}{{ task.kind === "hls" ? ` · 共 ${task.total} 片` : "" }}</span>
        </div>
        <div v-if="task.kind === 'hls'" class="kv">
          <span class="k">时长</span>
          <span class="v">{{ formatDuration(task.meta?.duration) }}</span>
        </div>
        <div class="kv">
          <span class="k">完整性</span>
          <span class="v">{{ integrity }}</span>
        </div>
        <div class="kv">
          <span class="k">创建时间</span>
          <span class="v mono">{{ created }}</span>
        </div>
      </section>

      <section v-if="task.error" class="block error">
        <h3 class="block-title">错误信息</h3>
        <p class="err-text">{{ task.error }}</p>
      </section>
    </div>

    <footer class="foot">
      <template v-if="!confirming">
        <button v-if="active" class="primary" type="button" @click="emit('pause', task.id)">
          <AppIcon name="pause" :size="14" />暂停
        </button>
        <button v-else-if="!done" class="primary" type="button" @click="emit('resume', task.id)">
          <AppIcon name="play" :size="14" />{{ task.status === "error" ? "重试" : "继续下载" }}
        </button>
        <button v-else class="primary" type="button" @click="emit('open', task.path)">
          <AppIcon name="file" :size="14" />打开文件
        </button>
        <button
          v-if="!done"
          class="ghost"
          type="button"
          :disabled="active || reprobing"
          title="暂停状态下可重新探测体积与镜像"
          @click="doReprobe"
        >
          <AppIcon name="refresh" :size="14" />重新探测
        </button>
        <button v-else class="ghost" type="button" @click="emit('reveal', task.directory)">
          <AppIcon name="folder" :size="14" />打开目录
        </button>
        <button class="ghost danger icon-only" type="button" title="移除任务" @click="confirming = true">
          <AppIcon name="trash" :size="14" />
        </button>
      </template>

      <div v-else class="confirm">
        <span class="confirm-text">移除后已下载的切片会被清空</span>
        <div class="confirm-btns">
          <button class="ghost" type="button" @click="remove(false)">仅移除任务</button>
          <button class="ghost danger" type="button" @click="remove(true)">连文件删除</button>
          <button class="ghost" type="button" @click="confirming = false">取消</button>
        </div>
      </div>
    </footer>
  </aside>
</template>

<style scoped>
.drawer {
  width: min(410px, 94vw);
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--panel);
  border-left: 1px solid var(--line-strong);
  box-shadow: var(--shadow-lg);
  overflow: hidden;
}

.head {
  display: flex;
  align-items: flex-start;
  gap: 11px;
  padding: 16px 18px;
  border-bottom: 1px solid var(--line);
}
.badge {
  width: 34px;
  height: 34px;
  border-radius: 10px;
  display: grid;
  place-items: center;
  background: var(--accent-soft);
  color: var(--accent);
  flex: none;
}
.title-block {
  flex: 1;
  min-width: 0;
}
.name {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--text);
  word-break: break-all;
  line-height: 1.35;
}
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-top: 6px;
}
.chip {
  font-size: 10.5px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--panel-2);
  color: var(--text-2);
}
.chip[data-tone="active"] {
  background: var(--accent-soft);
  color: var(--accent-ink);
}
.chip[data-tone="ok"] {
  background: var(--ok-soft);
  color: var(--ok);
}
.chip[data-tone="bad"] {
  background: var(--bad-soft);
  color: var(--bad);
}

.close {
  width: 30px;
  height: 30px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--text-2);
  display: grid;
  place-items: center;
  cursor: pointer;
  flex: none;
}
.close:hover {
  background: var(--panel-2);
  color: var(--text);
}

.scroll {
  flex: 1;
  overflow-y: auto;
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.progress {
  padding: 14px;
  border-radius: 13px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.big {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}
.pct {
  font-size: 28px;
  font-weight: 700;
  letter-spacing: -0.03em;
  line-height: 1;
  color: var(--text);
}
.pct i {
  font-style: normal;
  font-size: 13px;
  color: var(--text-3);
  margin-left: 2px;
}
.numbers {
  text-align: right;
}
.line {
  margin: 0;
  font-size: 12px;
  color: var(--text);
}
.line.sub {
  margin-top: 2px;
  font-size: 11.5px;
  color: var(--text-3);
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
}
.dot {
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: var(--text-4);
}
.track {
  height: 6px;
  border-radius: 99px;
  background: var(--line);
  overflow: hidden;
}
.fill {
  height: 100%;
  border-radius: 99px;
  background: var(--accent);
  transition: width 0.35s ease;
}
.fill[data-done="true"] {
  background: var(--ok);
}

.block {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.block-title {
  margin: 0;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--text-3);
}
.hint {
  margin: 0;
  font-size: 12px;
  color: var(--text-3);
  line-height: 1.5;
}

.peers {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
}
.peer {
  padding: 10px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
}
.peer-value {
  font-size: 15px;
  font-weight: 700;
  color: var(--text);
}
.peer-label {
  font-size: 11px;
  color: var(--text-3);
}

.limit-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.limit-pill {
  height: 28px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--text-2);
  font-size: 11.5px;
  cursor: pointer;
  transition: all 0.14s ease;
}
.limit-pill:hover {
  border-color: var(--line-strong);
  color: var(--text);
}
.limit-pill.on {
  background: var(--accent-soft);
  border-color: var(--accent);
  color: var(--accent-ink);
  font-weight: 600;
}

.kv {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
  font-size: 12px;
}
.k {
  color: var(--text-3);
  flex: none;
}
.v {
  color: var(--text);
  text-align: right;
  word-break: break-all;
}
.v.url,
.v.path {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  max-width: 260px;
}
.v.url span,
.v.path span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11.5px;
  color: var(--text-2);
}
.copy {
  width: 24px;
  height: 24px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--text-2);
  display: grid;
  place-items: center;
  cursor: pointer;
  flex: none;
}
.copy:hover {
  border-color: var(--accent);
  color: var(--accent);
}

.block.error {
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--bad);
  background: var(--bad-soft);
}
.err-text {
  margin: 0;
  font-size: 12px;
  color: var(--bad);
  line-height: 1.5;
  word-break: break-word;
}

.foot {
  padding: 13px 18px;
  border-top: 1px solid var(--line);
  display: flex;
  align-items: center;
  gap: 8px;
}
.primary {
  flex: 1;
  height: 34px;
  padding: 0 14px;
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
}
.primary:hover {
  background: var(--btn-bg-hover);
}
.ghost {
  height: 34px;
  padding: 0 12px;
  border-radius: 9px;
  border: 1px solid var(--line-strong);
  background: var(--panel-2);
  color: var(--text-2);
  font-size: 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  cursor: pointer;
}
.ghost:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--text);
}
.ghost:disabled {
  opacity: 0.45;
  cursor: default;
}
.ghost.icon-only {
  width: 34px;
  padding: 0;
  flex: none;
}
.ghost.danger:hover {
  border-color: var(--bad);
  color: var(--bad);
  background: var(--bad-soft);
}

.confirm {
  width: 100%;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.confirm-text {
  font-size: 12px;
  color: var(--text-2);
}
.confirm-btns {
  display: flex;
  gap: 6px;
}
.confirm-btns button {
  flex: 1;
}
</style>
