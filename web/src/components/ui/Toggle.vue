<script setup>
defineProps({ modelValue: { type: Boolean, default: false } });
const emit = defineEmits(["update:modelValue"]);
</script>

<template>
  <button
    class="toggle"
    type="button"
    role="switch"
    :aria-checked="modelValue"
    :class="{ on: modelValue }"
    @click="emit('update:modelValue', !modelValue)"
  >
    <span class="thumb" />
  </button>
</template>

<style scoped>
.toggle {
  width: 38px;
  height: 20px;
  padding: 2px;
  border: 0;
  border-radius: 999px;
  background: var(--line-strong);
  cursor: pointer;
  transition: background 0.2s ease;
}
.toggle.on {
  background: var(--accent);
}
.thumb {
  display: block;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: #ffffff;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.25);
  transition: transform 0.2s cubic-bezier(0.32, 0.72, 0.24, 1);
}
.toggle.on .thumb {
  transform: translateX(18px);
}
</style>
