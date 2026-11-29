#!/bin/bash
# wbspy 网关每日自动更新脚本
#
# 用途：定时检查上游 git 仓库，有更新则拉取、重装依赖（如需要）、重启服务并验活。
# 部署：配合 systemd timer 使用，见同目录 wbspy-update.timer / wbspy-update.service
#
# 设计要点：
#   1. 直连优先 —— 实测阿里 DoH 返回的 GitHub IP 常不可达，系统 DNS 更可靠
#   2. 多级重试 —— GitHub 在国内间歇性断连（GnuTLS -110 / 握手超时）
#      fetch 6 次（0/20/40/60/90/120s 间隔，预算约 10 分钟）
#      pull  4 次（间隔 30/60/90s）
#   3. 失败不破坏 —— pull 失败自动 reset 回原提交；fetch 全失败直接跳过
#   4. 就绪验证 —— 重启后轮询 systemd 状态 + 端口监听，最多等 60 秒，再验 HTTP 200
#   5. 日志轮转 —— 超过 500KB 自动截断保留末尾
#
# 用法：
#   sudo cp wbspy-update-check.sh /usr/local/bin/ && sudo chmod +x /usr/local/bin/wbspy-update-check.sh
#   sudo cp wbspy-update.{service,timer} /etc/systemd/system/
#   sudo systemctl daemon-reload && sudo systemctl enable --now wbspy-update.timer
#
# 手动执行一次：
#   sudo /usr/local/bin/wbspy-update-check.sh && tail -30 /var/log/wbspy-update-check.log

set -uo pipefail

# ---------------------------------------------------------------- 可配置项
LOG=${WBSPY_UPDATE_LOG:-/var/log/wbspy-update-check.log}
REPO=${WBSPY_REPO:-/opt/wbspy}
SVC=${WBSPY_SERVICE:-wbspy-web}
PY=${WBSPY_PYTHON:-$REPO/../wbspy-venv/bin/python}
PORT=${WBSPY_PORT:-8080}
BRANCH=${WBSPY_BRANCH:-main}

# 日志轮转
if [ -f "$LOG" ] && [ "$(stat -c%s "$LOG" 2>/dev/null || echo 0)" -gt 512000 ]; then
    tail -c 200000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi

exec >> "$LOG" 2>&1
echo ""
echo "========== $(date '+%Y-%m-%d %H:%M:%S') =========="

cd "$REPO" || { echo "  [错误] 仓库目录不存在: $REPO"; exit 1; }

CUR_VER=$(grep -oP '__version__ = "\K[^"]+' wbspy/_version.py 2>/dev/null || echo "?")
CUR_SHA=$(git rev-parse --short HEAD 2>/dev/null || echo "?")
echo "  [当前] 版本 $CUR_VER  提交 $CUR_SHA"

# ---------------------------------------------------------------- 1. fetch（多次重试）
fetch_ok=0
for attempt in 1 2 3 4 5 6; do
    case $attempt in
        1) WAIT=0 ;;
        2) WAIT=20 ;;
        3) WAIT=40 ;;
        4) WAIT=60 ;;
        5) WAIT=90 ;;
        6) WAIT=120 ;;
    esac
    [ "$WAIT" -gt 0 ] && { echo "  [等待] ${WAIT}s 后第 $attempt 次尝试"; sleep "$WAIT"; }

    if timeout 60 git fetch origin "$BRANCH" --quiet 2>&1; then
        echo "  [fetch] 第 $attempt 次成功"
        fetch_ok=1
        break
    fi
    echo "  [fetch] 第 $attempt 次失败"
done

if [ "$fetch_ok" = "0" ]; then
    echo "  [结论] 6 次 fetch 均失败，本次跳过（不动本地代码）"
    exit 0
fi

REMOTE_SHA=$(git rev-parse --short "origin/$BRANCH" 2>/dev/null || echo "?")
echo "  [远端] 提交 $REMOTE_SHA"

if [ "$CUR_SHA" = "$REMOTE_SHA" ]; then
    echo "  [结论] 已是最新，跳过"
    exit 0
fi

echo "  [新提交]"
git log --oneline "HEAD..origin/$BRANCH" 2>/dev/null | head -15 | sed 's/^/    /'

# 依赖是否变化
DEPS_CHANGED=0
if git diff --name-only "$CUR_SHA" "origin/$BRANCH" 2>/dev/null | grep -q "pyproject.toml"; then
    DEPS_CHANGED=1
fi

# ---------------------------------------------------------------- 2. pull（多次重试）
echo "  [执行] git pull"
pull_ok=0
for attempt in 1 2 3 4; do
    if timeout 90 git pull --quiet origin "$BRANCH" 2>&1; then
        pull_ok=1
        break
    fi
    echo "  [pull] 第 $attempt 次失败"
    [ "$attempt" -lt 4 ] && sleep $((attempt * 30))
done

if [ "$pull_ok" = "0" ]; then
    echo "  [失败] pull 多次失败，回滚到原提交 $CUR_SHA"
    git reset --hard "$CUR_SHA" --quiet 2>/dev/null
    exit 1
fi

NEW_VER=$(grep -oP '__version__ = "\K[^"]+' wbspy/_version.py 2>/dev/null || echo "?")
NEW_SHA=$(git rev-parse --short HEAD 2>/dev/null || echo "?")
echo "  [完成] 版本 $CUR_VER → $NEW_VER  提交 $CUR_SHA → $NEW_SHA"

# ---------------------------------------------------------------- 3. 依赖重装
if [ "$DEPS_CHANGED" = "1" ]; then
    echo "  [依赖] pyproject.toml 有变化，重装"
    "$PY" -m pip install -q -e . 2>&1 | tail -3
fi

# ---------------------------------------------------------------- 4. 重启并等待就绪
echo "  [重启] $SVC"
systemctl restart "$SVC" 2>&1

READY=0
for i in $(seq 1 30); do
    sleep 2
    if systemctl is-active --quiet "$SVC" && ss -tln 2>/dev/null | grep -q ":$PORT "; then
        READY=1
        echo "  [就绪] $((i * 2)) 秒内启动完成"
        break
    fi
done

if [ "$READY" = "0" ]; then
    echo "  [警告] 服务 60 秒内未就绪，最近日志："
    journalctl -u "$SVC" --no-pager -n 10 2>/dev/null | tail -8 | sed 's/^/    /'
    exit 1
fi

# ---------------------------------------------------------------- 5. 验活
sleep 2
HTTP=$(curl -s -o /dev/null -w "%{http_code}" --max-time 10 "http://127.0.0.1:$PORT/" 2>/dev/null)
echo "  [验证] HTTP $HTTP"

[ "$HTTP" != "200" ] && { echo "  [警告] HTTP 非 200，请检查"; exit 1; }

echo "  [完成] 更新成功"
echo "========== done =========="
