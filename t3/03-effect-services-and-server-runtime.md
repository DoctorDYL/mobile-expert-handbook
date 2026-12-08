# 第 3 章：服务端 Effect 架构、生命周期与热更新

如果说第 2 章的 `orchestration-v2` 是服务端的业务状态机，那么 Effect 服务体系就是支撑整个 `apps/server` 的骨架。T3 Code 服务端几乎所有功能，从项目管理、Git 操作、密钥读取、终端管理到云端隧道，全部写成可组合的 Effect 服务，再通过薄传输层暴露给 WebSocket、HTTP、MCP 工具、定时任务和 CLI。

## 3.1 为什么采用 Effect 服务 + 薄传输层

同一个服务端能力必须同时服务四类调用方：三端界面（WebSocket RPC）、运行中的外部 Agent（MCP 工具）、后台定时任务/Webhook，以及 `t3` CLI。维护者在 `docs/internals/02_effect-services.md` 中明确给出原因：如果把建目录、多步派发、重试或回滚写进某一个 WebSocket Handler，其余入口就会缺失该能力，而且测试必须拉起真实 Socket。

因此 `apps/server/src/ws.ts` 里的每个 Handler 只做三件事：解码输入、调用一个领域服务方法、映射领域错误。典型写法短到只有四行（`02_effect-services.md:26-29`）：

```ts
// apps/server/src/ws.ts: 薄传输处理器模板
[WS_METHODS.projectsCreateNew]: (input) =>
  projectFolders
    .createNamedProject(input)
    .pipe(Effect.mapError((cause) => new ProjectCreateNewError({ cause }))),
```

链路追踪 Span、请求指标和权限校验全部由挂在 `ServerWsRpcGroup` 上的两层分组中间件统一包办：

```mermaid
flowchart LR
    Req["WebSocket RPC 请求"] --> Inst["RpcInstrumentation (自动记录 Span 与延迟指标)"]
    Inst --> Auth["RpcAuthorization (校验方法与载荷作用域)"]
    Auth --> Handler["ws.ts 薄处理器 (解码 -> 调服务 -> 映射错误)"]
    Handler --> Service["领域 Effect Service (project/ git/ orchestration-v2/ ...)"]
```

## 3.2 一个标准 Effect 服务的内部构造

仓库里所有服务端模块严格遵守同一套结构约定（`02_effect-services.md`）：

1. **子路径命名空间导入**：统一写 `import * as Effect from "effect/Effect"`，引用其他服务写 `import * as Foo from "./Foo.ts"` 再 `yield* Foo.Foo` 与 `Foo.layer`，禁止根包解构或重命名导入 `layer`。
2. **结构化安全错误**：`Schema.TaggedError` 字段只放有界结构化属性（路径、实体 ID、阶段名、归一化分类），严禁把原始请求体、命令行参数、签名 URL、凭据或 `cause.message` 拼进错误消息；底层错误放进 `cause: Schema.Defect()`。捕获已知错误一律用 `Effect.catchTags({ ... })`。
3. **内联服务接口与纯环境注入**：通过 `Context.Service<Foo, { ... }>()("t3/area/Foo")` 定义服务，消费方用 `Foo["Service"]` 引用类型；依赖一律从 Effect 环境 `yield*` 获取，绝不通过函数参数或模块单例隐藏依赖。
4. **`Effect.fn` 追踪纪律**：服务操作统一用 `Effect.fn("Service.operation")` 自动建 Span 并捕获异步栈帧；仅在高频逐帧循环或空闲轮询里显式使用 `Effect.fnUntraced` 并附注释说明原因。
5. **运行时边界**：`ManagedRuntime.make` 与 `runPromise` 只允许出现在应用边界（CLI 入口 `binCli.ts` 的 `NodeRuntime.runMain`、HTTP 适配器、React），绝不出现在领域服务或持久层内部。共享内存状态的 Layer（如 `EffectOutbox.layer`、`layerEventSink`、`ThreadCommandExecutor.layer`）在 `runtimeLayer.ts` 和 `server.ts` 中按对象引用复用，利用 Effect 的 Layer 记忆化确保全服单例。

## 3.3 启动门控源码：ServerActivation 与 commandGate

服务端启动时面临两类时序冲突：后台协程（`EffectWorker`、云端隧道、自动结算）不能抢在崩溃恢复和升级试运行提交之前干活；而刚刚监听成功的 HTTP/WebSocket 端口如果提前收到客户端命令，也不能在服务未就绪前放行或粗暴报错。

先看只有 29 行的 `apps/server/src/serverActivation.ts:1-29`，它用 `Context.Reference` + 两枚 `Deferred` 实现了“先分叉、后停靠、统一放行”：

```ts
// apps/server/src/serverActivation.ts:7-29
export class ServerActivation extends Context.Reference<Effect.Effect<void> | undefined>(
  "t3/serverActivation",
  { defaultValue: () => undefined },
) {}

export const forkParkedFiber = Effect.fn("serverActivation.forkParkedFiber")(function* <A, E, R>(
  effect: Effect.Effect<A, E, R>,
): Effect.fn.Return<Fiber.Fiber<A, E>, never, Scope.Scope | R> {
  const activation = yield* ServerActivation;
  if (activation === undefined) {
    return yield* Effect.forkScoped(effect);
  }
  const parked = yield* Deferred.make<void>();
  const fiber = yield* Effect.forkScoped(
    Deferred.succeed(parked, undefined).pipe(Effect.andThen(activation), Effect.andThen(effect)),
  );
  yield* Deferred.await(parked);
  return fiber;
});

export const forkParked = <A, E, R>(
  effect: Effect.Effect<A, E, R>,
): Effect.Effect<void, never, Scope.Scope | R> => forkParkedFiber(effect).pipe(Effect.asVoid);
```

注意 L19-23 这个精巧的两阶段握手：`forkParkedFiber` 不是把子协程 `forkScoped` 出去就不管了，而是等子协程真正开始调度、把 `parked` 置为成功后才返回，此时子协程立刻停在 `activation` 的 `Deferred.await` 上。这样主启动流程就能确定：所有后台协程已经注册进了当前 `Scope`（退出时一定会被干净回收），并且百分之百还没执行任何一行真正的外部副作用。

接着看 `apps/server/src/serverRuntimeStartup.ts:105-145` 的命令准入闸门 `commandGate`：

```ts
// apps/server/src/serverRuntimeStartup.ts:105-145
const commandQueue = yield* Queue.unbounded<QueuedCommand>();
const commandReadinessState = yield* Ref.make<CommandReadinessState>("pending");

const commandWorker = Effect.forever(
  Queue.take(commandQueue).pipe(Effect.flatMap((command) => command.run)),
);
yield* Effect.forkScoped(commandWorker);

const enqueueCommand = Effect.fn("serverRuntimeStartup.enqueueCommand")(function* <A, E>(
  effect: Effect.Effect<A, E>,
): Effect.fn.Return<A, E | ServerRuntimeStartupError> {
  const readinessState = yield* Ref.get(commandReadinessState);
  if (readinessState === "ready") {
    return yield* effect;
  }
  if (readinessState !== "pending") {
    return yield* readinessState;
  }

  const result = yield* Deferred.make<A, E | ServerRuntimeStartupError>();
  yield* Queue.offer(commandQueue, {
    run: Deferred.await(commandReady).pipe(
      Effect.flatMap(() => effect),
      Effect.exit,
      Effect.flatMap((exit) => settleQueuedCommand(result, exit)),
    ),
  });
  return yield* Deferred.await(result);
});
```

当服务还在启动或等待升级提交（`pending`）时，抢先连上 `/ws` 发来的 RPC 命令会被封装进 `commandQueue` 并挂在 `Deferred.await(commandReady)` 上；一旦启动完成并调用 `signalCommandReady`，已排队的命令按原顺序依次放行，而后续新来的命令直接走 L117 的快路径零开销穿透。如果启动失败或进入停机，`failCommandReady` 把状态设为错误并唤醒所有等待中的 `Deferred`，优雅报错退出。

两把闸门配合起来的完整启动顺序如下：

```mermaid
flowchart TD
    S1["1. keybindings.start -> settings.start"] --> S2["2. legacyV1ThreadImporter.reconcileShells"]
    S2 --> S3["3. ProviderRuntimeRecoveryService.recover (先清理旧进程残留)"]
    S3 --> S4["4. recoverDelegatedTasks + forkParked(EffectWorker / Settlement / CloudLink)"]
    S4 --> S5["5. 等待 HTTP 端口就绪且全部辅助协程 parked"]
    S5 --> S6["6. 若处于升级试运行，调用 launcher.prepareTrial() 等待 committed"]
    S6 --> S7["7. 广播 welcome -> 打开 ServerActivation -> 打开 commandGate -> 广播 ready"]
```

优雅停机（`serverRuntimeStartup.ts:471`）则按精确逆序执行：先 `failCommandReady` 拒收新命令，中断 `EffectWorker`，调用 `prepareForShutdown` 为运行中轮次写入 `processLossCount: 0` 的续跑意图（确保正常更新不消耗崩溃预算），关闭所有 Provider 会话，最后以 32 条线程为一批运行 `reconcile("shutdown")`。

## 3.4 崩溃恢复与自动续跑熔断源码

遇到进程意外崩溃，下次启动的第 3 步 `ProviderRuntimeRecoveryService.reconcile("startup")` 会用索引查询 `projections.getRecoveryThreadIds("runtime")` 找出受影响线程，执行四项修复：回退尚未记录原生 Turn 的未受理轮次（`rewindUnacceptedRuns`）、把断链 Run 标为 `cancelled`（保留尚待 `checkpoint.capture` 的旧 `waiting` Run）、取消依赖旧进程内存回调的审批/后台任务并记入 `run.background-work-cancelled`，以及调用 `outbox.reconcileAfterProcessLoss` 取消进程绑定副作用、重排重放安全副作用。

对符合续跑条件的轮次，系统写入持久化副作用 `provider-runtime.continue`，等 `ServerActivation` 打开后由 `EffectWorker` 异步执行。为防止一条本身会导致服务器崩溃的对话把服务拖进死循环，`apps/server/src/orchestration-v2/RestartContinuation.ts:264-335` 写死了多层门禁与崩溃链熔断：

```ts
// apps/server/src/orchestration-v2/RestartContinuation.ts:289-318 (节选)
if (projection.thread.providerInstanceId !== source.providerInstanceId) return;
// A turn that keeps crashing the server would otherwise restart it forever.
let chainLength = 0;
const loopWindowStart =
  DateTime.toEpochMillis(source.completedAt ?? source.requestedAt) -
  CONTINUATION_LOOP_WINDOW_MS;
for (
  let run: OrchestrationV2Run | undefined = source;
  run?.restartContinuationOfRunId !== undefined && chainLength < MAX_CONTINUATION_CHAIN;
  run = projection.runs.find((candidate) => candidate.id === run?.restartContinuationOfRunId)
) {
  if (DateTime.toEpochMillis(run.requestedAt) < loopWindowStart) break;
  chainLength += 1;
}
if (
  input.processLossCount === undefined
    ? chainLength >= MAX_CONTINUATION_CHAIN
    : input.processLossCount > MAX_CONTINUATION_CHAIN
) {
  yield* Effect.logWarning("Not continuing a run restarted too many times in a row", {
    threadId: input.threadId,
    sourceRunId: input.sourceRunId,
  });
  return;
}
if (yield* restartStopRequested(threads.getThreadRecords, projection.thread, source)) return;
const sourceMessage = (yield* threads.getThreadRecords(input.threadId, ["messages"], {
  messageIds: [source.userMessageId],
})).messages.find((message) => message.id === source.userMessageId);
if (sourceMessage !== undefined && isNativeMaintenanceCommand(sourceMessage)) return;
```

读懂这几行就能明白它的安全边界：

1. **5 分钟滑窗 + 最多连续 3 次（`MAX_CONTINUATION_CHAIN = 3`）**：顺着 `restartContinuationOfRunId` 链表往回溯，只统计落在 `CONTINUATION_LOOP_WINDOW_MS`（5 分钟）内的连续续跑次数；如果是优雅升级停机，传入的 `processLossCount` 为 0，不触发崩溃熔断。
2. **六类静默拦截**：在 L271 的 `restartContinuationBlocked` 以及 L314-318 中，已归档、已删除、已手动结算、已延后、用户点击过停止、正在跑 `/compact` 或 `/logout` 等维护命令、或者正在等待人工审批/提问/密钥的轮次，一律跳过自动续跑。
3. **丢失后台任务显式告知模型（L319-334）**：如果崩溃前有后台任务被强制取消，`restartCancelledBackgroundWorkNote` 会把受影响的后台任务说明拼在 `CONTINUE_PROMPT` 前面发给 Agent，防止模型继续苦等一个已经死掉的子进程。

## 3.5 无向下迁移的事务式自更新源码（`serviceLauncher.ts`）

远程后台服务由 systemd、launchd 或 Task Scheduler 拉起。直接托管的并不是业务服务器，而是 `apps/server/src/serviceLauncher.ts` 实现的纯 Node 启动器 `__service-launcher`。它刻意**不引入 Effect 运行时**，只依赖 Node 内置模块，这样即使新下载的业务代码连依赖都加载不起来，启动器依然活蹦乱跳。

先看父子进程的分工与磁盘持久化原语：

```mermaid
flowchart LR
    OS["systemd / launchd / Task Scheduler"] --> Launcher["serviceLauncher (纯 Node，独占 service-state.json)"]
    Launcher -->|fork + Node IPC| Child["Server 子进程 (active / trial)"]
```

为了保证跨平台断电不丢状态文件，`serviceLauncher.ts:316-385` 处理了几个非常真实的操作系统差异：

```ts
// apps/server/src/serviceLauncher.ts:316-317, 365-385
const DB_FILE_SUFFIXES = ["", "-wal", "-shm"] as const;
const RESTORE_MARKER = ".restore-pending";

// Opened read-write: Windows refuses to flush a handle without write access.
async function syncFile(filePath: string): Promise<void> {
  const handle = await NodeFSP.open(filePath, "r+");
  try {
    await handle.sync();
  } finally {
    await handle.close();
  }
}

// Fsync makes renames durable; Windows returns EPERM and NTFS journals them itself.
async function syncDirectory(directory: string): Promise<void> {
  const handle = await NodeFSP.open(directory, "r");
  try {
    await handle.sync();
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== "EPERM") throw error;
  } finally {
    await handle.close();
  }
}
```

- `syncFile` 必须用 `"r+"` 读写模式打开，因为 Windows 拒绝刷盘只读句柄；
- `syncDirectory` 在重命名原子替换 `service-state.json` 后刷目录元数据，并在 Windows 返回 `EPERM` 时安全放行（NTFS 自身日志化重命名）；
- 备份 SQLite 时同时覆盖 `""`、`"-wal"`、`"-shm"` 三个文件，优先尝试 APFS `cp -c` 或 Linux `--reflink=auto` 做写时复制快照；还原前写下 `.restore-pending` 标记，哪怕还原半途断电，下次开机启动器也能继续把整库恢复做完。

再看子进程发来 `request-update` 后的七道防线（`serviceLauncher.ts:1270-1330`）：

```ts
// apps/server/src/serviceLauncher.ts:1270-1330 (节选)
if (role === "trial") {
  this.#timer = setTimeout(
    () => this.#enqueue(() => this.#handlePreparedTimeout(managed)),
    PREPARED_TIMEOUT_MS, // 30 分钟，给大库 SQLite 迁移留足时间
  );
}

// #handleUpdateRequest 内部七道预检：
if (child.role !== "active") return reject("Only the active server can request an update.");
if (child.version !== this.#state.activeVersion) return reject(/* ... */);
if (this.#state.update?.status === "pending") return reject("Another server update is already pending.");
if (!isExactServiceVersion(message.targetVersion)) return reject("The requested target is not an exact version.");
if (compareExactServiceVersions(message.targetVersion, child.version) <= 0) return reject(/* ... */);
if (!NodePath.isAbsolute(message.dbPath)) return reject(/* ... */);
if (!(await runtimeExists(this.#baseDir, message.targetVersion))) return reject(/* ... */);

// Failed checks must refuse updates rather than stop the server with unknown backup capacity.
const backupBlocker = await databaseBackupBlocker(
  this.#baseDir,
  message.dbPath,
  this.#backupSpaceProbe,
).catch((error) => /* 拒绝停服 */);
```

全套状态流转如以下时序图所示：

```mermaid
sequenceDiagram
    participant Old as 旧版 Server (active)
    participant L as serviceLauncher
    participant Disk as SQLite + db-backup
    participant Trial as 新版 Server (trial)

    Old->>L: IPC: request-update (targetVersion, dbPath)
    L->>L: 校验精确版本 / .install-complete / 磁盘备份余量
    L->>Disk: 原子写入 service-state.json (pending)
    L-->>Old: IPC: update-accepted (updateId)
    Note over Old,L: 等待 2s 交接窗口后停掉旧进程，一次性快照 SQLite三件套（重试不覆盖）
    L->>Trial: fork 新版 (role="trial", 超时 30min)
    alt 试运行就绪
        Trial->>L: 迁移完成 + 绑定 HTTP + 全部后台协程 parked -> 发送 prepared
        L->>Disk: 原子提交 activeVersion = targetVersion 并删除 db-backup
        L-->>Trial: IPC: committed (updateId)
        Trial->>Trial: 释放 ServerActivation 与 commandGate，向客户端推送 ready(committed)
    else 崩溃 / 迁移失败 / 超时
        L->>Trial: 终止 trial 进程
        L->>Disk: 写 .restore-pending -> 从 db-backup 还原 SQLite -> 重启旧版
    end
```

这套设计的精髓在于**用一次廉价的整库快照彻底免除了向下迁移（Down Migration）**（`docs/internals/07_server-updates.md`）：数据库迁移永远只需写单向前进 SQL，试运行只要没拿到 `committed` 就不会释放任何外部副作用，失败后回滚 SQLite 三件套立刻满血复活旧版本。客户端重连时对照 `ready` 事件中的 `updateOutcome` 和之前收到的 `updateId`，就能确切知道升级到底提交了还是回滚了。

下一章，我们深入 Provider 适配层与 ACP 协议的真实代码，看 Codex、Claude Code 和 ACP 如何在各自截然不同的协议之上实现统一的能力抽象。
