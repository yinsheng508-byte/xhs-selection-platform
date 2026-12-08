#!/usr/bin/env bash
# macOS 一键安装：按锁文件安装 Python / 前端依赖，生成本机 .env，并做环境自检。
# 用法：
#   ./scripts/mac/setup.sh                 # Python + Web 前端
#   ./scripts/mac/setup.sh --with-capture  # 另装手机采集用的独立抓包环境
#   ./scripts/mac/setup.sh --with-browser  # 另装 Web 监控用的 Chromium
#   ./scripts/mac/setup.sh --no-web        # 不装前端（只用手机采集 / 千帆）
# 本脚本不会安装或修改系统软件、数据库和模拟器；缺什么会提示你自己装。
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
cd "$ROOT"

WITH_WEB=1
WITH_CAPTURE=0
WITH_BROWSER=0
for arg in "$@"; do
  case "$arg" in
    --no-web) WITH_WEB=0 ;;
    --with-capture) WITH_CAPTURE=1 ;;
    --with-browser) WITH_BROWSER=1 ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "未知参数：$arg（用 --help 查看用法）" >&2; exit 2 ;;
  esac
done

say() { printf '\n==> %s\n' "$1"; }

say "检查必备工具"
missing=()
command -v git >/dev/null || missing+=("git     → brew install git")
command -v uv  >/dev/null || missing+=("uv      → brew install uv")
if [ "$WITH_WEB" = 1 ]; then
  command -v node >/dev/null || missing+=("node    → brew install node@24")
  command -v pnpm >/dev/null || missing+=("pnpm    → npm install --global pnpm@11.2.2")
fi
if [ ${#missing[@]} -gt 0 ]; then
  echo "缺少以下工具，请先安装后重新运行本脚本："
  printf '  - %s\n' "${missing[@]}"
  echo "（还没有 Homebrew？见 https://brew.sh/ ）"
  exit 1
fi
echo "必备工具已就绪"

say "安装 Python 3.12 与项目依赖（uv.lock）"
uv python install 3.12
uv sync --locked --group mobile --group browser --group datasets

if [ "$WITH_WEB" = 1 ]; then
  say "安装并构建 Web 前端（pnpm-lock.yaml）"
  pnpm install --frozen-lockfile
  pnpm --dir apps/web build
fi

if [ "$WITH_BROWSER" = 1 ]; then
  say "安装 Web 监控使用的 Chromium"
  uv run playwright install chromium
fi

if [ "$WITH_CAPTURE" = 1 ]; then
  say "创建手机采集抓包环境 data/capture-runtime"
  if [ ! -x data/capture-runtime/bin/python ]; then
    uv venv --python 3.12 data/capture-runtime
  fi
  uv pip install --python data/capture-runtime/bin/python \
    -r src/xhs_platform/mobile/capture/runtime-requirements.lock
  uv pip install --python data/capture-runtime/bin/python --no-deps -e .
fi

say "准备本机配置 .env"
if [ -f .env ]; then
  echo ".env 已存在，保持不变"
else
  cp .env.example .env
  chmod 600 .env
  echo "已从 .env.example 生成 .env —— 请把其中的 REPLACE_ME 改成你自己的数据库密码"
fi

say "环境自检"
uv run python scripts/doctor.py || true

cat <<'EOF'

安装步骤完成。接下来：
  1. 按 docs/installation/macos.md 第三步建好自己的 PostgreSQL 数据库并修改 .env
  2. 初始化数据库：uv run alembic upgrade head
  3. 启动服务：./scripts/mac/dev start   （查看状态 status，停止 stop）
EOF
