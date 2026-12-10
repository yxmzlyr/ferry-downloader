<script setup>
import { computed } from "vue";
import AppIcon from "../AppIcon.vue";

const props = defineProps({
  modelValue: { type: Number, default: 0 },
  min: { type: Number, default: 1 },
  max: { type: Number, default: 32 },
  step: { type: Number, default: 1 },
  suffix: { type: String, default: "" },
});
const emit = defineEmits(["update:modelValue"]);

const value = computed(() => Number(props.modelValue) || 0);
const canDown = computed(() => value.value > props.min);
const canUp = computed(() => value.value < props.max);

function commit(next) {
  const clamped = Math.min(props.max, Math.max(props.min, Math.round(next)));
  if (clamped !== value.value) emit("update:modelValue", clamped);
}
</script>

<template>
  <div class="stepper">
    <button class="knob" type="button" :disabled="!canDown" @click="commit(value - step)">
      <span class="dash" />
    </button>
    <div class="value">
      <input
        class="input"
        type="text"
        inputmode="numeric"
        :value="value"
        @change="commit(Number(($event.target).value) || min)"
      />
      <span v-if="suffix" class="suffix">{{ suffix }}</span>
    </div>
    <button class="knob" type="button" :disabled="!canUp" @click="commit(value + step)">
      <AppIcon name="plus" :size="14" />
    </button>
  </div>
</template>

<style scoped>
.stepper {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  height: 32px;
  padding: 0 4px;
  border: 1px solid var(--line-strong);
  border-radius: var(--r-sm);
  background: var(--panel);
  transition: border-color 0.18s ease;
}
.stepper:hover {
  border-color: var(--accent);
}
.knob {
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: var(--r-xs);
  background: transparent;
  color: var(--text-2);
  cursor: pointer;
  transition: background 0.16s ease, color 0.16s ease;
}
.knob:hover:not(:disabled) {
  background: var(--panel-2);
  color: var(--text);
}
.knob:disabled {
  opacity: 0.35;
  cursor: default;
}
.dash {
  width: 10px;
  height: 1.6px;
  border-radius: var(--r-sm);
  background: currentColor;
}
.value {
  display: flex;
  align-items: baseline;
  gap: 2px;
  min-width: 34px;
  justify-content: center;
}
.input {
  width: 28px;
  border: 0;
  background: transparent;
  text-align: center;
  font: inherit;
  font-size: var(--fs-md);
  color: var(--text);
  padding: 0;
}
.input:focus {
  outline: none;
}
.suffix {
  font-size: var(--fs-xs);
  color: var(--text-3);
}
</style>
