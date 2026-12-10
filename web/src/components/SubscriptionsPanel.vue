<script setup>
import { computed, ref } from "vue";
import AppIcon from "./AppIcon.vue";
import Modal from "./ui/Modal.vue";
import Toggle from "./ui/Toggle.vue";
import { formatAgo } from "../utils/format";

const props = defineProps({
  subscriptions: { type: Array, default: () => [] },
  settings: { type: Object, default: () => ({}) },
  busy: { type: String, default: "" },
});
const emit = defineEmits(["create", "check", "toggle", "remove"]);

const formOpen = ref(false);
const draft = ref(emptyDraft());
const error = ref("");

function emptyDraft() {
  return { name: "", url: "", keywords: "", interval_min: 30, directory: props.settings.download_dir || "" };
}

function openForm() {
  draft.value = emptyDraft();
  error.value = "";
  formOpen.value = true;
}

function submit() {
  if (!/^https?:\/\//i.test(draft.value.url.trim())) {
    error.value = "请填写 http/https 订阅地址";
    return;
  }
  emit("create", {
    ...draft.value,
    url: draft.value.url.trim(),
    name: draft.value.name.trim() || "未命名订阅",
    interval_min: Math.max(5, Number(draft.value.interval_min) || 30),
  });
  formOpen.value = false;
}

const empty = computed(() => props.subscriptions.length === 0);
</script>

<template>
  <section class="subs">
    <div class="toolbar">
      <span class="micro">订阅清单 / Feeds</span>
      <div class="tb-right">
        <span class="micro">{{ subscriptions.length }} 条</span>
        <button class="ink-btn small" type="button" @click="openForm">
          <AppIcon name="plus" :size="13" />新建订阅
        </button>
      </div>
    </div>

    <div v-if="!empty" class="cards">
      <article v-for="sub in subscriptions" :key="sub.id" class="card" :class="{ off: !sub.enabled }">
        <header class="head">
          <span class="badge"><AppIcon name="rss" :size="14" /></span>
          <div class="title">
            <p class="name">{{ sub.name }}</p>
            <p class="url mono" :title="sub.url">{{ sub.url }}</p>
          </div>
          <Toggle
            :model-value="sub.enabled"
            @update:model-value="emit('toggle', { id: sub.id, enabled: $event })"
          />
        </header>

        <div class="facts mono">
          <span><em>间隔</em>{{ sub.interval_min }} 分钟</span>
          <span><em>上次</em>{{ formatAgo(sub.last_check) }}</span>
          <span><em>已记录</em>{{ sub.seen }} 条</span>
          <span v-if="sub.keywords"><em>关键词</em>{{ sub.keywords }}</span>
        </div>

        <footer class="actions">
          <button class="line-btn" type="button" :disabled="busy === sub.id" @click="emit('check', sub.id)">
            <AppIcon name="refresh" :size="12" />{{ busy === sub.id ? "检查中" : "立即检查" }}
          </button>
          <button class="line-btn danger" type="button" @click="emit('remove', sub.id)">
            <AppIcon name="trash" :size="12" />删除
          </button>
        </footer>
      </article>
    </div>

    <div v-else class="empty framed">
      <span class="empty-icon" aria-hidden="true"><AppIcon name="rss" :size="17" /></span>
      <p class="empty-title">还没有订阅源</p>
      <p class="empty-hint">
        订阅 RSS / Atom 源后，新条目会自动建任务。首次检查只记录基线，不会把历史条目一次全下。
      </p>
      <button class="ink-btn" type="button" @click="openForm">
        <AppIcon name="plus" :size="13" />新建订阅
      </button>
      <ul class="specs">
        <li>最短 5 分钟</li>
        <li>关键词匹配</li>
        <li>自动识别类型</li>
      </ul>
    </div>

    <Modal v-if="formOpen" title="新建订阅" subtitle="RSS 2.0 / Atom 均可" :width="540" @close="formOpen = false">
      <div class="form">
        <label class="row">
          <span class="micro">订阅地址</span>
          <input v-model="draft.url" class="text" placeholder="https://example.com/feed.xml" spellcheck="false" />
        </label>
        <label class="row">
          <span class="micro">名称</span>
          <input v-model="draft.name" class="text" placeholder="例如：每日新片" spellcheck="false" />
        </label>
        <label class="row">
          <span class="micro">关键词</span>
          <input v-model="draft.keywords" class="text" placeholder="留空则全部推送，多个关键词用逗号分隔" spellcheck="false" />
        </label>
        <label class="row">
          <span class="micro">检查间隔</span>
          <div class="inline">
            <input v-model.number="draft.interval_min" class="text tiny" type="number" min="5" />
            <span class="micro">分钟</span>
          </div>
        </label>
        <label class="row">
          <span class="micro">保存目录</span>
          <input v-model="draft.directory" class="text" spellcheck="false" />
        </label>
        <p v-if="error" class="error">{{ error }}</p>
      </div>
      <template #footer>
        <button class="line-btn" type="button" @click="formOpen = false">取消</button>
        <button class="ink-btn" type="button" @click="submit">创建订阅</button>
      </template>
    </Modal>
  </section>
</template>

<style scoped>
.subs {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 0 2px 2px;
}
.tb-right {
  display: flex;
  align-items: center;
  gap: 14px;
}
.ink-btn.small {
  height: 28px;
  padding: 0 12px;
  font-size: var(--fs-sm);
}

.cards {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.card {
  padding: 15px 16px 14px;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--panel);
  box-shadow: var(--shadow);
  transition: border-color 0.16s ease, background 0.16s ease;
}
.card:hover {
  background: var(--panel-hover);
  border-color: var(--line-strong);
}
.card.off {
  opacity: 0.55;
}
.head {
  display: flex;
  align-items: center;
  gap: 12px;
}
.badge {
  width: 28px;
  height: 28px;
  display: grid;
  place-items: center;
  border: 1px solid var(--line);
  border-radius: var(--r-sm);
  background: var(--panel-2);
  color: var(--text-2);
  flex: none;
}
.title {
  flex: 1;
  min-width: 0;
}
.name {
  margin: 0;
  font-size: var(--fs-md);
  color: var(--text);
}
.url {
  margin: 3px 0 0;
  font-size: var(--fs-micro);
  color: var(--text-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  direction: ltr;
}
.facts {
  display: flex;
  flex-wrap: wrap;
  gap: 18px;
  margin: 11px 0 0 40px;
  font-size: var(--fs-xs);
  color: var(--text-2);
}
.facts em {
  font-style: normal;
  color: var(--text-3);
  margin-right: 6px;
}
.actions {
  display: flex;
  gap: 8px;
  margin: 11px 0 0 40px;
}

.empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: min(34vh, 300px);
  padding: 38px 28px 36px;
  border: 1px solid var(--line);
  border-radius: var(--r-lg);
  background: var(--panel);
}
.empty-icon {
  width: 34px;
  height: 34px;
  display: grid;
  place-items: center;
  margin-bottom: 14px;
  border: 1px solid var(--line);
  border-radius: var(--r-md);
  color: var(--text-3);
}
.empty-title {
  margin: 0 0 6px;
  font-size: var(--fs-md);
  color: var(--text);
  letter-spacing: -0.01em;
}
.empty-hint {
  margin: 0 0 16px;
  max-width: 420px;
  font-size: var(--fs-xs);
  line-height: 1.7;
  color: var(--text-3);
  text-align: center;
}
.specs {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 6px;
  margin: 16px 0 0;
  padding: 0;
  list-style: none;
}
.specs li {
  font-family: var(--mono);
  font-size: var(--fs-micro);
  letter-spacing: 0.08em;
  color: var(--text-3);
  padding: 3px 8px;
  border: 1px solid var(--line);
  border-radius: var(--r-xs);
  background: var(--panel-2);
}
.form {
  display: flex;
  flex-direction: column;
  gap: 13px;
}
.row {
  display: grid;
  grid-template-columns: 74px 1fr;
  align-items: center;
  gap: 12px;
}
.inline {
  display: flex;
  align-items: center;
  gap: 8px;
}
.text {
  width: 100%;
  height: 32px;
  padding: 0 10px;
  border: 1px solid var(--line-strong);
  border-radius: var(--r-sm);
  background: var(--panel);
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--text);
}
.text:focus {
  outline: none;
  border-color: var(--accent);
}
.text.tiny {
  width: 80px;
}
.error {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--bad);
}
</style>
