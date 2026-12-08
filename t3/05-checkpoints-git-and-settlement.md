# 第 5 章：Checkpoint 快照、Worktree 隔离与线程结算

让编程 Agent 在本地仓库改代码，用户最怕两件事：一是 Agent 改坏了代码却没有干净的“撤销到上一轮”按钮，二是快照机制往自己的开发分支里塞了一堆垃圾提交，把 `git log` 和暂存区弄得一团糟。

这一章直接拆开 `GitVcsDriver.ts`、`CheckpointRestoreSafety.ts`、`CheckpointRollbackService.ts` 和 `ThreadSettlementService.ts` 的源码，讲清隐藏 Git Ref 如何在不碰用户 `.git/index` 的情况下落盘，回滚如何锁死“隔离检查 -> 先回滚对话 -> 再动磁盘”的顺序，以及服务端如何接管线程自动结算。

## 5.1 隐藏 Git Ref 与零污染快照管线源码

Checkpoint（检查点）是一份完整的工作区文件快照，存放在隐藏 Git Ref 中，永远不向用户分支新增任何提交（`docs/internals/01_architecture.md`）：

```text
refs/t3/orchestration-v2/checkpoints/<base64url(sha256(scopeId)[0..32])>/ordinal/<n>
```

先看完整的四步隔离管线：

```mermaid
flowchart LR
    Lock["1. 按 cwd 加 KeyedLock"] --> Index["2. 加载缓存的独立临时索引 (GIT_INDEX_FILE)"]
    Index --> Stage["3. 隔离对象区 git add -A + write-tree + commit-tree"]
    Stage --> Publish["4. 硬链接对象入 .git/objects -> git update-ref 原子发布"]
```

核心隔离靠构造一份完全独立于用户主仓库索引的环境变量实现，见 `apps/server/src/vcs/GitVcsDriver.ts:1344-1359`：

```ts
// apps/server/src/vcs/GitVcsDriver.ts:1344-1359
const commitEnv: NodeJS.ProcessEnv = {
  GIT_INDEX_FILE: tempIndexPath,
  GIT_OBJECT_DIRECTORY: privateObjects,
  // A filter must not publish refs that depend on our disposable store.
  GIT_QUARANTINE_PATH: privateObjects,
  // Git accepts C-quoted alternate paths, including path-list separators.
  GIT_ALTERNATE_OBJECT_DIRECTORIES: quotedObjects.startsWith('"')
    ? quotedObjects
    : `"${quotedObjects}"`,
  GIT_AUTHOR_NAME: "T3 Code",
  GIT_AUTHOR_EMAIL: "t3code@users.noreply.github.com",
  GIT_COMMITTER_NAME: "T3 Code",
  GIT_COMMITTER_EMAIL: "t3code@users.noreply.github.com",
  // Any command on the scratch index can run the clean filter, not just add.
  ...VcsProcess.gitConfigEnv(hostEnv, "lfs.storage", privateLfs, hostPlatform),
};
```

这 15 行环境变量把四类污染风险全部挡在门外：

1. **`GIT_INDEX_FILE: tempIndexPath`**：`git add -A` 和 `git write-tree` 只读写临时索引，用户自己 `git add` 好的暂存区纹丝不动。配合 `checkpointCaptureIndex.ts` 在 `<gitCommonDir>/t3-checkpoint-indexes` 中缓存的临时索引（LRU 上限 32 个、14 天过期，用 Git 转换配置和 `.gitattributes` 指纹校验），大仓库可以复用文件 stat 缓存而不必每次全量重哈希。
2. **`GIT_OBJECT_DIRECTORY` + `GIT_QUARANTINE_PATH` + `GIT_ALTERNATE_OBJECT_DIRECTORIES`**：新建的 blob/tree/commit 全落进私有临时对象目录，只读借用主 `.git/objects` 已有对象；`GIT_QUARANTINE_PATH` 防止第三方 clean filter 偷偷发布依赖临时对象区的 Ref。待 `commit-tree` 成功后，代码在不可中断区并发（上限 16）把新对象硬链接进主 `.git/objects`（先落元数据再落 `.pack`），最后才执行 `git update-ref` 原子挂牌。
3. **私有 `lfs.storage`**：连 Git LFS 过滤器跑出的临时对象都隔离在 `privateLfs`，不会污染用户的 LFS 存储。
4. **盘中切分支 Diff 修正（`HEAD_MARK_TRAILER`）**：`GitVcsDriver.ts:658-659, 1812, 1917` 在快照提交消息尾部写入 `T3-Head-Moved-At: <sec> <index>` 记录当时的 `HEAD` reflog 锚点。如果 Agent 在一轮中途执行了 `git checkout` 切分支，抓结束快照时会顺着 `HEAD` reflog 找到 `checkout: moving from ...`，自动合成一个回放切分支增量的虚拟起点提交，确保展示给用户的 Diff 只包含本轮新写下的代码，而不是两个分支之间的几百个历史差异文件。

## 5.2 Turn 完成与 Checkpoint 捕获的解耦

大仓库抓快照、算 Diff、刷 PR 状态动辄数秒。系统把“Provider 轮次结束”和“抓快照”拆成两个独立里程碑，但在第 2 章我们看到的 `Orchestrator.holdRunAwaitingCapture`（`Orchestrator.ts:1898-1909`）为新到来的命令提供了一道“视图分裂”门控：

```mermaid
flowchart LR
    Term["Provider 发出 turn.terminal"] --> Sink["EventSink 单事务提交"]
    Sink --> RunDone["run.status = completed -> 客户端立刻停转，显示快照待生成"]
    Sink --> Outbox["入队 checkpoint.capture (同线程 FIFO 泳道)"]
    NewCmd["并发新消息 / 回滚 / Fork"] --> Hold["holdRunAwaitingCapture: 内存中视为 waiting"]
    Hold --> Wait["排队等 checkpoint.capture 提交完再释放"]
```

快照落盘后，慢速的 `WorkspaceEntries` 刷新、`VcsStatusBroadcaster` 和远端 PR 拉取统统交由 `RunFinalizationObserver` 扔进后台 `FiberSet`/`FiberMap` 异步跑，下一轮对话零等待。

## 5.3 对话与文件联动回滚源码

代码回滚最危险的两种事故是：误把别人正在用的共享工作区还原了，或者把文件还原了但底层 Agent 对话记忆没回滚（或者反过来）。

### 第一道门：隔离性双检（`CheckpointRestoreSafety.ts`）

在受理命令和执行回滚副作用时，都会调用 `apps/server/src/orchestration-v2/CheckpointRestoreSafety.ts:23-78` 的 `isCheckpointRestoreIsolated`：

```ts
// apps/server/src/orchestration-v2/CheckpointRestoreSafety.ts:44-78
const worktreePath = thread.worktreePath;
let shared = worktreePath == null;
if (!shared && worktreePath !== null) {
  // Storage cleanup may have removed the worktree; rollback recreates it.
  const resolve = (target: string) =>
    fileSystem.realPath(target).pipe(
      Effect.catchIf(
        (error) => error.reason._tag === "NotFound",
        (_error) => Effect.succeed(path.resolve(target)),
      ),
    );
  const cwd = yield* resolve(scope.cwd);
  const worktreeCwd = yield* resolve(worktreePath);
  shared = cwd !== worktreeCwd;
  if (!shared) {
    const restored = [
      cwd,
      ...(yield* Effect.forEach(taskFolder?.repositories ?? [], (repository) =>
        resolve(repository.worktreePath),
      )),
    ];
    const shell = yield* projections.getShellSnapshot();
    const threads = [...shell.threads, ...shell.archivedThreads];
    // 随后遍历所有非删除线程、活跃侧边对话及未结束子代理，检查是否与 restored 存在目录包含关系
  }
}
```

注意三个防漏细节：

- 先检查 `worktreePath == null`（跑在项目主目录直接判为共享，拒绝动文件并提示用户走仅回退对话）；
- 对已被清理的托管目录用 `NotFound -> path.resolve(target)` 兜底，让回滚前可以安全重建目录；
- 把多仓库 Task Folder 里的全部子仓库路径一并纳入 `restored`，逐一与所有存活/归档线程、有文件修改的侧边对话及未完结子代理的 `realPath` 做包含比对，防止跨仓库误杀。

### 第二道门：先对话、后磁盘、多轮清理（`CheckpointRollbackService.ts` & `GitVcsDriver.ts`）

直接看 `apps/server/src/orchestration-v2/CheckpointRollbackService.ts:417-446` 的执行顺序：

```ts
// apps/server/src/orchestration-v2/CheckpointRollbackService.ts:417-446
const rolledBackAttemptIds = new Set(context.rolledBackAttemptIds);
const providerThreadTurns = context.providerTurns.filter(
  (turn) =>
    turn.providerThreadId === providerThread.id &&
    (turn.runAttemptId === null || !rolledBackAttemptIds.has(turn.runAttemptId)),
);

const snapshot =
  runsToRollback.length === 0
    ? { providerThread }
    : yield* session.rollbackThread({
        providerThread,
        target: rollbackTarget,
        providerThreadTurns,
      });
if (restoreFiles) {
  yield* checkpoints.restore({ targets: restoreTargets, scopes: [scope, ...repositories] });
}
const staleScopeCheckpoints = staleCheckpoints.filter((stale) => stale.scopeId === scope.id);
if (staleScopeCheckpoints.length > 0) {
  yield* checkpoints.deleteStaleRefs({ scope, checkpoints: staleScopeCheckpoints });
}
yield* checkpoints.discardRepositorySnapshots({
  rootScope: scope,
  thread: context.thread,
  ordinals: runsToRollback.map((run) => run.ordinal),
});

// Lock against full-row thread writes that could restore the old native session after rollback.
yield* threadCommands.withLock(input.threadId, Effect.gen(function* () { /* 提交回滚事件 */ }));
```

逐行看这条铁律顺序：

1. **L424-431 先调 `session.rollbackThread`**：如果 Provider 拒绝或失败，整个 Effect 直接退出，**L432 的 `checkpoints.restore` 根本不会执行，磁盘一字节未动**。
2. **L432-443 还原磁盘并清旧基线**：多仓库还原前先预检并各留一份临时快照，任一仓库失败就全部回退；随后删除过期隐藏 Ref 并丢弃对应 `ordinal` 的仓库基线，防止后续复用序号时撞上旧快照。
3. **L446 加 `threadCommands.withLock` 提交元数据与新会话指针**：注释直指原因，必须加线程锁挡住并发整行写把旧的原生会话 ID 写回来；如果多仓库里有个别仓库缺少基线无法还原，还会先把 `rollbackUnrestored` 元数据事件排在最前面发出，让客户端看到回滚结果的第一时间就知道哪些目录没动。

而单目录还原内部（`GitVcsDriver.ts:2352-2398`）还有两个极硬核的 Git 边界处理：

```ts
// apps/server/src/vcs/GitVcsDriver.ts:2352-2389 (节选)
// 前方已跑完 git restore 与最多 4 轮 git clean -fd，随后 dry-run 复核：
const remaining = yield* execute({
  operation,
  cwd: input.cwd,
  args: [...longPaths, "clean", "-dn", "--", ...scope],
  env: { LC_ALL: "C" },
});
if (/^Would remove /m.test(remaining.stdout)) {
  yield* resetIndex;
  return yield* new VcsProcessExitError({
    operation,
    command: "git clean",
    cwd: input.cwd,
    exitCode: 0,
    detail: "Could not clean the checkpoint workspace: untracked files remain.",
  });
}
if (cleaned.exitCode !== 0) {
  // Git can remove every child, then fail trying to remove './' itself.
  const emptiedWorkspace =
    cleaned.exitCode === 1 &&
    /^warning: failed to remove \.\/: [^\n]+$/.test(cleaned.stderr.trim()) &&
    (yield* fileSystem.readDirectory(input.cwd).pipe(
      Effect.map((entries) => entries.length === 0),
      Effect.orElseSucceed(() => false),
    ));
  if (!emptiedWorkspace) { /* 报错 */ }
}
yield* resetIndex;
```

不仅 `git clean -fd` 迭代跑多轮（应对还原删掉 `.gitignore` 后新暴露出来的未追踪文件），跑完后还会用 `git clean -dn` 做 dry-run 验证确认无漏网之鱼，甚至专门兼容了“Git 删光了所有子文件后尝试删 `./` 自身返回退出码 1”的怪癖。

## 5.4 Worktree 异步启动与服务端线程结算源码

新建 Worktree 线程带首条消息时，`ThreadLaunchService.ts` 用 `dispatchMode: { type: "defer_start", workspaceStrategy }` 让 Run 立刻以 `preparing` 落盘，异步拉起 `GitWorkflowService.withWorkspaceLease`（按 `realPath` 串行加锁）建工作树、生成分支名（20s 超时）并执行 setup 脚本，完成后派发 `prepared-run.release`；如果建工作树失败，立起 `worktreeSetupPending` 挡住后续消息，绝不让消息掉回主目录运行。

最后看服务端主导的线程自动结算准入函数 `isAutoSettlementCandidate` 与 `isSnoozed`（`apps/server/src/orchestration-v2/ThreadSettlementService.ts:181-231`）：

```ts
// apps/server/src/orchestration-v2/ThreadSettlementService.ts:181-231
export function isAutoSettlementCandidate(
  thread: Omit<ProjectionStore.ProjectionSettlementCandidate, "latestResumingMessageAt">,
  nowMs: number,
): boolean {
  if (thread.archivedAt !== null || thread.settledOverride !== null) return false;
  if (thread.pinnedAt != null || thread.autoSettleDisabledAt != null) return false;
  if (thread.pendingRuntimeRequest !== null) return false;
  // A guest is waiting on the owner; settling would hide the Request.
  if ((thread.pendingGuestMessageCount ?? 0) > 0) return false;
  if (thread.activityRunStatus != null) return false;
  const pendingTasks = thread.pendingBackgroundTasks ?? [];
  if (backgroundWorkHoldsCompletion(pendingTasks)) return false;
  // Settling ends a watch, which would silently drop a reviewer's later comments.
  if (pendingTasks.some(isPullRequestWatchTask)) return false;
  if (threadHasQueuedTurnStart(thread, nowMs)) return false;
  // Interrupted runs must keep the same snooze protection the sidebar shows.
  return !isSnoozed(thread, nowMs);
}

/** Match client effectiveSnoozed so agents and sidebar agree. */
export function isSnoozed(thread: /* ... */, nowMs: number): boolean {
  const snoozedUntilMs = toMillis(thread.snoozedUntil);
  if (snoozedUntilMs === null || snoozedUntilMs <= nowMs) return false;
  if ((thread.pendingGuestMessageCount ?? 0) > 0) return false;
  const snoozedAtMs = toMillis(thread.snoozedAt);
  if (
    thread.pendingRuntimeRequest !== null &&
    (thread.pendingRuntimeRequest.kind !== "user_input" ||
      snoozedAtMs === null ||
      DateTime.toEpochMillis(thread.pendingRuntimeRequest.createdAt) > snoozedAtMs)
  ) {
    return false;
  }
  const completedAtMs = toMillis(thread.latestRunCompletedAt);
  const wokeOnError =
    thread.status === "failed" &&
    (snoozedAtMs === null || (completedAtMs !== null && completedAtMs > snoozedAtMs));
  return !wokeOnError;
}
```

每一个 `return false` 都对应一条真实的防误伤规则：有访客提案在等主人、有 PR 评论监控（`isPullRequestWatchTask`，结算会停掉监控导致漏掉 Reviewer 评论）、有 2 分钟宽限期内的排队任务、有活跃终端子进程，或者仍在有效延后窗口内且未被新错误/新提问唤醒，都不会被自动结算。真正满足“所有关联 PR 均已合并/关闭”、“超期不活跃”或“子代理与父线程均已结束”时，服务端才带 `snapshotAt: thread.updatedAt` 乐观锁派发 `thread.auto-settle`，并在 `thread.settled` 后关闭终端、按 `settledAt` 去重执行一次独立 Worktree 上的 `settle` 清理脚本。

下一章，我们深入认证授权、跨机 Peer Links 与 T3 Connect 的真实加密与守卫源码。
