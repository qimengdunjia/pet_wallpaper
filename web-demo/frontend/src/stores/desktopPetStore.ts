// 文件用途：管理桌宠素材、桌面放置位置和网页音乐演示状态。
import { computed, reactive } from "vue";
import { fetchDesktopPets, generateDesktopPet } from "@/lib/api";
import type { DesktopPet, DesktopPetJob } from "@/types";
import { findPetById } from "./petStore";

export const desktopPresets: Pick<DesktopPet, "id" | "name" | "species">[] = [
  { id: "preset-cat", name: "猫咪", species: "cat" },
  { id: "preset-dog", name: "狗狗", species: "dog" },
  { id: "preset-bird", name: "鹦鹉", species: "bird" },
];

export const desktopSpeciesLabels = { cat: "猫咪", dog: "狗狗", bird: "鸟" };
const initialPosition = { x: 0.88, y: 0.84 };
const storageKey = `pet-desktop:${new URLSearchParams(window.location.search).get("session")
  ?.replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 64) || "default"}`;

function readPlacement(): { petId: string | null; x: number; y: number } {
  const fallback = { petId: null, ...initialPosition };
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) || "null");
    if (!saved || (typeof saved.petId !== "string" && saved.petId !== null) ||
        !Number.isFinite(saved.x) || !Number.isFinite(saved.y)) return fallback;
    return { petId: saved.petId, x: clampPosition(saved.x), y: clampPosition(saved.y) };
  } catch {
    return fallback;
  }
}

export const desktopPetState = reactive({
  ...readPlacement(),
  pets: [] as DesktopPet[],
  jobs: [] as DesktopPetJob[],
  musicPlaying: false,
  returnRoute: "wallpaper" as "wallpaper" | "home" | "welcome",
});

export const activeDesktopPet = computed(() => {
  const pet = desktopPetState.pets.find((item) => item.id === desktopPetState.petId);
  if (pet?.id.startsWith("preset-")) return pet;
  const profile = findPetById(pet?.id);
  return pet && profile ? { ...pet, name: profile.name } : undefined;
});

let pollTimer: number | undefined;
let loading: ReturnType<typeof fetchDesktopPets> | undefined;

/** 判断桌宠模型任务是否仍在等待或生成。 */
export function isDesktopPetGenerating(job: DesktopPetJob | undefined): boolean {
  return job?.status === "queued" || job?.status === "running";
}

function schedulePoll() {
  stopDesktopPetPolling();
  if (desktopPetState.jobs.some(isDesktopPetGenerating)) {
    pollTimer = window.setTimeout(() => void loadDesktopPets().catch(() => {}), 1500);
  }
}

/** 将位置限定为可用区域内的相对坐标，避免拖动或窗口变化时越界。 */
export function clampPosition(value: number): number {
  return Math.max(0, Math.min(1, value));
}

/** 载入桌宠素材和进度，存在进行中的任务时继续轮询。 */
export async function loadDesktopPets() {
  if (loading) return;
  loading = fetchDesktopPets();
  try {
    const { pets, jobs } = await loading;
    desktopPetState.pets = pets;
    desktopPetState.jobs = jobs;
  } finally {
    loading = undefined;
    schedulePoll();
  }
}

/** 提交桌宠生成并跟踪任务，保留该档案上一套已发布素材。 */
export async function submitDesktopPet(id: string, photo: File | null, requestKey: string) {
  const job = await generateDesktopPet(id, photo, requestKey);
  await loading?.catch(() => {});
  desktopPetState.jobs = [...desktopPetState.jobs.filter((item) => item.pet_id !== id), job];
  schedulePoll();
  return job;
}

/** 清除当前页面的轮询计时器，服务器任务可独立继续。 */
export function stopDesktopPetPolling() {
  window.clearTimeout(pollTimer);
  pollTimer = undefined;
}

/** 保存当前桌宠和相对位置，供刷新后恢复。 */
export function persistDesktopPlacement() {
  const { petId, x, y } = desktopPetState;
  try {
    localStorage.setItem(storageKey, JSON.stringify({ petId, x, y }));
  } catch {
    // 浏览器可能禁用存储，本次会话仍可展示。
  }
}

/** 确认目标素材可以加载后将其放到桌面。 */
export async function placeDesktopPet(pet: DesktopPet) {
  const preview = new Image();
  preview.src = pet.image_url;
  await preview.decode();
  desktopPetState.petId = pet.id;
  persistDesktopPlacement();
}

/** 收起当前桌宠，保留已生成素材和桌面位置。 */
export function hideDesktopPet() {
  desktopPetState.petId = null;
  persistDesktopPlacement();
}
