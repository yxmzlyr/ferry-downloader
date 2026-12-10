<script setup>
import { computed, ref } from "vue";
import AppIcon from "./AppIcon.vue";
import TaskRow from "./TaskRow.vue";
import { percentOf } from "../utils/format";

const props = defineProps({
  tasks: { type: Array, default: () => [] },
  filter: { type: String, default: "all" },
  selectedId: { type: String, default: null },
});
const emit = defineEmits([
  "select", "pause", "resume", "cancel", "remove", "reveal", "open",
  "pause-all", "resume-all", "retry-failed", "clear-done", "context",
]);

const search = ref("");
const kindFilter = ref("all");
const sortBy = ref("newest");
const searchEl = ref(null);

const KIND_TABS = [
  { key: "all", label: "全部" },
  { key: "http", label: "直链" },
  { key: "hls", label: "HLS" },
  { key: "torrent", label: "BT" },
  { key: "video", label: "视频" },
];

const EMPTY = {
  all: { title: "还没有下载任务", hint: "把链接粘到上方输入框，回车即可开始多线程分段加速。" },
  active: { title: "没有正在下载的任务", hint: "新建任务后，这里会实时呈现分段进度与镜像速率。" },
  done: { title: "还没有完成的任务", hint: "下载完成并通过哈希校验的文件会归档到这里。" },
  paused: { title: "没有暂停的任务", hint: "暂停的任务会保留本地断点切片，随时可以续传。" },
  error: { title: "没有失败的任务", hint: "网络恢复后可一键重试或重新探测来源。" },
};

const visibleTasks = computed(() => {
  const q = search.value.trim().toLowerCase();
  const list = props.tasks.filter((task) => {
    if (kindFilter.value !== "all") {
      if (kindFilter.value === "video") {
        if (!["video", "browser"].includes(task.kind)) return false;
      } else if (task.kind !== kindFilter.value) {
        return false;
      }
    }
    if (q) {
      const hay = `${task.filename || ""} ${task.url || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const sorted = [...list];
  sorted.sort((a, b) => {
    if (sortBy.value === "speed") return (b.speed || 0) - (a.speed || 0);
    if (sortBy.value === "progress") return percentOf(b) - percentOf(a);
    if (sortBy.value === "size") return (b.total || 0) - (a.total || 0);
    if (sortBy.value === "name") return String(a.filename || "").localeCompare(String(b.filename || ""));
    return (b.created_at || 0) - (a.created_at || 0);
  });
  return sorted;
});

const empty = computed(() => {
  if (search.value.trim() || kindFilter.value !== "all") {
    return { title: "没有匹配的任务", hint: "换个关键词或切回“全部”类型筛选看看。" };
  }
  return EMPTY[props.filter] || EMPTY.all;
});

defineExpose({
  focusSearch: () => searchEl.value?.focus(),
});
</script>

<template>
  <section class="list">
    <div class="queue-toolbar">
      <div class="search-box">
        <AppIcon name="search" :size="13" class="s-ico" />
        <input
          ref="searchEl"
          v-model="search"
          type="text"
          placeholder="搜索文件名或链接…"
          spellcheck="false"
        />
        <button v-if="search" class="clear-x" type="button" aria-label="清除搜索" @click="search = ''">
          <AppIcon name="close" :size="11" />
        </button>
        <kbd v-else class="mono">Ctrl+K</kbd>
      </div>

      <div class="kind-pills">
        <button
          v-for="tab in KIND_TABS"
          :key="tab.key"
          class="kind-pill"
          :class="{ active: kindFilter === tab.key }"
          type="button"
          @click="kindFilter = tab.key"
        >
          {{ tab.label }}
        </button>
      </div>

      <select v-model="sortBy" class="sort-select" aria-label="排序方式">
        <option value="newest">按最新创建</option>
        <option value="speed">按实时速率</option>
        <option value="progress">按完成进度</option>
        <option value="size">按文件体积</option>
        <option value="name">按文件名 A-Z</option>
      </select>

      <div class="batch-group">
        <button class="batch-btn" type="button" @click="emit('pause-all')">全部暂停</button>
        <button class="batch-btn" type="button" @click="emit('resume-all')">全部继续</button>
        <button class="batch-btn" type="button" @click="emit('retry-failed')">重试失败</button>
        <button class="batch-btn" type="button" @click="emit('clear-done')">清理已完成</button>
      </div>
    </div>

    <div v-if="visibleTasks.length" class="ledger">
      <TransitionGroup name="rows" tag="div" class="rows">
        <TaskRow
          v-for="(task, index) in visibleTasks"
          :key="task.id"
          :task="task"
          :index="index"
          :selected="selectedId === task.id"
          @select="emit('select', $event)"
          @pause="emit('pause', $event)"
          @resume="emit('resume', $event)"
          @remove="emit('remove', $event)"
          @reveal="emit('reveal', $event)"
          @open="emit('open', $event)"
          @context="emit('context', $event)"
        />
      </TransitionGroup>
    </div>

    <div v-else class="empty">
      <span class="empty-icon" aria-hidden="true"><AppIcon name="download" :size="18" /></span>
      <p class="empty-title">{{ empty.title }}</p>
      <p class="empty-hint">{{ empty.hint }}</p>
      <ul class="specs">
        <li>32 分段并行</li>
        <li>多镜像竞速</li>
        <li>断点续传校验</li>
        <li>直链 · HLS · BT · 视频</li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.list {
  display: flex;
  flex-direction: column;
  gap: 12px;
  flex: 1;
  min-height: 0;
}

.queue-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.search-box {
  flex: 1;
  min-width: 170px;
  max-width: 260px;
  height: 32px;
  padding: 0 9px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: var(--panel);
  display: flex;
  align-items: center;
  gap: 7px;
  transition: border-color 0.15s ease;
}
.search-box:focus-within {
  border-color: var(--accent);
}
.s-ico {
  color: var(--text-3);
}
.search-box input {
  flex: 1;
  min-width: 0;
  border: 0;
  background: transparent;
  font-size: 12.5px;
  color: var(--text);
  outline: none;
}
.search-box input::placeholder {
  color: var(--text-3);
}
.search-box kbd {
  font-size: 10px;
  padding: 1px 5px;
  border-radius: 4px;
  border: 1px solid var(--line);
  color: var(--text-3);
}
.clear-x {
  width: 18px;
  height: 18px;
  border-radius: 50%;
  border: 0;
  background: var(--panel-2);
  color: var(--text-2);
  display: grid;
  place-items: center;
  cursor: pointer;
}

.kind-pills {
  display: inline-flex;
  padding: 2px;
  border-radius: 9px;
  background: var(--panel-2);
  border: 1px solid var(--line);
  gap: 2px;
}
.kind-pill {
  height: 26px;
  padding: 0 9px;
  border-radius: 7px;
  border: 0;
  background: transparent;
  color: var(--text-2);
  font-size: 11.5px;
  cursor: pointer;
  transition: all 0.14s ease;
}
.kind-pill:hover {
  color: var(--text);
}
.kind-pill.active {
  background: var(--panel);
  color: var(--accent-ink);
  font-weight: 600;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.1);
}

.sort-select {
  height: 32px;
  padding: 0 10px;
  border-radius: 9px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--text-2);
  font-size: 12px;
  cursor: pointer;
  outline: none;
}
.sort-select:focus {
  border-color: var(--accent);
}

.batch-group {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}
.batch-btn {
  height: 30px;
  padding: 0 10px;
  border-radius: 8px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--text-2);
  font-size: 11.5px;
  cursor: pointer;
  transition: all 0.14s ease;
}
.batch-btn:hover {
  border-color: var(--line-strong);
  color: var(--text);
  background: var(--panel-hover);
}

.ledger {
  flex: 1;
  min-height: 0;
}
.rows {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.empty {
  flex: 1;
  min-height: 240px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  padding: 36px 20px;
  border-radius: 16px;
  border: 1px dashed var(--line-strong);
  background: var(--panel);
}
.empty-icon {
  width: 44px;
  height: 44px;
  border-radius: 13px;
  display: grid;
  place-items: center;
  background: var(--accent-soft);
  color: var(--accent);
  margin-bottom: 12px;
}
.empty-title {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text);
}
.empty-hint {
  margin: 6px 0 0;
  max-width: 420px;
  font-size: 12.5px;
  color: var(--text-3);
}
.specs {
  list-style: none;
  margin: 18px 0 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}
.specs li {
  font-size: 11.5px;
  color: var(--text-2);
  padding: 4px 10px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--panel-2);
}

.rows-enter-active,
.rows-leave-active {
  transition: opacity 0.2s ease, transform 0.2s ease;
}
.rows-enter-from,
.rows-leave-to {
  opacity: 0;
  transform: translateY(6px);
}

@media (max-width: 920px) {
  .rows {
    grid-template-columns: 1fr;
  }
}
</style>
