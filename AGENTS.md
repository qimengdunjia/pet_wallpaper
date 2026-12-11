<!-- 文件用途：记录项目目录、常用命令、ComfyUI 双卡服务、测试验收及提示词优化约定。 -->

# 项目开发约定

## 项目目录与常用命令

- Python 虚拟环境统一使用仓库根目录 `.venv/`；通用测试素材位于 `test-assets/`（不入库）。
- `web-demo/` 承载横屏网页 Demo 的前端（Vue 3 + TS）、后端（FastAPI + SQLite）与验收素材，开发入口见[网页 Demo 开发文档](docs/网页Demo开发文档.md)，需求与动画规格见 [PRD](docs/宠物交互壁纸_PRD.md) 与[宠物动画需求](docs/宠物动画需求.md)。
  - 启动服务：`bash scripts/run_demo.sh`（默认 `http://127.0.0.1:8080`，自动检测前端源码变更并重构建，已兼容 `socks://` 代理）。
  - 离线回归：`bash scripts/test_demo.sh`（依次执行后端 pytest、前端 Vitest、类型检查与生产构建）。
- `algorithm-lab/` 承载算法验证页、ComfyUI 工作流与本机算法数据。
  - 启动服务：`bash scripts/run.sh`（默认端口 `8000`）。
  - 离线回归：`bash scripts/test.sh`。

## ComfyUI 视频生成服务

- SSH 服务器别名：`z890ud`，服务器部署目录：`~/workspace/tz/pet_wallpaper`。
- 单卡实例监听服务器 `http://127.0.0.1:8188`；双卡部署时 GPU 0 / GPU 1 分别监听 `8188` 和 `8189`（共用模型、输入与输出目录），后端分别配置 `COMFYUI_BASE_URL=http://127.0.0.1:18188` 与 `COMFYUI_SECONDARY_BASE_URL=http://127.0.0.1:18189`。
- 在本机建立并保持 SSH 端口转发：

  ```bash
  # 单卡
  ssh -N -L 127.0.0.1:18188:127.0.0.1:8188 z890ud

  # 双卡（同时转发 GPU 0 / GPU 1）
  ssh -N -L 127.0.0.1:18188:127.0.0.1:8188 -L 127.0.0.1:18189:127.0.0.1:8189 z890ud
  ```

- 转发建立后，本机可通过 `http://127.0.0.1:18188`（及双卡时的 `http://127.0.0.1:18189`）访问服务器上的 ComfyUI 服务。

## Demo 测试与验收

- 接口测试卡住或本机服务无法监听时，先用单个用例确认沙箱是否限制套接字，再跑完整回归。
- 跑浏览器验收前先确认 Playwright 与本机 Chromium 匹配；使用临时数据目录和 `mock` 模拟供应商，在一轮里验证改动路径。

## 提示词优化

- 优化时不要越写越多，在实现预期效果的前提下控制提示词长度。
- 测试提示词时使用双 GPU（`18188` + `18189`）并行验证，测试素材在/home/tz/workspace/pet_wallpaper/test-assets。
- 网页 Demo 所有提示词统一保存在唯一文件 `web-demo/backend/prompts.json`（仅包含生效提示词 `active` 与命名提示词 `named`，修改后无需重启后端）。
