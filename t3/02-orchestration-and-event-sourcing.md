# 第 2 章：事件溯源编排引擎（orchestration-v2）

编排引擎是把用户意图、外部 Agent 进程、本地 Git 仓库和持久化状态粘合在一起的状态机。在 T3 Code 里，这套引擎位于 `apps/server/src/orchestration-v2/`，采用了“纯命令决策 + 单事务事件与投影同步提交 + 事务发件箱（Transactional Outbox）”的架构。

它要解决的是多客户端并发操作下的经典难题：用户在手机上点了停止，同时电脑上连发两条追问，而底层的 Claude CLI 正在吐出最后一段工具调用输出，服务进程还随时可能因为升级或崩溃重启。如果把数据库写入、Provider 调用和前端推送混在一个异步函数里，竞态、重复执行和半截状态会迅速失控。

## 2.1 三段式管线：Orchestrator、EventSink 与 EffectWorker

先看最基础的两部分：`Orchestrator` 负责做决定，`EventSink` 负责把决定落盘。

```mermaid
flowchart LR
    Cmd["外部命令 (RPC / MCP / 定时任务)"] --> Orch["Orchestrator (按 Thread 加锁，纯函数决策)"]
    Orch -->|返回待提交的 Events + OutboxEffects| Sink["EventSink (单 SQLite 事务提交)"]
```

落盘时，`EventSink` 不是只写一张事件表，而是在同一个 SQLite 事务里把四类数据一起写完：命令回执（Receipt）、领域事件（Event）、读模型投影（Projection）和待执行的发件箱副作用（Outbox Effect）。事务提交后，再按严格顺序通知订阅者。

```mermaid
flowchart LR
    Cmd["外部命令"] --> Orch["Orchestrator (无 I/O 纯决策)"]
    Orch --> Sink["EventSink"]
    subgraph Tx["单个 SQLite 事务（全成或全败）"]
        Sink --> R["CommandReceipt (幂等回执)"]
        Sink --> E["EventStore (领域事件)"]
        Sink --> P["ProjectionStore (15+ 张读模型表)"]
        Sink --> O["EffectOutbox (副作用队列)"]
    end
    Sink -->|提交后在 publishLane 内推送| Pub["PubSub -> WebSocket 订阅者"]
```

最后加上异步执行闭环：`EffectWorker` 从 `EffectOutbox` 取出副作用去调用外部系统（启动 Provider、抓 Checkpoint、生成标题、执行回滚），然后把执行结果作为新的事件或命令送回 `EventSink` / `Orchestrator`。

```mermaid
flowchart LR
    Cmd["外部命令"] --> Orch["Orchestrator"]
    Orch --> Sink["EventSink (单事务写入 Receipt / Event / Projection / Outbox)"]
    Sink --> Outbox["EffectOutbox (SQLite 持久化队列)"]
    Outbox -->|唤醒并按 Thread 串行认领| Worker["EffectWorker (4 个协程)"]
    Worker --> Ext["外部 I/O (Provider CLI / Git / 标题模型)"]
    Ext -->|结果回流| Orch
    Ext -->|流式事件批量摄取| Sink
```

把这三段拆开之后，系统获得了两条铁律（`docs/internals/01_architecture.md`）：

1. 任何命令决策函数和 SQLite 事务内部，都不允许执行外部 I/O。
2. 客户端收到 `dispatchCommand` 的成功响应，只代表“意图已持久化”，不代表 Provider 已经开始回复或 Checkpoint 已经生成。

## 2.2 命令串行化、防死锁层级与快照门控

所有领域命令都进入 `apps/server/src/orchestration-v2/Orchestrator.ts`。直接看外层锁选择器 `dispatchWithReceipt`（`apps/server/src/orchestration-v2/Orchestrator.ts:16828-16885`）：

```ts
// apps/server/src/orchestration-v2/Orchestrator.ts:16828-16885
const dispatchWithReceipt = Effect.fnUntraced(function* (command: OrchestrationV2ServerCommand) {
  if (
    (command.type === "thread.fork" || command.type === "thread.merge_back") &&
    command.sourcePoint.type === "latest_stable"
  ) {
    yield* awaitLatestRunCapture(command.sourceThreadId);
  }
  const dispatch = threadDispatch.withLock(
    commandThreadId(command),
    dispatchWithReceiptEffect(command),
  );
  if (command.type === "thread.fork" && command.sourceThreadId !== command.targetThreadId) {
    const source = yield* findThread(command.sourceThreadId);
    const target = yield* findThread(command.targetThreadId);
    const skipsSourceLock =
      source === null ||
      target !== null ||
      (command.sideChat === true && source.lineage.sideChat === true);
    return yield* skipsSourceLock
      ? dispatch
      : threadDispatch.withLock(command.sourceThreadId, dispatch);
  }
  if (
    command.type === "thread.delete" ||
    command.type === "thread.archive" ||
    command.type === "thread.unarchive"
  ) {
    const cascade = threadDispatch.withLock(
      command.threadId,
      liveSideChatIds(command.threadId).pipe(
        Effect.flatMap((sideChatIds) =>
          sideChatIds.reduce(
            (locked, sideChatId) => threadDispatch.withLock(sideChatId, locked),
            dispatchWithReceiptEffect(command, sideChatIds),
          ),
        ),
      ),
    );
    return yield* command.type === "thread.delete"
      ? threadDispatch.withDeletionLock(cascade)
      : cascade;
  }
  const message =
    command.type === "thread.metadata.update" ? metadataUpdateContinuation(command) : command;
  if (message?.type === "message.dispatch")
    return yield* messageIntake.withLock(
      message.threadId,
      mayStartSubagentFollowup(message)
        ? withSubagentParentLock(message.threadId, dispatch)
        : dispatch,
    );
  // ...
});
```

这段 50 多行的锁装配代码决定了整个编排层会不会死锁，逐段看它的四个精妙点：

1. **等待快照必须在拿锁之前（L16831-16836）**：`thread.fork` 或 `thread.merge_back` 请求从 `latest_stable` 出发时，先调用 `awaitLatestRunCapture`。因为 Checkpoint 捕获提交自己也要拿源线程锁，如果先拿锁再等快照就会自己把自己锁死。
2. **严格的全局锁层级**：`thread.delete` 最外层先拿全局 1 许可的 `withDeletionLock`，再拿主线程锁，最后通过 `sideChatIds.reduce` 逐个套上所有存活侧边对话（Side-Chat）的锁。父锁永远在子锁外层。
3. **防逆序死锁的 `skipsSourceLock`（L16847-16853）**：`thread.fork` 正常要先锁 `sourceThreadId` 再锁 `targetThreadId`，防止源线程被并发删除。但如果请求试图“从侧边对话再分叉侧边对话”或“分叉到已存在的线程”，拿源锁会破坏父子锁顺序，而这两个非法请求本身就会被后续 `dispatchOnce` 拒绝，所以这里刻意跳过源锁直接交给里面拒掉。
4. **`messageIntake` 抢在读血缘之前（L16879-16885）**：发消息时先占住 `messageIntake.withLock`，再决定是否加父锁。这样第一条消息在异步查血缘表时，不会让后发的第二条消息插队。

拿完锁进入 `dispatchWithReceiptEffect`（`Orchestrator.ts:16536-16600`），代码按固定顺序做三道前置保护：

```ts
// apps/server/src/orchestration-v2/Orchestrator.ts:16547-16594
const existingReceipt = yield* commandReceipts.getByCommandId(command.commandId).pipe(/* ... */);
if (Option.isSome(existingReceipt)) {
  return yield* replayCommandReceipt(command, existingReceipt.value);
}

// Recheck under the lock; the user may have raised modes since sender preflight.
const limit = yield* DispatchModeLimit;
if (limit !== undefined) {
  const threadId = commandThreadId(command);
  const shell = yield* projectionStore.getThreadShell(threadId).pipe(/* ... */);
  if (shell !== null) yield* refuseAboveDispatchModeLimit(command, threadId, shell);
}

if (
  command.type === "message.dispatch" &&
  command.restartContinuationOfRunId === undefined &&
  command.steerFollowUpOfRunId === undefined &&
  (command.dispatchMode.type === "start_immediately" ||
    command.dispatchMode.type === "queue_after_active" ||
    command.dispatchMode.type === "defer_start")
) {
  yield* mapDispatchError(command)(
    requeueUnreadSteers(command.threadId).pipe(
      Effect.andThen(startNextQueuedRun(command.threadId, { latestRunEnded: true })),
    ),
  );
}
```

- L16547 先查命令回执，命中则直接重放结果。
- L16563 在**线程锁内**二次校验 `DispatchModeLimit`。如果外部 MCP 客户端在发送前通过了预检，但在排队拿锁的瞬间用户把目标线程调成了 `full-access`，这里会当场拦住，消除检查到执行之间的时间窗（TOCTOU）越权。
- L16577 处理“新消息跑得比上一轮结束回调还快”的竞态：如果用户发的新消息赶在 `handleRunUpdate` 释放队列之前进了锁，就先把上一轮未读的 Steer 放回队列并启动队首，让新消息老老实实排在后面，不会插队。

而读取投影时的 `holdRunAwaitingCapture`（`Orchestrator.ts:1898-1909`）更是只有 12 行，却把第 5 章的“完成与快照解耦”做得滴水不漏：

```ts
// apps/server/src/orchestration-v2/Orchestrator.ts:1898-1909
const holdRunAwaitingCapture = Effect.fn("Orchestrator.holdRunAwaitingCapture")(function* (
  projection: OrchestrationV2ThreadProjection,
) {
  const latest = latestStartedRun(projection.runs);
  if (latest === undefined || !(yield* awaitsCheckpointCapture(latest))) return projection;
  return {
    ...projection,
    runs: projection.runs.map((run) =>
      run.id === latest.id ? { ...run, status: "waiting" as const, completedAt: null } : run,
    ),
  };
});
```

数据库里的 `run` 已经是 `completed`，前端早就不转圈了；但只要它还欠着一条 `checkpoint.capture`，`readCommandProjection` 返回给命令决策函数的内存投影会临时把它覆写成 `status: "waiting"`，让后续新消息、纠偏和回滚自动排队。

## 2.3 EventSink 源码深潜：单事务、publishLane 与 CAS 条件写

`apps/server/src/orchestration-v2/EventSink.ts` 是整台服务端的写入枢纽。先看它最核心的并发原语 `commitThenPublishNow`（`EventSink.ts:329-355`）：

```ts
// apps/server/src/orchestration-v2/EventSink.ts:329-355
// Serialize commit and publish; reordered publication makes clients drop earlier sequences.
const publishLane = yield* Semaphore.make(1);
const commitThenPublishNow = <A, E, R>(
  transaction: Effect.Effect<A, E, R>,
  publish: (committed: A) => Effect.Effect<void>,
) =>
  Effect.uninterruptibleMask((restore) => {
    let holdsLane = false;
    const takeLane = publishLane.take(1).pipe(
      Effect.andThen(
        Effect.sync(() => {
          holdsLane = true;
        }),
      ),
      Effect.uninterruptible,
    );
    // Cancellation may roll back the transaction's work. Once it commits,
    // every subscriber must hear about it before this writer can exit.
    // Otherwise a failed child run can leave its parent's task running.
    return sql
      .withTransaction(Effect.tap(restore(transaction), () => takeLane))
      .pipe(
        Effect.tap(publish),
        Effect.ensuring(
          Effect.suspend(() => (holdsLane ? publishLane.release(1) : Effect.void)),
        ),
      );
  });
```

这 27 行是教科书级的 Effect 并发写法，拆开看每一层嵌套的用意：

1. 外层套 `Effect.uninterruptibleMask`，但把业务事务体放在 `restore(transaction)` 里，保证事务提交前依然响应协程中断、干净回滚 SQLite。
2. 关键在 `Effect.tap(restore(transaction), () => takeLane)`：**在 `sql.withTransaction` 真正执行 `COMMIT` 之前的最后一刻**，以不可中断方式拿到容量为 1 的 `publishLane` 信号量。
3. SQLite 事务提交后，在释放 `publishLane` 之前执行 `Effect.tap(publish)`（也是不可中断的），把事件送入 `PubSub` 并唤醒 `EffectOutbox`。最后 `Effect.ensuring` 兜底释放信号量。

这样就彻底消灭了“事务 A 先 commit 拿了序号 101，事务 B 后 commit 拿了序号 102，但 B 抢先推给了 WebSocket，导致客户端以为 101 丢了”的乱序问题，也保证了子 Run 失败提交后，父任务绝不会因为写协程半途被取消而漏掉通知。

再看 `commitCommandEffect`（`EventSink.ts:788-875`）如何在单事务里完成六步落盘：

```ts
// apps/server/src/orchestration-v2/EventSink.ts:791-875 (节选)
const result = yield* commitThenPublish(
  [input.threadId, ...projectedThreadIds(input.events)],
  Effect.gen(function* () {
    const reserved = yield* commandReceipts.insertIfAbsent({
      commandId: input.commandId,
      threadId: input.threadId,
      commandType: input.commandType,
      acceptedAt: input.acceptedAt,
      resultSequence: 0,
      status: "accepted",
      error: null,
    });
    if (!reserved) {
      const existing = yield* existingCommandResult(input.commandId);
      return { ...existing, committed: false as const, cancelledEffectIds: [] };
    }
    // 若为 thread.fork，事务内二次确认源线程 deleted_at IS NULL，防源线程刚被删
    // ...
    const normalized = yield* normalizeEvents(/* ... */);
    const storedEvents = yield* eventStore.append({
      commandId: input.commandId,
      events: normalized,
    });
    const sequence = storedEvents.at(-1)?.sequence ?? /* ... */;
    const outcomes = yield* applyStoredEvents(storedEvents);
    yield* effectOutbox.enqueue(input.effects);
    const receipt = {
      commandId: input.commandId,
      threadId: input.threadId,
      commandType: input.commandType,
      acceptedAt: input.acceptedAt,
      resultSequence: sequence,
      status: "accepted" as const,
      error: null,
    };
    yield* commandReceipts.upsert(receipt);
    // 取消被作废的未结算 outbox 副作用...
  }),
  publish,
);
```

注意 L810-838 隐藏的一个细粒度竞态兜底：`thread.fork` 规划阶段可能未锁源线程，所以在 SQLite 写事务内部还会执行一次 `SELECT 1 FROM orchestration_v2_projection_threads WHERE thread_id = ? AND deleted_at IS NULL`，一旦源线程刚刚被删除，就立刻把回执改写成 `rejected` 并中止，防止复活已被清理的历史 Checkpoint。

对于外部 Provider 异步回流的事件，`EventSink.ts:545-597` 用 `writeIfRunCurrentEffect` 做数据库级 CAS 守卫：

```ts
// apps/server/src/orchestration-v2/EventSink.ts:557-597
const rows = yield* sql<{ readonly status: string; readonly active_attempt_id: string | null }>`
  SELECT
    status,
    json_extract(payload_json, '$.activeAttemptId') AS active_attempt_id
  FROM orchestration_v2_projection_runs
  WHERE run_id = ${input.runId}
    AND thread_id = ${input.threadId}
  LIMIT 1
`;
const current = rows[0];
if (
  current === undefined ||
  current.status !== input.expectedStatus ||
  current.active_attempt_id !== input.activeAttemptId
) {
  return { committed: false as const, storedEvents: [] };
}
if (input.unlessInterruptRequested !== undefined) {
  const { requestId, resultId } = input.unlessInterruptRequested;
  const pending = yield* sql<{ readonly pending: number }>`
    SELECT EXISTS (
      SELECT 1 FROM orchestration_v2_projection_turn_items
      WHERE thread_id = ${input.threadId} AND turn_item_id = ${requestId}
    ) AND NOT EXISTS (
      SELECT 1 FROM orchestration_v2_projection_turn_items
      WHERE thread_id = ${input.threadId} AND turn_item_id = ${resultId}
    ) AS pending
  `;
  if (pending[0]?.pending === 1) {
    return { committed: false as const, storedEvents: [] };
  }
}
```

它在同一 SQLite 事务里同时核对三件事：Run 状态未变、`activeAttemptId` 未换代、且不存在已发出但尚未结算的 `interrupt-request`。一旦用户刚刚点了停止或切换了重试代次，旧进程迟到的流式事件直接返回 `{ committed: false }` 静默丢弃。

## 2.4 流式合批：ProviderCommitBatch 源码拆解

当十几个 Agent 同时流式吐字时，单条事件一个事务会把 SQLite 写锁打满。`apps/server/src/orchestration-v2/ProviderCommitBatch.ts`（默认开启 `T3CODE_PROVIDER_COMMIT_BATCHING=true`）在 `EventSink` 前面加了一个自适应合批器，常量定义在文件顶部：`MAX_EVENTS = 64`、`MAX_BYTES = 1 MiB`、`MAX_QUEUED = 256`、`MAX_HOLD_NANOS = 100ms`。

看 `takeBatch` 与 `commitPrefix` 的核心调度逻辑（`ProviderCommitBatch.ts:275-335`）：

```ts
// apps/server/src/orchestration-v2/ProviderCommitBatch.ts:275-335 (节选)
const ready = Array.from(streams, (stream) =>
  stream.jobs.length === 0 ? [] : [{ stream, rank: rank(stream, now) }],
)
  .flat()
  .sort((left, right) => { /* 按多维优先级元组排序 */ });

for (const { stream } of ready) {
  let take = 0;
  while (take < stream.jobs.length && take < MAX_EVENTS - units.length) {
    const next = stream.jobs[take]!.bytes;
    if (units.length + take > 0 && bytes + next > MAX_BYTES) break;
    bytes += next;
    take++;
  }
  const taken = stream.jobs.splice(0, take);
  units.push(...coalesce(taken));
  stream.servedAt = ++servings;
  if (units.length >= MAX_EVENTS || bytes >= MAX_BYTES) break;
}

// commitPrefix 内部：在单次 withProviderBatch 事务里循环执行每个合并后的 unit
for (const { job, superseded } of units) {
  if (
    taken > 0 &&
    waitingWrites.size > 0 &&
    (yield* Clock.monotonicTimeNanos) - startedAt >= MAX_HOLD_NANOS &&
    Array.from(waitingWrites).some((jobs) =>
      units.slice(taken).every((unit) => !jobs.has(unit.job) && !unit.superseded.some((j) => jobs.has(j))),
    )
  )
    return;
  // 每条 unit 跑在自己的 SQLite savepoint 中
}
```

这里有三个值得细品的工程细节：

1. **按实体折叠（`coalesce(taken)`）**：同一线程上连续到达的多条 `node.updated` / `message.updated` / `turn_item.updated` 快照，在入库前合并成最后一条最新快照，被覆盖的旧 job 记在 `superseded` 里，等最新快照提交成功一并兑现。
2. **视图优先 + 30 秒防饥饿**：`rank(stream, now)` 会把用户当前在界面上正看着的线程（`ThreadViewers.isViewed`）排在后台无人观看的委派子线程前面，同时超过 30 秒未获服务的后台流自动提权。
3. **100ms 主动让路（L323-335）**：批量写入跑在一次大事务里，每条 unit 套一个 Savepoint。如果已经提交了至少一条，耗时达到 `100ms`，且外面有**不依赖本批剩余内容**的高优写请求（例如用户刚点了发送或停止，登记在 `waitingWrites` 中）在等写锁，`commitPrefix` 立刻提前结束本批提交，把写锁让给交互命令。

## 2.5 发件箱 SQL 泳道与 EffectWorker 防卡死机制

`apps/server/src/orchestration-v2/EffectOutbox.ts` 用一条精炼的 SQL 谓词 `claimableCandidatePredicate`（`EffectOutbox.ts:347-400`）同时实现了“按线程严格 FIFO”与“标题生成独立并行泳道”两个调度约束：

```sql
-- apps/server/src/orchestration-v2/EffectOutbox.ts:347-400 (展开后的核心 SQL)
candidate.available_at <= :availableBefore
AND candidate.status = 'pending'
AND NOT EXISTS (
  SELECT 1
  FROM orchestration_v2_effect_outbox AS active
  WHERE active.thread_id = candidate.thread_id
    AND (
      active.status = 'running'
      OR (
        active.status = 'pending'
        AND active.rowid < candidate.rowid
      )
    )
    AND (
      (candidate.effect_type = 'thread-title.generate' AND active.effect_type = 'thread-title.generate')
      OR
      (candidate.effect_type != 'thread-title.generate' AND active.effect_type != 'thread-title.generate')
    )
)
AND (
  candidate.effect_type != 'thread-title.generate'
  OR (
    SELECT COUNT(*)
    FROM orchestration_v2_effect_outbox AS running_title
    WHERE running_title.status = 'running'
      AND running_title.effect_type = 'thread-title.generate'
  ) < :maxRunningTitleGenerations
)
```

读懂这段 SQL，就读懂了整个发件箱的并发边界：

- `active.status = 'running'` 保证同一线程的同一泳道最多只有一个副作用在跑。
- `active.status = 'pending' AND active.rowid < candidate.rowid` **刻意不带 `active.available_at <= now` 过滤**。只要排在前面的回滚或快照任务处于退避等待中，排在后面的新一轮对话就绝对不能越级认领。
- 最后一个 `AND (...)` 把 `thread-title.generate` 与普通业务分成两条互不阻塞的泳道，同时把全服并发标题生成上限钉在 `maxRunningTitleGenerations = concurrency - 1`（`EffectWorker.ts:1080`），确保耗时的标题模型永远抢不光全部 4 个 Worker 槽位。

再看 `apps/server/src/orchestration-v2/EffectWorker.ts:1082-1105` 的工作协程循环：

```ts
// apps/server/src/orchestration-v2/EffectWorker.ts:1082-1105
const runWorker = Effect.gen(function* () {
  while (true) {
    const attempt = yield* worker.runOnce(claimLimits).pipe(
      Effect.map((worked) => (worked ? ("worked" as const) : ("idle" as const))),
      Effect.catchCause((cause) =>
        Effect.logWarning("Orchestration effect worker failed", cause).pipe(
          Effect.as("failed" as const),
        ),
      ),
      Effect.forkIn(scope),
    );
    const outcome = yield* Fiber.join(attempt).pipe(
      Effect.timeoutOption(EFFECT_WORKER_SLOT_WAIT),
      Effect.map(Option.getOrElse(() => "worked" as const)),
    );
    if (outcome === "worked") {
      yield* Effect.yieldNow;
      continue;
    }
    if (outcome === "failed") {
      yield* Effect.sleep(Duration.millis(Math.min(1_000, livenessPollIntervalMs)));
      continue;
    }
    // idle 时查 nextClaimableAt 精确休眠或等 30s 存活轮询，同时监听 Queue 立刻唤醒
  }
});
```

注意 `Effect.forkIn(scope)` 配合 `Fiber.join(attempt).pipe(Effect.timeoutOption(EFFECT_WORKER_SLOT_WAIT))`（30 秒）的设计：如果某条 Provider 请求卡住（例如外部 CLI 挂起等待人工审批），30 秒后 `timeoutOption` 返回 `None`，被映射成 `"worked"`，**该工作槽位立刻脱手进入下一轮循环去服务其他线程**；与此同时，刚才被分叉出去的 `attempt` 协程继续在后台活着并保持数据库行 `status = 'running'`，只阻塞它自己所属的那一条线程，不会把整台服务器的 4 个槽位全部占死。

## 2.6 命令回执、SQLite 双线程与 1 天有界事件日志

为了兼顾桌面/单机磁盘占用与在线重连的增量回放，`orchestration-v2` 放弃了“靠全量事件日志从零重建投影”的教条：

- **SQLite 双 Worker 线程隔离（`apps/server/src/persistence/Sqlite.ts`）**：开启 WAL、`synchronous = NORMAL`、`checkpoint_fullfsync = ON`、`busy_timeout = 5000`、`journal_size_limit = 128 MiB`，通过 `NodeSqliteClient` 把读写分离到独立 `readerWorker` 与 `writerWorker` 线程，防止慢磁盘阻塞 JS 主事件循环。118 个只进不退的迁移采用单迁移单事务执行，CLI 访问时受 `ServerOwnsDatabaseError` 保护避免与活服务撞迁移。
- **1 天有界窗口（`ProjectionMaintenance.ts`）**：`pruneEventStore` 按 50 行分页删除超过 1 天（`RETAINED_EVENT_HISTORY`）的 V2 事件，同时保留每条流最新行（`MAX(sequence)`）、`thread.created`、`status='running'` 的 `run.updated` 和被 `promptSequence` 去重引用的锚点行，并把截断水位线写入 `event-log-pruned-through`。客户端游标落到水位线以下时直接改走投影快照同步。
- **回执例外与升级解码防死锁**：重复 `commandId` 若曾 `accepted` 则直接重放，曾 `rejected` 则抛 `OrchestratorCommandPreviouslyRejectedError`，唯独因权限上限被拒（`OrchestratorThreadAboveModeLimitError`）刻意不写拒绝回执，允许用户调高权限后直接重试。在 `EffectOutbox.claimNext` 里，任何因跨版本升级导致反序列化失败的发件箱行都会立刻标为 `failed`，防止一条坏数据卡死整条线程的 FIFO 泳道。

读完这一章，你已经看到了编排引擎里的每一把锁、每一个 SQL 条件和每一层事务边界。下一章我们看外围的 Effect 服务约定、启动闸门、崩溃续跑熔断以及无向下迁移的事务式自更新源码。
