"""发布时自动截图 + 更新 README「界面预览」段。

用法：
    python tools/screenshot.py                 # 本机起 wbspy web → 截全部 tab → 更新 README
    python tools/screenshot.py --no-readme     # 只截图
    python tools/screenshot.py --base-url http://127.0.0.1:8178   # 复用已在跑的实例

流程：隔离 HOME 起一个干净实例（无账号数据，UI 呈现空态/演示文案）→
Playwright 逐 tab 点击截图到 docs/screenshots/<tab>.png →
按 TABS 清单重写 README 的 <!-- screenshots:start --> … end 段。
以后 Web UI 加新 tab，只需往 TABS 里加一行，README 预览自动跟上。
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# tab id → (截图文件名, README 说明)。顺序即 README 展示顺序。
# login 单独做头图，不进网格。
TABS: dict[str, tuple[str, str]] = {
    "dash":      ("dash.png",      "概览（池健康 / 今日请求 / 服务状态）"),
    "accounts":  ("accounts.png",  "账号池（优先级策略 + 健康总览）"),
    "auto":      ("auto.png",      "积分自动化（托管节奏 + 运行历史）"),
    "gateway":   ("gateway.png",   "OpenAI 兼容网关"),
    "log_drawer": ("log_drawer.png", "全局日志抽屉（实时/历史/调试，任意页面右下角唤出）"),
    "free":      ("models.png",    "我的模型（聚合目录）"),
    "switch":    ("switch.png",    "桌面切换"),
    "hide":      ("hide.png",      "屏蔽（对话渠道一键下架）"),
    "changelog": ("changelog.png", "更新日志"),
    "diag":      ("diag.png",      "诊断"),
    "lite":      ("lite.png",      "瘦客户端 /lite（手机友好四屏：状态/聊天/签到/官方会话）"),
}
HERO = ("login", "login.png", "登录渠道墙（13 家渠道扫码登录）")

SHOTS_START = "<!-- screenshots:start -->"
SHOTS_END = "<!-- screenshots:end -->"


def _start_server(home: Path, port: int) -> subprocess.Popen:
    """隔离 HOME 起干净实例（避免污染真实 ~/.wbspy）。"""
    env = dict(os.environ, HOME=str(home), WBSPY_NO_BROWSER="1")
    proc = subprocess.Popen(
        [sys.executable, "-m", "wbspy", "web", "--port", str(port)],
        cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    import socket
    for _ in range(60):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return proc
        except OSError:
            time.sleep(0.5)
    proc.terminate()
    raise RuntimeError("wbspy web 启动超时")


def take_shots(base_url: str, out_dir: Path) -> list[str]:
    """逐 tab 截图，返回落盘文件名列表。"""
    from playwright.sync_api import sync_playwright

    out_dir.mkdir(parents=True, exist_ok=True)
    done: list[str] = []
    exe = os.environ.get("WBSPY_CHROMIUM") or None   # 默认交给 playwright 找
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=exe, headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = browser.new_page(
            viewport={"width": 1440, "height": 900},
            device_scale_factor=2)                    # 2x 更清晰
        page.goto(base_url, wait_until="networkidle")
        page.wait_for_timeout(1200)
        # 新版本弹窗（updModal）等 .on 类会挡住后续点击——截图前一律关掉
        page.evaluate(
            "document.querySelectorAll('.modal.on')"
            ".forEach(m => m.classList.remove('on'))")
        page.wait_for_timeout(200)

        def shoot(tab_id: str, filename: str) -> None:
            if tab_id != "login":
                page.click(f'button[data-tab="{tab_id}"]')
                page.wait_for_timeout(900)            # 等异步数据/动效
            page.screenshot(path=str(out_dir / filename))
            done.append(filename)
            print(f"  ✓ {filename}")

        # 头图：登录渠道墙
        shoot("login", HERO[1])
        for tab_id, (filename, _cap) in TABS.items():
            if tab_id == "lite":                      # 瘦客户端：独立页面 + 手机视口
                page.set_viewport_size({"width": 420, "height": 800})
                page.goto(base_url + "/lite", wait_until="networkidle")
                page.wait_for_timeout(1500)
                page.screenshot(path=str(out_dir / filename))
                done.append(filename)
                print(f"  ✓ {filename}")
            elif tab_id == "log_drawer":                # 悬浮抽屉：点 📜 唤出
                page.click("#logFab")
                page.wait_for_timeout(700)
                page.screenshot(path=str(out_dir / filename))
                done.append(filename)
                print(f"  ✓ {filename}")
                page.click("#logDrawerBg")            # 关抽屉
                page.wait_for_timeout(300)
            else:
                shoot(tab_id, filename)
        browser.close()
    return done


def update_readme(readme: Path) -> bool:
    """按 TABS 清单重写预览段；无标记时提示先埋标记。返回是否改动。"""
    text = readme.read_text(encoding="utf-8")
    if SHOTS_START not in text or SHOTS_END not in text:
        print(f"!! README 缺少 {SHOTS_START}…{SHOTS_END} 标记，跳过更新")
        return False

    def img(name: str, cap: str) -> str:
        return (f"[![{cap}](docs/screenshots/{name})]"
                f"(docs/screenshots/{name})")

    hero_cap = HERO[2]
    lines = [
        SHOTS_START,
        "",
        img(HERO[1], hero_cap),
        "",
        "| | |",
        "|---|---|",
    ]
    entries = [(name, cap) for name, cap in TABS.values()]
    for i in range(0, len(entries), 2):
        pair = entries[i:i + 2]
        cells = [img(n, c) for n, c in pair]
        if len(cells) == 1:
            cells.append("")
        lines.append("| " + " | ".join(cells) + " |")
    caps = " · ".join([hero_cap] + [cap for _n, cap in TABS.values()])
    lines += ["", f"*{caps}。以上为演示数据截图。*", "", SHOTS_END, ""]
    new_block = "\n".join(lines)

    start = text.index(SHOTS_START)
    end = text.index(SHOTS_END) + len(SHOTS_END)
    updated = text[:start] + new_block + text[end:]
    # 折叠块后可能残留旧的说明行（斜体注释），清理紧随其后的旧斜体行
    updated = re.sub(
        r"\n\*[^*\n]*以上为演示数据截图\*。?", "", updated)
    # new_block 尾部带一个换行，反复运行会在段后累积空行——压回固定两个
    updated = re.sub(r"(<!-- screenshots:end -->)\n{3,}", r"\1\n\n", updated)
    if updated != text:
        readme.write_text(updated, encoding="utf-8")
        return True
    return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8199)
    ap.add_argument("--base-url", help="复用已在跑的实例（不另起进程）")
    ap.add_argument("--out", default="docs/screenshots")
    ap.add_argument("--readme", default="README.md")
    ap.add_argument("--no-readme", action="store_true", help="只截图")
    args = ap.parse_args()

    out_dir = ROOT / args.out
    proc = None
    if args.base_url:
        base_url = args.base_url
    else:
        home = Path(os.environ.get("WBSPY_SHOT_HOME") or "/tmp/wbspy-shots")
        home.mkdir(parents=True, exist_ok=True)
        print(f"起隔离实例（HOME={home}）…")
        proc = _start_server(home, args.port)
        base_url = f"http://127.0.0.1:{args.port}"
    try:
        print(f"截图 → {out_dir}")
        take_shots(base_url, out_dir)
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    if not args.no_readme and update_readme(ROOT / args.readme):
        print(f"README 已更新：{args.readme}")


if __name__ == "__main__":
    main()
