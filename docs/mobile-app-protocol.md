# WorkBuddy 移动端（Android）逆向报告

> 侦察时间：2026-11-29 · 样本：官网直链 `workbuddy-latest.apk`（212MB，`download.codebuddy.cn/web/workbuddy/workbuddy-latest.apk`）
> 目的：确认「官方端对话是否服务端存储」——这决定账号池能否直接读官方端（含云电脑）的聊天。

## 1. App 架构

| 层 | 技术 | 位置 |
|---|---|---|
| 业务主体 | **Flutter（Dart AOT）** | `lib/arm64-v8a/libapp.so`（字符串明文可读） |
| 壳/推送/登录 | React Native + 原生 | `assets/index.android.bundle`、classes*.dex |
| 云电脑串流 | 腾讯云游戏 WebRTC | `cloudrender/cloudgame/cgmanager`、`webrtc.liveplay.myqcloud.com` |

核心结论先行：**对话记录是服务端存储的**（手机端日志原话 `[CloudChatNotifier] initFromStorage: remote-only ... messages reload from server`；「跨端接力」`fork-query` 直接从服务端 fork 出 `newSessionId`）。官方客户端只是薄壳——**池账号凭 accessToken 完全可以绕过官方客户端直接读写服务端会话**。

## 2. 服务端接口图（host：`www.workbuddy.cn`，staging 同路径）

### 2.1 会话与消息（账号池读官方对话的关键）

| 接口 | 作用 | 证据 |
|---|---|---|
| `GET /api/session/messages` | **读会话消息**（分页） | `[CloudChatNotifier]` 拉历史；404 时日志「session/sandbox gone」 |
| `POST /v2/agent-gateway` | **聊天发送/流式接收**（SSE，`application/json, text/event-stream`） | agent 网关主通道 |
| `/api/session/fork-query` | **跨端接力**：fork 会话返回 `newSessionId`（`[ForkQuery] ok: newSessionId=`） | 证明会话是服务端实体、跨端可续 |
| `/v2/chat/queue/status` / `cancel` | 任务队列状态/取消 | 排队执行的任务 |
| `/api/memory/profile`、`/api/memory/update_profile` | 记忆档案读写 | |

### 2.2 云电脑（RemoteDesk）

调用链：`alloc` → `start` → `urlsign` → WebRTC 拉流。

| 接口 | 作用 |
|---|---|
| `/as/conversation-sync/remotedesk/alloc` | 分配云电脑实例（返回 `connId`，需 pushToken/deviceId） |
| `/as/conversation-sync/remotedesk/start` | 启动（`RemoteDesktopStartStatus` 状态机） |
| `/as/conversation-sync/remotedesk/urlsign` | **给 `webrtc://` 串流地址签名**（校验 `sessionid == connId`、deviceType） |
| `/as/conversation-sync/remotedesk/stop` | 释放 |
| `/agentos/links/runtimes/`、`/runtimes/([^/?#]+)` | agent 运行时（云沙箱）链接 |
| `/as/workdir/list` | 云端工作目录 |

串流底层是腾讯云游戏引擎（`/cloudrender/cloudgame/cgmanager/alloc_instance`、`webrtc.liveplay.myqcloud.com` 拉流，`&appid=remotedesktop`）。**urlsign 产出的是标准 WebRTC 播放地址 → 理论上可用 WebRTC 播放器只读观看云电脑画面**；键鼠操控是另一套双向通道，复刻成本高，建议第一期不做。

### 2.3 设备与在线（与桌面端逆向吻合）

| 接口 | 作用 |
|---|---|
| `/as/conversation-sync/devices/online` | 设备在线查询 |
| `/edge-cloud/credentials` | Channel 凭据（与 docs/mobile-pairing-protocol.md 一致） |

### 2.4 鉴权

- `Authorization: Bearer <accessToken>`（`TokenResponse(accessToken: ...)`，与 wbspy 账号库存的同源）
- 另有 `x-device-token` 头（设备绑定）
- **clientType 门禁基本在客户端侧**：so 内大量「xxx isn't supported on mobile yet. Please link on desktop.」类字符串——是 App 自己按端隐藏入口，服务端接口未必校验

## 3. 对 wbspy 的结论（回答「有没有实现必要」）

1. **池账号读官方端对话：可行，且是正确路线。** 对话在服务端（`/api/session/messages`），云电脑任务的聊天与产物同为服务端会话——不需要官方客户端在场，不需要 edge-sync 通道。
2. **从池账号发消息同步回官方端：可行。** 走 `/v2/agent-gateway` 原生通道，发出的消息在手机/网页/云电脑全端可见（当前 wbspy 的 OpenAI 兼容网关做不到这一点）。
3. **云电脑画面只读观看：可试。** urlsign 后是标准 WebRTC 流；操控暂不做。
4. **形态**：wbspy 新 tab「会话」＝多账号统一收件箱（官方任何端都做不到按池切换查看）。

## 4. 待确认（下一步）

以上路径与日志证据来自静态逆向；**请求/响应字段形状**需真实流量确认。两个途径任选：
- 官方网页端登录（池账号）→ DevTools Network 抓 HAR（打开会话 + 发一条消息）
- 或给沙箱的 wbspy 登录一个真账号，直接探测 `/api/session/messages` 等端点

拿到形状后即可实现「会话」tab（列表 → 消息 → 可选续聊 → 云电脑会话/产物只读）。
