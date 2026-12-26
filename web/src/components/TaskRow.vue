<script setup>
import { computed, onBeforeUnmount, ref } from "vue";
import AppIcon from "./AppIcon.vue";
import {
  formatEta, formatSpeed, kindMeta, percentOf, progressText, statusMeta,
} from "../utils/format";

const props = defineProps({
  task: { type: Object, required: true },
  index: { type: Number, default: 0 },
  selected: { type: Boolean, default: false },
  compact: { type: Boolean, default: false },
});
const emit = defineEmits(["select", "pause", "resume", "cancel", "remove", "reveal", "open", "context"]);

const confirming = ref(false);
let timer = null;

const meta = computed(() => statusMeta(props.task.status));
const kind = computed(() => kindMeta(props.task.kind));
const percent = computed(() => percentOf(props.task));
const done = computed(() => props.task.status === "done");
const active = computed(() => ["downloading", "merging", "probing", "queued"].includes(props.task.status));
const peers = computed(() => props.task.meta?.peers ?? 0);
const seeds = computed(() => props.task.meta?.seeds ?? 0);

const percentText = computed(() => {
  if (done.value) return "100%";
  if (!props.task.total) return "—";
  return `${percent.value.toFixed(percent.value >= 10 ? 0 : 1)}%`;
});

const barTone = computed(() => {
  if (done.value) return "ok";
  if (props.task.status === "error") return "bad";
  if (props.task.status === "paused" || props.task.status === "cancelled") return "muted";
  return "active";
});

const limitBadge = computed(() => {
  const v = props.task.speed_limit;
  if (v === null || v === undefined || v <= 0) return "";
  return v >= 1024 ? `限 ${(v / 1024).toFixed(1)}M` : `限 ${v}K`;
});

// 12 格分段条：真实分片数据时按分片聚合，否则按整体进度平滑分布
const miniChunks = computed(() => {
  const count = 12;
  if (done.value) return Array.from({ length: count }, () => 100);
  const segs = props.task.segments || [];
  if (segs.length >= 2) {
    return Array.from({ length: count }, (_, idx) => {
      const start = Math.floor((idx / count) * segs.length);
      const end = Math.max(start + 1, Math.floor(((idx + 1) / count) * segs.length));
      let sum = 0;
      let n = 0;
      for (let i = start; i < end && i < segs.length; i += 1) {
        const s = segs[i];
        const size = s.size || (s.end && s.start ? s.end - s.start + 1 : 1);
        sum += size > 0 ? Math.min(100, (s.done / size) * 100) : 0;
        n += 1;
      }
      return n ? Math.round(sum / n) : 0;
    });
  }
  const exact = (percent.value / 100) * count;
  return Array.from({ length: count }, (_, idx) => {
    if (idx + 1 <= exact) return 100;
    if (idx < exact) return Math.round((exact - idx) * 100);
    return 0;
  });
});

function askRemove() {
  if (!confirming.value) {
    confirming.value = true;
    clearTimeout(timer);
    timer = window.setTimeout(() => (confirming.value = false), 3000);
    return;
  }
  clearTimeout(timer);
  confirming.value = false;
  emit("remove", props.task.id);
}

function onContext(event) {
  emit("context", { event, task: props.task });
}

onBeforeUnmount(() => clearTimeout(timer));
</script>

<template>
  <article
    class="row"
    :class="{ selected, compact }"
    :data-status="task.status"
    @click="emit('select', task.id)"
    @contextmenu.prevent="onContext"
  >
    <div class="card-head">
      <span class="kind-box" :data-tone="barTone">
        <AppIcon :name="done ? 'check' : task.status === 'error' ? 'alert' : kind.icon" :size="16" />
      </span>

      <div class="title-col">
        <span class="name" :title="task.filename">{{ task.filename }}</span>
        <div class="badges">
          <span class="state" :data-tone="meta.tone">{{ meta.label }}</span>
          <span class="chip">{{ kind.label }}</span>
          <span v-if="task.mirrors && task.mirrors.length" class="chip mono">{{ task.mirrors.length + 1 }} 源</span>
          <span v-if="limitBadge" class="chip warn mono">{{ limitBadge }}</span>
        </div>
      </div>

      <span class="pct mono">{{ percentText }}</span>
    </div>

    <p v-if="task.status === 'error' && task.error" class="err" :title="task.error">{{ task.error }}</p>

    <div class="seg-bar" :data-tone="barTone">
      <span v-for="(fill, idx) in miniChunks" :key="idx" class="seg-chunk">
        <span class="seg-fill" :style="{ width: `${fill}%` }" />
      </span>
    </div>

    <div class="card-foot">
      <p class="stats mono">
        <span class="num">{{ progressText(task) }}</span>
        <template v-if="active">
          <em>·</em>
          <span class="speed">{{ formatSpeed(task.speed) }}</span>
          <template v-if="task.eta">
            <em>·</em>
            <span>{{ formatEta(task.eta) }}</span>
          </template>
          <template v-else-if="task.kind === 'torrent'">
            <em>·</em>
            <span>种 {{ seeds }} / 连 {{ peers }}</span>
          </template>
        </template>
        <template v-else-if="done">
          <em>·</em>
          <span class="path" :title="task.directory">{{ task.directory }}</span>
        </template>
      </p>

      <div class="actions" @click.stop>
        <button v-if="active" class="act" type="button" title="暂停" @click="emit('pause', task.id)">
          <AppIcon name="pause" :size="13" />
        </button>
        <button
          v-else-if="!done"
          class="act"
          type="button"
          :title="task.status === 'error' ? '重试' : '继续'"
          @click="emit('resume', task.id)"
        >
          <AppIcon name="play" :size="13" />
        </button>
        <button v-if="done" class="act" type="button" title="打开文件" @click="emit('open', task.path)">
          <AppIcon name="file" :size="13" />
        </button>
        <button v-if="done" class="act" type="button" title="打开所在目录" @click="emit('reveal', task.path || task.directory)">
          <AppIcon name="folder" :size="13" />
        </button>
        <button
          class="act"
          :class="{ danger: confirming }"
          type="button"
          :title="confirming ? '再次点击确认移除' : '移除任务'"
          @click="askRemove"
        >
          <AppIcon :name="confirming ? 'check' : 'trash'" :size="13" />
        </button>
      </div>
    </div>
  </article>
</template>

<style scoped>
.row {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 14px 16px;
  border-radius: 15px;
  border: 1px solid var(--line);
  background: var(--panel);
  box-shadow: var(--shadow);
  cursor: pointer;
  transition: border-color 0.16s ease, background 0.16s ease, transform 0.14s ease, box-shadow 0.16s ease;
  min-width: 0;
}
.row:hover {
  border-color: var(--line-strong);
  background: var(--panel-hover);
}
.row.selected {
  border-color: var(--accent);
  box-shadow: 0 0 0 1px var(--accent), var(--shadow);
}
.row.compact {
  gap: 7px;
  padding: 10px 12px;
  border-radius: 13px;
  background: rgba(255, 255, 255, 0.03);
  box-shadow: none;
}
:root[data-theme="arc"] .row.compact,
:root[data-theme="sequoia"] .row.compact,
:root[data-theme="paper"] .row.compact {
  background: var(--panel);
}
.row.compact:hover {
  background: var(--panel-hover);
}
.row.compact .kind-box {
  width: 28px;
  height: 28px;
  border-radius: 8px;
}
.row.compact .name {
  font-size: 12.5px;
}
.row.compact .pct {
  font-size: 12px;
}

.card-head {
  display: flex;
  align-items: flex-start;
  gap: 11px;
  min-width: 0;
}
.kind-box {
  width: 36px;
  height: 36px;
  border-radius: 10px;
  display: grid;
  place-items: center;
  flex: none;
  background: var(--panel-2);
  border: 1px solid var(--line);
  color: var(--text-2);
}
.kind-box[data-tone="active"] {
  background: var(--accent-soft);
  color: var(--accent);
  border-color: transparent;
}
.kind-box[data-tone="ok"] {
  background: var(--ok-soft);
  color: var(--ok);
  border-color: transparent;
}
.kind-box[data-tone="bad"] {
  background: var(--bad-soft);
  color: var(--bad);
  border-color: transparent;
}

.title-col {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.name {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.badges {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}
.state,
.chip {
  font-size: 10.5px;
  font-weight: 600;
  padding: 1.5px 7px;
  border-radius: 999px;
  line-height: 1.45;
}
.state[data-tone="active"] {
  background: var(--accent-soft);
  color: var(--accent-ink);
}
.state[data-tone="ok"] {
  background: var(--ok-soft);
  color: var(--ok);
}
.state[data-tone="bad"] {
  background: var(--bad-soft);
  color: var(--bad);
}
.state[data-tone="muted"],
.state[data-tone="neutral"],
.chip {
  background: var(--panel-2);
  color: var(--text-2);
}
.chip.warn {
  background: var(--warn-soft);
  color: var(--warn);
}

.pct {
  font-size: 13px;
  font-weight: 700;
  color: var(--text);
  flex: none;
  padding-top: 1px;
}

.err {
  margin: 0;
  font-size: 11.5px;
  color: var(--bad);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.seg-bar {
  display: flex;
  gap: 2.5px;
  height: 6px;
}
.seg-chunk {
  flex: 1;
  display: block;
  height: 100%;
  border-radius: 99px;
  background: var(--line);
  overflow: hidden;
}
.seg-fill {
  display: block;
  height: 100%;
  border-radius: 99px;
  background: var(--accent);
  transition: width 0.35s ease;
}
.seg-bar[data-tone="ok"] .seg-fill {
  background: var(--ok);
}
.seg-bar[data-tone="bad"] .seg-fill {
  background: var(--bad);
}
.seg-bar[data-tone="muted"] .seg-fill {
  background: var(--text-3);
}

.card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--rule);
  min-width: 0;
}
.stats {
  margin: 0;
  font-size: 11.5px;
  color: var(--text-2);
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
}
.stats em {
  font-style: normal;
  color: var(--text-4);
}
.speed {
  color: var(--accent);
  font-weight: 600;
}
.path {
  overflow: hidden;
  text-overflow: ellipsis;
  color: var(--text-3);
}

.actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
}
.act {
  width: 28px;
  height: 28px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: transparent;
  color: var(--text-2);
  display: grid;
  place-items: center;
  cursor: pointer;
  transition: all 0.14s ease;
}
.act:hover {
  border-color: var(--line-strong);
  background: var(--panel-2);
  color: var(--text);
}
.act.danger {
  border-color: var(--bad);
  background: var(--bad-soft);
  color: var(--bad);
}
</style>
