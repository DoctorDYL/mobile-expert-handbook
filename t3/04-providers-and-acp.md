# 第 4 章：Provider 适配层与 ACP 协议体系

T3 Code 同时支持十几种编程 Agent：Codex、Claude Code、Antigravity、Cursor、Grok、OpenCode、Kiro、Pi、Muse、fx，以及任意遵循 ACP 协议的外部代理。如果编排引擎和前端界面到处写 `if (provider === "codex")` 或 `if (provider === "claude")`，每接一个新 Agent 就会把整个仓库改得千疮百孔。

这一章结合真实适配器源码，讲清楚 T3 Code 如何用五层对象模型把外部进程隔离干净，如何用 12 组结构化能力标志取代按名称分支，以及 Codex、Claude Code 和 ACP 三大路线在底层究竟是怎么跑起来的。

## 4.1 五层对象模型：从驱动到运行会话

理解 Provider 子系统，先不要混用“Provider”这一个词。仓库把静态集成代码、用户账号配置和运行中的子进程拆成了五个独立概念（`docs/internals/00_glossary.md`、`docs/internals/03_providers.md`）。

先看静态到配置这一半：一个 `Driver` 是某种 Agent 的无状态工厂，负责创建多个互相隔离的 `ProviderInstance`。

```mermaid
flowchart LR
    Driver["ProviderDriver (静态工厂，如 CodexDriver / ClaudeDriver)"] -->|create() 在独立 Scope 构建| Inst1["ProviderInstance A (个人账号 / CODEX_HOME A)"]
    Driver -->|create() 在独立 Scope 构建| Inst2["ProviderInstance B (公司账号 / CODEX_HOME B)"]
```

把协议翻译与运行进程接上后，完整的五层边界就清晰了：

```mermaid
flowchart LR
    Driver["ProviderDriver (packages/provider-*)"] --> Inst["ProviderInstance (账号配置 / 密钥 / continuationIdentity)"]
    Inst --> Adapter["ProviderAdapterV2 (纯协议翻译边界 + 能力声明)"]
    Adapter -->|openSession()| Session["ProviderSession (活子进程，可挂一条或多条 ProviderThread)"]
    Session -->|Stream ProviderAdapterV2Event| Orch["orchestration-v2 (只看能力，不看名字)"]
```

每个层级对应明确的源码职责：

| 层级 | 核心类型与源码位置 | 职责 |
| --- | --- | --- |
| Provider | `ProviderDriverKind`（`packages/contracts/src/providerInstance.ts`） | Agent 运行时种类的领域标识（如 `codex`、`claudeAgent`、`acpRegistry`）。 |
| Driver | `ProviderDriver`（`packages/provider-core/src/server/driver.ts`，注册在 `apps/server/src/provider/builtInDrivers.ts`） | 声明 `configSchema`、`defaultConfig`、`metadata`、可选的 `usage` 读取器，以及在子 `Scope` 中构建实例的 `create(input)`。 |
| Provider Instance | `ProviderInstance`（`apps/server/src/provider/ProviderInstanceRegistry.ts`） | 一份独立配置的账号与运行环境，持有自己的设置、经 `SecretResolver` 解析后的密钥、环境变量、`continuationIdentity`、状态快照和 `orchestrationAdapter`。同一驱动下的两个实例绝不共享任何可变状态。 |
| Adapter | `ProviderAdapterV2`（`packages/provider-core/src/server/ProviderAdapter.ts`） | 挂在实例上的协议边界，暴露 `getCapabilities()`、`planSelectionTransition()` 和 `openSession(input)`，把底层私有协议翻译为统一的 `ProviderAdapterV2Event` 事件流。 |
| Session | `ProviderAdapterV2SessionRuntime`（由 `apps/server/src/orchestration-v2/ProviderSessionManager.ts` 监管） | 绑定到 `ProviderSessionId` 的真实子进程或长连接，暴露 `ensureThread`、`resumeThread`、`startTurn`、`steerTurn`、`interruptTurn`、`respondToRuntimeRequest`、`rollbackThread`、`forkThread` 等方法。Session 随时可以空闲回收或崩溃重启，但上层的 `Thread` 不会丢失。 |

在包边界上（参考实现为 `packages/provider-pi`），服务端 Provider 包只允许导入 `@t3tools/provider-core/server/*`、`@t3tools/contracts` 和 `@t3tools/shared`，禁止反向依赖 `apps/server`，需要访问路径、配置、附件或凭据存储时一律走 `ProviderHost` 接口；客户端配置元数据从 `./client` 导出，保持浏览器和 React Native 安全。应用层 ID 为主键，原生 ID 统一包装为带作用域与强度等级的 `OrchestrationV2ProviderRef`（`{ driver, nativeId, strength: "strong" | "weak" | "none" }`）。

## 4.2 能力驱动：用 12 组声明替代名字判断

`OrchestrationV2ProviderCapabilities`（`packages/contracts/src/orchestrationV2.ts:301-448`）把一个 Agent 的能力拆成 12 个维度：`sessions`、`threads`、`turns`、`streaming`、`tools`、`approvals`、`planning`、`subagents`、`context`、`checkpointing`、`identity`、`runtimePolicy`。

编排层与客户端严格遵循两条诚实能力原则（`docs/internals/03_providers.md`）：

1. **绝不假装原生权限模式**：只暴露 Provider 原生能强制执行的模式，绝不靠 T3 在中间自动点击同意来伪造“自动接受”。遇到未提供的旧模式时，`RuntimePolicyV2.resolve` 直接降级回 `approval-required`。
2. **能力不足即按契约退化**：Fork 时满足 `threads.canForkThread && nativeThreadRef.strength === "strong"` 走原生 `session.forkThread`，否则创建 `OrchestrationV2ContextTransfer` 在下一轮注入可移植摘要；切换模型/实例时结合 `continuationIdentity` 与 `adapter.planSelectionTransition` 决定 `reuse`、`switch_model_in_session`、`restart_and_resume`、`create_with_handoff` 或 `reject`；会话空闲回收也按 `canResumeAfterRestart` 分档（支持原生恢复 2 分钟回收，不支持则放宽到 30 分钟）。

## 4.3 Codex 适配器源码拆解（`CodexAdapterV2.ts`）

Codex 通过 `packages/effect-codex-app-server/src/client.ts` 与 `codex app-server` 走 stdio NDJSON JSON-RPC 通信，单进程可承载多条 Provider Thread（`supportsMultipleProviderThreadsPerSession: true`），并通过影子 `CODEX_HOME` 隔离多账号。

### 权限映射、额外写目录与不可信应用上下文隔离

看 `apps/server/src/orchestration-v2/Adapters/CodexAdapterV2.ts:931-973` 的 `buildCodexTurnStartParams`：

```ts
// apps/server/src/orchestration-v2/Adapters/CodexAdapterV2.ts:931-973
const runtimeModeDefaults = codexRuntimeModeTurnDefaults(input.runtimePolicy.runtimeMode);
const approvalPolicy =
  input.runtimePolicy.approvalPolicy === undefined
    ? runtimeModeDefaults.approvalPolicy
    : yield* decodeTurnApprovalPolicy(input.runtimePolicy.approvalPolicy);
const baseSandboxPolicy =
  input.runtimePolicy.sandboxPolicy === undefined
    ? runtimeModeDefaults.sandboxPolicy
    : yield* decodeTurnSandboxPolicy(input.runtimePolicy.sandboxPolicy);
const extraRoots = input.runtimePolicy.workspace?.extraRoots ?? [];
const sandboxPolicy =
  baseSandboxPolicy?.type === "workspaceWrite" && extraRoots.length > 0
    ? {
        ...baseSandboxPolicy,
        writableRoots: [
          ...new Set([...(baseSandboxPolicy.writableRoots ?? []), ...extraRoots]),
        ],
      }
    : baseSandboxPolicy;
// ...
// MCP-written app context must be quoted user input, not developer instructions.
const appContext = Object.fromEntries(
  (input.appContext ?? []).map((entry) => [
    entry.key,
    { kind: "untrusted" as const, value: entry.text },
  ]),
);
```

这里有两个特别容易被忽略的细节：

1. **多仓库工作区与权限正交映射**：`codexRuntimeModeTurnDefaults` 把 T3 的四档 `runtimeMode` 映射到 Codex 原生 `{ approvalPolicy, approvalsReviewer, sandboxPolicy }`（`approval-required` 对应 `untrusted`/`user`/`readOnly`，`auto-accept-edits` 对应 `on-request`/`user`/`workspaceWrite`，`auto` 对应 `on-request`/`auto_review`/`workspaceWrite`，`full-access` 对应 `dangerFullAccess`）。当用户在多仓库 Task Folder 中工作时，L940-949 自动把 `workspace.extraRoots` 去重并入 `writableRoots`。而 `interactionMode`（`default` / `plan`）在每轮通过 `collaborationMode` 独立下发。
2. **提示词注入防线（L967-973）**：外部 MCP 工具写进来的 `appContext` 必须标记为 `{ kind: "untrusted", value: entry.text }` 当作引用用户输入传入，绝不能塞进高特权的 developer instructions，防止外部上下文提权覆盖系统指令。

### 解决“早期停止（Early Stop）”竞态的 `nativeStartReady` 闸门

用户刚点发送就立刻点停止时，`turn/start` 往往只收到了排队确认，Codex 还没发出 `turn/started`。如果直接发 `turn/interrupt`，Codex 可能会把中断吞掉并让轮次挂死。看 `CodexAdapterV2.ts:9162-9195` 的解法：

```ts
// apps/server/src/orchestration-v2/Adapters/CodexAdapterV2.ts:9162-9195
// Null start timestamps ACK queued turns; interruption must wait for turn/started.
if (context.nativeStartReady !== undefined) {
  const ready = yield* Deferred.await(context.nativeStartReady).pipe(
    Effect.timeoutOption("10 seconds"),
  );
  if (Option.isNone(ready)) {
    return yield* toProtocolError(
      "Codex did not start the queued turn within 10 seconds; Stop could not be delivered.",
    );
  }
}
if ((yield* Ref.get(activeTurns)).get(context.nativeTurnId) !== context) {
  continue;
}
yield* client.request("turn/interrupt", {
  threadId: yield* getNativeThreadId(context.providerThread),
  turnId: context.nativeTurnId,
});
// 随后并发终止已追踪后台终端，并在 CODEX_STOP_CONFIRM_TIMEOUT_MS (10s) 内等完成确认
const [, completed] = yield* Effect.all(
  [
    terminateTrackedTerminals(interruptTargets),
    Effect.forEach(
      interruptTargets,
      (target) => Deferred.await(target.completion),
      { concurrency: "unbounded", discard: true },
    ).pipe(Effect.timeoutOption(CODEX_STOP_CONFIRM_TIMEOUT_MS)),
  ],
  { concurrency: "unbounded" },
);
```

收到排队确认时，适配器为该轮挂上一枚 `nativeStartReady: Deferred<void>`（L2772），直到真正收到 `turn/started` 通知才 `Deferred.succeed`（L5501 / L7538）。中断路径先等最多 10 秒让 `nativeStartReady` 落地，再次确认 `activeTurns` 仍是同一轮，再发送 `turn/interrupt`，并并发清理关联后台终端、等待 10 秒终态确认，超时则抛 `ProviderAdapterInterruptTimeoutError` 交由界面触发强制停止。

## 4.4 Claude Code 适配器源码拆解（`ClaudeAdapterV2.ts`）

Claude Code 走 `@anthropic-ai/claude-agent-sdk` 的 `query()` 接口（单会话单线程），核心工程难点在两个地方：进程树防泄漏和基于消息 UUID 的回滚。

### 五条管道与进程组防孤儿机制（`spawnClaudeProcessGroup`）

Claude CLI 运行时会再拉起 MCP 子服务与工具子进程。如果 T3 服务端崩溃或被强杀，普通的子进程 `kill()` 会把这些孙进程全部漏成孤儿僵尸进程。看 `apps/server/src/orchestration-v2/Adapters/ClaudeAdapterV2.ts:429-481`：

```ts
// apps/server/src/orchestration-v2/Adapters/ClaudeAdapterV2.ts:436-478
const cwd = options.cwd ?? ".";
const child = NodeChildProcess.spawn(
  "/bin/sh",
  [
    "-c",
    CLAUDE_GROUP_WATCH_SCRIPT,
    "t3-claude",
    cwd.startsWith("/") ? cwd : `./${cwd}`,
    options.command,
    ...options.args,
  ],
  {
    env: options.env,
    signal: options.signal,
    stdio: ["pipe", "pipe", "pipe", "pipe", "pipe"],
    detached: true,
  },
);
let forget: (() => void) | undefined;
// Always drained, so a chatty CLI never blocks on a full stderr pipe.
child.stderr?.setEncoding("utf8").on("data", onStderr).once("close", onStderrClose);
child.once("exit", () => {
  try {
    signalProcessGroup(child.pid ?? 0, "SIGKILL");
  } catch {}
  try {
    forget?.();
  } catch {}
  onExit?.();
});
const gate = child.stdio[4];
if (child.pid !== undefined && gate !== null && gate !== undefined && "end" in gate) {
  try {
    forget = register?.(child.pid);
    gate.on("error", () => child.kill("SIGKILL"));
    gate.end("ready\n");
  } catch (cause) {
    child.kill("SIGKILL");
    gate.destroy();
    throw cause;
  }
}
```

拆开看这五条 `stdio` 管道的精巧配合：

1. `detached: true` 让 `/bin/sh` 成为独立进程组组长（`pgid = child.pid`）。一旦子进程退出，L460 直接对整个进程组发 `SIGKILL`，连根清理所有孙进程。
2. **`fd[4]` 注册闸门（L467-478）**：Shell 包装脚本先阻塞等待 `fd[4]` 读到 `"ready\n"` 才真正 `exec` Claude CLI。父进程必须先把 `child.pid` 登记到清理表（`register(child.pid)`）之后才向 `fd[4]` 写入 `"ready\n"`，消除了“进程已经启动但还没来得及登记就崩溃”的窗口。
3. **`fd[3]` 断链监视**：如果 T3 服务端本身崩溃，内核会自动关闭 `fd[3]` 的写端，包装脚本收到 EOF 后立刻自我了断并清理进程组。Linux 环境下还会进一步套一层 `AgentScope` cgroup 单元，非 systemd 环境用 `parseClaudeProcessTable`（对比 `pid + lstart` 启动时间防止 PID 复用误杀，L490）兜底。
4. **安全注入 MCP**：T3 本地 MCP 服务不通过命令行参数或环境变量传密钥，而是用 `queryRuntime.setMcpServers(...)` 走 stdin 注入。

### 用 `resumeSessionAt` 实现对话精准回滚

Claude SDK 没有原地截断磁盘日志的 RPC，但支持从历史某条消息 UUID 分叉续跑。看 `ClaudeAdapterV2.ts:15398-15448` 的 `rollbackThread`：

```ts
// apps/server/src/orchestration-v2/Adapters/ClaudeAdapterV2.ts:15398-15448
const nativeThreadId = yield* getNativeThreadId(rollbackInput.providerThread);
yield* closeLiveQueryForNativeThread(nativeThreadId);
// The rewound history may no longer hold the turns that carried app notes.
deliveredAppContext.delete(nativeThreadId);
const now = yield* DateTime.now;
const resumeSessionAt = yield* resolveClaudeRollbackResumeSessionAt(rollbackInput);

if (rollbackInput.target.type === "thread_start" && resumeSessionAt === null) {
  const resetNativeThreadId = yield* queryRunner.allocateSessionId;
  return {
    providerThread: {
      ...makeProviderThread({
        // ... 分配全新的 resetNativeThreadId，彻底清空对话记忆
        nativeThreadId: resetNativeThreadId,
        now,
      }),
      handoffIds: rollbackInput.providerThread.handoffIds,
    },
    messages: [],
    runtimeRequests: [],
  };
}

return {
  providerThread: {
    ...rollbackInput.providerThread,
    providerSessionId: input.providerSessionId,
    nativeConversationHeadRef:
      resumeSessionAt === null
        ? null
        : { driver: CLAUDE_PROVIDER, nativeId: resumeSessionAt, strength: "weak" as const },
    status: "idle" as const,
    lastRunOrdinal: rollbackInput.target.appRunOrdinal,
    updatedAt: now,
  },
  messages: [],
  runtimeRequests: [],
};
```

步骤很干脆：先关掉活着的 `queryRuntime`、清空 `deliveredAppContext`（避免以为旧的提示词上下文还在模型记忆里）。如果回滚到线程起点，直接分配一个全新的 `resetNativeThreadId`；如果回滚到中间某一轮，则把目标消息 UUID 记入 `nativeConversationHeadRef`，下一次 `startTurn` 读取它作为 `resumeSessionAt` 传给 Claude SDK，实现精准时光倒流。

## 4.5 ACP 适配器源码拆解（`packages/provider-acp`）

ACP 体系由三层构成：`packages/effect-acp`（`AcpClient` 负责 stdio NDJSON JSON-RPC 与 v1/v2 Schema 兼容）、`packages/provider-acp`（通用 `makeAcpAdapterV2` 引擎）和 `packages/provider-acp-registry`（严格遵循规范的通用注册表驱动）外加第一方定制 Flavor（Antigravity、Grok、Kiro、fx）。

```mermaid
flowchart TD
    Proto["packages/effect-acp (AcpClient: v1/v2 Schema)"] --> Core["packages/provider-acp (makeAcpAdapterV2 + AcpSessionRuntime)"]
    Core --> Generic["packages/provider-acp-registry (零特判，严格按 ACP 规范)"]
    Core --> Flavors["第一方 Flavor (Antigravity / Grok / Kiro / fx)"]
```

### 握手后动态升级能力（`negotiatedCapabilities`）

通用 ACP 适配器不知道远端代理到底实现了多少可选协议，所以在 `initialize` 与 `session/new` 之后调用 `packages/provider-acp/src/server/adapter.ts:1023-1062` 动态覆盖保守基线：

```ts
// packages/provider-acp/src/server/adapter.ts:1023-1062
function negotiatedCapabilities(
  base: OrchestrationV2ProviderCapabilities,
  started: AcpSessionRuntime.AcpSessionRuntimeStartResult,
  modelOptionArrivesLate: boolean,
  forksFromTurn: boolean,
  steersWithPrompt: boolean,
): OrchestrationV2ProviderCapabilities {
  const agent = started.initializeResult.agentCapabilities ?? {};
  const session = agent.sessionCapabilities;
  const setup = started.sessionSetupResult;
  const canSwitchModel =
    modelOptionArrivesLate || canSwitchModelInSession(setup.configOptions, setup.models);
  const canLoad = agent.loadSession === true;
  const canFork = session?.fork != null;
  return {
    ...base,
    sessions: { ...base.sessions, supportsModelSwitchInSession: canSwitchModel },
    threads: {
      ...base.threads,
      canReadThreadSnapshot: canLoad,
      canForkThread: canFork,
      canForkFromTurn: canFork && forksFromTurn,
    },
    turns: {
      ...base.turns,
      supportsActiveSteering: base.turns.supportsActiveSteering || steersWithPrompt,
    },
    tools: { ...base.tools, supportsMcpTools: true },
    checkpointing: { ...base.checkpointing, providerCanReadConversationSnapshot: canLoad },
  };
}
```

### 客户端边界权限裁决与防提权细节（`clientPolicy.ts`）

因为通用 ACP 代理没有统一沙盒协议，它的 `runtimePolicy.enforcement` 是 `"client-boundary"`，每次代理发起 `session/request_permission`、文件读写或终端执行请求时，T3 在 `packages/provider-acp/src/server/clientPolicy.ts:194-250` 做裁决：

```ts
// packages/provider-acp/src/server/clientPolicy.ts:238-250
/** ACP cannot link commands to terminals; approved execute requests grant execution for the turn or accepted session. */
export function makeAcpClientPolicyGrants(): AcpClientPolicyGrants {
  let sessionExecute = false;
  let turnExecute: string | null = null;
  return {
    recordApproval: (input) => {
      // Other kinds also show as command cards, but approving them must not open terminals.
      if (input.toolKind !== "execute") return;
      if (input.scope === "session") {
        sessionExecute = true;
      } else {
        turnExecute = input.turnKey;
      }
    },
    // ...
  };
}
```

留意 L244-245 的注释：虽然很多其他类型的工具在 UI 上也渲染成命令卡片，但只有 `toolKind === "execute"` 获批才能授予终端执行权，防止用户批准了一次只读卡片却意外打开了命令执行口子。写文件前还会做符号链接 `realpathSync` 越界检查。

由于 ACP 没有原生对话回滚接口，`adapter.ts:11200` 在回滚时调用 `startReplacementAcpRuntime` 换起一个全新的 ACP 会话并分配新会话 ID；下一轮 `ProviderTurnStartService` 检测到 `nativeSessionMissesKeptTurns`，自动把保留下来的历史摘要重播进新会话。

## 4.6 踩坑清单与同构扩展模式

`docs/internals/03_providers.md` 记录了跨适配器反复踩过的雷区：延迟宣告配置必须等宣告完再下发且跳过未提供项；`"Default"` 是哨兵值绝不能原样发给 CLI；后台任务与子代理可能活得比当前轮次长，更新必须按子代理 ID 路由；内置 `model-manifest.json` 与远端拉取靠 `updatedAt` 裁决版本，改动必须递增时间戳；适配器行为必须用真实 Provider 录制的协议回放夹具跑通真实 Orchestrator 与 Projection，不靠手写帧猜协议。

这套“客户端安全元数据 `./client` + 服务端 Effect 驱动”的包结构也被完整复用到另外两个子系统：代码托管驱动 `packages/source-control-*`（GitHub / GitLab / Bitbucket / Azure DevOps / Forgejo / GitCafe）与密钥提供者 `packages/secret-provider-*`（`SecretResolver` 带全生命周期含负缓存的内存缓存，防止锁定的 1Password 反复弹窗）。

下一章，我们深入 Checkpoint 快照、Git Worktree 隔离与线程结算的真实代码。
