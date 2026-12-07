<!-- 文件用途：切换壁纸与桌宠的实际供应商，并调试图片、视频参数与结果。 -->
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";
import backIcon from "@/assets/mastergo/back-chevron.svg";
import GenerationOptionSave from "@/components/GenerationOptionSave.vue";
import {
  ApiError,
  buildDebugMediaUrl,
  cancelDebugRun,
  deleteDebugRun,
  fetchDebugMeta,
  fetchGenerationOptions,
  formatDebugPrompt,
  fetchDebugRun,
  fetchDebugRuns,
  inspectDebugComfyUI,
  resetGenerationOption,
  saveGenerationOption,
  setProductionProvider,
  submitDebugRun,
  unlockGenerationSettings,
} from "@/lib/api";
import { petState } from "@/stores/petStore";
import { setRoute, showToast, systemState } from "@/stores/systemStore";
import type {
  ComfyUIImageParams,
  ComfyUIInfoResponse,
  ComfyUIVideoParams,
  DecorationAccessory,
  DebugMediaOutput,
  DebugMediaType,
  DebugMeta,
  GenerationOptions,
  DebugProvider,
  DebugRun,
  DebugScene,
  DebugSpecies,
  KlingImageParams,
  KlingVideoParams,
} from "@/types";

interface ImageSelection {
  file: File | null;
  source: string | null;
  previewUrl: string;
  label: string;
}

const password = ref("");
const passwordInput = ref<HTMLInputElement>();
const unlocking = ref(false);
const authError = ref("");
const switchingProductionProvider = ref(false);
const productionProviderErrors = reactive<Record<DebugScene, string>>({ wallpaper: "", desktop: "" });

const meta = ref<DebugMeta | null>(null);
const comfyInfo = ref<ComfyUIInfoResponse | null>(null);
const probingComfy = ref(false);

const scene = ref<DebugScene>("wallpaper");
const provider = ref<DebugProvider>("comfyui");
const mediaType = ref<DebugMediaType>("image");

const imagePresetKind = ref<"portrait" | "idle">("idle");
const desktopImageSlots = [
  { id: "desktop-idle", label: "待机图 (1:1)" },
  { id: "desktop-drag-pose", label: "拖动姿势图 (1:1)" },
] as const;
type DesktopImagePreset = typeof desktopImageSlots[number]["id"];
const desktopImagePresets = reactive<Record<DebugProvider, DesktopImagePreset>>({
  comfyui: "desktop-idle",
  kling: "desktop-idle",
});
const desktopImagePreset = computed(() => desktopImagePresets[provider.value]);
const wallpaperVideoSlots = [
  { id: "idle-video", label: "待机" },
  { id: "left", label: "左侧" },
  { id: "center", label: "中央" },
  { id: "right", label: "右侧" },
  { id: "poke", label: "戳一戳" },
  { id: "belly-rub", label: "摸肚子" },
  { id: "lick-left-paw", label: "舔左前爪" },
  { id: "lick-right-paw", label: "舔右前爪" },
  { id: "yarn-ball", label: "扔毛线球" },
  { id: "cat-teaser", label: "逗猫" },
] as const;
type WallpaperVideoPreset = typeof wallpaperVideoSlots[number]["id"];
const videoPresetKind = ref<WallpaperVideoPreset>("idle-video");
const desktopVideoSlots = [
  { id: "desktop-idle-video", label: "待机动作" },
  { id: "desktop-music", label: "音乐播放" },
  { id: "desktop-click", label: "点击宠物" },
  { id: "desktop-drag", label: "拖动宠物" },
] as const;
type DesktopVideoPreset = typeof desktopVideoSlots[number]["id"];
const desktopVideoPresets = reactive<Record<DebugProvider, DesktopVideoPreset>>({
  comfyui: "desktop-music",
  kling: "desktop-music",
});
const desktopVideoPreset = computed(() => desktopVideoPresets[provider.value]);
const generationOptions = ref<GenerationOptions | null>(null);
const loadedPrompt = ref<{ prompt: string; source: string } | null>(null); // 保留格式转换前的提示词。
const loadingOptions = ref(false);
let optionsEpoch = 0; // 动物和用途切换后丢弃旧请求。
let promptFormatEpoch = 0;

function createImageSelection(): ImageSelection {
  return { file: null, source: null, previewUrl: "", label: "" };
}

function createSceneDraft(targetScene: DebugScene = "wallpaper") {
  const isDesk = targetScene === "desktop";
  const comfyImage: ComfyUIImageParams = {
    base_url: "http://127.0.0.1:18188",
    prompt: "",
    auto_prefix_prompt: true,
    width: isDesk ? 1024 : 2560,
    height: isDesk ? 1024 : 1440,
    seed: 49,
    steps: 6,
    cfg: 1,
    sampler_name: "euler",
    scheduler: "simple",
    denoise: 1,
    unet_name: "minimax_h3_image_pruned_int8_convrot.safetensors",
    weight_dtype: "default",
    clip_name: "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    clip_type: "minimax",
    clip_device: "default",
    vae_name: "minimax_h3_image_vae_fp16.safetensors",
    flatten_secondary_rgba: true,
  };

  const comfyVideo: ComfyUIVideoParams = {
    base_url: "http://127.0.0.1:18188",
    prompt: "",
    wrap_timeline: true,
    soundscape: "None.",
    non_diegetic_music: "None.",
    use_same_last_frame: true,
    sample_width: isDesk ? 384 : 1344,
    sample_height: isDesk ? 384 : 768,
    output_width: isDesk ? 384 : 1920,
    output_height: isDesk ? 384 : 1080,
    fps: 24,
    duration_seconds: 4,
    model_frames: null,
    seed: isDesk ? 49 : null,
    sampler_name: "lcm",
    sigmas: "1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0",
    upscale_method: "bicubic",
    crop: "center",
    resample_strategy: "uniform",
    unet_name: "minimax_h3_fl2va_pruned_fp8_scaled.safetensors",
    weight_dtype: "default",
    lora_name: "pika_h3_flex_fl2va_v1_bf16.safetensors",
    lora_strength: 1,
    clip_name: "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
    clip_type: "minimax",
    clip_device: "default",
    vae_name: "minimax_h3_video_vae_fp16.safetensors",
  };

  const klingImage: KlingImageParams = {
    prompt: "",
    auto_format_prompt: true,
    model_name: "kling-v3-omni",
    resolution: "2k",
    aspect_ratio: "16:9",
    n: 1,
    result_type: "single",
    flatten_secondary_rgba: true,
  };

  const klingVideo: KlingVideoParams = {
    prompt: "",
    auto_format_prompt: true,
    model: "kling-3.0",
    resolution: "1080p",
    duration: 4,
    last_frame_mode: "same",
    multi_shot: false,
  };

  return {
    comfyImage, comfyVideo, klingImage, klingVideo,
    imagePrimary: createImageSelection(),
    imageSecondary: createImageSelection(),
    videoPrimary: createImageSelection(),
    videoSecondary: createImageSelection(),
    advancedJson: { comfyImage: "", comfyVideo: "", klingImage: "", klingVideo: "" },
    presetLabels: {} as Partial<Record<`${DebugProvider}:${DebugMediaType}`, string>>,
    species: "cat" as DebugSpecies,
  };
}

// 两个场景共用表单结构和执行入口，各自保留参考图、提示词与参数草稿。
const sceneDrafts = reactive({ wallpaper: createSceneDraft("wallpaper"), desktop: createSceneDraft("desktop") });
const dragVideoPrimary = reactive(createImageSelection()); // 与音乐和点击用的待机图分开保存。
const draft = computed(() => sceneDrafts[scene.value]);
const comfyImage = computed(() => draft.value.comfyImage);
const comfyVideo = computed(() => draft.value.comfyVideo);
const klingImage = computed(() => draft.value.klingImage);
const klingVideo = computed(() => draft.value.klingVideo);
const imagePrimary = computed(() => draft.value.imagePrimary);
const imageSecondary = computed(() => draft.value.imageSecondary);
const videoPrimary = computed(() => draft.value.videoPrimary);
const videoSecondary = computed(() => draft.value.videoSecondary);
const advancedJson = computed(() => draft.value.advancedJson);
const presetSpecies = computed({
  get: () => draft.value.species,
  set: (species: DebugSpecies) => { draft.value.species = species; },
});
const advancedOpen = ref(false);

const primaryFileInput = ref<HTMLInputElement>();
const secondaryFileInput = ref<HTMLInputElement>();
const objectUrls = new Set<string>();

const runs = ref<DebugRun[]>([]);
const selectedRunId = ref<string | null>(null);
const filterProvider = ref<"all" | DebugProvider>("all");
const filterMedia = ref<"all" | DebugMediaType>("all");
const submitting = ref(false);
const savingOption = ref(false);
const saveErrors = reactive({ prompt: "", params: "" });
const submitError = ref("");
const payloadExpanded = ref(false);
const videoLoop = ref(true);

let pollTimer: number | null = null;
let polling = false;
let pollEpoch = 0; // 停止或重新启动轮询后，丢弃之前的在途响应。
let studioActive = true;

const isUnlocked = computed(() => Boolean(systemState.settingsToken && meta.value));
const isDesktop = computed(() => scene.value === "desktop");
const isMulti = computed(() => presetSpecies.value === "multi");
const desktopPreset = computed(() => mediaType.value === "image" ? desktopImagePreset.value : desktopVideoPreset.value);
const presetTarget = computed(() => ({
  provider: provider.value,
  media_type: mediaType.value,
  preset: isDesktop.value ? desktopPreset.value : mediaType.value === "image" ? imagePresetKind.value : videoPresetKind.value,
  species: presetSpecies.value,
}));
const optionsKey = computed(() => [provider.value, presetTarget.value.preset, presetSpecies.value].join(":"));
const optionsBusy = computed(() => loadingOptions.value || !generationOptions.value || savingOption.value || submitting.value);
let restoredTarget: typeof presetTarget.value | undefined;
let pendingVideoTailTarget: typeof presetTarget.value | undefined; // 切换媒体后，保留历史图作为尾帧的操作。
const productionProvider = computed(() => meta.value?.production_providers?.[scene.value]);
const providerName = computed(() => provider.value === "comfyui" ? "ComfyUI" : "可灵");
const activeOptionNote = computed(() => !isMulti.value && productionProvider.value && productionProvider.value !== provider.value
  ? `${isDesktop.value ? "桌宠" : "网页壁纸"}使用 ${providerName.value} 时生效`
  : "");
const isDragVideo = computed(() => isDesktop.value && desktopPreset.value === "desktop-drag");
const ACCESSORY_IDS = new Set<DecorationAccessory>(["bow-tie", "bandana", "glasses", "santa-hat"]);
const selectedAccessory = computed<DecorationAccessory>(() => {
  if (isDesktop.value || mediaType.value !== "image" || imagePresetKind.value !== "idle") return "none";
  const source = imageSecondary.value.source;
  if (!source?.startsWith("accessory:")) return "none";
  const id = source.slice("accessory:".length) as DecorationAccessory;
  return ACCESSORY_IDS.has(id) ? id : "none";
});
const klingTailMode = computed(() => isDragVideo.value ? "same" : klingVideo.value.last_frame_mode);
const activePresetLabel = computed(() => draft.value.presetLabels[`${provider.value}:${mediaType.value}`] || "");
const referenceSamples = computed(() => (meta.value?.samples ?? [])
  .filter((sample) => isDesktop.value || sample.id !== "sample:bird"));

const activePrimary = computed(() => {
  if (mediaType.value === "image") return imagePrimary.value;
  return isDragVideo.value ? dragVideoPrimary : videoPrimary.value;
});
const activeSecondary = computed(() => (mediaType.value === "image" ? imageSecondary.value : videoSecondary.value));

const activePrompt = computed({
  get(): string {
    if (provider.value === "comfyui") {
      return mediaType.value === "image" ? comfyImage.value.prompt : comfyVideo.value.prompt;
    }
    return mediaType.value === "image" ? klingImage.value.prompt : klingVideo.value.prompt;
  },
  set(val: string) {
    if (provider.value === "comfyui") {
      if (mediaType.value === "image") comfyImage.value.prompt = val;
      else comfyVideo.value.prompt = val;
    } else if (mediaType.value === "image") {
      klingImage.value.prompt = val;
    } else {
      klingVideo.value.prompt = val;
    }
  },
});

const promptGuide = computed(() => {
  if (provider.value !== "kling") return "";
  if (mediaType.value === "image") return klingImage.value.model_name === "kling-4.0" ? "" : " / 上限 2500";
  return klingVideo.value.model === "kling-4.0" ? "" : " / 建议 ≤ 2500";
});

const showSecondaryPicker = computed(() => {
  if (mediaType.value === "image") return true;
  if (isDragVideo.value) return false;
  if (provider.value === "comfyui") return !comfyVideo.value.use_same_last_frame;
  return klingVideo.value.last_frame_mode === "custom";
});

const computedAlignedFrames = computed(() => {
  const target = Math.max(5, Math.round(comfyVideo.value.duration_seconds * comfyVideo.value.fps));
  return target + ((5 - (target % 17)) % 17);
});

const mergedComfyOptions = computed(() => {
  const suggested = meta.value?.comfyui.suggested_models;
  const remote = comfyInfo.value?.models;
  const uniq = (a?: string[], b?: string[]) => [...new Set([...(a || []), ...(b || [])])];
  return {
    imageUnets: uniq(suggested?.image_unets, remote?.unets),
    videoUnets: uniq(suggested?.video_unets, remote?.unets),
    loras: uniq(suggested?.loras, remote?.loras),
    clips: uniq(suggested?.clips, remote?.clips),
    imageVaes: uniq(suggested?.image_vaes, remote?.vaes),
    videoVaes: uniq(suggested?.video_vaes, remote?.vaes),
    samplers: uniq(suggested?.samplers, remote?.samplers),
    schedulers: uniq(suggested?.schedulers, remote?.schedulers),
    weightDtypes: uniq(suggested?.weight_dtypes, remote?.weight_dtypes),
  };
});

const klingOptions = computed(() => {
  const s = meta.value?.kling.suggested_models;
  const uniq = (list: string[] | undefined, fallback: string[], current: string) => {
    const base = list?.length ? list : fallback;
    return current && !base.includes(current) ? [...base, current] : base;
  };
  return {
    imageModels: uniq(s?.image_models, ["kling-v3-omni", "kling-image-o1", "kling-4.0"], klingImage.value.model_name),
    imageResolutions: uniq(s?.image_resolutions, ["1k", "2k", "4k", "8k"], klingImage.value.resolution),
    aspectRatios: uniq(s?.aspect_ratios, ["16:9", "1:1", "9:16", "4:3", "3:4", "3:2", "2:3", "21:9", "auto"], klingImage.value.aspect_ratio),
    resultTypes: uniq(s?.result_types, ["single", "series"], klingImage.value.result_type),
    videoModels: uniq(s?.video_models, ["kling-3.0", "kling-4.0"], klingVideo.value.model),
    videoResolutions: uniq(s?.video_resolutions, ["720p", "1080p"], klingVideo.value.resolution),
  };
});

const petImageSources = computed(() => {
  const list: Array<{ id: string; label: string; url: string }> = [];
  for (const pet of petState.pets) {
    if (pet.is_default) continue;
    if (pet.original_photo_url) {
      list.push({ id: `pet-original:${pet.id}`, label: `${pet.name} · 原照`, url: pet.original_photo_url });
    }
    if (pet.active_assets?.idle_image?.url && pet.active_version_id) {
      list.push({
        id: `pet-idle:${pet.active_version_id}`,
        label: `${pet.name} · 待机图`,
        url: pet.active_assets.idle_image.url,
      });
    }
  }
  return list;
});

const filteredRuns = computed(() =>
  runs.value.filter((run) => {
    if ((run.scene ?? "wallpaper") !== scene.value) return false;
    if (filterProvider.value !== "all" && run.provider !== filterProvider.value) return false;
    if (filterMedia.value !== "all" && run.media_type !== filterMedia.value) return false;
    return true;
  }),
);

const selectedRun = computed(
  () => runs.value.find((item) => (item.scene ?? "wallpaper") === scene.value && item.id === selectedRunId.value)
    ?? filteredRuns.value[0] ?? null,
);

function switchScene(next: DebugScene) {
  if (next === scene.value) return;
  scene.value = next;
  submitError.value = "";
  payloadExpanded.value = false;
}

/** 将当前场景的实际生成切换到 next，成功后同步调试台和网页运行状态。 */
async function switchProductionProvider(next: DebugProvider) {
  const token = systemState.settingsToken;
  if (!token || switchingProductionProvider.value || productionProvider.value === next) return;
  const target = scene.value;
  switchingProductionProvider.value = true;
  productionProviderErrors[target] = "";
  try {
    const result = await setProductionProvider(token, target, next);
    if (systemState.config) {
      systemState.config.provider = result.production_providers.wallpaper;
      systemState.config.mock_controls_enabled = result.mock_controls_enabled;
    }
    if (meta.value && systemState.settingsToken === token) {
      meta.value.production_providers = result.production_providers;
    }
    const label = target === "wallpaper" ? "壁纸" : "桌宠";
    const actual = result.production_providers[target];
    showToast(`${label}生成已切换到 ${actual === "kling" ? "可灵" : "ComfyUI"}`, "success");
  } catch (err) {
    if (!handleAuthExpired(err)) {
      productionProviderErrors[target] = err instanceof Error ? err.message : "切换实际供应商失败";
    }
  } finally {
    switchingProductionProvider.value = false;
  }
}

function trackObjectUrl(url: string): string {
  objectUrls.add(url);
  return url;
}

function revokeAllObjectUrls() {
  for (const url of objectUrls) {
    URL.revokeObjectURL(url);
  }
  objectUrls.clear();
}

function setSelectionSource(target: ImageSelection, source: string | null, previewUrl: string, label: string) {
  target.file = null;
  target.source = source;
  target.previewUrl = previewUrl;
  target.label = label;
}

function setSelectionFile(target: ImageSelection, file: File) {
  const url = trackObjectUrl(URL.createObjectURL(file));
  target.file = file;
  target.source = null;
  target.previewUrl = url;
  target.label = file.name;
}

function clearSelection(target: ImageSelection) {
  target.file = null;
  target.source = null;
  target.previewUrl = "";
  target.label = "";
}

function mediaUrl(url: string): string {
  return buildDebugMediaUrl(url, systemState.settingsToken);
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatElapsed(ms: number | null): string {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1000) return `${ms} ms`;
  return `${(ms / 1000).toFixed(1)} s`;
}

function statusText(status: DebugRun["status"]): string {
  const map: Record<DebugRun["status"], string> = {
    queued: "排队中",
    running: "生成中",
    ready: "已完成",
    failed: "失败",
    cancelled: "已取消",
  };
  return map[status] || status;
}

function stageText(stage: string): string {
  const map: Record<string, string> = {
    queued: "排队中",
    preparing: "准备输入",
    uploading: "上传参考图",
    submitting: "提交任务",
    polling: "等待模型生成",
    downloading: "下载并校验结果",
    ready: "生成完成",
    failed: "执行失败",
    cancelled: "已取消",
  };
  return map[stage] || stage;
}

function handleAuthExpired(err: unknown): boolean {
  if (err instanceof ApiError && err.status === 401) {
    systemState.settingsToken = "";
    meta.value = null;
    stopPolling();
    authError.value = "解锁令牌已失效，请重新输入设置密码";
    return true;
  }
  return false;
}

function applyDefaultsFromMeta(data: DebugMeta) {
  const wall = sceneDrafts.wallpaper;
  const initialProvider = data.production_providers?.wallpaper;
  if (initialProvider === "comfyui" || initialProvider === "kling") provider.value = initialProvider;

  if (!wall.imagePrimary.source && !wall.imagePrimary.file && data.samples.length > 0) {
    const first = data.samples[0];
    setSelectionSource(wall.imagePrimary, first.id, first.url, first.label);
  }
  if (!wall.videoPrimary.source && !wall.videoPrimary.file) {
    const defaultIdle = data.samples.find((s) => s.id === "sample:default-idle") ?? data.samples[0];
    if (defaultIdle) {
      setSelectionSource(wall.videoPrimary, defaultIdle.id, defaultIdle.url, defaultIdle.label);
    }
  }
}

async function initializeStudio() {
  const token = systemState.settingsToken;
  if (!token) return;
  try {
    const [loadedMeta, loadedRuns] = await Promise.all([fetchDebugMeta(token), fetchDebugRuns(token)]);
    meta.value = loadedMeta;
    applyDefaultsFromMeta(loadedMeta);
    runs.value = loadedRuns;
    if (loadedRuns.length > 0 && !selectedRunId.value) {
      selectedRunId.value = loadedRuns[0].id;
    }
    ensurePolling();
    // 静默探测一次 ComfyUI，不阻塞界面。
    void probeComfy(true);
  } catch (err) {
    if (!handleAuthExpired(err)) {
      authError.value = err instanceof Error ? err.message : "加载调试配置失败";
    }
  }
}

async function unlock() {
  unlocking.value = true;
  authError.value = "";
  try {
    const result = await unlockGenerationSettings(password.value);
    systemState.settingsToken = result.token;
    await initializeStudio();
  } catch (err) {
    authError.value = err instanceof Error ? err.message : "密码验证失败";
  } finally {
    password.value = "";
    unlocking.value = false;
    await nextTick();
    passwordInput.value?.focus();
  }
}

async function probeComfy(silent = false) {
  if (!systemState.settingsToken || probingComfy.value) return;
  const endpoint = mediaType.value === "image" ? comfyImage.value.base_url : comfyVideo.value.base_url;
  probingComfy.value = true;
  try {
    comfyInfo.value = await inspectDebugComfyUI(systemState.settingsToken, endpoint);
    if (!silent) {
      if (comfyInfo.value.online) {
        showToast("ComfyUI 连接正常，已同步可用模型列表", "success");
      } else {
        showToast(comfyInfo.value.error || "ComfyUI 未连通", "warning");
      }
    }
  } catch (err) {
    if (!handleAuthExpired(err) && !silent) {
      showToast(err instanceof Error ? err.message : "探测 ComfyUI 失败", "error");
    }
  } finally {
    probingComfy.value = false;
  }
}

const parameterField = computed(() => {
  if (provider.value === "comfyui") return mediaType.value === "image" ? "comfyImage" : "comfyVideo";
  return mediaType.value === "image" ? "klingImage" : "klingVideo";
});

function displayParameters(values: Record<string, unknown>) {
  const field = parameterField.value;
  const { custom_workflow, extra_payload, extra_settings, ...params } = values;
  Object.assign(draft.value[field], params);
  const advanced = custom_workflow ?? extra_payload ?? extra_settings;
  advancedJson.value[field] = advanced ? JSON.stringify(advanced, null, 2) : "";
}

function displayPrompt(prompt: string, source = prompt) {
  promptFormatEpoch += 1;
  activePrompt.value = prompt;
  loadedPrompt.value = { prompt, source };
}

function selectSavedOption(kind: "prompt" | "params", name: string) {
  const options = generationOptions.value;
  if (!options) return;
  saveErrors[kind] = "";
  if (kind === "prompt") {
    const named = options.named.prompt[name];
    if (name && typeof named === "string") displayPrompt(named);
    else displayPrompt(options.prompt, options.source_prompt);
    void syncKlingPrompt();
  } else {
    displayParameters(name && Object.hasOwn(options.named.params, name) ? options.named.params[name] : options.params);
  }
}

async function loadGenerationOptions() {
  const token = systemState.settingsToken;
  const target = presetTarget.value;
  const accessory = selectedAccessory.value;
  const epoch = ++optionsEpoch;
  generationOptions.value = null;
  saveErrors.prompt = "";
  saveErrors.params = "";
  if (!token || !isUnlocked.value) {
    loadingOptions.value = false;
    return;
  }
  if (restoredTarget !== target) displayPrompt("");
  loadingOptions.value = true;
  submitError.value = "";
  try {
    const options = await fetchGenerationOptions(token, { ...target, accessory });
    if (!studioActive || epoch !== optionsEpoch || target !== presetTarget.value) return;
    generationOptions.value = options;
    if (restoredTarget === target) {
      restoredTarget = undefined;
      return;
    }
    displayParameters(options.params);
    displayPrompt(options.prompt, options.source_prompt);
    if (pendingVideoTailTarget === target) {
      pendingVideoTailTarget = undefined;
      setCustomVideoTail();
    }
    draft.value.presetLabels[`${target.provider}:${target.media_type}`] = options.label;
    if (target.media_type === "image" && !imagePrimary.value.file &&
      (!imagePrimary.value.source || imagePrimary.value.source.startsWith("sample:"))) {
      const sample = meta.value?.samples.find((item) => item.id === `sample:${target.species}`);
      if (sample) setSelectionSource(imagePrimary.value, sample.id, sample.url, sample.label);
      else clearSelection(imagePrimary.value);
    }
  } catch (err) {
    if (studioActive && epoch === optionsEpoch && !handleAuthExpired(err)) {
      submitError.value = err instanceof Error ? err.message : "读取生成设置失败";
    }
  } finally {
    if (epoch === optionsEpoch) loadingOptions.value = false;
  }
}

async function syncAccessoryPrompt() {
  const token = systemState.settingsToken;
  const target = presetTarget.value;
  const accessory = selectedAccessory.value;
  if (!token || !isUnlocked.value || loadingOptions.value) return;
  if (loadedPrompt.value?.prompt !== activePrompt.value) return;
  const epoch = ++optionsEpoch;
  try {
    const options = await fetchGenerationOptions(token, { ...target, accessory });
    if (!studioActive || epoch !== optionsEpoch || target !== presetTarget.value || accessory !== selectedAccessory.value) {
      return;
    }
    generationOptions.value = options;
    if (loadedPrompt.value?.prompt === activePrompt.value) {
      displayPrompt(options.prompt, options.source_prompt);
    }
    draft.value.presetLabels[`${target.provider}:${target.media_type}`] = options.label;
  } catch (err) {
    handleAuthExpired(err);
  }
}

function randomizeSeed() {
  const nextSeed = Math.floor(Math.random() * 2147483647);
  if (mediaType.value === "image") comfyImage.value.seed = nextSeed;
  else comfyVideo.value.seed = nextSeed;
}

function setComfyBaseUrl(url: string) {
  comfyImage.value.base_url = url;
  comfyVideo.value.base_url = url;
}

function handleFileInput(slot: "primary" | "secondary", event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  const target = slot === "primary" ? activePrimary.value : activeSecondary.value;
  setSelectionFile(target, file);
  input.value = "";
}

function handleQuickPickSource(slot: "primary" | "secondary", sourceId: string) {
  const target = slot === "primary" ? activePrimary.value : activeSecondary.value;
  if (!sourceId) {
    clearSelection(target);
    return;
  }
  const sample = meta.value?.samples.find((s) => s.id === sourceId);
  if (sample) {
    setSelectionSource(target, sample.id, sample.url, sample.label);
    return;
  }
  const acc = meta.value?.accessories.find((a) => a.source === sourceId);
  if (acc) {
    setSelectionSource(target, acc.source, acc.thumbnail_url || "", `配饰：${acc.label}`);
    return;
  }
  const petImg = petImageSources.value.find((p) => p.id === sourceId);
  if (petImg) {
    setSelectionSource(target, petImg.id, petImg.url, petImg.label);
  }
}

function parseOptionalJson(text: string, fieldName: string): Record<string, unknown> | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch (err) {
    throw new Error(`${fieldName} 不是合法的 JSON：${err instanceof Error ? err.message : ""}`);
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error(`${fieldName} 必须是 JSON 对象`);
  }
  return parsed as Record<string, unknown>;
}

function currentParams(): Record<string, unknown> {
  if (provider.value === "comfyui" && mediaType.value === "image") {
    return {
      ...comfyImage.value,
      custom_workflow: parseOptionalJson(advancedJson.value.comfyImage, "自定义 Workflow JSON"),
    };
  }
  if (provider.value === "comfyui" && mediaType.value === "video") {
    return {
      ...comfyVideo.value,
      use_same_last_frame: isDragVideo.value || comfyVideo.value.use_same_last_frame,
      model_frames: comfyVideo.value.model_frames ? Number(comfyVideo.value.model_frames) : null,
      seed: typeof comfyVideo.value.seed === "number" ? comfyVideo.value.seed : null,
      custom_workflow: parseOptionalJson(advancedJson.value.comfyVideo, "自定义 Workflow JSON"),
    };
  }
  if (provider.value === "kling" && mediaType.value === "image") {
    return {
      ...klingImage.value,
      extra_payload: parseOptionalJson(advancedJson.value.klingImage, "附加请求参数 JSON"),
    };
  }
  return {
    ...klingVideo.value,
    last_frame_mode: klingTailMode.value,
    prompt: klingVideo.value.auto_format_prompt ? promptSource() : klingVideo.value.prompt,
    extra_settings: parseOptionalJson(advancedJson.value.klingVideo, "附加视频设置 JSON"),
  };
}

function promptSource() {
  return loadedPrompt.value?.prompt === activePrompt.value ? loadedPrompt.value.source : activePrompt.value;
}

async function handleSaveOption(kind: "prompt" | "params", name?: string) {
  const token = systemState.settingsToken;
  if (!token || optionsBusy.value) return false;
  const target = presetTarget.value;
  saveErrors[kind] = "";
  if (kind === "prompt" && !promptSource().trim()) {
    saveErrors.prompt = "请输入提示词";
    return false;
  }
  savingOption.value = true;
  try {
    const { prompt: _prompt, ...params } = kind === "params" ? currentParams() : {};
    const options = await saveGenerationOption(token, {
      ...target, name, ...(kind === "prompt" ? { prompt: promptSource() } : { params }),
    });
    if (target === presetTarget.value && studioActive) {
      generationOptions.value = options;
    }
    showToast(kind === "prompt" ? "提示词已保存" : "参数已保存", "success");
    return true;
  } catch (err) {
    if (!handleAuthExpired(err) && target === presetTarget.value) {
      saveErrors[kind] = err instanceof Error ? err.message : "保存失败";
    }
    return false;
  } finally {
    savingOption.value = false;
  }
}

async function handleResetOption(kind: "prompt" | "params") {
  const token = systemState.settingsToken;
  if (!token || optionsBusy.value) return false;
  const target = presetTarget.value;
  const accessory = selectedAccessory.value;
  saveErrors[kind] = "";
  savingOption.value = true;
  try {
    const options = await resetGenerationOption(token, { ...target, kind, accessory });
    if (target === presetTarget.value && studioActive) {
      restoredTarget = undefined;
      generationOptions.value = options;
      if (kind === "prompt") {
        displayPrompt(options.prompt, options.source_prompt);
        draft.value.presetLabels[`${target.provider}:${target.media_type}`] = options.label;
      } else {
        displayParameters(options.params);
        await syncKlingPrompt();
      }
    }
    showToast(kind === "prompt" ? "已恢复默认提示词" : "已恢复默认参数", "success");
    return true;
  } catch (err) {
    if (!handleAuthExpired(err) && target === presetTarget.value) {
      saveErrors[kind] = err instanceof Error ? err.message : "恢复默认失败";
    }
    return false;
  } finally {
    savingOption.value = false;
  }
}

async function handleSubmit() {
  if (!systemState.settingsToken || optionsBusy.value) return;
  submitError.value = "";

  const primary = activePrimary.value;
  const secondary = activeSecondary.value;
  if (!primary.file && !primary.source) {
    submitError.value = isDragVideo.value
      ? "请先生成或上传拖动姿势图"
      : mediaType.value === "image" ? "请先上传或选择主参考图" : "请先上传或选择视频首帧图";
    return;
  }

  let paramsPayload: Record<string, unknown>;
  try {
    paramsPayload = currentParams();
    if (provider.value === "comfyui" && mediaType.value === "video") paramsPayload.seed ??= 49;
  } catch (err) {
    submitError.value = err instanceof Error ? err.message : "参数解析失败";
    return;
  }

  const promptValue = String(paramsPayload.prompt || "").trim();
  if (!promptValue) {
    submitError.value = "提示词不能为空";
    return;
  }

  const sendSecondary = showSecondaryPicker.value && Boolean(secondary.file || secondary.source);
  if (
    mediaType.value === "video" && showSecondaryPicker.value &&
    !sendSecondary
  ) {
    submitError.value = "已启用自定义尾帧，请上传或选择尾帧参考图";
    return;
  }

  submitting.value = true;
  try {
    const label =
      activePresetLabel.value ||
      `${isDesktop.value ? "桌宠 · " : ""}${provider.value === "comfyui" ? "ComfyUI" : "可灵"} · ${mediaType.value === "image" ? "图片" : "视频"}`;
    const created = await submitDebugRun(systemState.settingsToken, {
      provider: provider.value,
      mediaType: mediaType.value,
      scene: scene.value,
      preset: presetTarget.value.preset,
      species: presetSpecies.value,
      params: paramsPayload,
      presetLabel: label,
      primaryFile: primary.file,
      primarySource: primary.source,
      secondaryFile: sendSecondary ? secondary.file : null,
      secondarySource: sendSecondary ? secondary.source : null,
    });
    runs.value = [created, ...runs.value];
    selectedRunId.value = created.id;
    payloadExpanded.value = false;
    ensurePolling();
    showToast("调试任务已提交，正在执行", "info", 2200);
  } catch (err) {
    if (!handleAuthExpired(err)) {
      submitError.value = err instanceof Error ? err.message : "提交调试任务失败";
    }
  } finally {
    submitting.value = false;
  }
}

async function handleCancelRun(run: DebugRun) {
  if (!systemState.settingsToken) return;
  try {
    const updated = await cancelDebugRun(systemState.settingsToken, run.id);
    replaceRunInList(updated);
    if (updated.status === "cancelled") showToast("已取消调试任务", "warning", 2200);
    else showToast("任务已结束", "info", 2200);
  } catch (err) {
    if (!handleAuthExpired(err)) {
      showToast(err instanceof Error ? err.message : "取消任务失败", "error");
    }
  }
}

function removeRunFromList(runId: string) {
  runs.value = runs.value.filter((item) => item.id !== runId);
  if (selectedRunId.value === runId) selectedRunId.value = runs.value[0]?.id ?? null;
}

async function handleDeleteRun(run: DebugRun) {
  if (!systemState.settingsToken) return;
  try {
    await deleteDebugRun(systemState.settingsToken, run.id);
    removeRunFromList(run.id);
    showToast("已删除该调试记录", "info", 1800);
  } catch (err) {
    if (!handleAuthExpired(err)) {
      showToast(err instanceof Error ? err.message : "删除失败", "error");
    }
  }
}

function setCustomVideoTail() {
  if (provider.value === "comfyui") comfyVideo.value.use_same_last_frame = false;
  else klingVideo.value.last_frame_mode = "custom";
}

function useOutputAsImage(
  run: DebugRun,
  output: DebugMediaOutput,
  targetMedia: DebugMediaType,
  slot: "primary" | "secondary",
) {
  if (!output.source_ref) return;
  const previousTarget = presetTarget.value;
  mediaType.value = targetMedia;
  if (slot === "primary" && run.species) presetSpecies.value = run.species;
  if (isDesktop.value && slot === "primary") {
    if (targetMedia === "video") {
      const usesDragPose = run.preset === "desktop-drag-pose";
      const nextPreset = usesDragPose ? "desktop-drag"
        : desktopVideoPreset.value === "desktop-drag" ? "desktop-music" : desktopVideoPreset.value;
      if (provider.value === "comfyui" && !usesDragPose) comfyVideo.value.use_same_last_frame = true;
      if (provider.value === "kling" && !usesDragPose) klingVideo.value.last_frame_mode = "same";
      desktopVideoPresets[provider.value] = nextPreset;
    } else if (run.preset !== "desktop-drag-pose") {
      desktopImagePresets[provider.value] = "desktop-drag-pose";
    }
  }
  const target =
    targetMedia === "image"
      ? slot === "primary"
        ? imagePrimary.value
        : imageSecondary.value
      : slot === "primary"
        ? activePrimary.value
        : videoSecondary.value;
  setSelectionSource(
    target,
    output.source_ref,
    mediaUrl(output.url),
    `调试产出 #${run.id.slice(0, 6)} (${output.width}×${output.height})`,
  );
  if (targetMedia === "video" && slot === "secondary") {
    if (presetTarget.value !== previousTarget || loadingOptions.value) pendingVideoTailTarget = presetTarget.value;
    else setCustomVideoTail();
  }
  const slotName =
    targetMedia === "image"
      ? slot === "primary"
        ? "生图主参考图"
        : "生图第二参考图"
      : slot === "primary"
        ? isDesktop.value ? "视频首尾帧" : "视频首帧"
        : "视频尾帧";
  showToast(`已将该图片设为${slotName}`, "success", 2200);
}

function restoreRunToForm(run: DebugRun) {
  switchScene(run.scene ?? "wallpaper");
  provider.value = run.provider;
  mediaType.value = run.media_type;
  if (run.species) presetSpecies.value = run.species;
  const legacyDrag = isDesktop.value && !run.preset && run.media_type === "video"
    && run.preset_label.startsWith("桌宠 · 拖动宠物");
  if (isDesktop.value && run.media_type === "image") {
    desktopImagePresets[run.provider] = run.preset === "desktop-drag-pose" ? "desktop-drag-pose" : "desktop-idle";
  } else if (isDesktop.value) {
    const matchingSlot = desktopVideoSlots.find((slot) =>
      run.preset ? slot.id === run.preset : run.preset_label.startsWith(`桌宠 · ${slot.label}`),
    );
    desktopVideoPresets[run.provider] = matchingSlot?.id ?? "desktop-music";
  } else if (run.media_type === "image") {
    imagePresetKind.value = run.preset === "portrait" || (!run.preset && run.preset_label.startsWith("正面照")) ? "portrait" : "idle";
  } else {
    videoPresetKind.value = wallpaperVideoSlots.find((slot) => slot.id === run.preset)?.id ?? "idle-video";
  }
  restoredTarget = legacyDrag ? undefined : presetTarget.value;
  displayPrompt("");
  loadedPrompt.value = null;
  draft.value.presetLabels[`${run.provider}:${run.media_type}`] = run.preset_label || "";
  const p = run.params || {};

  if (run.provider === "comfyui" && run.media_type === "image") {
    const { custom_workflow, ...rest } = p as Record<string, unknown>;
    Object.assign(comfyImage.value, rest);
    advancedJson.value.comfyImage = custom_workflow ? JSON.stringify(custom_workflow, null, 2) : "";
  } else if (run.provider === "comfyui" && run.media_type === "video") {
    const { custom_workflow, ...rest } = p as Record<string, unknown>;
    Object.assign(comfyVideo.value, rest);
    advancedJson.value.comfyVideo = custom_workflow ? JSON.stringify(custom_workflow, null, 2) : "";
  } else if (run.provider === "kling" && run.media_type === "image") {
    const { extra_payload, ...rest } = p as Record<string, unknown>;
    Object.assign(klingImage.value, rest);
    advancedJson.value.klingImage = extra_payload ? JSON.stringify(extra_payload, null, 2) : "";
  } else {
    const { extra_settings, ...rest } = p as Record<string, unknown>;
    Object.assign(klingVideo.value, rest);
    advancedJson.value.klingVideo = extra_settings ? JSON.stringify(extra_settings, null, 2) : "";
  }

  if (legacyDrag) {
    // 旧拖动任务是从待机起动，回填时重新应用悬空版本，避免把旧待机图写进拖动槽位。
    void loadGenerationOptions();
    showToast("已回填参数，请选择拖动姿势图", "info", 2200);
    return;
  }

  const targetPrimary = activePrimary.value;
  const targetSecondary = run.media_type === "image" ? imageSecondary.value : videoSecondary.value;
  if (run.inputs.primary) {
    setSelectionSource(
      targetPrimary,
      run.inputs.primary.source_ref,
      mediaUrl(run.inputs.primary.url),
      `历史输入：${run.inputs.primary.label}`,
    );
  }
  if (run.inputs.secondary) {
    setSelectionSource(
      targetSecondary,
      run.inputs.secondary.source_ref,
      mediaUrl(run.inputs.secondary.url),
      `历史输入：${run.inputs.secondary.label}`,
    );
  } else {
    clearSelection(targetSecondary);
  }
  showToast("已将历史任务的参数与输入图回填到表单", "success", 2200);
}

async function copyJson(data: unknown) {
  try {
    await navigator.clipboard.writeText(JSON.stringify(data, null, 2));
    showToast("已复制 JSON 到剪贴板", "success", 1800);
  } catch {
    showToast("复制失败，请手动选中复制", "warning", 2000);
  }
}

function replaceRunInList(updated: DebugRun) {
  const idx = runs.value.findIndex((item) => item.id === updated.id);
  if (idx >= 0) runs.value.splice(idx, 1, updated);
}

function isActiveRun(run: DebugRun) {
  return run.status === "queued" || run.status === "running";
}

function isKlingRemoteRun(run: DebugRun) {
  return run.provider === "kling" && (Boolean(run.remote_task_id) || run.stage === "submitting");
}

function ensurePolling() {
  if (!studioActive || polling || !runs.value.some(isActiveRun)) return;
  polling = true;
  const epoch = ++pollEpoch;
  const poll = async () => {
    pollTimer = null;
    const token = systemState.settingsToken;
    if (!token) {
      stopPolling();
      return;
    }
    const active = runs.value.filter(isActiveRun);
    for (const item of active) {
      try {
        const latest = await fetchDebugRun(token, item.id);
        if (epoch !== pollEpoch) return;
        if (runs.value.some((run) => run.id === item.id && isActiveRun(run))) replaceRunInList(latest);
      } catch (err) {
        if (epoch !== pollEpoch) return;
        if (handleAuthExpired(err)) return;
        if (err instanceof ApiError && err.status === 404) removeRunFromList(item.id);
      }
    }
    if (runs.value.some(isActiveRun)) pollTimer = window.setTimeout(poll, 2000);
    else stopPolling();
  };
  pollTimer = window.setTimeout(poll, 2000);
}

function stopPolling() {
  pollEpoch += 1;
  polling = false;
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer);
    pollTimer = null;
  }
}

async function syncKlingPrompt() {
  const token = systemState.settingsToken;
  const loaded = loadedPrompt.value;
  if (!token || loadingOptions.value || provider.value !== "kling" || !loaded?.source || activePrompt.value !== loaded.prompt) return;
  const isImage = mediaType.value === "image";
  const params = isImage ? klingImage.value : klingVideo.value;
  if (!params.auto_format_prompt) return;
  const seq = ++promptFormatEpoch;
  const target = presetTarget.value;
  try {
    const result = await formatDebugPrompt(token, {
      prompt: loaded.source,
      media_type: target.media_type,
      model_name: isImage ? klingImage.value.model_name : klingVideo.value.model,
      last_frame_mode: isImage ? undefined : klingTailMode.value,
    });
    if (studioActive && seq === promptFormatEpoch && target === presetTarget.value && activePrompt.value === loaded.prompt) {
      displayPrompt(result.prompt, loaded.source);
    }
  } catch (err) {
    handleAuthExpired(err);
  }
}

watch([presetTarget, isUnlocked], () => { void loadGenerationOptions(); });
watch(selectedAccessory, (next, prev) => {
  if (next !== prev) void syncAccessoryPrompt();
});
watch(
  () => [klingImage.value.model_name, klingVideo.value.model, klingTailMode.value,
    klingImage.value.auto_format_prompt, klingVideo.value.auto_format_prompt],
  () => { void syncKlingPrompt(); },
);

watch(
  () => [scene.value, comfyImage.value.base_url, comfyVideo.value.base_url] as const,
  ([currentScene, imgUrl, vidUrl], [oldScene, oldImg, oldVid]) => {
    if (currentScene !== oldScene) return;
    if (imgUrl !== oldImg && imgUrl !== comfyVideo.value.base_url) comfyVideo.value.base_url = imgUrl;
    else if (vidUrl !== oldVid && vidUrl !== comfyImage.value.base_url) comfyImage.value.base_url = vidUrl;
  },
);

onMounted(() => {
  if (systemState.settingsToken) {
    void initializeStudio();
  }
});

onBeforeUnmount(() => {
  studioActive = false;
  stopPolling();
  revokeAllObjectUrls();
});
</script>

<template>
  <section class="debug-stage" aria-labelledby="debug-title" data-testid="debug-studio-view">
    <div v-if="!isUnlocked" class="debug-lock-card">
      <header class="debug-lock-header">
        <button
          class="circle-back-btn"
          type="button"
          aria-label="返回"
          @click="setRoute(systemState.settingsReturnRoute)"
        >
          <img :src="backIcon" alt="" />
        </button>
        <div>
          <h1 id="debug-title">生成调试台</h1>
          <p class="sub-desc">调试 ComfyUI 与可灵图片/视频模型、提示词与参数</p>
        </div>
      </header>
      <form class="lock-form" @submit.prevent="unlock">
        <label for="debug-password">设置密码</label>
        <input
          id="debug-password"
          ref="passwordInput"
          v-model="password"
          class="input-field"
          type="password"
          autocomplete="current-password"
          required
          :disabled="unlocking"
          data-testid="debug-password-input"
        />
        <p v-if="authError" class="error-text" role="alert">{{ authError }}</p>
        <button class="btn btn-primary" :disabled="unlocking" data-testid="debug-unlock-btn">
          {{ unlocking ? "正在验证…" : "解锁调试台" }}
        </button>
      </form>
    </div>

    <div v-else class="debug-shell">
      <header class="debug-topbar">
        <div class="topbar-title-group">
          <button
            class="circle-back-btn debug-back"
            type="button"
            aria-label="返回"
            @click="setRoute(systemState.settingsReturnRoute)"
          >
            <img :src="backIcon" alt="" />
          </button>
          <div>
            <h1 id="debug-title">生成调试台</h1>
          </div>
        </div>

        <div class="topbar-switchers">
          <div class="segment-group" role="group" aria-label="生成场景">
            <button
              type="button"
              :aria-pressed="scene === 'wallpaper'"
              data-testid="debug-scene-wallpaper"
              @click="switchScene('wallpaper')"
            >
              壁纸
            </button>
            <button
              type="button"
              :aria-pressed="scene === 'desktop'"
              data-testid="debug-scene-desktop"
              @click="switchScene('desktop')"
            >
              桌宠
            </button>
          </div>

          <div class="segment-group" role="group" aria-label="调试分支">
            <button
              type="button"
              :aria-pressed="provider === 'comfyui'"
              data-testid="debug-provider-comfyui"
              @click="provider = 'comfyui'"
            >
              调试 ComfyUI
            </button>
            <button
              type="button"
              :aria-pressed="provider === 'kling'"
              data-testid="debug-provider-kling"
              @click="provider = 'kling'"
            >
              调试可灵
            </button>
          </div>

          <div class="segment-group" role="group" aria-label="媒体类型">
            <button
              type="button"
              :aria-pressed="mediaType === 'image'"
              data-testid="debug-media-image"
              @click="mediaType = 'image'"
            >
              图片生成
            </button>
            <button
              type="button"
              :aria-pressed="mediaType === 'video'"
              data-testid="debug-media-video"
              @click="mediaType = 'video'"
            >
              视频生成
            </button>
          </div>
        </div>
      </header>

      <div class="debug-workspace">
        <!-- 左栏：配置与提交表单 -->
        <form class="debug-panel form-panel" @submit.prevent="handleSubmit">
          <!-- 1. 物种和生成用途 -->
          <section class="card-section">
            <div class="section-head">
              <h2>生成用途</h2>
              <div class="production-provider">
                <span>{{ isDesktop ? "桌宠实际生成" : "壁纸实际生成" }}</span>
                <span v-if="productionProvider === 'mock'" class="badge-hint">当前为模拟模式</span>
                <div class="mini-segment" role="group" aria-label="实际生成供应商">
                  <button
                    type="button"
                    :aria-pressed="productionProvider === 'comfyui'"
                    :disabled="switchingProductionProvider"
                    @click="switchProductionProvider('comfyui')"
                  >
                    ComfyUI
                  </button>
                  <button
                    type="button"
                    :aria-pressed="productionProvider === 'kling'"
                    :disabled="switchingProductionProvider"
                    @click="switchProductionProvider('kling')"
                  >
                    可灵
                  </button>
                </div>
              </div>
            </div>
            <p v-if="productionProviderErrors[scene]" class="error-text" role="alert">
              {{ productionProviderErrors[scene] }}
            </p>

            <div class="preset-row">
              <div class="mini-segment" role="group" aria-label="宠物类型">
                <button
                  type="button"
                  :aria-pressed="presetSpecies === 'cat'"
                  @click="presetSpecies = 'cat'"
                >
                  猫咪
                </button>
                <button
                  type="button"
                  :aria-pressed="presetSpecies === 'dog'"
                  @click="presetSpecies = 'dog'"
                >
                  狗狗
                </button>
                <button
                  v-if="isDesktop"
                  type="button"
                  :aria-pressed="presetSpecies === 'bird'"
                  @click="presetSpecies = 'bird'"
                >
                  鸟
                </button>
                <button
                  v-else
                  type="button"
                  :aria-pressed="isMulti"
                  @click="presetSpecies = 'multi'"
                >
                  多宠
                </button>
              </div>

              <div v-if="isDesktop && mediaType === 'image'" class="mini-segment" role="group" aria-label="图片类型">
                <button
                  v-for="slot in desktopImageSlots"
                  :key="slot.id"
                  type="button"
                  :aria-pressed="desktopImagePreset === slot.id"
                  :data-testid="`preset-${slot.id}`"
                  @click="desktopImagePresets[provider] = slot.id"
                >
                  {{ slot.label }}
                </button>
              </div>
              <div v-else-if="isDesktop" class="mini-segment" role="group" aria-label="视频动作槽位">
                <button
                  v-for="slot in desktopVideoSlots"
                  :key="slot.id"
                  type="button"
                  :aria-pressed="desktopVideoPreset === slot.id"
                  :data-testid="`preset-${slot.id}`"
                  @click="desktopVideoPresets[provider] = slot.id"
                >
                  {{ slot.label }}
                </button>
              </div>
              <template v-else-if="mediaType === 'image'">
                <div class="mini-segment" role="group" aria-label="图片类型">
                  <button
                    type="button"
                    :aria-pressed="imagePresetKind === 'portrait'"
                    data-testid="preset-portrait"
                    @click="imagePresetKind = 'portrait'"
                  >
                    正面照 (1:1)
                  </button>
                  <button
                    type="button"
                    :aria-pressed="imagePresetKind === 'idle'"
                    data-testid="preset-idle"
                    @click="imagePresetKind = 'idle'"
                  >
                    待机图 (16:9)
                  </button>
                </div>
              </template>
              <template v-else>
                <div class="mini-segment" role="group" aria-label="视频动作槽位">
                  <button
                    v-for="slot in wallpaperVideoSlots"
                    :key="slot.id"
                    type="button"
                    :aria-pressed="videoPresetKind === slot.id"
                    :data-testid="`preset-${slot.id}`"
                    @click="videoPresetKind = slot.id"
                  >
                    {{ slot.label }}
                  </button>
                </div>
              </template>

            </div>
          </section>

          <!-- 2. 参考图输入 -->
          <section class="card-section">
            <div class="section-head">
              <h2>{{ mediaType === "image" ? "参考图输入" : "首尾帧参考图" }}</h2>
              <span v-if="isDragVideo" class="badge-hint">首尾帧复用拖动姿势图</span>
              <span v-else-if="mediaType === 'video' && provider === 'comfyui'" class="inline-check">
                <label class="check-row">
                  <input v-model="comfyVideo.use_same_last_frame" type="checkbox" />
                  <span>尾帧复用首帧</span>
                </label>
              </span>
              <span v-else-if="mediaType === 'video' && provider === 'kling'" class="inline-check">
                <select
                  v-model="klingVideo.last_frame_mode"
                  class="input-field compact-input"
                  aria-label="尾帧模式"
                  data-testid="kling-last-frame-mode"
                >
                  <option value="same">首尾同图</option>
                  <option value="custom">自定义尾帧</option>
                  <option value="none">仅首帧（无尾帧）</option>
                </select>
              </span>
            </div>

            <div class="image-pickers" :class="{ 'two-cols': showSecondaryPicker }">
              <!-- 主参考图 -->
              <div class="image-slot">
                <div class="slot-title">
                  <strong>{{
                    isDragVideo ? "拖动姿势图（首尾帧）"
                      : isMulti ? mediaType === "image" ? "主参考图（宠物合照）" : "首帧参考图（多宠待机图）"
                      : mediaType === "video" ? "首帧参考图（待机图）"
                      : isDesktop && desktopImagePreset === "desktop-drag-pose" ? "主参考图（待机图或原照）"
                      : "主参考图（宠物原照）"
                  }}</strong>
                  <button
                    class="link-btn"
                    type="button"
                    @click="primaryFileInput?.click()"
                  >
                    上传本地图片
                  </button>
                  <input
                    ref="primaryFileInput"
                    type="file"
                    accept="image/jpeg,image/png,image/webp"
                    hidden
                    @change="handleFileInput('primary', $event)"
                  />
                </div>

                <div class="thumb-box" @click="primaryFileInput?.click()">
                  <img v-if="activePrimary.previewUrl" :src="activePrimary.previewUrl" alt="主参考图预览" />
                  <span v-else class="thumb-placeholder">{{
                    isDragVideo ? "上传拖动姿势图，或从生图结果设为拖动首尾帧"
                      : isMulti ? mediaType === "image" ? "点击上传多宠合照" : "上传多宠待机图，或从生图结果设为首帧"
                      : "点击上传或从下方选择样例"
                  }}</span>
                </div>
                <div class="slot-caption" :title="activePrimary.label">
                  {{ activePrimary.label || "未选择" }}
                </div>

                <select
                  v-if="!isDragVideo"
                  class="input-field compact-input"
                  :value="activePrimary.source || ''"
                  aria-label="快捷选择主参考图"
                  @change="handleQuickPickSource('primary', ($event.target as HTMLSelectElement).value)"
                >
                  <option value="">快捷选择样例 / 已有宠物…</option>
                  <optgroup v-if="meta" label="内置样例">
                    <option v-for="s in referenceSamples" :key="s.id" :value="s.id">{{ s.label }}</option>
                  </optgroup>
                  <optgroup v-if="petImageSources.length" label="当前会话宠物">
                    <option v-for="p in petImageSources" :key="p.id" :value="p.id">{{ p.label }}</option>
                  </optgroup>
                </select>
              </div>

              <!-- 第二参考图 / 尾帧 -->
              <div v-if="showSecondaryPicker" class="image-slot">
                <div class="slot-title">
                  <strong>{{ mediaType === "image" ? "第二参考图（配饰/可选）" : "尾帧参考图" }}</strong>
                  <div class="slot-actions">
                    <button class="link-btn" type="button" @click="secondaryFileInput?.click()">
                      上传
                    </button>
                    <button
                      v-if="activeSecondary.previewUrl || activeSecondary.source"
                      class="link-btn danger-link"
                      type="button"
                      @click="clearSelection(activeSecondary)"
                    >
                      清空
                    </button>
                  </div>
                  <input
                    ref="secondaryFileInput"
                    type="file"
                    accept="image/jpeg,image/png,image/webp"
                    hidden
                    @change="handleFileInput('secondary', $event)"
                  />
                </div>

                <div class="thumb-box" @click="secondaryFileInput?.click()">
                  <img v-if="activeSecondary.previewUrl" :src="activeSecondary.previewUrl" alt="第二参考图预览" />
                  <span v-else class="thumb-placeholder">
                    {{ mediaType === "image" ? "可选：配饰参考图或第二张图" : "点击上传或选择自定义尾帧" }}
                  </span>
                </div>
                <div class="slot-caption" :title="activeSecondary.label">
                  {{ activeSecondary.label || "未使用" }}
                </div>

                <select
                  class="input-field compact-input"
                  :value="activeSecondary.source || ''"
                  aria-label="快捷选择第二参考图"
                  @change="handleQuickPickSource('secondary', ($event.target as HTMLSelectElement).value)"
                >
                  <option value="">{{ mediaType === "image" ? "无 / 快捷选择配饰…" : "快捷选择尾帧…" }}</option>
                  <optgroup v-if="mediaType === 'image' && meta" label="预置配饰">
                    <option
                      v-for="acc in meta.accessories.filter((a) => a.source)"
                      :key="acc.id"
                      :value="acc.source!"
                    >
                      配饰：{{ acc.label }}
                    </option>
                  </optgroup>
                  <optgroup v-if="meta" label="内置样例">
                    <option v-for="s in meta.samples" :key="s.id" :value="s.id">{{ s.label }}</option>
                  </optgroup>
                  <optgroup v-if="petImageSources.length" label="当前会话宠物">
                    <option v-for="p in petImageSources" :key="p.id" :value="p.id">{{ p.label }}</option>
                  </optgroup>
                </select>

                <label v-if="mediaType === 'image'" class="check-row small-check">
                  <input
                    v-if="provider === 'comfyui'"
                    v-model="comfyImage.flatten_secondary_rgba"
                    type="checkbox"
                  />
                  <input v-else v-model="klingImage.flatten_secondary_rgba" type="checkbox" />
                  <span>透明背景自动铺白底 (flatten_rgba)</span>
                </label>
              </div>
            </div>
          </section>

          <!-- 3. 提示词编辑 -->
          <section class="card-section">
            <div class="section-head">
              <h2>提示词 (Prompt)</h2>
              <span
                class="char-counter"
                :class="{ warn: promptGuide && activePrompt.length > 2500 }"
              >
                {{ activePrompt.length }} 字{{ promptGuide }}
              </span>
            </div>
            <textarea
              v-model="activePrompt"
              class="input-field prompt-textarea"
              rows="6"
              :placeholder="loadingOptions ? '读取中…' : '输入生成提示词'"
              :disabled="loadingOptions"
              required
              data-testid="debug-prompt-textarea"
            />
            <div class="prompt-options">
              <label v-if="provider === 'comfyui' && mediaType === 'image'" class="check-row">
                <input v-model="comfyImage.auto_prefix_prompt" type="checkbox" />
                <span>自动补全 <code>&lt;Picture 1&gt;</code> 参考图前缀（已包含时不重复补全）</span>
              </label>
              <template v-else-if="provider === 'comfyui' && mediaType === 'video'">
                <label class="check-row">
                  <input v-model="comfyVideo.wrap_timeline" type="checkbox" />
                  <span>自动包装 MiniMax H3 Timeline 首尾帧与音频描述</span>
                </label>
                <div v-if="comfyVideo.wrap_timeline" class="param-grid two-cols">
                  <label class="field-item">
                    <span>overall_soundscape</span>
                    <input v-model="comfyVideo.soundscape" class="input-field compact-input" type="text" />
                  </label>
                  <label class="field-item">
                    <span>non_diegetic_music</span>
                    <input v-model="comfyVideo.non_diegetic_music" class="input-field compact-input" type="text" />
                  </label>
                </div>
              </template>
              <label v-else-if="provider === 'kling' && mediaType === 'image'" class="check-row">
                <input v-model="klingImage.auto_format_prompt" type="checkbox" />
                <span v-if="klingImage.model_name === 'kling-4.0'">
                  自动格式化（转换 <code>&lt;Picture 1/2&gt;</code> / <code>&lt;&lt;&lt;image_1/2&gt;&gt;&gt;</code> → <code>@image_1/@image_2</code> 并补前缀）
                </span>
                <span v-else>
                  自动格式化（转换 <code>&lt;Picture 1/2&gt;</code> / <code>@image_1/2</code> → <code>&lt;&lt;&lt;image_1/2&gt;&gt;&gt;</code> 并补前缀）
                </span>
              </label>
              <label v-else class="check-row">
                <input v-model="klingVideo.auto_format_prompt" type="checkbox" />
                <span v-if="klingVideo.model === 'kling-4.0'">
                  自动格式化（转换 <code>&lt;Picture 1/2&gt;</code> → <code>@start/@end</code>，按尾帧模式补首尾帧声明与静音约束）
                </span>
                <span v-else>
                  自动格式化（转换 <code>&lt;Picture 1/2&gt;</code> / <code>@start/@end</code> 为首尾帧自然语言描述，并补充静音约束）
                </span>
              </label>
            </div>
            <GenerationOptionSave
              :key="optionsKey"
              label="提示词"
              :names="Object.keys(generationOptions?.named.prompt ?? {})"
              :active-note="activeOptionNote"
              :debug-only="isMulti"
              :customized="Boolean(generationOptions?.custom_prompt)"
              :busy="optionsBusy"
              :save="(name) => handleSaveOption('prompt', name)"
              :reset="() => handleResetOption('prompt')"
              @choose="selectSavedOption('prompt', $event)"
            />
            <p v-if="saveErrors.prompt" class="error-text" role="alert">{{ saveErrors.prompt }}</p>
          </section>

          <!-- 4. 模型与核心参数 -->
          <section class="card-section">
            <div class="section-head">
              <h2>{{ provider === "comfyui" ? "ComfyUI 服务、模型与采样参数" : "可灵（Kling）模型与接口参数" }}</h2>
              <span
                v-if="provider === 'kling'"
                class="pill-tag"
                :class="meta?.kling.api_key_configured ? 'success' : 'danger'"
              >
                {{ meta?.kling.api_key_configured ? "KLING_API_KEY 已配置" : "未配置 KLING_API_KEY" }}
              </span>
              <span
                v-else-if="comfyInfo"
                class="pill-tag"
                :class="comfyInfo.online ? 'success' : 'warning'"
              >
                {{ comfyInfo.online ? `在线 · ${comfyInfo.devices?.[0]?.name || "ComfyUI"}` : "未连通" }}
              </span>
            </div>

            <!-- ComfyUI 端点栏 -->
            <div v-if="provider === 'comfyui'" class="endpoint-bar">
              <input
                v-model="comfyImage.base_url"
                class="input-field compact-input"
                type="url"
                placeholder="http://127.0.0.1:18188"
                aria-label="ComfyUI 服务地址"
                data-testid="comfyui-base-url"
              />
              <button
                v-for="ep in meta?.comfyui.endpoints || []"
                :key="ep"
                type="button"
                class="btn btn-soft btn-sm"
                @click="setComfyBaseUrl(ep)"
              >
                {{ ep.replace(/^https?:\/\//, "") }}
              </button>
              <button
                type="button"
                class="btn btn-soft btn-sm"
                :disabled="probingComfy"
                data-testid="probe-comfyui-btn"
                @click="probeComfy(false)"
              >
                {{ probingComfy ? "探测中…" : "探测模型" }}
              </button>
            </div>

            <!-- ComfyUI 图片参数 -->
            <template v-if="provider === 'comfyui' && mediaType === 'image'">
              <div class="param-grid two-cols">
                <label class="field-item">
                  <span>UNET 模型</span>
                  <input
                    v-model="comfyImage.unet_name"
                    class="input-field compact-input"
                    list="dl-comfy-img-unet"
                    data-testid="comfy-img-unet"
                  />
                </label>
                <label class="field-item">
                  <span>Weight Dtype</span>
                  <input v-model="comfyImage.weight_dtype" class="input-field compact-input" list="dl-comfy-dtype" />
                </label>
                <label class="field-item">
                  <span>CLIP 模型</span>
                  <input v-model="comfyImage.clip_name" class="input-field compact-input" list="dl-comfy-clip" />
                </label>
                <label class="field-item">
                  <span>VAE 模型</span>
                  <input v-model="comfyImage.vae_name" class="input-field compact-input" list="dl-comfy-img-vae" />
                </label>
                <label class="field-item">
                  <span>CLIP Type</span>
                  <input v-model="comfyImage.clip_type" class="input-field compact-input" type="text" />
                </label>
                <label class="field-item">
                  <span>CLIP Device</span>
                  <input v-model="comfyImage.clip_device" class="input-field compact-input" type="text" />
                </label>
              </div>

              <div class="size-shortcuts">
                <span>快捷尺寸：</span>
                <button type="button" class="chip-btn" @click="comfyImage.width = 1024; comfyImage.height = 1024">
                  1024×1024 (1:1)
                </button>
                <button type="button" class="chip-btn" @click="comfyImage.width = 1344; comfyImage.height = 768">
                  1344×768
                </button>
                <button type="button" class="chip-btn" @click="comfyImage.width = 1920; comfyImage.height = 1088">
                  1920×1088
                </button>
                <button type="button" class="chip-btn" @click="comfyImage.width = 2560; comfyImage.height = 1440">
                  2560×1440 (2K)
                </button>
              </div>

              <div class="param-grid four-cols">
                <label class="field-item">
                  <span>宽度 (px)</span>
                  <input v-model.number="comfyImage.width" class="input-field compact-input" type="number" min="128" max="4096" step="8" />
                </label>
                <label class="field-item">
                  <span>高度 (px)</span>
                  <input v-model.number="comfyImage.height" class="input-field compact-input" type="number" min="128" max="4096" step="8" />
                </label>
                <label class="field-item">
                  <span>Steps</span>
                  <input v-model.number="comfyImage.steps" class="input-field compact-input" type="number" min="1" max="100" step="1" data-testid="comfy-img-steps" />
                </label>
                <label class="field-item">
                  <span>CFG</span>
                  <input v-model.number="comfyImage.cfg" class="input-field compact-input" type="number" min="0" max="30" step="0.1" />
                </label>
                <label class="field-item">
                  <span>Sampler</span>
                  <input v-model="comfyImage.sampler_name" class="input-field compact-input" list="dl-comfy-sampler" />
                </label>
                <label class="field-item">
                  <span>Scheduler</span>
                  <input v-model="comfyImage.scheduler" class="input-field compact-input" list="dl-comfy-scheduler" />
                </label>
                <label class="field-item">
                  <span>Denoise</span>
                  <input v-model.number="comfyImage.denoise" class="input-field compact-input" type="number" min="0" max="1" step="0.05" />
                </label>
                <label class="field-item">
                  <span>Seed <button class="link-btn" type="button" @click="randomizeSeed">随机</button></span>
                  <input v-model.number="comfyImage.seed" class="input-field compact-input" type="number" min="0" step="1" />
                </label>
              </div>
            </template>

            <!-- ComfyUI 视频参数 -->
            <template v-else-if="provider === 'comfyui' && mediaType === 'video'">
              <div class="param-grid two-cols">
                <label class="field-item">
                  <span>视频 UNET 模型</span>
                  <input v-model="comfyVideo.unet_name" class="input-field compact-input" list="dl-comfy-vid-unet" data-testid="comfy-vid-unet" />
                </label>
                <label class="field-item">
                  <span>Weight Dtype</span>
                  <input v-model="comfyVideo.weight_dtype" class="input-field compact-input" list="dl-comfy-dtype" />
                </label>
                <label class="field-item">
                  <span>LoRA 模型（留空则不加载）</span>
                  <input v-model="comfyVideo.lora_name" class="input-field compact-input" list="dl-comfy-lora" data-testid="comfy-vid-lora" />
                </label>
                <label class="field-item">
                  <span>LoRA 强度</span>
                  <input v-model.number="comfyVideo.lora_strength" class="input-field compact-input" type="number" min="-5" max="5" step="0.05" />
                </label>
                <label class="field-item">
                  <span>CLIP 模型</span>
                  <input v-model="comfyVideo.clip_name" class="input-field compact-input" list="dl-comfy-clip" />
                </label>
                <label class="field-item">
                  <span>视频 VAE 模型</span>
                  <input v-model="comfyVideo.vae_name" class="input-field compact-input" list="dl-comfy-vid-vae" />
                </label>
              </div>

              <div class="param-grid four-cols">
                <label class="field-item">
                  <span>采样宽 (px)</span>
                  <input v-model.number="comfyVideo.sample_width" class="input-field compact-input" type="number" min="128" max="4096" step="2" />
                </label>
                <label class="field-item">
                  <span>采样高 (px)</span>
                  <input v-model.number="comfyVideo.sample_height" class="input-field compact-input" type="number" min="128" max="4096" step="2" />
                </label>
                <label class="field-item">
                  <span>成片宽 (px)</span>
                  <input v-model.number="comfyVideo.output_width" class="input-field compact-input" type="number" min="128" max="4096" step="2" />
                </label>
                <label class="field-item">
                  <span>成片高 (px)</span>
                  <input v-model.number="comfyVideo.output_height" class="input-field compact-input" type="number" min="128" max="4096" step="2" />
                </label>
                <label class="field-item">
                  <span>时长 (秒)</span>
                  <input
                    v-model.number="comfyVideo.duration_seconds"
                    class="input-field compact-input"
                    type="number"
                    min="0.5"
                    max="20"
                    step="0.5"
                    data-testid="comfy-vid-duration"
                  />
                </label>
                <label class="field-item">
                  <span>FPS</span>
                  <input v-model.number="comfyVideo.fps" class="input-field compact-input" type="number" min="1" max="60" step="1" />
                </label>
                <label class="field-item">
                  <span>模型帧数（自动={{ computedAlignedFrames }}）</span>
                  <input
                    :value="comfyVideo.model_frames ?? ''"
                    class="input-field compact-input"
                    type="number"
                    min="5"
                    max="512"
                    placeholder="留空自动对齐 17k+5"
                    @input="comfyVideo.model_frames = ($event.target as HTMLInputElement).value ? Number(($event.target as HTMLInputElement).value) : null"
                  />
                </label>
                <label class="field-item">
                  <span>Seed <button class="link-btn" type="button" @click="randomizeSeed">随机</button></span>
                  <input v-model.number="comfyVideo.seed" class="input-field compact-input" type="number" min="0" step="1" placeholder="自动" />
                </label>
                <label class="field-item">
                  <span>Sampler</span>
                  <input v-model="comfyVideo.sampler_name" class="input-field compact-input" list="dl-comfy-sampler" />
                </label>
                <label class="field-item">
                  <span>缩放算法</span>
                  <select v-model="comfyVideo.upscale_method" class="input-field compact-input">
                    <option v-for="m in meta?.comfyui.suggested_models.upscale_methods || ['bicubic']" :key="m" :value="m">
                      {{ m }}
                    </option>
                  </select>
                </label>
                <label class="field-item">
                  <span>裁切模式</span>
                  <select v-model="comfyVideo.crop" class="input-field compact-input">
                    <option value="center">center</option>
                    <option value="disabled">disabled</option>
                  </select>
                </label>
                <label class="field-item">
                  <span>重采样策略</span>
                  <input v-model="comfyVideo.resample_strategy" class="input-field compact-input" type="text" />
                </label>
              </div>

              <label class="field-item">
                <span>ManualSigmas 序列</span>
                <input v-model="comfyVideo.sigmas" class="input-field compact-input mono-input" type="text" />
              </label>
            </template>

            <!-- 可灵图片参数 -->
            <template v-else-if="provider === 'kling' && mediaType === 'image'">
              <div class="param-grid three-cols">
                <label class="field-item">
                  <span>模型 (model_name)</span>
                  <select
                    v-model="klingImage.model_name"
                    class="input-field compact-input"
                    data-testid="kling-img-model"
                  >
                    <option v-for="m in klingOptions.imageModels" :key="m" :value="m">{{ m }}</option>
                  </select>
                </label>
                <label class="field-item">
                  <span>分辨率 (resolution)</span>
                  <select v-model="klingImage.resolution" class="input-field compact-input">
                    <option v-for="m in klingOptions.imageResolutions" :key="m" :value="m">{{ m }}</option>
                  </select>
                </label>
                <label class="field-item">
                  <span>宽高比 (aspect_ratio)</span>
                  <select
                    v-model="klingImage.aspect_ratio"
                    class="input-field compact-input"
                    data-testid="kling-img-ratio"
                  >
                    <option v-for="m in klingOptions.aspectRatios" :key="m" :value="m">{{ m }}</option>
                  </select>
                </label>
                <label class="field-item">
                  <span>
                    {{
                      klingImage.model_name === "kling-4.0" && klingImage.result_type === "series"
                        ? "组图张数 (series_amount: 2–10)"
                        : "生成张数 (n: 1–9)"
                    }}
                  </span>
                  <input
                    v-model.number="klingImage.n"
                    class="input-field compact-input"
                    type="number"
                    :min="klingImage.model_name === 'kling-4.0' && klingImage.result_type === 'series' ? 2 : 1"
                    :max="klingImage.model_name === 'kling-4.0' && klingImage.result_type === 'series' ? 10 : 9"
                    step="1"
                    data-testid="kling-img-n"
                  />
                </label>
                <label class="field-item">
                  <span>结果类型 (result_type)</span>
                  <select v-model="klingImage.result_type" class="input-field compact-input">
                    <option v-for="m in klingOptions.resultTypes" :key="m" :value="m">{{ m }}</option>
                  </select>
                </label>
              </div>
            </template>

            <!-- 可灵视频参数 -->
            <template v-else>
              <div class="param-grid three-cols">
                <label class="field-item">
                  <span>模型 (model)</span>
                  <select
                    v-model="klingVideo.model"
                    class="input-field compact-input"
                    data-testid="kling-vid-model"
                  >
                    <option v-for="m in klingOptions.videoModels" :key="m" :value="m">{{ m }}</option>
                  </select>
                </label>
                <label class="field-item">
                  <span>分辨率 (resolution)</span>
                  <select
                    v-model="klingVideo.resolution"
                    class="input-field compact-input"
                    data-testid="kling-vid-res"
                  >
                    <option v-for="m in klingOptions.videoResolutions" :key="m" :value="m">{{ m }}</option>
                  </select>
                </label>
                <label class="field-item">
                  <span>时长 (duration: 3–15s)</span>
                  <input
                    v-model.number="klingVideo.duration"
                    class="input-field compact-input"
                    type="number"
                    min="3"
                    max="15"
                    step="1"
                    data-testid="kling-vid-duration"
                  />
                </label>
              </div>
              <label v-if="klingVideo.model !== 'kling-4.0'" class="check-row">
                <input v-model="klingVideo.multi_shot" type="checkbox" />
                <span>启用多镜头 (multi_shot)</span>
              </label>
            </template>

            <!-- 高级 JSON 扩展 -->
            <div class="advanced-box">
              <button class="link-btn" type="button" @click="advancedOpen = !advancedOpen">
                {{ advancedOpen ? "▾ 收起高级自定义 JSON" : "▸ 展开高级自定义 JSON（可选）" }}
              </button>
              <div v-if="advancedOpen" class="advanced-content">
                <template v-if="provider === 'comfyui'">
                  <p class="field-hint">
                    可选：直接粘贴完整的 ComfyUI API Workflow JSON 覆盖默认节点图。支持
                    <code>&#123;&#123;PRIMARY_IMAGE&#125;&#125;</code> 与 <code>&#123;&#123;SECONDARY_IMAGE&#125;&#125;</code> 占位符自动替换为本次上传文件名。
                  </p>
                  <textarea
                    v-if="mediaType === 'image'"
                    v-model="advancedJson.comfyImage"
                    class="input-field mono-input"
                    rows="6"
                    placeholder='留空则按上方表单组装标准工作流，例如 {"reference": {"class_type": "LoadImage", ...}}'
                  />
                  <textarea
                    v-else
                    v-model="advancedJson.comfyVideo"
                    class="input-field mono-input"
                    rows="6"
                    placeholder="留空则按上方表单组装标准视频工作流"
                  />
                </template>
                <template v-else>
                  <p class="field-hint">
                    {{
                      mediaType === "image"
                        ? klingImage.model_name === "kling-4.0"
                          ? "可选：合并到可灵 /image-generation/kling-4.0 请求体（settings 字段会合并到 settings 内，其余字段合入顶层）。"
                          : "可选：合并到可灵 /v1/images/omni-image 请求体顶层的额外 JSON 字段。"
                        : "可选：合并到可灵视频接口 settings 对象中的额外 JSON 字段（例如 cfg_scale、sound 等）。"
                    }}
                  </p>
                  <textarea
                    v-if="mediaType === 'image'"
                    v-model="advancedJson.klingImage"
                    class="input-field mono-input"
                    rows="4"
                    placeholder='例如 {"negative_prompt": "..."}'
                  />
                  <textarea
                    v-else
                    v-model="advancedJson.klingVideo"
                    class="input-field mono-input"
                    rows="4"
                    placeholder='例如 {"cfg_scale": 0.5}'
                  />
                </template>
              </div>
            </div>
            <GenerationOptionSave
              :key="optionsKey"
              label="参数"
              :names="Object.keys(generationOptions?.named.params ?? {})"
              :active-note="activeOptionNote"
              :debug-only="isMulti"
              :customized="Boolean(generationOptions?.custom_params)"
              :busy="optionsBusy"
              :save="(name) => handleSaveOption('params', name)"
              :reset="() => handleResetOption('params')"
              @choose="selectSavedOption('params', $event)"
            />
            <p v-if="saveErrors.params" class="error-text" role="alert">{{ saveErrors.params }}</p>
          </section>

          <footer class="submit-bar" data-testid="debug-submit-bar">
            <p v-if="submitError" class="error-text" role="alert" data-testid="debug-submit-error">{{ submitError }}</p>
            <button
              class="btn btn-primary submit-btn"
              type="submit"
              :disabled="optionsBusy"
              data-testid="debug-submit-btn"
            >
              {{
                submitting
                  ? "正在提交…"
                  : `提交 ${provider === "comfyui" ? "ComfyUI" : "可灵"} ${mediaType === "image" ? "图片" : "视频"}生成`
              }}
            </button>
          </footer>
        </form>

        <!-- 右栏：预览结果与历史记录 -->
        <aside class="debug-panel result-panel">
          <!-- 当前选中任务结果 -->
          <section class="card-section preview-card">
            <div class="section-head">
              <h2>结果预览与验收</h2>
              <div v-if="selectedRun" class="head-actions">
                <span class="pill-tag" :class="selectedRun.status === 'ready' ? 'success' : selectedRun.status === 'failed' ? 'danger' : 'info'">
                  {{ statusText(selectedRun.status) }}
                </span>
                <button
                  v-if="isActiveRun(selectedRun)"
                  class="btn btn-danger btn-sm"
                  type="button"
                  data-testid="debug-cancel-btn"
                  :disabled="isKlingRemoteRun(selectedRun)"
                  @click="handleCancelRun(selectedRun)"
                >
                  {{ isKlingRemoteRun(selectedRun) ? "远端任务无法取消" : "取消任务" }}
                </button>
                <button
                  class="btn btn-soft btn-sm"
                  type="button"
                  data-testid="debug-restore-btn"
                  @click="restoreRunToForm(selectedRun)"
                >
                  参数回填
                </button>
              </div>
            </div>

            <div v-if="!selectedRun" class="empty-preview">
              <p>暂无调试任务</p>
              <span>在左侧调整分支、模型、提示词与参数后点击提交，即可在此实时查看结果与请求详情。</span>
            </div>

            <div v-else class="run-detail">
              <div class="run-meta-strip">
                <span><strong>分支：</strong>{{ selectedRun.provider === "comfyui" ? "ComfyUI" : "可灵 Kling" }}</span>
                <span><strong>类型：</strong>{{ selectedRun.media_type === "image" ? "图片" : "视频" }}</span>
                <span><strong>耗时：</strong>{{ formatElapsed(selectedRun.elapsed_ms) }}</span>
                <span v-if="selectedRun.remote_task_id"><strong>远端 ID：</strong><code>{{ selectedRun.remote_task_id }}</code></span>
              </div>

              <div v-if="selectedRun.status === 'queued' || selectedRun.status === 'running'" class="progress-block">
                <div class="progress-label">
                  <span>{{ stageText(selectedRun.stage) }}</span>
                  <strong>{{ selectedRun.progress }}%</strong>
                </div>
                <div class="progress-track">
                  <div class="progress-fill" :style="{ width: `${selectedRun.progress}%` }" />
                </div>
              </div>

              <p v-if="selectedRun.error_message" class="error-box" role="alert">
                {{ selectedRun.error_message }}
              </p>

              <!-- 产出展示 -->
              <div v-if="selectedRun.outputs.length > 0" class="outputs-grid">
                <article v-for="(out, idx) in selectedRun.outputs" :key="out.filename" class="output-item">
                  <template v-if="out.kind === 'image'">
                    <a :href="mediaUrl(out.url)" target="_blank" rel="noopener" class="output-media-wrap">
                      <img :src="mediaUrl(out.url)" :alt="`生成结果 ${idx + 1}`" />
                    </a>
                    <div class="output-spec">
                      <span>{{ out.width }}×{{ out.height }} · {{ out.format.toUpperCase() }} · {{ formatBytes(out.size_bytes) }}</span>
                      <a :href="mediaUrl(out.url)" :download="out.filename" class="link-btn">下载</a>
                    </div>
                    <div class="output-actions">
                      <button
                        class="chip-btn"
                        type="button"
                        data-testid="use-as-video-first"
                        @click="useOutputAsImage(selectedRun, out, 'video', 'primary')"
                      >
                        {{ isDesktop
                          ? selectedRun.preset === "desktop-drag-pose" ? "设为拖动首尾帧" : "设为待机首尾帧"
                          : "设为视频首帧" }}
                      </button>
                      <button
                        v-if="!isDesktop"
                        class="chip-btn"
                        type="button"
                        @click="useOutputAsImage(selectedRun, out, 'video', 'secondary')"
                      >
                        设为视频尾帧
                      </button>
                      <button
                        class="chip-btn"
                        type="button"
                        @click="useOutputAsImage(selectedRun, out, 'image', 'primary')"
                      >
                        {{ isDesktop && selectedRun.preset !== "desktop-drag-pose"
                          ? "用于生成拖动姿势图" : "设为生图主参考" }}
                      </button>
                    </div>
                  </template>

                  <template v-else>
                    <div class="output-media-wrap video-wrap">
                      <video
                        :key="out.url"
                        :src="mediaUrl(out.url)"
                        controls
                        autoplay
                        muted
                        playsinline
                        :loop="videoLoop"
                      />
                    </div>
                    <div class="output-spec">
                      <span>
                        {{ out.width }}×{{ out.height }} · {{ out.fps }} fps · {{ out.duration }}s ·
                        {{ out.aspect_ratio }} · {{ formatBytes(out.size_bytes) }}
                      </span>
                      <div class="slot-actions">
                        <label class="check-row small-check">
                          <input v-model="videoLoop" type="checkbox" />
                          <span>循环</span>
                        </label>
                        <a :href="mediaUrl(out.url)" :download="out.filename" class="link-btn">下载 MP4</a>
                      </div>
                    </div>
                  </template>
                </article>
              </div>

              <!-- 输入图对照 -->
              <div v-if="Object.keys(selectedRun.inputs).length > 0" class="inputs-strip">
                <div v-for="(inp, slot) in selectedRun.inputs" :key="slot" class="mini-input-card">
                  <img :src="mediaUrl(inp.url)" :alt="slot" />
                  <div>
                    <strong>{{ slot === "primary" ? "主图 / 首帧" : "副图 / 尾帧" }}</strong>
                    <span>{{ inp.label }}</span>
                  </div>
                </div>
              </div>

              <!-- 请求 Payload / Workflow 详情 -->
              <div class="payload-box">
                <div class="payload-head">
                  <button class="link-btn" type="button" @click="payloadExpanded = !payloadExpanded">
                    {{ payloadExpanded ? "▾ 收起实际请求与 Workflow JSON" : "▸ 查看实际请求与 Workflow JSON" }}
                  </button>
                  <button
                    class="link-btn"
                    type="button"
                    @click="copyJson(selectedRun.request_payload)"
                  >
                    复制请求 JSON
                  </button>
                </div>
                <pre v-if="payloadExpanded" class="json-viewer">{{ JSON.stringify(selectedRun.request_payload, null, 2) }}</pre>
              </div>
            </div>
          </section>

          <!-- 历史调试记录 -->
          <section class="card-section history-card">
            <div class="section-head">
              <h2>调试历史 ({{ filteredRuns.length }})</h2>
              <div class="history-filters">
                <select v-model="filterProvider" class="input-field compact-input" aria-label="按分支筛选">
                  <option value="all">全部分支</option>
                  <option value="comfyui">ComfyUI</option>
                  <option value="kling">可灵</option>
                </select>
                <select v-model="filterMedia" class="input-field compact-input" aria-label="按媒体类型筛选">
                  <option value="all">全部类型</option>
                  <option value="image">图片</option>
                  <option value="video">视频</option>
                </select>
              </div>
            </div>

            <div v-if="filteredRuns.length === 0" class="empty-history">暂无匹配的历史记录</div>
            <ul v-else class="history-list">
              <li
                v-for="item in filteredRuns"
                :key="item.id"
                class="history-item"
                :class="{ active: selectedRun?.id === item.id }"
                :data-testid="`debug-run-${item.id}`"
                @click="selectedRunId = item.id"
              >
                <div class="history-main">
                  <div class="history-tags">
                    <span class="mini-tag" :class="item.provider">{{ item.provider === "comfyui" ? "ComfyUI" : "Kling" }}</span>
                    <span class="mini-tag">{{ item.media_type === "image" ? "图" : "视频" }}</span>
                    <span class="mini-tag status" :class="item.status">{{ statusText(item.status) }}</span>
                    <span class="history-time">{{ formatElapsed(item.elapsed_ms) }}</span>
                  </div>
                  <div class="history-title">{{ item.preset_label || item.id.slice(0, 8) }}</div>
                  <div class="history-prompt">{{ String(item.params?.prompt || "").slice(0, 64) }}</div>
                </div>
                <button
                  class="icon-del-btn"
                  type="button"
                  title="删除记录"
                  aria-label="删除记录"
                  :disabled="isActiveRun(item) && isKlingRemoteRun(item)"
                  @click.stop="handleDeleteRun(item)"
                >
                  ×
                </button>
              </li>
            </ul>
          </section>
        </aside>
      </div>
    </div>

    <!-- Datalist 候选模型与参数建议 -->
    <datalist id="dl-comfy-img-unet">
      <option v-for="m in mergedComfyOptions.imageUnets" :key="m" :value="m" />
    </datalist>
    <datalist id="dl-comfy-vid-unet">
      <option v-for="m in mergedComfyOptions.videoUnets" :key="m" :value="m" />
    </datalist>
    <datalist id="dl-comfy-lora">
      <option v-for="m in mergedComfyOptions.loras" :key="m" :value="m" />
    </datalist>
    <datalist id="dl-comfy-clip">
      <option v-for="m in mergedComfyOptions.clips" :key="m" :value="m" />
    </datalist>
    <datalist id="dl-comfy-img-vae">
      <option v-for="m in mergedComfyOptions.imageVaes" :key="m" :value="m" />
    </datalist>
    <datalist id="dl-comfy-vid-vae">
      <option v-for="m in mergedComfyOptions.videoVaes" :key="m" :value="m" />
    </datalist>
    <datalist id="dl-comfy-sampler">
      <option v-for="m in mergedComfyOptions.samplers" :key="m" :value="m" />
    </datalist>
    <datalist id="dl-comfy-scheduler">
      <option v-for="m in mergedComfyOptions.schedulers" :key="m" :value="m" />
    </datalist>
    <datalist id="dl-comfy-dtype">
      <option v-for="m in mergedComfyOptions.weightDtypes" :key="m" :value="m" />
    </datalist>
  </section>
</template>

<style scoped>
.debug-stage {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 54px 20px max(140px, calc(236 * var(--mastergo-unit)));
  user-select: text;
  -webkit-user-select: text;
}

.debug-lock-card {
  width: min(100%, 440px);
  margin: clamp(24px, 10vh, 110px) auto 0;
  padding: 28px;
  border-radius: var(--radius-xl);
  border: 1px solid var(--border-white);
  background: #f9fbff;
  box-shadow: var(--shadow-card);
  display: grid;
  gap: 20px;
}

.debug-lock-header {
  display: flex;
  align-items: center;
  gap: 14px;
}

.debug-lock-header h1,
.topbar-title-group h1 {
  margin: 0;
  font-size: clamp(20px, 2vw, 28px);
}

.lock-form {
  display: grid;
  gap: 12px;
}

.debug-shell {
  width: min(100%, 1520px);
  margin: 0 auto;
  display: grid;
  gap: 16px;
}

.debug-topbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  padding: 16px 22px;
  border-radius: 24px;
  background: rgba(249, 251, 255, 0.92);
  border: 1px solid var(--border-white);
  box-shadow: var(--shadow-card);
}

.topbar-title-group {
  display: flex;
  align-items: center;
  gap: 14px;
}

.debug-back {
  width: 36px;
  height: 36px;
}

.debug-back img {
  width: 16px;
  height: 16px;
}

.topbar-switchers {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.segment-group,
.mini-segment {
  display: inline-flex;
  flex-wrap: wrap;
  padding: 4px;
  border-radius: 12px;
  background: var(--surface-input);
  gap: 4px;
}

.segment-group button,
.mini-segment button {
  padding: 7px 14px;
  border-radius: 9px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
}

.mini-segment button {
  padding: 5px 10px;
  font-size: 12.5px;
}

.segment-group button[aria-pressed="true"],
.mini-segment button[aria-pressed="true"] {
  background: #ffffff;
  color: var(--text-primary);
  box-shadow: 0 2px 6px rgba(18, 22, 40, 0.12);
}

.debug-workspace {
  display: grid;
  grid-template-columns: minmax(0, 1.15fr) minmax(0, 0.95fr);
  gap: 16px;
  align-items: start;
}

.debug-panel {
  display: grid;
  gap: 14px;
  min-width: 0;
}

.card-section {
  background: rgba(249, 251, 255, 0.94);
  border: 1px solid var(--border-white);
  border-radius: 22px;
  padding: 16px 18px;
  box-shadow: 0 10px 28px rgba(42, 85, 148, 0.1);
  display: grid;
  gap: 12px;
  min-width: 0;
}

.section-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.section-head h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
}

.production-provider {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: var(--text-secondary);
}

.badge-hint {
  font-size: 12px;
  color: var(--text-muted);
}

.preset-row,
.endpoint-bar,
.size-shortcuts,
.head-actions,
.slot-actions,
.history-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.endpoint-bar input {
  flex: 1;
  min-width: 210px;
}

.compact-input {
  padding: 7px 11px;
  border-radius: 10px;
  font-size: 13px;
}

.mono-input {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12.5px;
}

.check-row {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  color: var(--text-primary);
  cursor: pointer;
}

.small-check {
  font-size: 12px;
  color: var(--text-secondary);
}

.image-pickers {
  display: grid;
  gap: 12px;
}

.image-pickers.two-cols {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.image-slot {
  display: grid;
  gap: 8px;
  padding: 10px;
  border-radius: 14px;
  background: #f1f5fc;
  min-width: 0;
}

.slot-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12.5px;
}

.thumb-box {
  height: 132px;
  border-radius: 10px;
  background: #e4ebf7;
  border: 1px dashed rgba(18, 22, 40, 0.16);
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  cursor: pointer;
}

.thumb-box img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}

.thumb-placeholder {
  font-size: 12px;
  color: var(--text-muted);
  text-align: center;
  padding: 0 12px;
}

.slot-caption {
  font-size: 12px;
  color: var(--text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.prompt-textarea {
  min-height: 120px;
  max-height: 45vh;
  resize: vertical;
  line-height: 1.55;
  font-size: 13.5px;
}

.prompt-options {
  display: grid;
  gap: 8px;
}

.char-counter {
  font-size: 12px;
  color: var(--text-muted);
}

.char-counter.warn {
  color: #b91c1c;
  font-weight: 600;
}

.param-grid {
  display: grid;
  gap: 10px;
}

.param-grid.two-cols {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}

.param-grid.three-cols {
  grid-template-columns: repeat(3, minmax(0, 1fr));
}

.param-grid.four-cols {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}

.field-item {
  display: grid;
  gap: 5px;
  min-width: 0;
}

.field-item > span {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.size-shortcuts {
  font-size: 12px;
  color: var(--text-secondary);
}

.chip-btn {
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  background: #e6effc;
  color: #1f4e99;
}

.chip-btn:hover {
  background: #d5e5fb;
}

.link-btn {
  font-size: 12px;
  font-weight: 600;
  color: #2563eb;
  padding: 2px 4px;
  text-decoration: none;
}

.link-btn:hover {
  text-decoration: underline;
}

.danger-link {
  color: #b91c1c;
}

.advanced-box {
  border-top: 1px solid var(--border-subtle);
  padding-top: 8px;
  display: grid;
  gap: 8px;
}

.advanced-content {
  display: grid;
  gap: 6px;
}

.field-hint {
  margin: 0;
  font-size: 12px;
  color: var(--text-secondary);
}

.submit-bar {
  position: fixed;
  left: 50%;
  bottom: max(56px, calc(144 * var(--mastergo-unit)));
  transform: translateX(-50%);
  z-index: 38;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 8px 12px;
  width: max-content;
  max-width: min(calc(100vw - 32px), 760px);
  padding: 8px 10px;
  border-radius: 26px;
  background: rgba(249, 251, 255, 0.88);
  backdrop-filter: blur(18px);
  -webkit-backdrop-filter: blur(18px);
  border: 1px solid var(--border-white);
  box-shadow: 0 14px 34px rgba(18, 28, 79, 0.2);
}

.submit-bar .error-text {
  padding-inline: 8px;
  font-weight: 600;
  text-align: center;
}

.submit-btn {
  flex-shrink: 0;
  min-width: 210px;
}

.error-text {
  margin: 0;
  font-size: 13px;
  color: #b91c1c;
}

.error-box {
  margin: 0;
  padding: 10px 12px;
  border-radius: 12px;
  background: rgba(226, 79, 79, 0.12);
  color: #991b1b;
  font-size: 13px;
  word-break: break-word;
}

.empty-preview,
.empty-history {
  padding: 28px 16px;
  text-align: center;
  color: var(--text-secondary);
  font-size: 13px;
}

.empty-preview p {
  margin: 0 0 6px;
  font-weight: 600;
  color: var(--text-primary);
}

.run-detail {
  display: grid;
  gap: 12px;
}

.run-meta-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 16px;
  font-size: 12.5px;
  color: var(--text-secondary);
}

.run-meta-strip code {
  font-size: 11.5px;
  background: #ebf1fa;
  padding: 1px 6px;
  border-radius: 6px;
}

.progress-block {
  display: grid;
  gap: 6px;
}

.progress-label {
  display: flex;
  justify-content: space-between;
  font-size: 12.5px;
}

.progress-track {
  height: 8px;
  border-radius: 999px;
  background: #e2eaf6;
  overflow: hidden;
}

.progress-fill {
  height: 100%;
  background: linear-gradient(90deg, #4981f2, #66b2ff);
  transition: width 0.25s ease;
}

.outputs-grid {
  display: grid;
  gap: 12px;
}

.output-item {
  border-radius: 14px;
  background: #eff4fc;
  padding: 10px;
  display: grid;
  gap: 8px;
}

.output-media-wrap {
  display: block;
  border-radius: 10px;
  overflow: hidden;
  background: #0f172a;
}

.output-media-wrap img,
.output-media-wrap video {
  display: block;
  width: 100%;
  max-height: 380px;
  object-fit: contain;
}

.output-spec {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: var(--text-secondary);
}

.output-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.inputs-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 8px;
}

.mini-input-card {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px;
  border-radius: 12px;
  background: #f1f5fc;
  min-width: 0;
}

.mini-input-card img {
  width: 48px;
  height: 48px;
  border-radius: 8px;
  object-fit: cover;
  background: #dce5f2;
  flex-shrink: 0;
}

.mini-input-card div {
  display: grid;
  gap: 2px;
  min-width: 0;
  font-size: 12px;
}

.mini-input-card span {
  color: var(--text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.payload-box {
  border-top: 1px solid var(--border-subtle);
  padding-top: 8px;
  display: grid;
  gap: 8px;
}

.payload-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.json-viewer {
  margin: 0;
  padding: 10px 12px;
  border-radius: 10px;
  background: #141b2d;
  color: #e2e8f0;
  font-size: 11.5px;
  line-height: 1.45;
  max-height: 320px;
  overflow: auto;
  white-space: pre-wrap;
  word-break: break-all;
}

.history-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 8px;
  max-height: 360px;
  overflow: auto;
}

.history-item {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 12px;
  background: #f1f5fc;
  border: 1.5px solid transparent;
  cursor: pointer;
}

.history-item:hover {
  background: #e7effc;
}

.history-item.active {
  background: #e4efff;
  border-color: #4981f2;
}

.history-main {
  display: grid;
  gap: 4px;
  min-width: 0;
}

.history-tags {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
}

.mini-tag {
  font-size: 11px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 999px;
  background: #dce6f7;
  color: #264270;
}

.mini-tag.comfyui {
  background: #dff3ff;
  color: #0369a1;
}

.mini-tag.kling {
  background: #ede9fe;
  color: #6d28d9;
}

.mini-tag.status.ready {
  background: rgba(33, 170, 76, 0.16);
  color: #15803d;
}

.mini-tag.status.failed {
  background: rgba(226, 79, 79, 0.16);
  color: #b91c1c;
}

.mini-tag.status.running,
.mini-tag.status.queued {
  background: rgba(73, 129, 242, 0.18);
  color: #1d4ed8;
}

.history-time {
  font-size: 11px;
  color: var(--text-muted);
}

.history-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.history-prompt {
  font-size: 12px;
  color: var(--text-secondary);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.icon-del-btn {
  width: 24px;
  height: 24px;
  border-radius: 6px;
  color: var(--text-muted);
  font-size: 16px;
  line-height: 1;
  flex-shrink: 0;
}

.icon-del-btn:hover {
  background: rgba(226, 79, 79, 0.16);
  color: #b91c1c;
}

@media (max-width: 1080px) {
  .debug-workspace {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 680px) {
  .debug-stage {
    padding-inline: 10px;
  }
  .image-pickers.two-cols,
  .param-grid.two-cols,
  .param-grid.three-cols,
  .param-grid.four-cols {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
