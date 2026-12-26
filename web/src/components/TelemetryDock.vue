<script setup>
import { computed, onMounted, ref, watch } from "vue";
import AppIcon from "./AppIcon.vue";
import TaskRow from "./TaskRow.vue";
import {
  formatEta, formatSpeed, kindMeta, percentOf, progressText, statusMeta,
} from "../utils/format";

const props = defineProps({
  tasks: { type: Array, default: () => [] },
  allTasks: { type: Array, default: () => [] },
  selectedId: { type: String, default: null },
  speedHistory: { type: Array, default: () => [] },
  accentColor: { type: String, default: "#bae6fd" },
});

const emit = defineEmits([
  "select",
  "inspect",
  "pause",
  "resume",
  "remove",
  "reveal",
  "open",
  "context",
]);

const frameRef = ref(null);
const sparkCanvasRef = ref(null);
const glowAngle = ref("130deg");
const glowOp = ref(0.24);

// Focus either explicitly selected task, or first active task, or latest task
const focusedIndex = computed(() => {
  const list = props.allTasks || [];
  if (!list.length) return -1;
  if (props.selectedId) {
    const idx = list.findIndex((t) => t.id === props.selectedId);
    if (idx >= 0) return idx;
  }
  const activeIdx = list.findIndex((t) => ["downloading", "merging", "probing", "queued"].includes(t.status));
  return activeIdx >= 0 ? activeIdx : 0;
});

const focused = computed(() => {
  const idx = focusedIndex.value;
  return idx >= 0 ? props.allTasks[idx] : null;
});

const meta = computed(() => (focused.value ? statusMeta(focused.value.status) : null));
const kind = computed(() => (focused.value ? kindMeta(focused.value.kind) : null));
const pct = computed(() => (focused.value ? (focused.value.status === "done" ? 100 : percentOf(focused.value)) : 0));
const isLive = computed(() => focused.value && ["downloading", "merging", "probing", "queued"].includes(focused.value.status));
const isDone = computed(() => focused.value?.status === "done");

const badgeText = computed(() => {
  if (!focused.value) return "STANDBY";
  if (isDone.value) return "ARCHIVED";
  if (focused.value.status === "error") return "ERROR";
  if (focused.value.status === "paused" || focused.value.status === "cancelled") return "PAUSED";
  return "STREAMING";
});

const badgeTone = computed(() => {
  if (!focused.value) return "idle";
  if (isDone.value) return "ok";
  if (focused.value.status === "error") return "bad";
  if (focused.value.status === "paused" || focused.value.status === "cancelled") return "warn";
  return "active";
});

const shards = computed(() => {
  const count = 16;
  const tk = focused.value;
  if (!tk) return Array.from({ length: count }, () => 0);
  if (tk.status === "done") return Array.from({ length: count }, () => 100);
  const segs = tk.segments || [];
  if (segs.length >= 2) {
    return Array.from({ length: count }, (_, idx) => {
      const start = Math.floor((idx / count) * segs.length);
      const end = Math.max(start + 1, Math.floor(((idx + 1) / count) * segs.length));
      let sum = 0;
      let n = 0;
      for (let i = start; i < end && i < segs.length; i += 1) {
        const s = segs[i];
        const sz = s.size || (s.end && s.start ? s.end - s.start + 1 : 1);
        sum += sz > 0 ? Math.min(100, (s.done / sz) * 100) : 0;
        n += 1;
      }
      return n ? Math.round(sum / n) : 0;
    });
  }
  const exact = (pct.value / 100) * count;
  return Array.from({ length: count }, (_, i) => (i + 1 <= exact ? 100 : i < exact ? Math.round((exact - i) * 100) : 0));
});

function stepTask(dir) {
  const list = props.allTasks || [];
  if (!list.length) return;
  const cur = focusedIndex.value < 0 ? 0 : focusedIndex.value;
  const next = list[(cur + dir + list.length) % list.length];
  if (next) emit("select", next.id);
}

function onPointerMove(e) {
  const el = frameRef.value;
  if (!el) return;
  const r = el.getBoundingClientRect();
  const cx = r.left + r.width / 2;
  const cy = r.top + r.height / 2;
  const angle = Math.atan2(e.clientY - cy, e.clientX - cx) * (180 / Math.PI) + 90;
  const dist = Math.hypot(e.clientX - cx, e.clientY - cy);
  glowAngle.value = `${angle.toFixed(1)}deg`;
  glowOp.value = Math.max(0.2, Math.min(1, 1.3 - dist / 460));
}

function drawSparkline() {
  const c = sparkCanvasRef.value;
  if (!c) return;
  const r = c.getBoundingClientRect();
  if (!r.width || !r.height) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  c.width = Math.round(r.width * dpr);
  c.height = Math.round(r.height * dpr);
  const ctx = c.getContext("2d");
  const w = r.width;
  const h = r.height;

  ctx.save();
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);

  const raw = props.speedHistory.slice(-26);
  const vals = raw.length >= 2 ? raw : [0, ...raw, 0];
  const peak = Math.max(1024 * 64, ...vals) * 1.15;
  const stepX = w / Math.max(vals.length - 1, 1);
  const col = props.accentColor || "#bae6fd";

  ctx.strokeStyle = "rgba(148, 163, 184, 0.14)";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(0, h * 0.5);
  ctx.lineTo(w, h * 0.5);
  ctx.stroke();

  const pts = vals.map((v, i) => ({ x: i * stepX, y: h - 4 - (v / peak) * (h - 10) }));
  ctx.beginPath();
  ctx.moveTo(pts[0].x, pts[0].y);
  for (let i = 1; i < pts.length; i++) {
    const midX = (pts[i - 1].x + pts[i].x) / 2;
    ctx.bezierCurveTo(midX, pts[i - 1].y, midX, pts[i].y, pts[i].x, pts[i].y);
  }

  ctx.save();
  ctx.lineTo(w, h);
  ctx.lineTo(0, h);
  ctx.closePath();
  const grad = ctx.createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, `${col}40`);
  grad.addColorStop(1, "rgba(0,0,0,0)");
  ctx.fillStyle = grad;
  ctx.fill();
  ctx.restore();

  ctx.strokeStyle = col;
  ctx.lineWidth = 1.6;
  ctx.stroke();

  const last = pts[pts.length - 1];
  ctx.fillStyle = col;
  ctx.beginPath();
  ctx.arc(Math.max(2, last.x - 1.5), last.y, 2.3, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();
}

watch(
  () => [props.speedHistory, props.accentColor, focused.value?.id],
  () => drawSparkline(),
  { deep: false },
);

onMounted(() => {
  drawSparkline();
});
</script>

<template>
  <aside
    ref="frameRef"
    class="dock-frame"
    :style="{ '--glow-angle': glowAngle, '--glow-op': glowOp }"
    @mousemove="onPointerMove"
  >
    <div class="dock-inner">
      <!-- TOP: STUDIO TELEMETRY INSPECTOR -->
      <section class="tele-card">
        <div class="tele-head mono">
          <div class="tele-title-group">
            <span class="tele-k">TELEMETRY</span>
            <div v-if="allTasks.length > 1" class="step-btns">
              <button type="button" class="step-btn" title="上一个任务" @click="stepTask(-1)">‹</button>
              <button type="button" class="step-btn" title="下一个任务" @click="stepTask(1)">›</button>
            </div>
          </div>
          <span class="tele-badge" :data-tone="badgeTone">{{ badgeText }}</span>
        </div>

        <!-- Sculpted Art Cover -->
        <div class="cover">
          <img
            v-if="focused?.meta?.thumbnail"
            :src="focused.meta.thumbnail"
            alt=""
            class="cover-img"
            referrerpolicy="no-referrer"
          />
          <div class="cover-bg" />
          <div class="cover-dots" />
          <div v-if="isLive" class="cover-sheen" />
          <div class="cover-top mono">
            <span class="pill-chip">{{ kind ? kind.label : "PARTICLE CORE" }}</span>
            <span class="idx-chip">
              {{ allTasks.length ? `${String(focusedIndex + 1).padStart(2, "0")} / ${String(allTasks.length).padStart(2, "0")}` : "00 / 00" }}
            </span>
          </div>
          <div class="cover-bot">
            <span class="pill-chip mono">{{ meta ? meta.label : "等待任务注入" }}</span>
            <strong class="pct-big mono">{{ focused ? `${Math.round(pct)}%` : "—" }}</strong>
          </div>
        </div>

        <!-- Task Title & Directory -->
        <div class="meta-block">
          <h2 class="task-name" :title="focused?.filename">
            {{ focused ? focused.filename : "粒子星核待命 · 空闲" }}
          </h2>
          <p class="task-path mono" :title="focused?.directory">
            {{ focused ? (focused.directory || "默认下载目录") : "粘贴链接或拖入文件开始多线程加速" }}
          </p>
        </div>

        <!-- Live Throughput Waveform -->
        <div class="spark-box">
          <div class="spark-head mono">
            <span>LIVE THROUGHPUT</span>
            <strong class="spark-val">{{ focused && isLive ? formatSpeed(focused.speed || 0) : "0 KB/s" }}</strong>
          </div>
          <canvas ref="sparkCanvasRef" class="spark-canvas" />
        </div>

        <!-- Compact Metrics + 16 Shard Channels -->
        <div v-if="focused" class="tele-metrics">
          <div class="m-pair mono">
            <span>{{ progressText(focused) }}</span>
            <span>{{ isDone ? "SHA-256 ✓" : isLive && focused.eta ? formatEta(focused.eta) : meta?.label }}</span>
          </div>
          <div class="shard-grid" aria-label="分片通道矩阵">
            <span v-for="(fill, i) in shards" :key="i" class="shard-cell">
              <span class="shard-fill" :style="{ width: `${fill}%` }" />
            </span>
          </div>
        </div>

        <!-- Primary Actions -->
        <div v-if="focused" class="tele-actions">
          <button
            v-if="isLive"
            type="button"
            class="act-btn primary"
            @click="emit('pause', focused.id)"
          >
            <AppIcon name="pause" :size="12" />
            <span>暂停</span>
          </button>
          <button
            v-else-if="!isDone"
            type="button"
            class="act-btn primary"
            @click="emit('resume', focused.id)"
          >
            <AppIcon name="play" :size="12" />
            <span>{{ focused.status === "error" ? "重试" : "继续" }}</span>
          </button>
          <button
            v-else
            type="button"
            class="act-btn primary"
            @click="emit('reveal', focused.path || focused.directory)"
          >
            <AppIcon name="folder" :size="12" />
            <span>定位文件</span>
          </button>

          <button type="button" class="act-btn" @click="emit('inspect', focused.id)">
            <AppIcon name="layers" :size="12" />
            <span>分段详情</span>
          </button>
        </div>
      </section>

      <!-- BOTTOM: LIVE SCROLLABLE TASK QUEUE (real .row cards for instant access & test compatibility) -->
      <section class="queue-pane" aria-label="实时任务队列">
        <div class="queue-head mono">
          <span>LIVE QUEUE</span>
          <b>{{ tasks.length }} 项</b>
        </div>
        <div v-if="tasks.length" class="queue-list">
          <TaskRow
            v-for="(task, index) in tasks"
            :key="task.id"
            :task="task"
            :index="index"
            :selected="task.id === selectedId"
            compact
            @select="emit('inspect', $event)"
            @pause="emit('pause', $event)"
            @resume="emit('resume', $event)"
            @remove="emit('remove', $event)"
            @reveal="emit('reveal', $event)"
            @open="emit('open', $event)"
            @context="emit('context', $event)"
          />
        </div>
        <div v-else class="queue-empty">
          <AppIcon name="download" :size="16" />
          <span>还没有下载任务</span>
          <small>支持直链 · YouTube · 抖音 · 夸克 · BT</small>
        </div>
      </section>
    </div>
  </aside>
</template>

<style scoped>
.dock-frame {
  position: relative;
  width: 344px;
  flex: none;
  border-radius: 20px;
  padding: 1px;
  background: var(--line);
  isolation: isolate;
  display: flex;
  min-height: 0;
}
.dock-frame::before {
  content: "";
  position: absolute;
  inset: 0;
  border-radius: inherit;
  background: conic-gradient(
    from var(--glow-angle, 130deg) at 50% 50%,
    transparent 0deg,
    transparent 282deg,
    rgba(186, 230, 253, 0.45) 320deg,
    rgba(255, 255, 255, 0.9) 340deg,
    rgba(148, 163, 184, 0.32) 356deg,
    transparent 360deg
  );
  opacity: var(--glow-op, 0.24);
  transition: opacity 0.26s ease;
  z-index: -1;
}
.dock-inner {
  flex: 1;
  min-height: 0;
  border-radius: 19px;
  background: var(--glass);
  backdrop-filter: blur(26px) saturate(1.15);
  -webkit-backdrop-filter: blur(26px) saturate(1.15);
  box-shadow: 0 1px 0 rgba(255, 255, 255, 0.08) inset;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  overflow: hidden;
}

.tele-card {
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.tele-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 10px;
}
.tele-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
}
.tele-k {
  color: var(--text-3);
  letter-spacing: 0.16em;
}
.step-btns {
  display: inline-flex;
  gap: 3px;
}
.step-btn {
  width: 20px;
  height: 20px;
  border-radius: 6px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--text-2);
  display: grid;
  place-items: center;
  cursor: pointer;
  transition: all 0.15s ease;
}
.step-btn:hover {
  color: var(--text);
  border-color: var(--line-strong);
}

.tele-badge {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 9.5px;
  letter-spacing: 0.06em;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--text-2);
}
.tele-badge[data-tone="active"] {
  background: var(--accent-soft);
  color: var(--accent-ink);
  border-color: transparent;
}
.tele-badge[data-tone="ok"] {
  background: var(--ok-soft);
  color: var(--ok-ink);
  border-color: transparent;
}
.tele-badge[data-tone="warn"] {
  background: var(--warn-soft);
  color: var(--warn);
  border-color: transparent;
}
.tele-badge[data-tone="bad"] {
  background: var(--bad-soft);
  color: var(--bad);
  border-color: transparent;
}

.cover {
  position: relative;
  height: 94px;
  border-radius: 14px;
  overflow: hidden;
  border: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: 9px 10px;
}
.cover-img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: cover;
  opacity: 0.45;
}
.cover-bg {
  position: absolute;
  inset: 0;
  background:
    radial-gradient(circle at 20% 18%, var(--accent-soft), transparent 58%),
    linear-gradient(145deg, rgba(16, 24, 42, 0.72), rgba(4, 7, 14, 0.88));
}
.cover-dots {
  position: absolute;
  inset: 0;
  background-image: radial-gradient(rgba(255, 255, 255, 0.13) 1px, transparent 1px);
  background-size: 11px 11px;
  opacity: 0.3;
}
.cover-sheen {
  position: absolute;
  inset: 0 auto 0 0;
  width: 84px;
  background: linear-gradient(90deg, transparent, rgba(255, 255, 255, 0.12), transparent);
  animation: coverSheen 4.4s cubic-bezier(0.4, 0, 0.2, 1) infinite;
  pointer-events: none;
}
@keyframes coverSheen {
  0% { transform: translateX(-110%) skewX(-18deg); }
  100% { transform: translateX(460%) skewX(-18deg); }
}
.cover-top,
.cover-bot {
  position: relative;
  z-index: 2;
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.cover-bot {
  align-items: flex-end;
}
.pill-chip {
  padding: 2px 7px;
  border-radius: 6px;
  background: rgba(0, 0, 0, 0.55);
  border: 1px solid rgba(255, 255, 255, 0.12);
  font-size: 9.5px;
  color: #e2e8f0;
  backdrop-filter: blur(8px);
}
.idx-chip {
  font-size: 10px;
  color: #cbd5e1;
}
.pct-big {
  font-size: 21px;
  font-weight: 400;
  color: #ffffff;
  line-height: 1;
}

.meta-block {
  min-width: 0;
}
.task-name {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.task-path {
  margin: 2px 0 0;
  font-size: 10.5px;
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.spark-box {
  border-radius: 12px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  padding: 8px 10px 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.spark-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 9.5px;
  color: var(--text-3);
}
.spark-val {
  color: var(--accent-ink);
  font-weight: 600;
}
.spark-canvas {
  width: 100%;
  height: 36px;
  display: block;
}

.tele-metrics {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.m-pair {
  display: flex;
  justify-content: space-between;
  font-size: 10.5px;
  color: var(--text-2);
}
.shard-grid {
  display: grid;
  grid-template-columns: repeat(16, minmax(0, 1fr));
  gap: 3px;
  height: 5px;
}
.shard-cell {
  border-radius: 2px;
  background: var(--rule);
  overflow: hidden;
}
.shard-fill {
  display: block;
  height: 100%;
  background: var(--accent);
  transition: width 0.25s ease;
}

.tele-actions {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
.act-btn {
  height: 32px;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: var(--panel-2);
  color: var(--text);
  font-size: 12px;
  font-weight: 500;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  cursor: pointer;
  transition: all 0.16s ease;
}
.act-btn:hover {
  border-color: var(--line-strong);
  background: var(--panel-hover);
}
.act-btn.primary {
  background: var(--btn-bg);
  color: var(--btn-fg);
  border-color: transparent;
  font-weight: 600;
}
.act-btn.primary:hover {
  background: var(--btn-bg-hover);
}

.queue-pane {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-top: 10px;
  border-top: 1px solid var(--rule);
}
.queue-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 10px;
  letter-spacing: 0.14em;
  color: var(--text-3);
  flex: none;
}
.queue-head b {
  color: var(--text-2);
  font-weight: 600;
  letter-spacing: 0;
}
.queue-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-right: 2px;
}
.queue-empty {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 5px;
  color: var(--text-3);
  font-size: 12px;
  border: 1px dashed var(--line);
  border-radius: 14px;
  padding: 16px;
  text-align: center;
}
.queue-empty small {
  font-size: 10.5px;
  color: var(--text-4);
}
</style>
