<!-- 文件用途：说明宠物壁纸网页 Demo 后端服务架构、接口与运行配置。 -->

# 网页 Demo 后端

本目录实现单应用同源部署的 Python FastAPI + SQLite 后端，负责宠物档案、照片校验存档、幂等异步生成、成品校验发布、上次成功壁纸恢复、Range 视频读取以及同源静态前端托管。

## 目录结构

- [`app/config.py`](app/config.py)：读取 `.env` 与环境变量中的供应商地址、数据目录和调试台解锁密码
- [`app/db.py`](app/db.py)：使用 SQLite WAL 持久化宠物档案、生成任务、壁纸版本以及调试记录
- [`app/media.py`](app/media.py)：照片规范化校验、FFprobe 视频规格读取、版本资产完整性校验
- [`app/providers.py`](app/providers.py)：`mock` 和 `kling` 生成适配器，可灵与 ComfyUI 共用分物种提示词和装扮模板
- [`app/comfyui.py`](app/comfyui.py)：提交 MiniMax H3 生图和 Pika H3 视频任务，查询历史并下载成品
- [`app/worker.py`](app/worker.py)：单实例任务锁、并发生成调度与进程重启恢复
- [`app/main.py`](app/main.py)：API 路由、同源静态文件托管与 HTTP Range 支持
- [`tests/test_api.py`](tests/test_api.py)：接口、幂等、Range 请求与重启恢复
- [`tests/test_kling_provider.py`](tests/test_kling_provider.py)：可灵请求协议、装扮流程、并发和断点恢复的离线验证

## 配置与运行

在仓库根目录执行以下命令即可启动（默认使用 `mock` 模式，端口 `8080`）：

```bash
cp -n web-demo/backend/.env.example web-demo/backend/.env
bash scripts/run_demo.sh
```

点击 Demo 底栏的齿轮，输入密码直接进入「生成调试台」。密码由 `DEMO_SETTINGS_PASSWORD` 指定，留空时服务首次启动会生成密码并写入数据目录的 `settings-password`。默认路径是 `web-demo/backend/data/settings-password`。

选择场景、供应商、物种和图片或视频用途后，调试台自动显示对应的提示词及参数。可分别「保存为生效提示词」和「保存为生效参数」，供对应供应商之后新建的上传照片壁纸任务或桌宠任务使用。已创建的任务继续使用原设置快照。也可分别输入名称另存，在相应区域的下拉菜单中查看和编辑，命名项供调试使用。

网页 Demo 的壁纸和桌宠提示词统一保存在数据目录的 `prompts.json`，默认是 `web-demo/backend/data/prompts.json`。每个用途在 `active` 下有一个条目，`prompt` 是两家供应商共用的生效文本。单独保存某个供应商版本时，文本和背景选项也存入同一条目。调试台的「恢复默认提示词」会切回该用途的共用文本。命名提示词存于 `named`。调试台重新读取设置及正式任务建单时会采用最新值，无需重启后端。

首次启动以 [prompts.default.json](prompts.default.json) 初始化数据目录。已有配置在启动时自动合并旧文件中的共用提示词及供应商版本，并迁入旧库中的生效、命名提示词。SQLite 继续保存生成参数、任务快照和历史记录。

在「生成用途」的实际生成开关中选择 ComfyUI 或可灵。壁纸和桌宠各自保存到 SQLite，选择后即用于对应场景的新任务。首次切换前读取 `DEMO_PROVIDER`，桌宠在 `mock` 下默认使用 ComfyUI。顶部的调试分支用于编辑配置和提交调试任务。

壁纸待机图显示无配饰提示词，用户在装扮页选定的背景和配饰会在生成时加入。壁纸图片每次生成一张，视频首尾共用对应参考图，ComfyUI 视频的 Seed 留空时随任务生成。自定义 Workflow 和附加请求 JSON 可随命名参数保存，供调试任务使用。

使用 ComfyUI 时，将 `z890ud` 的 `8188` 端口转发到本机 `18188`。服务地址可由后端的 `COMFYUI_BASE_URL` 覆盖。默认生图尺寸为 2560×1440。视频以 1344×768 采样，首尾共用等比居中裁切至采样尺寸的参考图，成片默认等比居中裁切为 1920×1080、24 fps 的 MP4。待机、左侧、中央和右侧各有一段四秒视频。

```bash
ssh -N -L 127.0.0.1:18188:127.0.0.1:8188 z890ud
```

双卡部署时，在 z890ud 上将两个 ComfyUI 实例分别绑定 GPU 0 和 GPU 1，仅监听本机的 `8188` 和 `8189`。两个实例共用模型、输入及输出目录，分别使用自己的用户目录、数据库和临时目录。后端配置 `COMFYUI_SECONDARY_BASE_URL=http://127.0.0.1:18189`，并转发第二个端口。待机图由主实例生成。四段视频进入同一队列，空闲实例每次领取一段，先完成的实例接着领取下一段。第二实例不可用时，尚未提交的视频由主实例生成。重启后，已提交的视频继续从原实例恢复。

```bash
ssh -N -L 127.0.0.1:18188:127.0.0.1:8188 -L 127.0.0.1:18189:127.0.0.1:8189 z890ud
```

可灵需在 `web-demo/backend/.env` 中配置 `KLING_API_KEY`。装扮流程先用可灵图片接口（支持 `kling-v3-omni`、`kling-image-o1` 或 `kling-4.0`，可通过 `KLING_IMAGE_MODEL` 配置，默认 `kling-v3-omni`）生成 1:1 正面照，确认后用原照与所选配饰生成 16:9 待机图。装扮任务与旧式任务均以同一待机图作为首尾帧，生成待机、左侧、中央和右侧四段视频。重启后按已保存的任务 ID 继续查询。若提交中断且缺少任务 ID，需先到可灵控制台核对。

可灵视频默认使用 `kling-3.0`、`1080p` 和 4 秒，可通过 `KLING_VIDEO_MODEL`、`KLING_VIDEO_RESOLUTION`、`KLING_VIDEO_DURATION` 调整。创建任务时保存这三项参数。`KLING_VIDEO_CONCURRENCY` 控制每个任务同时提交、查询及下载的视频数，取值 1～4，默认 4。

## 桌宠生成

桌宠使用调试台设置的实际供应商。猫、狗使用绿幕，鹦鹉使用蓝幕以保留绿色羽毛。FFmpeg 为生成结果移除色幕并输出透明 PNG 和 VP9 WebM。

提交 `POST /api/desktop-pets/{pet_id}` 后，网页通过 `GET /api/desktop-pets` 查询进度。服务重启会接续已落盘的模型任务，两张图片与四段视频均通过校验后才发布。旧版静态桌宠需要从原档案重新生成。

## 装扮流程

前端上传原照时向 `POST /api/generations` 传入 `require_decoration=true`。正面照生成后，任务进入 `awaiting_decoration`，前端用 `preview_url` 和选项参数获取合成预览。

`POST /api/generations/confirm` 接收一至两只宠物各自的 `job_id`、`background` 和 `accessory`。后端将该批次的选择一并保存，使用原照和选定配饰的参考图生成待机图，再由待机图生成四段视频。相同选择重复确认会返回现有任务。确认前可用 `POST /api/generations/cancel-decoration` 取消任务，`job_ids` 为待取消任务 ID。已确认任务失败后可通过 `retry_from_job_id` 复用原照和装扮选择。
