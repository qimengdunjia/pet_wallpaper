// 文件用途：封装网页 Demo 的同源接口，包含宠物档案、生成任务和调试台管理。
import type {
  AppConfig,
  ComfyUIInfoResponse,
  CurrentWallpaper,
  DebugMediaType,
  DebugMeta,
  DebugPreset,
  DebugProvider,
  DebugRun,
  DebugScene,
  DebugSpecies,
  DecorationChoice,
  DesktopPet,
  DesktopPetJob,
  DesktopPetSpecies,
  Gender,
  GenerationJob,
  PetProfile,
  GenerationOptions,
  KlingVideoParams,
  ProductionProviders,
  Species,
} from "@/types";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

function getSessionHeader(): Record<string, string> {
  if (typeof window === "undefined") return {};
  const params = new URLSearchParams(window.location.search);
  const override = params.get("session")?.trim();
  return override ? { "X-Demo-Session": override } : {};
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers || {});
  const sessionHeaders = getSessionHeader();
  for (const [k, v] of Object.entries(sessionHeaders)) {
    headers.set(k, v);
  }
  const res = await fetch(url, {
    credentials: "same-origin",
    ...init,
    headers,
  });
  let payload: Record<string, unknown> | null = null;
  try {
    payload = (await res.json()) as Record<string, unknown>;
  } catch {
    payload = null;
  }
  if (!res.ok) {
    const detail =
      payload && typeof payload.detail === "string"
        ? payload.detail
        : `请求失败 (${res.status})`;
    throw new ApiError(res.status, detail);
  }
  return payload as T;
}

export function createIdempotencyKey(prefix = "gen"): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return `${prefix}-${crypto.randomUUID()}`;
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

/** 读取 Demo 配置，并按素材内容版本更新过场地址，供预加载和播放器共用。 */
export async function fetchConfig(): Promise<AppConfig> {
  const config = await requestJson<AppConfig>("/api/config");
  for (const video of [config.transitions?.intro, config.transitions?.loop]) {
    if (!video?.sha256) continue;
    const separator = video.url.includes("?") ? "&" : "?";
    video.url += `${separator}v=${encodeURIComponent(video.sha256)}`;
  }
  return config;
}

/** 用设置密码换取调试台短期访问令牌。 */
export function unlockGenerationSettings(password: string): Promise<{ token: string }> {
  return requestJson("/api/settings/unlock", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password }),
  });
}

export async function fetchPets(): Promise<PetProfile[]> {
  const data = await requestJson<{ pets: PetProfile[] }>("/api/pets");
  return data.pets;
}

/** 读取当前会话的已发布桌宠素材和生成任务。 */
export function fetchDesktopPets() {
  return requestJson<{ pets: DesktopPet[]; jobs: DesktopPetJob[] }>("/api/desktop-pets");
}

/** 用上传照片或壁纸档案原照识别物种，返回与档案的匹配结果。 */
export function recognizeDesktopPet(petId: string, photo: File | null) {
  const body = new FormData();
  if (photo) body.set("photo", photo);
  return requestJson<{ species: DesktopPetSpecies; matches_profile: boolean }>(
    `/api/desktop-pets/${encodeURIComponent(petId)}/recognize`,
    { method: "POST", body },
  );
}

/** 为档案或内置预设提交模型生成，返回已接受的任务。requestKey 用于网络重试。 */
export async function generateDesktopPet(petId: string, photo: File | null, requestKey: string): Promise<DesktopPetJob> {
  const body = new FormData();
  if (photo) body.set("photo", photo);
  body.set("request_key", requestKey);
  const data = await requestJson<{ job: DesktopPetJob }>(`/api/desktop-pets/${encodeURIComponent(petId)}`, {
    method: "POST",
    body,
  });
  return data.job;
}

export async function createPet(input: {
  species: Species;
  name?: string;
  gender?: Gender;
  breed?: string;
}): Promise<PetProfile> {
  const data = await requestJson<{ pet: PetProfile }>("/api/pets", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
  return data.pet;
}

export async function updatePet(
  petId: string,
  input: { name?: string; gender?: Gender; breed?: string },
): Promise<PetProfile> {
  const data = await requestJson<{ pet: PetProfile }>(`/api/pets/${encodeURIComponent(petId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input),
  });
  return data.pet;
}

export function deletePet(petId: string): Promise<{ deleted_pet_id: string; was_current: boolean }> {
  return requestJson<{ deleted_pet_id: string; was_current: boolean }>(
    `/api/pets/${encodeURIComponent(petId)}`,
    { method: "DELETE" },
  );
}

/** 上传照片或从指定失败任务重试，返回宠物和提交后的任务快照。 */
export async function submitGeneration(input: {
  petId: string;
  idempotencyKey: string;
  photo?: File | Blob | null;
  mockDelaySeconds?: number;
  mockFail?: boolean;
  mockFailStage?: string;
  mockFailMessage?: string;
  requireDecoration?: boolean;
  retryFromJobId?: string;
}): Promise<{ reused: boolean; job: GenerationJob; pet?: PetProfile }> {
  const form = new FormData();
  form.append("pet_id", input.petId);
  form.append("idempotency_key", input.idempotencyKey);
  if (input.requireDecoration) form.append("require_decoration", "true");
  if (input.retryFromJobId) form.append("retry_from_job_id", input.retryFromJobId);
  if (input.photo) {
    const filename = input.photo instanceof File ? input.photo.name : "pet-photo.jpg";
    form.append("photo", input.photo, filename);
  }
  if (input.mockDelaySeconds !== undefined) {
    form.append("mock_delay_seconds", String(input.mockDelaySeconds));
  }
  if (input.mockFail) {
    form.append("mock_fail", "true");
    if (input.mockFailStage) form.append("mock_fail_stage", input.mockFailStage);
    if (input.mockFailMessage) form.append("mock_fail_message", input.mockFailMessage);
  }
  return requestJson<{ reused: boolean; job: GenerationJob; pet?: PetProfile }>("/api/generations", {
    method: "POST",
    body: form,
  });
}

/** 一次提交 choices 中各宠物的选择，返回进入动画生成的任务。 */
export async function confirmDecorations(
  choices: (DecorationChoice & { job_id: string })[],
): Promise<GenerationJob[]> {
  const { jobs } = await requestJson<{ jobs: GenerationJob[] }>("/api/generations/confirm", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ choices }),
  });
  return jobs;
}

/** 取消给定的未确认任务，返回其最新状态。 */
export async function cancelDecorations(jobIds: string[]): Promise<GenerationJob[]> {
  const { jobs } = await requestJson<{ jobs: GenerationJob[] }>("/api/generations/cancel-decoration", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ job_ids: jobIds }),
  });
  return jobs;
}

export async function fetchGenerations(): Promise<GenerationJob[]> {
  const data = await requestJson<{ jobs: GenerationJob[] }>("/api/generations");
  return data.jobs;
}

export async function fetchGeneration(jobId: string): Promise<GenerationJob> {
  const data = await requestJson<{ job: GenerationJob }>(`/api/generations/${encodeURIComponent(jobId)}`);
  return data.job;
}

export async function fetchCurrentWallpaper(): Promise<CurrentWallpaper | null> {
  const data = await requestJson<{ current: CurrentWallpaper | null }>("/api/current-wallpaper");
  return data.current;
}

export async function saveCurrentWallpaper(petId: string, versionId: string): Promise<CurrentWallpaper> {
  const data = await requestJson<{ current: CurrentWallpaper }>("/api/current-wallpaper", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pet_id: petId, version_id: versionId }),
  });
  return data.current;
}

/** 为调试媒体地址附加短期访问令牌，供 <img> / <video> 标签直接加载。 */
export function buildDebugMediaUrl(url: string, token: string): string {
  if (!token) return url;
  const separator = url.includes("?") ? "&" : "?";
  return `${url}${separator}token=${encodeURIComponent(token)}`;
}

/** 获取调试台默认模型、参数、预置提示词与参考图清单。 */
export function fetchDebugMeta(token: string): Promise<DebugMeta> {
  return requestJson<DebugMeta>("/api/debug/meta", {
    headers: { Authorization: `Bearer ${token}` },
  });
}

/** 将 scene 的实际生成切换到 provider，返回两个场景当前的供应商和模拟控制状态。 */
export function setProductionProvider(token: string, scene: DebugScene, provider: DebugProvider): Promise<{
  production_providers: ProductionProviders;
  mock_controls_enabled: boolean;
}> {
  return requestJson("/api/debug/production-provider", {
    method: "PUT",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify({ scene, provider }),
  });
}

type GenerationOptionsTarget = {
  provider: DebugProvider;
  media_type: DebugMediaType;
  preset: DebugPreset;
  species: DebugSpecies;
};

/** 读取指定选择的默认提示词、参数以及命名项。 */
export function fetchGenerationOptions(
  token: string,
  input: GenerationOptionsTarget & { accessory?: import("@/types").DecorationAccessory },
): Promise<GenerationOptions> {
  const { accessory, ...target } = input;
  const payload = accessory && accessory !== "none" ? { ...target, accessory } : target;
  return requestJson<GenerationOptions>("/api/debug/generation-options", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify(payload),
  });
}

/** 清除已保存的默认提示词或参数覆盖，恢复代码内置默认。 */
export function resetGenerationOption(
  token: string,
  input: GenerationOptionsTarget & { kind: "prompt" | "params"; accessory?: import("@/types").DecorationAccessory },
): Promise<GenerationOptions> {
  const { accessory, ...rest } = input;
  const payload = accessory && accessory !== "none" ? { ...rest, accessory } : rest;
  return requestJson<GenerationOptions>("/api/debug/generation-options/reset", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify(payload),
  });
}

/** 根据可灵模型和尾帧模式转换提示词，返回显示文本。 */
export function formatDebugPrompt(
  token: string,
  input: { prompt: string; media_type: DebugMediaType; model_name: string; last_frame_mode?: KlingVideoParams["last_frame_mode"] },
): Promise<{ prompt: string }> {
  return requestJson("/api/debug/prompt-format", {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify(input),
  });
}

/** 在指定用途单独保存提示词或参数，提供名称时保存为命名项。 */
export function saveGenerationOption(
  token: string,
  input: GenerationOptionsTarget & { name?: string } & ({ prompt: string } | { params: Record<string, unknown> }),
): Promise<GenerationOptions> {
  return requestJson("/api/debug/generation-options", {
    method: "PUT",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify(input),
  });
}

/** 探测 ComfyUI 服务连通性、GPU 设备及可用模型列表。 */
export function inspectDebugComfyUI(token: string, baseUrl: string): Promise<ComfyUIInfoResponse> {
  const qs = baseUrl.trim() ? `?base_url=${encodeURIComponent(baseUrl.trim())}` : "";
  return requestJson<ComfyUIInfoResponse>(`/api/debug/comfyui/info${qs}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
}

/** 列出当前会话的历史调试任务。 */
export async function fetchDebugRuns(token: string): Promise<DebugRun[]> {
  const data = await requestJson<{ runs: DebugRun[] }>("/api/debug/runs", {
    headers: { Authorization: `Bearer ${token}` },
  });
  return data.runs;
}

/** 查询单条调试任务最新状态。 */
export async function fetchDebugRun(token: string, runId: string): Promise<DebugRun> {
  const data = await requestJson<{ run: DebugRun }>(`/api/debug/runs/${encodeURIComponent(runId)}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  return data.run;
}

/** 提交新的 ComfyUI 或可灵图片/视频调试生成任务。 */
export async function submitDebugRun(
  token: string,
  input: {
    provider: DebugProvider;
    mediaType: DebugMediaType;
    scene?: DebugScene;
    preset?: DebugPreset;
    species?: DebugSpecies;
    params: Record<string, unknown>;
    presetLabel?: string;
    primaryFile?: File | null;
    primarySource?: string | null;
    secondaryFile?: File | null;
    secondarySource?: string | null;
  },
): Promise<DebugRun> {
  const form = new FormData();
  form.append("provider", input.provider);
  form.append("media_type", input.mediaType);
  if (input.scene) form.append("scene", input.scene);
  if (input.preset) form.append("preset", input.preset);
  if (input.species) form.append("species", input.species);
  form.append("params_json", JSON.stringify(input.params));
  if (input.presetLabel) form.append("preset_label", input.presetLabel);
  if (input.primaryFile) {
    form.append("primary_file", input.primaryFile, input.primaryFile.name);
  } else if (input.primarySource) {
    form.append("primary_source", input.primarySource);
  }
  if (input.secondaryFile) {
    form.append("secondary_file", input.secondaryFile, input.secondaryFile.name);
  } else if (input.secondarySource) {
    form.append("secondary_source", input.secondarySource);
  }
  const data = await requestJson<{ run: DebugRun }>("/api/debug/runs", {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
    body: form,
  });
  return data.run;
}

/** 取消正在执行的调试任务。 */
export async function cancelDebugRun(token: string, runId: string): Promise<DebugRun> {
  const data = await requestJson<{ run: DebugRun }>(`/api/debug/runs/${encodeURIComponent(runId)}/cancel`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` },
  });
  return data.run;
}

/** 删除指定历史调试任务及其磁盘文件。 */
export function deleteDebugRun(token: string, runId: string): Promise<{ deleted_run_id: string }> {
  return requestJson<{ deleted_run_id: string }>(`/api/debug/runs/${encodeURIComponent(runId)}`, {
    method: "DELETE",
    headers: { Authorization: `Bearer ${token}` },
  });
}
