# 第 1 章：全局架构与边界划分

T3 Code 是一个控制编程 Agent 的极简客户端与服务端系统。它的核心不是自己重新实现大模型推理，而是用一个常驻的 Node WebSocket 服务端包装 Codex、Claude Code、Cursor、OpenCode、Antigravity、Kiro、Pi、Grok 等外部命令行 Agent，再把控制面暴露给 Web、Desktop（Electron）和 Mobile（React Native）三端界面。

这套架构解决一个具体问题：用户希望在笔记本电脑、托管网页 `app.t3.codes` 或手机上同时操控多台开发机上的编程 Agent，但文件系统、Git 仓库、终端进程和本地 CLI 登录态只能留在开发机上。

## 1.1 控制面与执行环境的严格分离

理解 T3 Code 的第一步，是把“执行环境（Environment）”和“客户端（Client）”分开。

一个 Environment 就是一台运行着 `t3` 服务端的机器，连同它拥有的文件系统、Git 仓库、终端 PTY、Provider 凭据以及 SQLite 状态数据库（默认在 `~/.t3/userdata/statev2.sqlite`）。Client 只是通过受认证的 HTTP 和 WebSocket RPC 操控这个 Environment 的界面。

这条边界对桌面端同样有效。Electron 桌面应用虽然自带并拉起了一个本地 `apps/server` 进程，但它的渲染进程依然走完全相同的认证 RPC 通道，不会绕过服务端直接读写项目文件或调用 Provider CLI。

先看最简的客户端与服务端关系：

```mermaid
flowchart LR
    Client["Client (Web / Desktop / Mobile)"] -->|HTTP / WebSocket RPC| Server["Environment (apps/server)"]
```

把执行资源放进 Environment 内部后，所有有状态的本地能力都被收口到服务端一侧：

```mermaid
flowchart LR
    Client["Client (Web / Desktop / Mobile)"] -->|Authenticated RPC| Server["Environment (apps/server)"]
    Server --> State["SQLite 状态库 (statev2.sqlite)"]
    Server --> Workspace["文件系统 / Git / Worktree / 终端"]
    Server --> Providers["外部 Agent CLI 进程"]
```

再把多环境与远程传输加进来，整张系统全景就成形了。无论客户端是连本机、局域网、Tailscale、SSH 端口转发，还是走 T3 Connect 的 Cloudflare 隧道，传输方式只改变“怎么连到服务端”，不改变“谁负责执行”。

```mermaid
flowchart LR
    subgraph Clients["多端客户端"]
        Web["Web / app.t3.codes"]
        Desktop["Desktop Renderer"]
        Mobile["Mobile (iOS / Android)"]
    end

    Web & Desktop & Mobile --> Runtime["packages/client-runtime (连接与状态同步)"]
    Runtime -->|直连 / Tailscale / SSH / T3 Connect| EnvA["Environment A (本机或桌面内置服务端)"]
    Runtime -->|直连 / Tailscale / SSH / T3 Connect| EnvB["Environment B (远程开发机服务端)"]

    subgraph EnvA_Inner["Environment 内部所有权"]
        EnvA --> StateA["SQLite + 编排引擎"]
        EnvA --> GitA["工作区 + 隐藏 Git Ref"]
        EnvA --> ProcA["Provider 子进程 + PTY"]
    end
```

维护者在 `docs/internals/01_architecture.md` 中明确写下了这条设计红线：远程客户端绝不能用自己的本地文件系统、本地凭据或本机回环地址去替代目标 Environment 的状态。后面第 6 章会看到，哪怕在 Electron 的远程预览窗口里打开 `localhost` 网页，桌面端也会通过固定 SOCKS5 代理把流量隧道回远程服务端，如果隧道失败就直接报错，绝不悄悄回退到本机的 `localhost`。

## 1.2 Monorepo 的四层所有权边界

整个仓库是一个由 pnpm 管理的 Monorepo，代码按职责切分为四块核心边界。

| 目录 | 角色 | 所有权与边界 |
| --- | --- | --- |
| `apps/server` | 服务端与 CLI（`t3`） | 持有 Provider 进程、PTY 终端、Git 与 Checkpoint、SQLite 持久化状态、项目文件、MCP 服务与预览代理。 |
| `packages/contracts` | 线协议契约 | 用 Effect Schema 定义全部 WebSocket RPC（约 170 多个接口）、HTTP API、命令、领域事件、能力描述与权限表。无重型运行时逻辑。 |
| `packages/client-runtime` | 跨端客户端运行时 | 统一承载连接管理、断线重连、多环境路由、订阅状态同步与受保护的 RPC 命令。Web、Desktop 渲染层和 Mobile 共用这一套逻辑。 |
| `packages/provider-*` | Provider 适配包 | 把每个外部 Agent 的私有协议、进程管理和怪癖隔离在 `ProviderAdapterV2` 之后。编排层和界面只读能力标志，不判断 Provider 名称。 |

围绕这四层，仓库还有几组按同一插件思路拆分的支撑包：

- `apps/web`、`apps/desktop`、`apps/mobile`、`apps/marketing`：四个前端与壳工程。其中 `apps/desktop` 的渲染层直接复用 `apps/web` 的构建产物，仅通过受限的 `window.desktopBridge` 补齐原生窗口、预览隧道与内置服务端管理能力。
- `packages/shared`：纯工具与底层运行时原语（例如 `KeyedLock`、`nodeSqliteClient`、`relayClient`、`socketFrameParts`），严格采用子路径导出，不提供顶层 barrel 文件。
- `packages/source-control-*` 与 `packages/secret-provider-*`：代码托管平台驱动（GitHub、GitLab、Bitbucket、Azure DevOps、Forgejo 等）和密钥库驱动（如 1Password），结构上照搬 Provider 的“客户端安全元数据 + 服务端 Effect 驱动”拆分方式。
- `packages/effect-acp`、`packages/effect-codex-app-server`、`packages/ssh`、`packages/tailscale`：独立封装的协议客户端与网络通道库。
- `native/`：少量必须脱离 Electron 主进程或需要系统原生 API 的独立编译二进制（Rust 资源监控 `t3-resource-monitor`、macOS 端侧语音转写 Swift 二进制 `t3-apple-speech`、Linux 浏览器密钥工具 `t3-browser-secret`）。
- `oxlint-plugin-t3code/`、`evals/`、`scripts/scenarios/`：用静态 AST 规则、模型行为评测和真实应用端到端场景锁住架构纪律。

为什么要把 `packages/client-runtime` 独立出来，而不是让 Web 和 Mobile 各自维护一套连接代码？维护者在 `docs/internals/09_connection-runtime.md` 中给出了直接原因：连接重试、多环境状态和订阅恢复如果分散在各端，很快就会出现互相打架的重连循环，且 Web 与 Mobile 的行为会迅速分叉。把平台差异（本地存储、安全存储、网络状态回调、系统唤醒信号）收窄为薄薄一层 `ConnectionPlatform` 注入，就能保证三端共用同一个连接状态机。

## 1.3 配置归属：绝不跨环境静默回退

在多环境系统里，最容易出事故的不是网络断线，而是“改错了机器的配置”。T3 Code 把配置按所有权切成了两半（`docs/internals/01_architecture.md`）：

1. 客户端偏好（主题、界面布局、本地快捷键偏好等）存在当前客户端本地。
2. 环境默认配置（`ServerSettings`）与项目覆盖配置（`projectSettingsOverrides`）存在对应服务端自己的数据库里。

由此导出两条硬约束：

- 如果目标环境当前不可达，绝不能静默回退去读写另一台环境的配置。
- 设置界面里的“All environments（所有环境）”选项，只是对当前已连接的多台服务器执行一次显式批量修改，它不是一份持久化全局默认值，也不承诺同步给后续新连上的机器。

## 1.4 领域模型：从 Project 到 Turn 的生命周期

在进入源码细节之前，需要先把几个核心实体之间的从属关系理顺。

- 一个 `Environment` 包含多个 `Project`，每个 Project 指向该机器上的一个根目录（Workspace Root）。
- 一个 `Project` 包含多个 `Thread`。Thread 是持久化的对话和工作记录，它保存在 SQLite 中，不会因为底层 Codex 或 Claude CLI 进程退出、崩溃或空闲回收而消失。
- 每个 `Thread` 可以绑定在项目主目录，也可以拥有自己独立的 Git `Worktree`（甚至是多仓库组成的 Task Folder）。
- 一个 `Thread` 里包含按时间推进的多个 `Run`（对应用户视角的一次 `Turn`）。每个 Run 背后会挂载一个或多个 `ProviderSession` 与 `ProviderThread` 引用。
- `RuntimeMode`（权限策略，决定 Agent 能不能自动写文件或跑命令）和 `InteractionMode`（交互方式，比如普通执行还是 Plan 规划模式）是两个独立维度，互不混淆。

## 1.5 一次完整 Turn 的端到端预演

为了把后面八章串成一个整体，我们先沿着一条真实路径走一遍：当用户在聊天框输入需求并按下回车后，请求如何穿过客户端、网络、编排引擎和外部 CLI，最终把代码改动和 Diff 带回屏幕。

第一步，客户端只负责发命令并接收“意图已落盘”的确认：

```mermaid
sequenceDiagram
    participant UI as Client UI (Web/Mobile)
    participant CR as client-runtime
    participant WS as apps/server (ws.ts)
    participant Orch as Orchestrator + EventSink

    UI->>CR: 触发 message.dispatch
    CR->>CR: permissionAtom 与 RpcPermissionGuard 校验作用域
    CR->>WS: WebSocket RPC dispatchCommand
    WS->>WS: RpcAuthorization 服务端鉴权
    WS->>Orch: 串行获取 Thread 锁，纯函数决策事件
    Orch->>Orch: 单 SQLite 事务写入 Receipt + Event + Projection + Outbox
    Orch-->>WS: 返回 sequence（仅代表意图落盘）
    WS-->>CR: RPC 立即返回
```

第二步，真正的外部 I/O 发生在事务提交之后。后台 `EffectWorker` 从发件箱认领任务，拉起 Provider 并回流流式事件：

```mermaid
sequenceDiagram
    participant Outbox as EffectOutbox + EffectWorker
    participant Start as ProviderTurnStartService
    participant Adapter as ProviderAdapterV2 (Codex/Claude/ACP)
    participant Sink as EventSink + ProviderCommitBatch
    participant Client as 已订阅的 Client

    Outbox->>Start: 认领 provider-turn.start（按 Thread 串行）
    Start->>Start: 恢复缺失 Worktree / 准备 Context Handoff / 抓基线 Checkpoint
    Start->>Adapter: openSession + startTurn
    loop 流式输出期间
        Adapter-->>Sink: text/tool/plan/subagent 事件流
        Sink->>Sink: 合并写批次（上限 64 条或 1 MiB）写入 SQLite 投影
        Sink-->>Client: 通过 PubSub 推送给 ThreadStream 订阅者
    end
```

第三步，Provider 轮次结束并不等于所有收尾都结束。系统把“Agent 干完活”和“抓 Git 快照与刷新 PR 状态”拆成两步：

```mermaid
sequenceDiagram
    participant Adapter as ProviderAdapterV2
    participant Sink as EventSink
    participant Worker as EffectWorker
    participant Git as CheckpointCaptureService
    participant Client as Client UI

    Adapter-->>Sink: turn.terminal
    Sink->>Sink: 原子写入 run.status=completed，同时入队 checkpoint.capture
    Sink-->>Client: 客户端立刻停止转圈，标记 Checkpoint 待生成
    Note over Sink,Worker: 此时编排决策仍把该 Run 视为 waiting，后续消息与回滚自动排队等待快照完成
    Worker->>Git: 认领 checkpoint.capture
    Git->>Git: 在独立临时索引中写入隐藏 Git Ref（不污染用户分支）
    Git->>Sink: 提交 checkpoint.captured 与 run.checkpointId
    Sink-->>Client: 推送 Diff 可用状态，并释放后续排队消息
```

记住这条链路里的四个关键接缝：

1. 命令决策不做 I/O，也不等待外部进程。
2. 状态更新与副作用意图在同一个 SQLite 事务里提交，避免“数据库改了但任务丢了”或“任务跑了但状态没落盘”。
3. 协议细节全部留在适配器里，上层编排只看能力声明。
4. 客户端收到的永远是受控窗口内的投影和增量事件，而不是把整棵数据库或原始命令行 stdout 塞进 WebSocket。

下一章，我们就直接拆开服务端的核心心脏：`apps/server/src/orchestration-v2/`。
