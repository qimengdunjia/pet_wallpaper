// 文件用途：定义网页 Demo 页面状态及后端返回的档案、任务和素材结构。
export type Species = "cat" | "dog";
export type Gender = "弟弟" | "妹妹" | "未设置";
export type HotzoneSlot = "left" | "center" | "right";
export type DrivingMode = "parked" | "driving";
export type ProviderMode = "mock" | "kling" | "comfyui";
export type ActionSlot = "idle" | HotzoneSlot;
export type RouteView =
  | "welcome"
  | "home"
  | "onboarding-species"
  | "onboarding-upload"
  | "onboarding-decoration"
  | "generating"
  | "wallpaper"
  | "desktop-pets"
  | "debug";

export type DesktopPetSpecies = Species | "bird";
export type DesktopPetMotion = "idle" | "music" | "click" | "drag";

export interface DesktopPet {
  id: string;
  name: string; // 自定义桌宠沿用车机壁纸的宠物档案名
  species: DesktopPetSpecies;
  image_url: string; // 图像模型生成的待机图
  drag_pose_url: string; // 图像模型生成的拖动首尾帧
  videos: Record<DesktopPetMotion, string>; // 按触发状态读取带透明通道的视频
}

export interface DesktopPetJob {
  id: string;
  pet_id: string;
  status: "queued" | "running" | "ready" | "failed";
  completed_steps: number; // 已生成并验收的素材数
  total_steps: number;
  error_message: string | null;
}

export type DecorationBackground = "cream" | "pink" | "blue" | "lavender";
export type DecorationAccessory = "none" | "bow-tie" | "bandana" | "glasses" | "santa-hat";

export interface DecorationChoice {
  background: DecorationBackground;
  accessory: DecorationAccessory;
}

export interface ImageAssetMeta {
  url: string;
  format: string;
  mime: string;
  width: number;
  height: number;
  size_bytes: number;
}

export interface VideoAssetMeta {
  url: string;
  format: string;
  mime: string;
  width: number;
  height: number;
  fps: number;
  duration: number;
  aspect_ratio: string;
  size_bytes: number;
}

type TransitionVideoMeta = VideoAssetMeta & {
  sha256?: string; // 过场素材的内容版本，旧清单可以省略。
  mse_codec?: string; // 分片 MP4 的编码标识，用于连续播放。
};

export interface AssetVersionManifest {
  version_id: string;
  version_number: number;
  created_at: string;
  idle_image: ImageAssetMeta;
  idle_video?: VideoAssetMeta | null;
  actions: Record<HotzoneSlot, VideoAssetMeta>;
}

export interface GenerationJob {
  id: string;
  pet_id: string;
  idempotency_key: string;
  provider: string;
  status: "queued" | "generating" | "awaiting_decoration" | "ready" | "failed" | "cancelled";
  stage: string;
  progress: number;
  version_id: string | null;
  error_message: string | null;
  assets: AssetVersionManifest | null;
  staged?: boolean; // 是否需要先经过正面照与装扮确认。
  decoration?: DecorationChoice | null;
  preview_url?: string | null;
  created_at: string;
  updated_at: string;
}

export interface PetProfile {
  id: string;
  species: Species;
  name: string;
  gender: Gender;
  breed: string;
  is_default?: boolean;
  original_photo_url: string | null;
  active_version_id: string | null;
  latest_job_id: string | null;
  active_assets: AssetVersionManifest | null;
  latest_job: GenerationJob | null;
  created_at: string;
  updated_at: string;
}

export interface CurrentWallpaper {
  pet_id: string;
  version_id: string;
  updated_at: string;
  pet: PetProfile;
  assets: AssetVersionManifest;
}

export interface AppConfig {
  seat_key_url?: string; // 由服务端与站点连接策略一起下发的按键地址。
  provider: ProviderMode;
  mock_controls_enabled: boolean;
  default_mock_delay_seconds: number;
  max_upload_mb: number;
  decoration_backgrounds?: Record<DecorationBackground, string>;
  transitions: {
    intro: TransitionVideoMeta | null;
    loop: TransitionVideoMeta | null;
  };
  sample_uploads: {
    cat: string;
    dog: string;
  };
  default_wallpaper?: CurrentWallpaper | null;
}

export type DebugProvider = "comfyui" | "kling";
export type DebugMediaType = "image" | "video";
export type DebugScene = "wallpaper" | "desktop";
export type DebugSpecies = DesktopPetSpecies | "multi"; // 多宠同框仅用于壁纸调试。
export interface ProductionProviders {
  wallpaper: ProviderMode; // 网页壁纸使用的实际供应商，启动配置可指定模拟模式。
  desktop: DebugProvider; // 桌宠使用的实际供应商。
}
export type DebugPreset =
  | "portrait" | "idle" | "idle-video" | "left" | "center" | "right"
  | "poke" | "belly-rub" | "lick-left-paw" | "lick-right-paw" | "yarn-ball" | "cat-teaser"
  | "desktop-idle" | "desktop-drag-pose" | "desktop-idle-video" | "desktop-music" | "desktop-click" | "desktop-drag";
export type DebugRunStatus = "queued" | "running" | "ready" | "failed" | "cancelled";

export interface ComfyUIImageParams {
  base_url: string;
  prompt: string;
  auto_prefix_prompt: boolean;
  width: number;
  height: number;
  seed: number;
  steps: number;
  cfg: number;
  sampler_name: string;
  scheduler: string;
  denoise: number;
  unet_name: string;
  weight_dtype: string;
  clip_name: string;
  clip_type: string;
  clip_device: string;
  vae_name: string;
  flatten_secondary_rgba: boolean;
  custom_workflow?: Record<string, unknown> | null;
}

export interface ComfyUIVideoParams {
  base_url: string;
  prompt: string;
  wrap_timeline: boolean;
  soundscape: string;
  non_diegetic_music: string;
  use_same_last_frame: boolean;
  sample_width: number;
  sample_height: number;
  output_width: number;
  output_height: number;
  fps: number;
  duration_seconds: number;
  model_frames: number | null;
  seed: number | null; // 留空时壁纸视频按任务生成 Seed。
  sampler_name: string;
  sigmas: string;
  upscale_method: string;
  crop: string;
  resample_strategy: string;
  unet_name: string;
  weight_dtype: string;
  lora_name: string;
  lora_strength: number;
  clip_name: string;
  clip_type: string;
  clip_device: string;
  vae_name: string;
  custom_workflow?: Record<string, unknown> | null;
}

export interface KlingImageParams {
  prompt: string;
  auto_format_prompt: boolean;
  model_name: string;
  resolution: string;
  aspect_ratio: string;
  n: number;
  result_type: string;
  flatten_secondary_rgba: boolean;
  extra_payload?: Record<string, unknown> | null;
}

export interface KlingVideoParams {
  prompt: string;
  auto_format_prompt: boolean;
  model: string;
  resolution: string;
  duration: number;
  last_frame_mode: "same" | "custom" | "none";
  multi_shot: boolean;
  extra_settings?: Record<string, unknown> | null;
}

export interface DebugSampleSource {
  id: string;
  label: string;
  url: string;
}

export interface DebugMeta {
  production_providers?: ProductionProviders;
  comfyui: {
    default_base_url: string;
    endpoints: string[];
    image_defaults: ComfyUIImageParams;
    video_defaults: ComfyUIVideoParams;
    suggested_models: {
      image_unets: string[];
      video_unets: string[];
      loras: string[];
      clips: string[];
      image_vaes: string[];
      video_vaes: string[];
      samplers: string[];
      schedulers: string[];
      weight_dtypes: string[];
      upscale_methods: string[];
      crops: string[];
    };
  };
  kling: {
    api_key_configured: boolean;
    base_url: string;
    image_defaults: KlingImageParams;
    video_defaults: KlingVideoParams;
    suggested_models: {
      image_models: string[];
      image_resolutions: string[];
      aspect_ratios: string[];
      result_types: string[];
      video_models: string[];
      video_resolutions: string[];
    };
  };
  samples: DebugSampleSource[];
  backgrounds: Array<{ id: DecorationBackground; label: string; color: string }>;
  accessories: Array<{
    id: DecorationAccessory;
    label: string;
    source: string | null;
    thumbnail_url: string | null;
  }>;
  prompts: Record<Species, Record<ActionSlot | "image", string>>;
  portrait_size: { width: number; height: number };
}

export interface ComfyUIInfoResponse {
  online: boolean;
  endpoint: string;
  error?: string;
  devices?: Array<{
    name: string;
    type: string;
    vram_total_mb: number;
    vram_free_mb: number;
  }>;
  models?: {
    unets: string[];
    weight_dtypes: string[];
    clips: string[];
    clip_types: string[];
    vaes: string[];
    loras: string[];
    samplers: string[];
    schedulers: string[];
  };
}

export interface DebugMediaInput {
  filename: string;
  label: string;
  url: string;
  source_ref: string;
}

export interface DebugMediaOutput {
  kind: "image" | "video";
  filename: string;
  url: string;
  source_ref?: string;
  remote_filename?: string;
  format: string;
  mime: string;
  width: number;
  height: number;
  size_bytes: number;
  fps?: number;
  duration?: number;
  aspect_ratio?: string;
}

export interface DebugRun {
  id: string;
  provider: DebugProvider;
  media_type: DebugMediaType;
  scene?: DebugScene; // 未标记场景的历史任务使用壁纸调试台。
  preset?: DebugPreset | null; // 用途随任务保存，供回填与复用。
  species?: DebugSpecies | null; // 旧任务没有主体选项。
  preset_label: string;
  status: DebugRunStatus;
  stage: string;
  progress: number;
  endpoint: string;
  remote_task_id: string | null;
  params: Record<string, unknown>;
  request_payload: Record<string, unknown>;
  inputs: Record<string, DebugMediaInput>;
  outputs: DebugMediaOutput[];
  error_message: string | null;
  elapsed_ms: number | null;
  created_at: string;
  updated_at: string;
}

export interface GenerationOptions {
  prompt: string;
  source_prompt: string; // 供应商格式化前的原文。
  params: Record<string, unknown>;
  label: string;
  custom_prompt?: boolean;
  custom_params?: boolean;
  named: {
    prompt: Record<string, string>;
    params: Record<string, Record<string, unknown>>;
  };
}
