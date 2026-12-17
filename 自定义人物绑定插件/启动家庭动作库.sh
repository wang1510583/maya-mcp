#!/usr/bin/env bash
# Start in the foreground, on the server's Tailscale IPv4 address only.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$(realpath -- "$0")")"
if [[ ! -x .venv/bin/python ]]; then
    echo "请先按《家庭服务器使用说明.md》准备 Python 环境。" >&2
    exit 1
fi
export PYTHONDONTWRITEBYTECODE=1
export MOTION_STUDIO_DATA="$PWD/motion_studio/.local"
if [[ "${1-}" = "--show-key" ]]; then
    cd motion_studio
    exec ../.venv/bin/python -c 'from home_access import access_key; import library; print(access_key(library.DATA))'
fi
if [[ ! -s "$MOTION_STUDIO_DATA/library.json" || ! -f motion_studio/dist/index.html ]]; then
    echo "缺少动作库目录或网页，请先检查项目文件。" >&2
    exit 1
fi
.venv/bin/python -c 'import numpy'
if [[ ! -x motion_studio/tools/fbx_reader ]]; then
    echo "缺少 Linux FBX 读取器，暂时不能导入新 FBX。" >&2
fi
exec .venv/bin/python -u motion_studio/server.py --tailnet --port "${MOTION_STUDIO_PORT:-8787}"
