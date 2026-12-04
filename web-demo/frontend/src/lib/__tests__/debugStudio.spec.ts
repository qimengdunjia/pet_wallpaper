// 文件用途：验证生成调试台页面的解锁、ComfyUI/可灵分支切换、自动加载与独立保存、参数修改提交及图转视频复用流程。
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import CarBottomDock from "@/components/CarBottomDock.vue";
import DebugStudioView from "@/views/DebugStudioView.vue";
import { setRoute, resetSystemState, systemState } from "@/stores/systemStore";
import type { DebugProvider, DebugScene, ProductionProviders } from "@/types";

const mockMeta = {
  production_providers: { wallpaper: "comfyui", desktop: "comfyui" },
  comfyui: {
    default_base_url: "http://127.0.0.1:18188",
    endpoints: ["http://127.0.0.1:18188"],
    image_defaults: {
      base_url: "http://127.0.0.1:18188",
      prompt: "默认 ComfyUI 生图提示词",
      auto_prefix_prompt: true,
      width: 2560,
      height: 1440,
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
    },
    video_defaults: {
      base_url: "http://127.0.0.1:18188",
      prompt: "默认 ComfyUI 视频提示词",
      wrap_timeline: true,
      soundscape: "None.",
      non_diegetic_music: "None.",
      use_same_last_frame: true,
      sample_width: 1344,
      sample_height: 768,
      output_width: 1920,
      output_height: 1080,
      fps: 24,
      duration_seconds: 4,
      model_frames: null,
      seed: 49,
      sampler_name: "lcm",
      sigmas: "1.0, 0.5, 0.0",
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
    },
    suggested_models: {
      image_unets: ["minimax_h3_image_pruned_int8_convrot.safetensors"],
      video_unets: ["minimax_h3_fl2va_pruned_fp8_scaled.safetensors"],
      loras: ["pika_h3_flex_fl2va_v1_bf16.safetensors"],
      clips: ["qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors"],
      image_vaes: ["minimax_h3_image_vae_fp16.safetensors"],
      video_vaes: ["minimax_h3_video_vae_fp16.safetensors"],
      samplers: ["euler", "lcm"],
      schedulers: ["simple", "karras"],
      weight_dtypes: ["default"],
      upscale_methods: ["bicubic"],
      crops: ["center", "disabled"],
    },
  },
  kling: {
    api_key_configured: true,
    base_url: "https://api-beijing.klingai.com",
    image_defaults: {
      prompt: "默认可灵生图提示词",
      auto_format_prompt: true,
      model_name: "kling-v3-omni",
      resolution: "2k",
      aspect_ratio: "16:9",
      n: 1,
      result_type: "single",
      flatten_secondary_rgba: true,
    },
    video_defaults: {
      prompt: "默认可灵视频提示词",
      auto_format_prompt: true,
      model: "kling-3.0",
      resolution: "1080p",
      duration: 4,
      last_frame_mode: "same",
      multi_shot: false,
    },
    suggested_models: {
      image_models: ["kling-v3-omni", "kling-image-o1", "kling-4.0"],
      image_resolutions: ["1k", "2k", "4k", "8k"],
      aspect_ratios: ["16:9", "1:1"],
      result_types: ["single", "series"],
      video_models: ["kling-3.0", "kling-4.0"],
      video_resolutions: ["720p", "1080p"],
    },
  },
  samples: [
    { id: "sample:cat", label: "示例猫咪原照", url: "/api/assets/samples/cat/upload" },
    { id: "sample:dog", label: "示例狗狗原照", url: "/api/assets/samples/dog/upload" },
  ],
  backgrounds: [{ id: "blue", label: "浅蓝色", color: "#A3CEF7" }],
  accessories: [
    { id: "none", label: "无配饰", source: null, thumbnail_url: null },
    { id: "bow-tie", label: "蝴蝶结", source: "accessory:bow-tie", thumbnail_url: "/api/assets/decoration/bow-tie" },
  ],
  prompts: {
    cat: { image: "cat img", idle: "cat idle", left: "cat left", center: "cat center", right: "cat right" },
    dog: { image: "dog img", idle: "dog idle", left: "dog left", center: "dog center", right: "dog right" },
  },
  portrait_size: { width: 1024, height: 1024 },
};

describe("DebugStudioView", () => {
  beforeEach(() => {
    resetSystemState();
    vi.restoreAllMocks();
  });

  it("分别切换壁纸和桌宠实际供应商，并在请求失败时保留当前选择", async () => {
    systemState.settingsToken = "switch-test";
    systemState.config = {
      provider: "mock", mock_controls_enabled: true, default_mock_delay_seconds: 2, max_upload_mb: 10,
      transitions: { intro: null, loop: null }, sample_uploads: { cat: "", dog: "" },
    };
    const providers: ProductionProviders = { wallpaper: "mock", desktop: "comfyui" };
    const updates: Array<{ scene: DebugScene; provider: DebugProvider }> = [];
    let rejectSwitch = true;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/debug/meta") return Response.json({ ...mockMeta, production_providers: providers });
      if (url === "/api/debug/runs") return Response.json({ runs: [] });
      if (url.startsWith("/api/debug/comfyui/info")) return Response.json({ online: false });
      if (url === "/api/debug/generation-options") {
        return Response.json({ prompt: "测试提示词", params: {}, named: { prompt: {}, params: {} }, label: "测试用途" });
      }
      if (url === "/api/debug/production-provider" && init?.method === "PUT") {
        const body = JSON.parse(String(init.body)) as { scene: DebugScene; provider: DebugProvider };
        updates.push(body);
        if (rejectSwitch) return Response.json({ detail: "请先在后端配置可灵 API 密钥" }, { status: 422 });
        providers[body.scene] = body.provider;
        return Response.json({ production_providers: providers, mock_controls_enabled: providers.wallpaper === "mock" });
      }
      throw new Error(url);
    }));
    const wrapper = mount(DebugStudioView);
    try {
      await flushPromises();
      const chooser = () => wrapper.get('[aria-label="实际生成供应商"]');
      expect(wrapper.text()).toContain("当前为模拟模式");
      await chooser().findAll("button")[1].trigger("click");
      await flushPromises();
      expect(wrapper.text()).toContain("请先在后端配置可灵 API 密钥");
      expect(systemState.config?.provider).toBe("mock");

      rejectSwitch = false;
      await chooser().findAll("button")[0].trigger("click");
      await flushPromises();
      expect(systemState.config?.provider).toBe("comfyui");
      expect(systemState.config?.mock_controls_enabled).toBe(false);
      await wrapper.get('[data-testid="debug-scene-desktop"]').trigger("click");
      await chooser().findAll("button")[1].trigger("click");
      await flushPromises();
      expect(chooser().findAll("button")[1].attributes("aria-pressed")).toBe("true");
      expect(wrapper.get('[data-testid="debug-provider-comfyui"]').attributes("aria-pressed")).toBe("true");
      await wrapper.get('[data-testid="debug-scene-wallpaper"]').trigger("click");
      expect(chooser().findAll("button")[0].attributes("aria-pressed")).toBe("true");
      expect(updates).toEqual([
        { scene: "wallpaper", provider: "kling" }, { scene: "wallpaper", provider: "comfyui" },
        { scene: "desktop", provider: "kling" },
      ]);
    } finally {
      wrapper.unmount();
      vi.unstubAllGlobals();
    }
  });

  it("解锁后自动加载提示词和参数、独立保存并提交 ComfyUI/可灵任务，并一键将产出图设为视频首帧", async () => {
    const submittedForms: Array<{ provider: string; mediaType: string; params: Record<string, unknown>; primarySource: string | null }> = [];
    let savedPrompt = "";
    let savedParams: Record<string, unknown> = {};
    const named = { prompt: {} as Record<string, string>, params: {} as Record<string, Record<string, unknown>> };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/settings/unlock") {
        return new Response(JSON.stringify({ token: "tok-123" }), { status: 200 });
      }
      if (url === "/api/debug/meta") {
        const meta = { ...mockMeta, production_providers: { ...mockMeta.production_providers, wallpaper: "mock" } };
        return new Response(JSON.stringify(meta), { status: 200 });
      }
      if (url === "/api/debug/runs" && (!init?.method || init.method === "GET")) {
        return new Response(JSON.stringify({ runs: [] }), { status: 200 });
      }
      if (url.startsWith("/api/debug/comfyui/info")) {
        return new Response(JSON.stringify({ online: true, endpoint: "http://127.0.0.1:18188", devices: [{ name: "RTX 5090", type: "cuda", vram_total_mb: 32768, vram_free_mb: 28000 }], models: { unets: [], weight_dtypes: [], clips: [], clip_types: [], vaes: [], loras: [], samplers: [], schedulers: [] } }), { status: 200 });
      }
      if (url === "/api/debug/generation-options") {
        const request = JSON.parse(String(init?.body));
        const defaults = mockMeta[request.provider as "comfyui" | "kling"];
        const isImage = request.media_type === "image";
        const portrait = request.provider === "comfyui" && request.preset === "portrait" && request.species === "cat";
        if (init?.method === "PUT") {
          expect(portrait).toBe(true);
          if (request.prompt) {
            expect(request.params).toBeUndefined();
            if (request.name) named.prompt[request.name] = request.prompt;
            else savedPrompt = request.prompt;
          } else {
            expect(request.params.prompt).toBeUndefined();
            if (request.name) named.params[request.name] = request.params;
            else savedParams = request.params;
          }
        }
        const { prompt: defaultPrompt, ...params } = isImage ? defaults.image_defaults : defaults.video_defaults;
        const prompt = portrait ? savedPrompt || "<Picture 1> 正面照提示词" : isImage
          ? `${request.species} 待机图` : "以 首帧参考图 生成动作";
        return new Response(JSON.stringify({
          prompt,
          source_prompt: isImage ? prompt || defaultPrompt : mockMeta.prompts.cat.idle,
          params: portrait ? { ...params, width: 1024, height: 1024, ...savedParams } : params,
          named: portrait ? named : { prompt: {}, params: {} },
          label: request.preset,
        }));
      }
      if (url === "/api/debug/prompt-format") {
        const request = JSON.parse(String(init?.body));
        const prompt = request.media_type === "image" ? "@image_1 生图" :
          request.model_name === "kling-4.0" ? "以 @start 到 @end 生成动作" : "以 首帧参考图 生成动作";
        return new Response(JSON.stringify({ prompt }));
      }
      if (url === "/api/debug/runs" && init?.method === "POST") {
        const form = init.body as FormData;
        const providerVal = String(form.get("provider"));
        const mediaVal = String(form.get("media_type"));
        const paramsObj = JSON.parse(String(form.get("params_json")));
        submittedForms.push({
          provider: providerVal,
          mediaType: mediaVal,
          params: paramsObj,
          primarySource: form.get("primary_source") ? String(form.get("primary_source")) : null,
        });
        return new Response(
          JSON.stringify({
            run: {
              id: `run-${submittedForms.length}`,
              provider: providerVal,
              media_type: mediaVal,
              preset_label: String(form.get("preset_label") || ""),
              status: "ready",
              stage: "ready",
              progress: 100,
              endpoint: "http://127.0.0.1:18188",
              remote_task_id: "remote-1",
              params: paramsObj,
              request_payload: { mock: true },
              inputs: {
                primary: {
                  filename: "primary.jpg",
                  label: "sample:cat",
                  url: "/api/debug/media/run-1/inputs/primary.jpg",
                  source_ref: "debug-input:run-1:primary",
                },
              },
              outputs:
                mediaVal === "image"
                  ? [
                      {
                        kind: "image",
                        filename: "output-0.png",
                        url: "/api/debug/media/run-1/outputs/output-0.png",
                        source_ref: "debug-output:run-1:0",
                        format: "png",
                        mime: "image/png",
                        width: 1024,
                        height: 1024,
                        size_bytes: 123456,
                      },
                    ]
                  : [
                      {
                        kind: "video",
                        filename: "output-0.mp4",
                        url: "/api/debug/media/run-2/outputs/output-0.mp4",
                        format: "mp4",
                        mime: "video/mp4",
                        width: 1920,
                        height: 1080,
                        fps: 24,
                        duration: 4,
                        aspect_ratio: "16:9",
                        size_bytes: 456789,
                      },
                    ],
              error_message: null,
              elapsed_ms: 1200,
              created_at: "2026-11-30T00:00:00Z",
              updated_at: "2026-11-30T00:00:01Z",
            },
          }),
          { status: 202 },
        );
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(DebugStudioView);
    expect(wrapper.find('[data-testid="debug-password-input"]').exists()).toBe(true);

    // 1. 输入密码解锁
    await wrapper.find('[data-testid="debug-password-input"]').setValue("pw");
    await wrapper.find("form.lock-form").trigger("submit");
    await flushPromises();
    expect(systemState.settingsToken).toBe("tok-123");
    expect(wrapper.find('[data-testid="debug-prompt-textarea"]').exists()).toBe(true);
    expect(wrapper.text()).toContain("网页壁纸使用 ComfyUI 时生效");

    // 2. 切换用途自动回填，分别保存提示词、参数以及命名项。
    expect(wrapper.text()).not.toContain("套用预设");
    expect(wrapper.text()).not.toContain("保存为正式生成设置");
    const button = (label: string) => wrapper.findAll("button").find((item) => item.text() === label)!;
    const prompt = () => wrapper.get<HTMLTextAreaElement>('[data-testid="debug-prompt-textarea"]');
    const steps = () => wrapper.get<HTMLInputElement>('[data-testid="comfy-img-steps"]');
    await wrapper.get('[data-testid="preset-portrait"]').trigger("click");
    await flushPromises();
    expect(prompt().element.value).toContain("正面照提示词");
    await wrapper.get('[data-testid="comfy-img-unet"]').setValue("my_custom_unet.safetensors");
    await steps().setValue("10");
    await prompt().setValue("保存的正面照");
    await button("保存为生效提示词").trigger("click");
    await flushPromises();
    expect(savedPrompt).toBe("保存的正面照");
    expect(savedParams).toEqual({});
    await prompt().setValue("调试中的正面照");
    await button("保存为生效参数").trigger("click");
    await flushPromises();
    expect(savedParams).toMatchObject({ unet_name: "my_custom_unet.safetensors", steps: 10 });
    expect(savedPrompt).toBe("保存的正面照");

    await button("另存提示词").trigger("click");
    await wrapper.get('[aria-label="提示词名称"]').setValue("另一版");
    await wrapper.get('[aria-label="提示词名称"]').trigger("keydown.enter");
    await flushPromises();
    expect(named.prompt["另一版"]).toBe("调试中的正面照");
    await steps().setValue("4");
    await button("另存参数").trigger("click");
    await wrapper.get('[aria-label="参数名称"]').setValue("快速参数");
    await wrapper.get('[aria-label="参数名称"]').trigger("keydown.enter");
    await flushPromises();
    expect(named.params["快速参数"].steps).toBe(4);

    await button("狗狗").trigger("click");
    await flushPromises();
    expect(prompt().element.value).toBe("dog 待机图");
    await button("猫咪").trigger("click");
    await flushPromises();
    expect(prompt().element.value).toBe("保存的正面照");
    expect(steps().element.value).toBe("10");
    await wrapper.get('[aria-label="已保存的提示词"]').setValue("另一版");
    expect(prompt().element.value).toBe("调试中的正面照");
    expect(steps().element.value).toBe("10");
    await wrapper.get('[aria-label="已保存的参数"]').setValue("快速参数");
    expect(steps().element.value).toBe("4");
    expect(prompt().element.value).toBe("调试中的正面照");
    await wrapper.get('[aria-label="已保存的提示词"]').setValue("");
    await wrapper.get('[aria-label="已保存的参数"]').setValue("");
    await wrapper.find("form.form-panel").trigger("submit");
    await flushPromises();

    expect(submittedForms).toHaveLength(1);
    expect(submittedForms[0].provider).toBe("comfyui");
    expect(submittedForms[0].mediaType).toBe("image");
    expect(submittedForms[0].params.unet_name).toBe("my_custom_unet.safetensors");
    expect(submittedForms[0].params.steps).toBe(10);

    // 3. 将刚生成的图片一键设为视频首帧，切到可灵分支修改模型为 kling-4.0 与时长 6s 并提交
    await wrapper.find('[data-testid="use-as-video-first"]').trigger("click");
    await wrapper.find('[data-testid="debug-provider-kling"]').trigger("click");
    await flushPromises();
    await wrapper.find('[data-testid="kling-vid-model"]').setValue("kling-4.0");
    await wrapper.find('[data-testid="kling-vid-duration"]').setValue("6");
    await wrapper.find("form.form-panel").trigger("submit");
    await flushPromises();

    expect(submittedForms).toHaveLength(2);
    expect(submittedForms[1].provider).toBe("kling");
    expect(submittedForms[1].mediaType).toBe("video");
    expect(submittedForms[1].primarySource).toBe("debug-output:run-1:0");
    expect(submittedForms[1].params.model).toBe("kling-4.0");
    expect(submittedForms[1].params.duration).toBe(6);
    // 发送设置中的原始提示词，由后端按当前模型重新组装。
    expect(submittedForms[1].params.prompt).toBe(mockMeta.prompts.cat.idle);

    // 4. 切回可灵生图，修改模型并验证引用转换。
    await wrapper.find('[data-testid="debug-media-image"]').trigger("click");
    await flushPromises();
    const imgModelSelect = wrapper.find('[data-testid="kling-img-model"]');
    const optionValues = imgModelSelect.findAll("option").map((o) => o.element.getAttribute("value"));
    expect(optionValues).toEqual(["kling-v3-omni", "kling-image-o1", "kling-4.0"]);
    await imgModelSelect.setValue("kling-4.0");
    expect(wrapper.text()).toContain("@image_1/@image_2");
    await flushPromises();
    expect(prompt().element.value).toBe("@image_1 生图");
    expect(button("保存为生效提示词").exists()).toBe(true);
    expect(wrapper.text()).toContain("网页壁纸使用 可灵 时生效");

    await wrapper.find('[data-testid="kling-img-n"]').setValue("2");
    await wrapper.find("form.form-panel").trigger("submit");
    await flushPromises();
    expect(submittedForms).toHaveLength(3);
    expect(submittedForms[2].provider).toBe("kling");
    expect(submittedForms[2].mediaType).toBe("image");
    expect(submittedForms[2].params.model_name).toBe("kling-4.0");
    expect(submittedForms[2].params.n).toBe(2);

    // 5. 切回视频读取当前模型和提示词，再更改模型验证尾帧引用。
    await wrapper.find('[data-testid="debug-media-video"]').trigger("click");
    await flushPromises();
    expect(wrapper.text()).toContain("首尾帧自然语言描述");
    expect(prompt().element.value).toBe("以 首帧参考图 生成动作");

    await wrapper.find('[data-testid="kling-vid-model"]').setValue("kling-4.0");
    await flushPromises();
    expect(wrapper.text()).toContain("@start/@end");
    expect((wrapper.find('[data-testid="debug-prompt-textarea"]').element as HTMLTextAreaElement).value).toBe(
      "以 @start 到 @end 生成动作",
    );

    // 手动修改提示词后切换尾帧模式，不应覆盖用户输入
    const callsBeforeManualEdit = fetchMock.mock.calls.length;
    await wrapper.find('[data-testid="debug-prompt-textarea"]').setValue("用户自定义动作提示词");
    await wrapper.find('[data-testid="kling-last-frame-mode"]').setValue("none");
    await flushPromises();
    expect(fetchMock.mock.calls.length).toBe(callsBeforeManualEdit);
    expect((wrapper.find('[data-testid="debug-prompt-textarea"]').element as HTMLTextAreaElement).value).toBe(
      "用户自定义动作提示词",
    );

    wrapper.unmount();
  });

  it("删除后的在途轮询响应无法恢复已删除的记录", async () => {
    systemState.settingsToken = "mock-only";
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const run = {
      id: "active", provider: "comfyui", media_type: "image", status: "running", stage: "polling",
      params: { prompt: "测试" }, inputs: {}, outputs: [], created_at: "2026-11-30T00:00:00Z",
      updated_at: "2026-11-30T00:00:00Z", elapsed_ms: null, remote_task_id: "remote",
    };
    let releasePoll!: (response: Response) => void;
    const oldPoll = new Promise<Response>((resolve) => { releasePoll = resolve; });
    const response = (body: unknown) => new Response(JSON.stringify(body));
    const runUrl = "/api/debug/runs/active";
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/debug/meta") return response(mockMeta);
      if (url === "/api/debug/runs") return response({ runs: [run] });
      if (url.startsWith("/api/debug/comfyui/info")) return response({ online: false });
      if (url === runUrl && init?.method === "DELETE") return response({ deleted_run_id: run.id });
      if (url === runUrl) return oldPoll;
      throw new Error(url);
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(DebugStudioView);
    try {
      await flushPromises();
      await vi.advanceTimersByTimeAsync(4000);
      const pollCalls = () => fetchMock.mock.calls.filter(([url, options]) => url === runUrl && !options?.method);
      expect(pollCalls()).toHaveLength(1);
      const row = '[data-testid="debug-run-active"]';
      await wrapper.get(row).get('button[aria-label="删除记录"]').trigger("click");
      await flushPromises();
      expect(wrapper.find(row).exists()).toBe(false);
      releasePoll(response({ run }));
      await flushPromises();
      await vi.advanceTimersByTimeAsync(2000);
      expect(wrapper.find(row).exists()).toBe(false);
      expect(pollCalls()).toHaveLength(1);
    } finally {
      wrapper.unmount();
      vi.useRealTimers();
      vi.unstubAllGlobals();
    }
  });

  it("桌宠场景按动作回填并独立保存提示词和参数", async () => {
    systemState.settingsToken = "tok-desktop";
    const saved: { prompt?: string; params?: Record<string, unknown> } = {};
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/debug/meta") return new Response(JSON.stringify(mockMeta), { status: 200 });
      if (url === "/api/debug/runs") return new Response(JSON.stringify({ runs: [] }), { status: 200 });
      if (url.startsWith("/api/debug/comfyui/info")) return new Response(JSON.stringify({ online: false }), { status: 200 });
      if (url === "/api/debug/generation-options") {
        const body = JSON.parse(String(init?.body || "{}"));
        const isDrag = body.preset === "desktop-drag";
        const duration = isDrag ? 3 : 4;
        const options = isDrag && body.provider === "comfyui" ? saved : {};
        if (init?.method === "PUT") {
          expect(body).toMatchObject({ provider: "comfyui", media_type: "video", species: "cat", preset: "desktop-drag" });
          if (body.prompt) {
            expect(body.params).toBeUndefined();
            saved.prompt = body.prompt;
          } else {
            expect(body.params.prompt).toBeUndefined();
            saved.params = body.params;
          }
        }
        const prompt = options.prompt ?? `${body.provider}:${body.preset}:${duration}s`;
        return new Response(
          JSON.stringify({
            prompt,
            source_prompt: prompt,
            params:
              body.provider === "comfyui"
                ? { sample_width: 384, sample_height: 384, output_width: 384, output_height: 384,
                    duration_seconds: duration, ...options.params }
                : { duration },
            named: { prompt: {}, params: {} },
            label: isDrag ? "桌宠 · 拖动宠物 · 猫咪" : "桌宠 · 音乐播放 · 猫咪",
          }),
          { status: 200 },
        );
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    const wrapper = mount(DebugStudioView);
    try {
      await flushPromises();
      await wrapper.find('[data-testid="debug-scene-desktop"]').trigger("click");
      await wrapper.find('[data-testid="debug-media-video"]').trigger("click");
      await flushPromises();

      // 默认音乐播放为 4s，切到拖动宠物后变为 3s，再切回音乐播放恢复 4s
      expect((wrapper.get('[data-testid="comfy-vid-duration"]').element as HTMLInputElement).value).toBe("4");
      await wrapper.get('[data-testid="preset-desktop-drag"]').trigger("click");
      await flushPromises();
      expect((wrapper.get('[data-testid="comfy-vid-duration"]').element as HTMLInputElement).value).toBe("3");
      const button = (label: string) => wrapper.findAll("button").find((item) => item.text() === label)!;
      const prompt = () => wrapper.get<HTMLTextAreaElement>('[data-testid="debug-prompt-textarea"]');
      const duration = () => wrapper.get<HTMLInputElement>('[data-testid="comfy-vid-duration"]');
      await prompt().setValue("桌宠拖动默认提示词");
      await duration().setValue("5");
      await button("保存为生效提示词").trigger("click");
      await flushPromises();
      expect(saved).toEqual({ prompt: "桌宠拖动默认提示词" });
      await button("保存为生效参数").trigger("click");
      await flushPromises();
      expect(saved.params?.duration_seconds).toBe(5);
      await wrapper.get('[data-testid="preset-desktop-music"]').trigger("click");
      await flushPromises();
      expect(duration().element.value).toBe("4");
      await wrapper.get('[data-testid="preset-desktop-drag"]').trigger("click");
      await flushPromises();
      expect(duration().element.value).toBe("5");
      expect(prompt().element.value).toBe("桌宠拖动默认提示词");

      // 可灵分支同样自动同步 3s / 4s
      await wrapper.get('[data-testid="debug-provider-kling"]').trigger("click");
      await flushPromises();
      expect((wrapper.get('[data-testid="kling-vid-duration"]').element as HTMLInputElement).value).toBe("4");
      await wrapper.get('[data-testid="preset-desktop-drag"]').trigger("click");
      await flushPromises();
      expect((wrapper.get('[data-testid="kling-vid-duration"]').element as HTMLInputElement).value).toBe("3");
    } finally {
      wrapper.unmount();
      vi.unstubAllGlobals();
    }
  });

  it("点击底栏设置按钮直接进入生成调试台", async () => {
    setRoute("home", { syncHash: false });
    const dock = mount(CarBottomDock);
    await dock.get('button[aria-label="设置"]').trigger("click");
    expect(systemState.route).toBe("debug");
    expect(systemState.settingsReturnRoute).toBe("home");
    dock.unmount();
  });

  it("显示自定义状态并支持独立恢复默认提示词/参数，且选择预置配饰时同步待机图提示词", async () => {
    systemState.settingsToken = "tok-reset";
    let customPrompt: string | null = "旧的自定义提示词";
    let customSteps: number | null = 12;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === "/api/debug/meta") return Response.json(mockMeta);
      if (url === "/api/debug/runs") return Response.json({ runs: [] });
      if (url.startsWith("/api/debug/comfyui/info")) return Response.json({ online: false });
      if (url === "/api/debug/generation-options/reset" && init?.method === "POST") {
        const body = JSON.parse(String(init.body)) as { kind: "prompt" | "params"; accessory?: string };
        if (body.kind === "prompt") customPrompt = null;
        else customSteps = null;
        const prompt = customPrompt ?? (body.accessory ? `内置待机+${body.accessory}` : "内置默认多宠提示词");
        return Response.json({
          prompt,
          source_prompt: prompt,
          params: { ...mockMeta.comfyui.image_defaults, steps: customSteps ?? 6 },
          named: { prompt: {}, params: {} },
          label: body.accessory ? `待机图 · 多宠 · ${body.accessory}` : "待机图 · 多宠",
          custom_prompt: customPrompt !== null,
          custom_params: customSteps !== null,
        });
      }
      if (url === "/api/debug/generation-options") {
        const body = JSON.parse(String(init?.body || "{}")) as { accessory?: string };
        const prompt = customPrompt ?? (body.accessory ? `内置待机+${body.accessory}` : "内置默认多宠提示词");
        return Response.json({
          prompt,
          source_prompt: prompt,
          params: { ...mockMeta.comfyui.image_defaults, steps: customSteps ?? 6 },
          named: { prompt: {}, params: {} },
          label: body.accessory ? `待机图 · 多宠 · ${body.accessory}` : "待机图 · 多宠",
          custom_prompt: customPrompt !== null,
          custom_params: customSteps !== null,
        });
      }
      throw new Error(`Unexpected fetch: ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    const wrapper = mount(DebugStudioView);
    try {
      await flushPromises();
      const prompt = () => wrapper.get<HTMLTextAreaElement>('[data-testid="debug-prompt-textarea"]');
      const steps = () => wrapper.get<HTMLInputElement>('[data-testid="comfy-img-steps"]');
      const button = (label: string) => wrapper.findAll("button").find((item) => item.text() === label);

      expect(prompt().element.value).toBe("旧的自定义提示词");
      expect(steps().element.value).toBe("12");
      expect(button("恢复默认提示词")?.exists()).toBe(true);
      expect(button("恢复默认参数")?.exists()).toBe(true);

      await button("恢复默认提示词")!.trigger("click");
      await flushPromises();
      expect(prompt().element.value).toBe("内置默认多宠提示词");
      expect(button("恢复默认提示词")).toBeUndefined();
      expect(button("恢复默认参数")?.exists()).toBe(true);

      await wrapper.get('[aria-label="快捷选择第二参考图"]').setValue("accessory:bow-tie");
      await flushPromises();
      expect(prompt().element.value).toBe("内置待机+bow-tie");

      // 手动编辑后不再被配饰切换覆盖
      await prompt().setValue("手工编辑提示词");
      await wrapper.get('[aria-label="快捷选择第二参考图"]').setValue("");
      await flushPromises();
      expect(prompt().element.value).toBe("手工编辑提示词");

      await button("恢复默认参数")!.trigger("click");
      await flushPromises();
      expect(steps().element.value).toBe("6");
      expect(button("恢复默认参数")).toBeUndefined();
    } finally {
      wrapper.unmount();
      vi.unstubAllGlobals();
    }
  });
});
