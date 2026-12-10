<script setup>
import { computed } from "vue";
import { formatBytes } from "../utils/format";

const props = defineProps({
  segments: { type: Array, default: () => [] },
  height: { type: Number, default: 14 },
  tone: { type: String, default: "active" },
});

const items = computed(() =>
  props.segments.map((segment) => {
    const size = segment.size || (segment.end && segment.start ? segment.end - segment.start + 1 : 1);
    const ratio = size > 0 ? Math.min(1, segment.done / size) : 0;
    return { ...segment, size, ratio };
  }),
);

const useGrid = computed(() => items.value.length > 0 && items.value.length <= 64);
const finished = computed(() => items.value.filter((item) => item.ratio >= 0.999).length);
const average = computed(() => {
  if (!items.value.length) return 0;
  const sum = items.value.reduce((acc, item) => acc + item.ratio, 0);
  return (sum / items.value.length) * 100;
});

function grow(segment) {
  return Math.max(1, segment.size);
}
</script>

<template>
  <div class="wrap">
    <div v-if="useGrid" class="grid" :data-tone="tone">
      <div
        v-for="segment in items"
        :key="segment.index"
        class="cell"
        :class="{ done: segment.ratio >= 0.999 }"
        :title="`第 ${segment.index + 1} 段 · ${formatBytes(segment.size)} · 已完成 ${(segment.ratio * 100).toFixed(0)}%`"
      >
        <i class="cell-fill" :style="{ height: `${Math.round(segment.ratio * 100)}%` }" />
      </div>
    </div>

    <div v-else class="map" :style="{ height: `${height}px` }" :data-tone="tone">
      <div
        v-for="segment in items"
        :key="segment.index"
        class="seg"
        :style="{ flexGrow: grow(segment) }"
        :title="`第 ${segment.index + 1} 段 · ${formatBytes(segment.size)} · 已完成 ${(segment.ratio * 100).toFixed(0)}%`"
      >
        <div class="fill" :style="{ width: `${segment.ratio * 100}%` }" />
      </div>
    </div>

    <p class="legend mono">
      <span>共 {{ items.length }} 个切片</span>
      <span class="sep">·</span>
      <span>已完成 {{ finished }} / {{ items.length }}</span>
      <span class="sep">·</span>
      <span>均值 {{ average.toFixed(0) }}%</span>
    </p>
  </div>
</template>

<style scoped>
.wrap {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(16px, 1fr));
  gap: 4px;
}
.cell {
  height: 18px;
  border-radius: 4px;
  background: var(--line);
  position: relative;
  overflow: hidden;
}
.cell-fill {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  background: var(--accent);
  transition: height 0.35s ease;
}
.cell.done .cell-fill,
.grid[data-tone="ok"] .cell-fill {
  background: var(--ok);
}

.map {
  display: flex;
  gap: 1.5px;
  border-radius: 6px;
  overflow: hidden;
}
.seg {
  position: relative;
  flex-basis: 0;
  min-width: 2px;
  background: var(--line);
  overflow: hidden;
}
.seg .fill {
  height: 100%;
  background: var(--accent);
  transition: width 0.35s ease;
}
.map[data-tone="ok"] .seg .fill {
  background: var(--ok);
}

.legend {
  margin: 0;
  font-size: 11px;
  color: var(--text-3);
}
.sep {
  margin: 0 5px;
  color: var(--text-4);
}
</style>
