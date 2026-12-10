<script setup>
const filename = defineModel("filename", { type: String, default: "" });
const checksum = defineModel("checksum", { type: String, default: "" });
const referer = defineModel("referer", { type: String, default: "" });
const cookie = defineModel("cookie", { type: String, default: "" });
</script>

<template>
  <div class="advanced">
    <label class="field-row">
      <span>另存为</span>
      <input v-model="filename" class="line" placeholder="留空则使用服务器文件名" />
    </label>
    <label class="field-row">
      <span>SHA-256</span>
      <input v-model="checksum" class="line" placeholder="可选，下载完成后自动校验" />
    </label>
    <label class="field-row">
      <span>Referer</span>
      <input v-model="referer" class="line" placeholder="部分站点需要来源页" />
    </label>
    <label class="field-row">
      <span>Cookie</span>
      <input v-model="cookie" class="line" placeholder="仅用于你自己有权限访问的资源" />
    </label>
  </div>
</template>

<style scoped>
.advanced {
  display: grid;
  gap: 8px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--line);
}
.field-row {
  display: grid;
  grid-template-columns: 68px 1fr;
  align-items: center;
  gap: 10px;
  font-size: var(--fs-sm);
  color: var(--text-3);
}
.line {
  height: 30px;
  padding: 0 10px;
  border: 1px solid var(--line-strong);
  border-radius: var(--r-sm);
  background: var(--panel);
  font: inherit;
  font-size: var(--fs-sm);
  color: var(--text);
}
.line:focus {
  outline: none;
  border-color: var(--accent);
  box-shadow: 0 0 0 3px rgba(47, 107, 246, 0.1);
}
</style>
