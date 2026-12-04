<!-- 文件用途：为生成调试台的提示词或参数提供独立的保存和命名项选择入口。 -->
<script setup lang="ts">
import { nextTick, ref } from "vue";

const props = defineProps<{
  label: string;
  names: string[];
  activeNote?: string; // 当前场景使用其他供应商时，说明默认值的生效条件。
  debugOnly?: boolean; // 调试默认值使用独立的按钮文案。
  customized?: boolean; // 当前是否已保存过覆盖代码内置默认的自定义值。
  busy: boolean;
  save: (name?: string) => Promise<boolean>;
  reset?: () => Promise<boolean>;
}>();
const emit = defineEmits<{
  choose: [name: string];
}>();

const selectedName = ref("");
const name = ref("");
const naming = ref(false);
const input = ref<HTMLInputElement>();

/** 打开当前区域的名称输入框，并默认填入已选名称。 */
async function openName() {
  name.value = selectedName.value;
  naming.value = true;
  await nextTick();
  input.value?.focus();
}

/** 保存当前区域的内容到输入的名称，成功后选中该名称。 */
async function saveNamed() {
  if (props.busy || !name.value.trim()) return;
  const title = name.value.trim();
  if (await props.save(title)) {
    selectedName.value = title;
    naming.value = false;
  }
}

/** 将当前区域的内容设为对应生成用途的默认值，成功后选中生效项。 */
async function saveActive() {
  if (await props.save()) selectedName.value = "";
}

/** 清除当前区域的自定义默认覆盖，恢复代码内置默认值。 */
async function resetActive() {
  if (!props.reset || props.busy) return;
  if (await props.reset()) {
    selectedName.value = "";
    naming.value = false;
  }
}
</script>

<template>
  <div class="option-actions">
    <select
      v-if="names.length"
      v-model="selectedName"
      :aria-label="`已保存的${label}`"
      :disabled="busy"
      @change="emit('choose', selectedName)"
    >
      <option value="">{{ debugOnly ? "默认" : "生效" }}{{ label }}</option>
      <option v-for="item in names" :key="item" :value="item">{{ item }}</option>
    </select>
    <button type="button" :disabled="busy" @click="saveActive">
      保存为{{ debugOnly ? "默认" : "生效" }}{{ label }}
    </button>
    <button
      v-if="customized && reset"
      type="button"
      class="reset-btn"
      :disabled="busy"
      @click="resetActive"
    >
      恢复默认{{ label }}
    </button>
    <span v-if="customized" class="custom-badge">已自定义</span>
    <button v-if="!naming" type="button" :disabled="busy" @click="openName">
      另存{{ label }}
    </button>
    <template v-else>
      <input
        ref="input"
        v-model="name"
        :aria-label="`${label}名称`"
        maxlength="80"
        :disabled="busy"
        @keydown.enter.prevent="saveNamed"
        @keydown.esc.stop="naming = false"
      />
      <button type="button" :disabled="busy || !name.trim()" @click="saveNamed">保存</button>
      <button type="button" :disabled="busy" @click="naming = false">取消</button>
    </template>
    <span v-if="activeNote" class="active-note">{{ activeNote }}</span>
  </div>
</template>

<style scoped>
.option-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
}
.option-actions button,
.option-actions select,
.option-actions input {
  max-width: 100%;
  min-height: 34px;
  padding: 6px 10px;
  border: 1px solid var(--line, #dce6f4);
  border-radius: 10px;
  background: var(--surface-input, #f6f9ff);
  color: var(--text-primary, #1d304b);
  font: inherit;
  font-size: 13px;
}
.option-actions button {
  cursor: pointer;
}
.option-actions button:hover:not(:disabled) {
  background: #eaf2ff;
}
.option-actions :disabled {
  cursor: default;
  opacity: 0.55;
}
.reset-btn {
  border-color: #f0c9c9;
  background: #fff6f6;
  color: #a63434;
}
.reset-btn:hover:not(:disabled) {
  background: #fdeaea;
}
.custom-badge {
  padding: 2px 8px;
  border-radius: 999px;
  background: #fff4db;
  color: #8a5a00;
  font-size: 12px;
  font-weight: 500;
}
.active-note {
  color: var(--text-secondary);
  font-size: 12px;
}
</style>
