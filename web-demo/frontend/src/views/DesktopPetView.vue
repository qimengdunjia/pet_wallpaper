<!-- 文件用途：预览内置桌宠，并从既有壁纸宠物档案直接生成桌宠。 -->
<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { createIdempotencyKey, recognizeDesktopPet } from "@/lib/api";
import {
  desktopPetState, desktopPresets, desktopSpeciesLabels, hideDesktopPet, isDesktopPetGenerating,
  loadDesktopPets, placeDesktopPet, submitDesktopPet,
} from "@/stores/desktopPetStore";
import { getAllPets } from "@/stores/petStore";
import { playerState } from "@/stores/playerStore";
import { setRoute, showToast, systemState } from "@/stores/systemStore";
import type { DesktopPet, DesktopPetSpecies } from "@/types";

const page = ref<"preset" | "custom" | "create">(
  desktopPetState.petId && !desktopPetState.petId.startsWith("preset-") ? "custom" : "preset",
);
const selectedId = ref(desktopPetState.petId ?? desktopPresets[0].id);
const profiles = computed(() => getAllPets().filter((pet) => Boolean(pet.active_version_id)));
const profileId = ref(profiles.value.find((pet) => pet.id === playerState.currentPetId)?.id ?? profiles.value[0]?.id ?? "");
const profile = computed(() => profiles.value.find((pet) => pet.id === profileId.value));
const photo = ref<File | null>(null);
const photoUrl = ref("");
const photoPreview = computed(() => photoUrl.value || profile.value?.original_photo_url || "");
const detected = ref<{ species: DesktopPetSpecies; matches_profile: boolean } | null>(null);
const autoPlace = ref(true);
const pending = ref<"recognize" | "submit" | "place" | null>(null);
const error = ref("");
const pets = computed(() => page.value === "preset" ? desktopPresets : profiles.value.filter(
  (pet) => desktopPetState.jobs.some((job) => job.pet_id === pet.id),
));
const selected = computed(() => pets.value.find((pet) => pet.id === selectedId.value) ?? pets.value[0]);
const assets = computed(() => new Map(desktopPetState.pets.map((pet) => [pet.id, pet])));
const selectedAsset = computed(() => assets.value.get(selected.value?.id ?? ""));
const job = computed(() => desktopPetState.jobs.find((item) =>
  item.pet_id === (page.value === "create" ? profileId.value : selected.value?.id),
));
const generating = computed(() => isDesktopPetGenerating(job.value));
let requestKey: { petId: string; key: string } | undefined;
const submitted = ref<{ id: string; petId: string; autoPlace: boolean; page: typeof page.value }>();

watch(profileId, () => {
  setPhoto(null);
});
void loadDesktopPets().catch((err: Error) => { error.value = err.message; });
onBeforeUnmount(() => {
  if (photoUrl.value) URL.revokeObjectURL(photoUrl.value);
});

function openPage(nextPage: typeof page.value) {
  page.value = nextPage;
  error.value = "";
  if (nextPage === "custom") {
    void loadDesktopPets().catch((err: Error) => { error.value = err.message; });
  }
}

function setPhoto(file: File | null) {
  if (photoUrl.value) URL.revokeObjectURL(photoUrl.value);
  photo.value = file;
  photoUrl.value = file ? URL.createObjectURL(file) : "";
  detected.value = null;
  requestKey = undefined;
  error.value = "";
}

function onChoosePhoto(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (file) setPhoto(file);
  input.value = "";
}

function leave() {
  setRoute(desktopPetState.returnRoute);
}

async function recognize() {
  if (!profile.value || pending.value) return;
  pending.value = "recognize";
  error.value = "";
  detected.value = null;
  try {
    detected.value = await recognizeDesktopPet(profile.value.id, photo.value);
  } catch (err) {
    error.value = err instanceof Error ? err.message : "照片识别失败，请换一张照片";
  } finally {
    pending.value = null;
  }
}

async function generate(id: string, source: File | null = null) {
  if (pending.value || generating.value) return;
  const revision = systemState.routeRevision;
  const generatingPage = page.value;
  pending.value = "submit";
  error.value = "";
  if (requestKey?.petId !== id) requestKey = { petId: id, key: createIdempotencyKey("desktop") };
  try {
    const task = await submitDesktopPet(id, source, requestKey.key);
    requestKey = undefined;
    if (revision === systemState.routeRevision) {
      submitted.value = { id: task.id, petId: id, autoPlace: generatingPage === "create" && autoPlace.value, page: generatingPage };
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : "桌宠生成失败，请重试";
  } finally {
    pending.value = null;
  }
}

watch([() => desktopPetState.jobs, submitted], ([jobs, submission]) => {
  const task = jobs.find(({ id }) => id === submission?.id);
  if (!task || (task.status !== "ready" && task.status !== "failed") || !submission) return;
  submitted.value = undefined;
  const pet = assets.value.get(submission.petId);
  if (task.status !== "ready" || !pet || page.value !== submission.page) return;
  const visibleId = page.value === "create" ? profileId.value : selected.value?.id;
  if (visibleId !== pet.id) return;
  selectedId.value = pet.id;
  if (page.value === "create") page.value = "custom";
  if (submission.autoPlace && systemState.drivingMode === "parked") {
    void place(pet);
  } else {
    showToast(`${pet.name}的桌宠已生成`, "success");
  }
});

function editProfile(id: string) {
  profileId.value = id;
  openPage("create");
}

async function place(pet: DesktopPet) {
  pending.value = "place";
  error.value = "";
  try {
    await placeDesktopPet(pet);
    leave();
  } catch {
    error.value = "桌宠素材加载失败，请重试";
  } finally {
    pending.value = null;
  }
}
</script>

<template>
  <section class="desk-screen mastergo-cloud-sky" data-testid="desktop-pet-view">
    <div class="desk-frame">
      <header class="desk-header">
        <button type="button" class="desk-back" aria-label="返回桌面" :disabled="pending === 'place'" @click="leave">‹</button>
        <h1>桌宠</h1>
        <nav class="desk-tabs" aria-label="桌宠类型">
          <button :class="{ selected: page === 'preset' }" :disabled="!!pending" @click="openPage('preset')">预设</button>
          <button :class="{ selected: page !== 'preset' }" :disabled="!!pending" @click="openPage('custom')">我的桌宠</button>
        </nav>
      </header>

      <div class="desk-body">
        <aside class="desk-collection">
          <button v-if="page !== 'preset'" class="desk-create" :disabled="!!pending" @click="openPage('create')">
            <span aria-hidden="true">＋</span> 新建桌宠
          </button>
          <button
            v-for="pet in pets"
            :key="pet.id"
            class="desk-item"
            :class="{ selected: page !== 'create' && pet.id === selected?.id }"
            :aria-pressed="page !== 'create' && pet.id === selected?.id"
            :disabled="!!pending"
            @click="selectedId = pet.id; error = ''; if (page === 'create') page = 'custom'"
          >
            <span v-if="assets.has(pet.id)" class="desk-item-art"><img :src="assets.get(pet.id)?.image_url" alt="" /></span>
            <span class="desk-item-name">{{ pet.name }}</span>
            <span v-if="pet.id === desktopPetState.petId" class="desk-playing">陪伴中</span>
          </button>
        </aside>

        <form v-if="page === 'create'" class="desk-panel desk-form" @submit.prevent="detected?.matches_profile && profile ? generate(profile.id, photo) : recognize()">
          <h2>生成桌宠</h2>
          <template v-if="profiles.length">
            <label class="desk-field">
              宠物档案
              <select v-model="profileId" :disabled="!!pending">
                <option v-for="pet in profiles" :key="pet.id" :value="pet.id">{{ pet.name }} · {{ desktopSpeciesLabels[pet.species] }}</option>
              </select>
            </label>
            <div class="desk-photo">
              <img v-if="photoPreview" :src="photoPreview" alt="用于生成的宠物照片" />
              <div>
                <strong>{{ photo ? "已选择照片" : "壁纸档案原照" }}</strong>
                <input id="desktop-pet-photo" class="desk-file" type="file" accept="image/jpeg,image/png" :disabled="!!pending || generating" @change="onChoosePhoto" />
                <label class="desk-upload" for="desktop-pet-photo" :class="{ disabled: !!pending || generating }">上传照片</label>
              </div>
            </div>
            <p v-if="detected" class="desk-detection" :class="{ invalid: !detected.matches_profile }" role="status">
              识别结果：{{ desktopSpeciesLabels[detected.species] }}<span v-if="!detected.matches_profile">，与档案不一致</span>
            </p>
            <p v-if="generating && job" class="desk-detection" role="status">正在生成素材 {{ job.completed_steps }}/{{ job.total_steps }}</p>
            <p v-if="error || job?.error_message" class="desk-error" role="alert">{{ error || job?.error_message }}</p>
            <div class="desk-form-actions">
              <label class="desk-checkbox"><input v-model="autoPlace" type="checkbox" :disabled="!!pending || generating" /> 生成后放置桌面</label>
              <button
                class="btn btn-black desk-primary"
                type="submit"
                :disabled="!!pending || generating || !photoPreview || detected?.matches_profile === false"
              >
                {{ pending === "recognize" ? "正在识别…" : pending === "submit" ? "正在提交…" : detected ? "生成桌宠" : "识别照片" }}
              </button>
            </div>
          </template>
          <p v-else class="desk-empty">先创建猫或狗的车机壁纸档案。</p>
        </form>

        <div v-else-if="selected" class="desk-panel desk-preview" :data-species="selected.species">
          <div class="desk-art">
            <img v-if="selectedAsset" :key="selectedAsset.image_url" :src="selectedAsset.image_url" :alt="selected.name" />
          </div>
          <div class="desk-preview-footer">
            <div>
              <h2>{{ selected.name }}</h2>
              <p v-if="generating && job" class="desk-detection" role="status">正在生成素材 {{ job.completed_steps }}/{{ job.total_steps }}</p>
              <p v-if="error || job?.error_message" class="desk-error" role="alert">{{ error || job?.error_message }}</p>
            </div>
            <button v-if="selectedAsset && selected.id === desktopPetState.petId" class="btn btn-ghost desk-primary" @click="hideDesktopPet">收起桌宠</button>
            <button v-else-if="selectedAsset" class="btn btn-black desk-primary" :disabled="!!pending" @click="place(selectedAsset)">放置桌面</button>
            <button v-else-if="page === 'preset'" class="btn btn-black desk-primary" :disabled="!!pending || generating" @click="generate(selected.id)">
              {{ generating ? "正在生成…" : "生成桌宠" }}
            </button>
            <button v-else-if="!generating" class="btn btn-black desk-primary" @click="editProfile(selected.id)">重新生成</button>
          </div>
        </div>

        <div v-else class="desk-panel desk-empty" role="status">
          {{ error || "还没有生成桌宠" }}
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.desk-screen {
  flex: 1;
  display: grid;
  place-items: center;
  min-height: 0;
  padding: max(45px, 6vh) 24px max(50px, 7vh);
  background: var(--bg-sky);
  overflow: hidden;
}

.desk-frame {
  z-index: 1;
  display: flex;
  flex-direction: column;
  width: min(100%, 1010px);
  height: min(100%, 590px);
  min-height: 0;
  padding: clamp(14px, 2.8vw, 32px);
  border: 1px solid #fffc;
  border-radius: 30px;
  background: linear-gradient(145deg, #fafcffea, #eff4fff2);
  box-shadow: 0 25px 80px #375a9238;
}

.desk-header { display: flex; align-items: center; gap: 15px; margin-bottom: 18px; }
.desk-header h1 { margin: 0; font-size: clamp(24px, 3.2vw, 36px); letter-spacing: -0.02em; }
.desk-back { width: 40px; height: 40px; border-radius: 14px; background: #fff; font-size: 30px; line-height: 1; }
.desk-tabs { margin-left: auto; display: flex; gap: 3px; padding: 4px; background: #e6edf9; border-radius: 14px; }
.desk-tabs button { padding: 7px clamp(10px, 2vw, 24px); border-radius: 10px; white-space: nowrap; font-weight: 650; }
.desk-tabs .selected { background: #fff; box-shadow: 0 2px 8px #26375415; }

.desk-body {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(130px, 0.92fr) minmax(0, 1.8fr);
  gap: clamp(10px, 2vw, 21px);
}

.desk-collection { min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 8px; }
.desk-item, .desk-create {
  display: flex;
  align-items: center;
  flex: 0 0 auto;
  gap: 9px;
  width: 100%;
  padding: 8px 11px;
  border: 1px solid #fff9;
  border-radius: 15px;
  color: #182237;
  background: #ffffff83;
  text-align: left;
}
.desk-item.selected { background: #fff; border-color: #b6c7ed; box-shadow: inset 3px 0 #5067ca; }
.desk-create { min-height: 48px; font-weight: 700; color: #3552a3; }
.desk-item-art { display: grid; place-items: center; width: 47px; height: 46px; padding: 3px; border-radius: 11px; background: #e9eefb; }
.desk-item-art img { width: 100%; height: 40px; object-fit: contain; }
.desk-item-name { font-weight: 700; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.desk-playing { margin-left: auto; color: #267757; font-size: 12px; white-space: nowrap; }
.desk-panel { min-width: 0; min-height: 0; border: 1px solid #fff; border-radius: 20px; background: #ffffffbb; overflow: auto; }
.desk-preview { display: flex; flex-direction: column; overflow: hidden; }
.desk-art {
  position: relative;
  flex: 1;
  min-height: 0;
  display: grid;
  place-items: center;
  padding: 12px;
  background: radial-gradient(ellipse at 55% 50%, #fff9, transparent 62%), linear-gradient(150deg, #ebeaff, #dbeafc);
}
.desk-preview[data-species="dog"] .desk-art { background: radial-gradient(ellipse at 55% 50%, #fff9, transparent 62%), linear-gradient(150deg, #fff0ce, #e3eafc); }
.desk-preview[data-species="bird"] .desk-art { background: radial-gradient(ellipse at 55% 50%, #fff9, transparent 62%), linear-gradient(150deg, #e9f4d6, #dceeea); }
.desk-art img { position: absolute; inset: 5% 10% 10%; width: 80%; height: 85%; object-fit: contain; filter: drop-shadow(0 12px 10px #23395936); }
.desk-preview-footer { min-width: 0; padding: 13px clamp(10px, 2vw, 24px); display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.desk-panel h2 { margin: 0; color: #161f35; font-size: clamp(18px, 2.4vw, 27px); }
.desk-primary { flex-shrink: 0; min-height: 42px; padding: 0 19px; white-space: nowrap; }
.desk-empty { display: grid; place-items: center; color: #526482; padding: 14px; }
.desk-form { display: flex; flex-direction: column; gap: 9px; padding: clamp(13px, 2vw, 23px); }
.desk-field { display: grid; gap: 5px; font-size: 14px; font-weight: 650; }
.desk-field select { width: 100%; min-height: 35px; padding: 5px 10px; border: 1px solid #d9e3f1; border-radius: 9px; background: #f1f5fc; }
.desk-photo { display: flex; align-items: center; gap: 14px; min-height: 59px; }
.desk-photo img { width: clamp(70px, 22vh, 190px); max-width: 53%; aspect-ratio: 1.45; object-fit: cover; border-radius: 9px; }
.desk-photo strong { display: block; font-size: 14px; }
.desk-file { position: absolute; width: 1px; height: 1px; opacity: 0; }
.desk-upload { display: inline-flex; align-items: center; min-height: 30px; color: #3e59af; cursor: pointer; font-size: 14px; font-weight: 650; }
.desk-upload.disabled { pointer-events: none; opacity: 0.5; }
.desk-file:focus-visible + .desk-upload { outline: 2px solid #5067ca; outline-offset: 2px; }
.desk-detection, .desk-error { margin: 0; font-size: 14px; color: #277352; }
.desk-detection.invalid, .desk-error { color: #a82a32; }
.desk-form-actions { margin-top: auto; display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.desk-checkbox { display: flex; align-items: center; gap: 5px; font-size: 13px; }
.desk-checkbox input { accent-color: #425abc; }

@media (max-width: 580px) {
  .desk-screen { padding-inline: 10px; }
  .desk-frame { border-radius: 19px; padding: 11px; }
  .desk-body { grid-template-columns: minmax(108px, 0.75fr) minmax(0, 1.4fr); }
  .desk-item { flex-wrap: wrap; gap: 4px; }
  .desk-item-art { width: 33px; height: 33px; }
  .desk-item-art img { height: 28px; }
  .desk-playing { margin-left: 0; }
  .desk-preview-footer, .desk-form-actions { flex-wrap: wrap; }
}
</style>
