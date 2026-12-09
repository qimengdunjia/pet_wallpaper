#!/usr/bin/env bash
# 文件用途：从仓库根目录启动同源网页 Demo 服务（默认 127.0.0.1:8080，单 worker）。
set -euo pipefail

PROJECT_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ ! -x "$PROJECT_ROOT/.venv/bin/python3" ]]; then
  echo "请在仓库根目录创建虚拟环境并安装依赖："
  echo "  python3 -m venv .venv && .venv/bin/python3 -m pip install -r web-demo/backend/requirements.txt"
  exit 1
fi

FRONTEND_DIR="$PROJECT_ROOT/web-demo/frontend"
DIST_INDEX="$FRONTEND_DIR/dist/index.html"

frontend_needs_build() {
  if [[ ! -f "$DIST_INDEX" ]]; then
    return 0
  fi
  if [[ -n "$(find "$FRONTEND_DIR" -maxdepth 1 \( -name 'index.html' -o -name 'package.json' -o -name 'package-lock.json' -o -name 'tsconfig*.json' -o -name 'vite.config.*' \) -newer "$DIST_INDEX" -print -quit)" ]]; then
    return 0
  fi
  if [[ -d "$FRONTEND_DIR/src" ]] && [[ -n "$(find "$FRONTEND_DIR/src" -newer "$DIST_INDEX" -print -quit)" ]]; then
    return 0
  fi
  if [[ -d "$FRONTEND_DIR/public" ]] && [[ -n "$(find "$FRONTEND_DIR/public" -newer "$DIST_INDEX" -print -quit)" ]]; then
    return 0
  fi
  return 1
}

if frontend_needs_build; then
  if [[ -d "$FRONTEND_DIR/node_modules" ]]; then
    echo "检测到前端构建产物缺失或源码已更新，正在执行 npm run build..."
    (cd "$FRONTEND_DIR" && npm run build)
  elif [[ ! -f "$DIST_INDEX" ]]; then
    echo "提示：尚未构建前端静态文件（web-demo/frontend/dist）。"
    echo "可先执行：cd web-demo/frontend && npm install && npm run build"
  else
    echo "提示：检测到前端源码已更新，但缺少 node_modules，将继续使用现有 dist 产物。"
  fi
fi

# 仅在 Demo 进程中规范代理协议，兼容终端导出的 socks:// 地址。
proxy_env=()
for proxy_name in http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY; do
  proxy_url="${!proxy_name-}"
  if [[ "$proxy_url" == socks://* ]]; then
    proxy_env+=("$proxy_name=socks5://${proxy_url#socks://}")
  fi
done

cd "$PROJECT_ROOT/web-demo/backend"
exec env "${proxy_env[@]}" PYTHONPATH= "$PROJECT_ROOT/.venv/bin/python3" -m uvicorn app.main:app --host 127.0.0.1 --port "${DEMO_PORT:-8080}" --workers 1
