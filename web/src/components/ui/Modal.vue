<script setup>
import { nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import AppIcon from "../AppIcon.vue";

const props = defineProps({
  title: { type: String, default: "" },
  subtitle: { type: String, default: "" },
  width: { type: Number, default: 560 },
});
const emit = defineEmits(["close"]);

const sheet = ref(null);
let lastActive = null;
const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function focusables() {
  if (!sheet.value) return [];
  return [...sheet.value.querySelectorAll(FOCUSABLE)].filter(
    (node) => node.offsetParent !== null,
  );
}

function onKey(event) {
  if (event.key === "Escape") {
    emit("close");
    return;
  }
  if (event.key !== "Tab") return;
  const nodes = focusables();
  if (!nodes.length) return;
  const first = nodes[0];
  const last = nodes[nodes.length - 1];
  // 焦点陷阱：Tab / Shift+Tab 在弹窗内循环
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

onMounted(() => {
  lastActive = document.activeElement;
  window.addEventListener("keydown", onKey);
  nextTick(() => {
    // 打开即把焦点交给第一个可交互元素，键盘用户不必先 Tab 一轮
    const first = focusables()[0];
    (first || sheet.value)?.focus?.();
  });
});

onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKey);
  lastActive?.focus?.();
});
</script>

<template>
  <Teleport to="body">
    <Transition name="modal">
      <div class="scrim" @mousedown.self="emit('close')">
        <section
          ref="sheet"
          class="sheet"
          :style="{ width: `${props.width}px` }"
          role="dialog"
          aria-modal="true"
          tabindex="-1"
          :aria-label="title"
        >
          <header class="head">
            <div>
              <h2 class="title">{{ title }}</h2>
              <p v-if="subtitle" class="sub">{{ subtitle }}</p>
            </div>
            <button class="x" type="button" aria-label="关闭" @click="emit('close')">
              <AppIcon name="close" :size="16" />
            </button>
          </header>
          <div class="body">
            <slot />
          </div>
          <footer v-if="$slots.footer" class="foot">
            <slot name="footer" />
          </footer>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.scrim {
  position: fixed;
  inset: 0;
  z-index: 60;
  display: grid;
  place-items: center;
  padding: 24px;
  background: var(--scrim);
  backdrop-filter: blur(6px);
}
.sheet {
  max-width: calc(100vw - 32px);
  max-height: calc(100vh - 64px);
  display: flex;
  flex-direction: column;
  background: var(--panel);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-lg);
  border: 1px solid var(--line-strong);
  overflow: hidden;
  outline: none;
}
.head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  padding: 20px 22px 8px;
}
.title {
  margin: 0;
  font-size: var(--fs-lg);
  color: var(--text);
}
.sub {
  margin: 4px 0 0;
  font-size: var(--fs-sm);
  color: var(--text-3);
}
.x {
  width: 30px;
  height: 30px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
  transition: background 0.16s ease, color 0.16s ease;
}
.x:hover {
  background: var(--panel-2);
  color: var(--text);
}
.body {
  padding: 12px 22px 18px;
  overflow-y: auto;
}
.foot {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding: 11px 22px 14px;
  background: var(--panel-2);
}
.modal-enter-active,
.modal-leave-active {
  transition: opacity 0.2s ease;
}
.modal-enter-active .sheet,
.modal-leave-active .sheet {
  transition: transform 0.24s cubic-bezier(0.32, 0.72, 0.24, 1), opacity 0.2s ease;
}
.modal-enter-from,
.modal-leave-to {
  opacity: 0;
}
.modal-enter-from .sheet,
.modal-leave-to .sheet {
  transform: translateY(10px) scale(0.985);
}
</style>
