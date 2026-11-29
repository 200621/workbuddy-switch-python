# 运维脚本（Linux systemd）

服务器（如 onecloud / ARM 小主机）上长期运行时用得着的东西，放在这里方便复用。

## wbspy-update-check.sh —— 网关每日自动更新

拉上游最新代码 → 重装依赖（如需要）→ 重启服务 → 验活。配 systemd timer 每天凌晨跑一次。

### 为什么不是简单的 `git pull`

国内网络访问 GitHub 有三个坑，这个脚本逐个绕开：

| 坑 | 现象 | 对策 |
|---|---|---|
| **DoH 返回的 IP 不可达** | 阿里 DoH 给出 `20.205.243.165`，实测 curl 全部超时 | 不注入 DoH IP，直连优先，用系统 DNS |
| **TLS 间歇性断连** | `GnuTLS recv error (-110): The TLS connection was non-properly terminated` | fetch 重试 6 次，间隔 0/20/40/60/90/120s |
| **服务重启有过渡态** | `systemctl restart` 后立刻 `is-active` 返回 inactive | 轮询最多 60 秒，同时检查 systemd 状态和端口监听 |

### 安全边界

- **fetch 全失败** → 直接跳过，不动本地代码
- **pull 失败** → `git reset --hard` 回滚到原提交
- **服务未就绪** → 打印最近日志并返回非 0，不假装成功
- **日志轮转** → 超过 500KB 截断保留末尾 200KB

### 部署

```bash
# 1. 安装脚本
sudo cp wbspy-update-check.sh /usr/local/bin/
sudo chmod +x /usr/local/bin/wbspy-update-check.sh

# 2. 安装 timer
sudo cp wbspy-update.service wbspy-update.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wbspy-update.timer

# 3. 确认
systemctl list-timers wbspy-update.timer
```

### 手动跑一次

```bash
sudo /usr/local/bin/wbspy-update-check.sh
tail -30 /var/log/wbspy-update-check.log
```

### 环境变量

脚本头部可改，也可运行时覆盖：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `WBSPY_UPDATE_LOG` | `/var/log/wbspy-update-check.log` | 日志路径 |
| `WBSPY_REPO` | `/opt/wbspy` | 仓库路径 |
| `WBSPY_SERVICE` | `wbspy-web` | systemd 服务名 |
| `WBSPY_PYTHON` | `$WBSPY_REPO/../wbspy-venv/bin/python` | 虚拟环境解释器 |
| `WBSPY_PORT` | `8080` | 验活端口 |
| `WBSPY_BRANCH` | `main` | 跟踪分支 |

### 日志样例

```
========== 2026-11-29 07:02:44 ==========
  [当前] 版本 0.2.68  提交 e5d7ba5
  [远端] 提交 d587a5e
  [新提交]
    d587a5e release: v0.2.69 — 手机连接大版本
    358a9b2 feat(mobile): 补齐原始 edge-sync 默认指令面
  [执行] git pull
  [完成] 版本 0.2.68 → 0.2.69  提交 e5d7ba5 → d587a5e
  [重启] wbspy-web
  [就绪] 30 秒内启动完成
  [验证] HTTP 200
  [完成] 更新成功
========== done ==========
```

## 相关：服务开机自启别忘了

配 systemd 时最容易漏的一步 —— 写了 `[Install]` 段但没 `enable`，机器一重启服务就没了：

```bash
sudo systemctl enable wbspy-web
systemctl is-enabled wbspy-web   # 应输出 enabled
```
