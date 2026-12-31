#!/bin/bash
set -u

workbench_dir="$(cd -P -- "$(/usr/bin/dirname "${BASH_SOURCE[0]}")" && pwd)" || exit 1
project_dir="$(cd -P -- "$workbench_dir/.." && pwd)" || exit 1
port=8780
url="http://127.0.0.1:$port/"

# Reuse the running workbench so a second click does not start another server.
page="$(/usr/bin/curl -q --noproxy '*' --max-time 2 --fail --silent "$url")" || page=
if [[ "$page" == *'id="workspace"'* && "$page" == *'id="drawing"'* ]]; then
    exec /usr/bin/open "$url"
fi

python="$project_dir/.venv/bin/python"
if [[ ! -x "$python" ]]; then
    printf '找不到 CAD 自动化的 Python 环境。请在项目根目录执行 uv sync，再双击此文件。\n' >&2
    exit 1
fi

cd -- "$project_dir" || exit 1
exec "$python" "$workbench_dir/server.py" --port "$port" --open
