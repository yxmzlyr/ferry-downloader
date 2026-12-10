<script setup>
import AppIcon from "./AppIcon.vue";

defineProps({ items: { type: Array, default: () => [] } });

const ICONS = { ok: "check", bad: "alert", info: "zap" };
</script>

<template>
  <Teleport to="body">
    <div class="stack">
      <TransitionGroup name="toast">
        <div v-for="item in items" :key="item.id" class="toast" :data-tone="item.tone || 'info'">
          <span class="mark"><AppIcon :name="ICONS[item.tone] || ICONS.info" :size="13" /></span>
          <span class="text">{{ item.message }}</span>
        </div>
      </TransitionGroup>
    </div>
  </Teleport>
</template>

<style scoped>
.stack {
  position: fixed;
  left: 50%;
  bottom: 58px;
  transform: translateX(-50%);
  z-index: 80;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  pointer-events: none;
}
.toast {
  display: flex;
  align-items: center;
  gap: 9px;
  max-width: 360px;
  padding: 10px 14px 10px 11px;
  border-radius: var(--r-md);
  background: rgba(23, 24, 26, 0.95);
  color: #f2f5fa;
  font-size: var(--fs-sm);
  letter-spacing: 0.01em;
  box-shadow: 0 10px 28px rgba(16, 24, 40, 0.22);
  backdrop-filter: blur(6px);
}
.mark {
  width: 20px;
  height: 20px;
  display: grid;
  place-items: center;
  border-radius: var(--r-xs);
  background: rgba(255, 255, 255, 0.14);
  color: #cfe0ff;
  flex: none;
}
.toast[data-tone="ok"] .mark {
  background: rgba(52, 192, 138, 0.24);
  color: #7ef0bd;
}
.toast[data-tone="bad"] .mark {
  background: rgba(235, 128, 128, 0.24);
  color: #ffb3b0;
}
.text {
  line-height: 1.4;
}
.toast-enter-active,
.toast-leave-active {
  transition: opacity 0.2s ease, transform 0.2s ease;
}
.toast-enter-from,
.toast-leave-to {
  opacity: 0;
  transform: translateY(8px);
}
.toast-move {
  transition: transform 0.2s ease;
}
</style>
