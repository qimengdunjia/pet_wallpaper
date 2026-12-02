// 文件用途：管理桌宠素材、桌面放置位置和网页音乐演示状态。
import { computed, reactive } from "vue";
import { fetchDesktopPets } from "@/lib/api";
import type { DesktopPet } from "@/types";
import { findPetById } from "./petStore";

export const desktopPresets: DesktopPet[] = [
  { id: "preset-cat", name: "猫咪", species: "cat", image_url: "/api/assets/desktop-pets/cat" },
  { id: "preset-dog", name: "狗狗", species: "dog", image_url: "/api/assets/desktop-pets/dog" },
  { id: "preset-bird", name: "鹦鹉", species: "bird", image_url: "/api/assets/desktop-pets/bird" },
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
  customPets: [] as DesktopPet[],
  musicPlaying: false,
  returnRoute: "wallpaper" as "wallpaper" | "home" | "welcome",
});

export const activeDesktopPet = computed(() => {
  const preset = desktopPresets.find((pet) => pet.id === desktopPetState.petId);
  if (preset) return preset;
  const custom = desktopPetState.customPets.find((pet) => pet.id === desktopPetState.petId);
  const profile = findPetById(custom?.id);
  return custom && profile ? { ...custom, name: profile.name } : undefined;
});

/** 将位置限定为可用区域内的相对坐标，避免拖动或窗口变化时越界。 */
export function clampPosition(value: number): number {
  return Math.max(0, Math.min(1, value));
}

/** 从后台载入生成过的桌宠，并补全刷新前选中的桌宠。 */
export async function loadDesktopPets() {
  desktopPetState.customPets = await fetchDesktopPets();
}

/** 将生成结果加入自定义桌宠列表，更新同一档案的旧素材。 */
export function saveDesktopPet(pet: DesktopPet) {
  desktopPetState.customPets = [...desktopPetState.customPets.filter((current) => current.id !== pet.id), pet];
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
