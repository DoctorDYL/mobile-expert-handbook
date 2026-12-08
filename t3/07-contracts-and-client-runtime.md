# 第 7 章：强类型契约与跨端 Client Runtime

在客户端和服务端独立发版的系统里，最让人头疼的故障通常发生在“网络边界”上：手机 App 刚从应用商店更新，家里的开发机还没升级；或者地铁进隧道断网三秒，WebSocket 重连和 HTTP 刷新 Token 互相打架，把好端端的会话给拆了。

这一章结合 `packages/contracts` 和 `packages/client-runtime` 的真实源码，拆解四层前向兼容 Schema、零拷贝 ID 驻留压缩、`EnvironmentSupervisor` 的静默死连接探测、嵌套 `WeakMap` 投影追踪，以及双点校验的 `RpcPermissionGuard`。

## 7.1 `packages/contracts`：前向兼容编解码与 ID 驻留压缩源码

`packages/contracts`（`@t3tools/contracts`）是全仓唯一的线协议真相源，不含重型运行时逻辑。`packages/contracts/src/rpc.ts` 用 `Rpc.make` 声明全部 170 多个一元与流式接口并挂上 `RpcScopeAuthorization` 中间件，客户端在 `packages/client-runtime/src/rpc/protocol.ts` 直接 `RpcClient.make(WsRpcGroup)` 派生出完整类型客户端。

### 拒绝伪造与容忍未知标签：`ForwardCompatibleUnion`

因为托管网页 `app.t3.codes`、App Store 手机端和用户开发机上的 `t3` 服务端永远异步发版，线协议必须同时做到两件事：**遇到未来版本新增的标签不能崩，但遇到已知标签却字段残缺的脏数据必须立刻报错**。

看 `packages/contracts/src/baseSchemas.ts:181-218` 的实现：

```ts
// packages/contracts/src/baseSchemas.ts:181-218
/** Class identity prevents decoded payloads from impersonating unknown members. */
export class UnknownUnionMember<Tag extends string = string> {
  readonly tag: Tag;
  readonly value: string;
  constructor(tag: Tag, value: string) {
    this.tag = tag;
    this.value = value;
  }
}

/** Unknown members are decode-only; encoding one fails. */
export const ForwardCompatibleUnion = <
  const Members extends ReadonlyArray<Schema.Top & { readonly fields: object }>,
  const Tag extends string,
>(
  members: Members,
  tag: Tag,
) => {
  const known = knownTags(members, tag);
  const unknownMember = Schema.Struct({
    [tag]: Schema.String.check(
      Schema.makeFilter(
        (value: string) => !known.has(value) || `A known ${tag} must decode in full.`,
      ),
    ),
  } as Record<Tag, Schema.String>).pipe(
    Schema.decodeTo(Schema.instanceOf(UnknownUnionMember<Tag>), {
      decode: SchemaGetter.transform(
        (raw: Record<string, string>) => new UnknownUnionMember(tag, raw[tag]!),
      ),
      encode: SchemaGetter.forbidden(() => `Unknown ${tag} values are never sent.`),
    }),
  );
  return Schema.Union([...members, unknownMember]) as unknown as ForwardCompatibleUnion<
    Members,
    Tag
  >;
};
```

拆开看这三处防御：

1. **只兜底未知标签（L203）**：`!known.has(value)` 保证如果某个已知成员少字段或类型错了，绝不会滑进 `unknownMember` 分支被悄悄吞掉，而是立刻报解码错误。
2. **用类实例身份防伪造（L182）**：未知成员解码成 `UnknownUnionMember` 类实例而非普通对象，外部 JSON 载荷不可能伪造它；同时 `encode: SchemaGetter.forbidden(...)` 保证未知成员只能解码、绝不会被编码发回服务端。
3. **配合主版本与能力协商**：此外还有 `ORCHESTRATION_PROTOCOL_VERSION = 2` 主协议门控、`ExecutionEnvironmentDescriptor.capabilities` 约 60 项双向能力标志、`OrchestrationV2UnknownThreadStreamEvent`（忽略未知事件但照常推进游标 `sequence`），以及 `baseSchemas.ts:14-29` 的 `TrimmedString`（无首尾空白时不调 `.trim()`，绕开 React Native Hermes 每次 `.trim()` 都复制字符串导致重复 ID 无法共享内存的问题）。

### 原地展开的 ID 驻留压缩：`withRecordIdTable`

长线程快照里反复出现成千上万个相同的 `threadId`、`runId`、`nodeId`。当客户端订阅声明 `acceptCompactIds` 时，`packages/contracts/src/orchestrationV2IdTable.ts:95-125` 在编码和解码边界自动驻留与展开：

```ts
// packages/contracts/src/orchestrationV2IdTable.ts:95-125
export const withRecordIdTable = <S extends Schema.Top>(
  schema: S,
  container: (value: JsonObject) => string | null | undefined,
) => {
  const codec = Schema.toCodecJson(schema);
  type Encoded = typeof codec.Encoded;
  return ParsedJson.pipe(
    Schema.decodeTo(codec, {
      decode: SchemaGetter.transform((raw: unknown): Encoded => {
        if (!isObject(raw) || !Array.isArray(raw.ids)) return raw as Encoded;
        // Consumed on the parsed object itself, so decoding it again is a no-op.
        const ids: ReadonlyArray<unknown> = raw.ids;
        delete raw.ids;
        const key = container(raw);
        const target = key === null ? raw : key === undefined ? undefined : raw[key];
        if (isObject(target)) expandRecordIds(target, ids);
        return raw as Encoded;
      }),
      encode: SchemaGetter.transform((encoded: Encoded): unknown => {
        if (!isObject(encoded) || encoded.idTable !== true) return encoded;
        const { idTable: _idTable, ...rest } = encoded;
        const key = container(rest);
        const ids: Array<string | number> = [];
        if (key === null) return { ...internRecordIds(rest, ids), ids };
        const target = key === undefined ? undefined : rest[key];
        if (key === undefined || !isObject(target)) return rest;
        return { ...rest, [key]: internRecordIds(target, ids), ids };
      }),
    }),
  );
};
```

编码端在 `encoded.idTable === true` 时把所有重复的 `id`、`*Id`、`*Ids` 抽成顶层 `ids` 数组并替换为整数下标；解码端直接在新解析出的 JSON 对象上删掉 `raw.ids` 并调用 `expandRecordIds` **原地展开**（零额外整树拷贝，且因为删了 `raw.ids`，重复解码天然幂等）。

## 7.2 `packages/client-runtime`：唯一的重试所有者与静默探活源码

`packages/client-runtime`（严禁根包导入，只走子路径）把连接管理、断线重连和状态同步统一收拢，三端只注入薄薄一层 `ConnectionPlatform`。

```mermaid
flowchart LR
    Platform["平台适配层 (Storage / SecureStore / 网络与唤醒)"] --> Reg["EnvironmentRegistry (按 EnvironmentId 隔离 Scope)"]
    Reg --> Sup["EnvironmentSupervisor (唯一传输重试所有者)"]
    Sup -->|retryTransientErrors=false 单次尝试| Rpc["RpcSession (WS + 分片重组 + 15s 心跳 + initialConfig)"]
    Auth["RemoteEnvironmentAuthorization"] -->|握手鉴权 + 到期原地续签| Rpc
    Auth -->|HTTP 刷新失败绝不拆活 Socket| Http["HTTP (早期快照 / 分页历史)"]
    Rpc --> State["ShellSync + ThreadSync + createEnvironmentRpcCommand"]
```

### 为什么底层禁重试，全交给 `EnvironmentSupervisor`

`docs/internals/09_connection-runtime.md` 规定 `EnvironmentSupervisor` 是传输重试的唯一所有者。因此 `packages/client-runtime/src/rpc/session.ts:268` 刻意传了 `retryTransientErrors: false` 和 `Schedule.recurs(0)`，杜绝传输层与业务层跑出两套打架的重连循环。

监管器用带抖动的指数退避（`1s` 到 `300s`），只有持续连接超过 `BACKOFF_RESET_AFTER_MS`（`30_000ms`，`supervisor.ts:73, 1117`）才重置退避；每 `60s` 定时检测是否有更高优先级的路由（如 LAN 优于隧道）恢复可达。

移动设备上最难缠的场景是：**iOS 切后台时会把 TCP 套接字悄悄杀掉，但根本不给 JS 发 `close` 事件**，同时操作系统的 `offline` 广播又经常误报（尤其对 `localhost`）。盲目重连会打断正常会话，不重连又会一直卡在死 Socket 上。看 `packages/client-runtime/src/connection/supervisor.ts:755-793` 的 `awaitSilentSocket` 如何用双向竞速精准抓出假活连接：

```ts
// packages/client-runtime/src/connection/supervisor.ts:755-793
const awaitSilentSocket = Effect.fn("EnvironmentSupervisor.awaitSilentSocket")(function* (
  lease: ConnectedLease,
  routeKind: ConnectionRouteKind | undefined,
  longResume: boolean,
) {
  const startedAt = yield* Clock.monotonicTimeNanos;
  yield* Effect.sleep(SILENT_SOCKET_CHECK_AFTER); // 500ms
  const configLoaded = yield* lease.session.initialConfig.pipe(
    Effect.as(true),
    Effect.catchCause(() => Effect.succeed(false)),
  );
  if (!configLoaded) return yield* Effect.never;
  // Frames that queued while the app was suspended have drained by now, so
  // a later frame shows the path still works.
  const framesBefore = yield* lease.session.inboundFrames;
  const socketSilent = lease.session.inboundFrames.pipe(
    Effect.map((frames) => frames === framesBefore),
  );
  const frameArrives = Effect.sleep(FRAME_CHECK_EVERY).pipe(
    Effect.andThen(socketSilent),
    Effect.repeat({ while: (silent) => silent }),
    Effect.as("alive" as const),
  );
  const hostAnswersWhileSilent = Effect.gen(function* () {
    // A radio still waking up or a stale pooled connection can fail one check.
    while ((yield* driver.checkHost(lease.prepared)) !== "answered") {
      yield* Effect.sleep(SILENT_SOCKET_RECHECK_EVERY);
    }
    if (!answersQuickly(routeKind) && !longResume) {
      const silentFor = (yield* Clock.monotonicTimeNanos) - startedAt;
      const remaining = Duration.toNanosUnsafe(REMOTE_SILENT_SOCKET_AFTER) - silentFor; // 2500ms
      if (remaining > 0n) yield* Effect.sleep(Duration.nanos(remaining));
    }
    return (yield* socketSilent) ? ("silent" as const) : ("alive" as const);
  });
  return yield* Effect.race(hostAnswersWhileSilent, frameArrives);
});
```

这段逻辑把“网络真断了 / 服务端忙”和“Socket 死了但主机还活着”分得一清二楚：

1. 先等 `500ms` 让挂起期间积压在缓冲区里的旧帧排空，再记录基准计数 `framesBefore`。
2. `frameArrives` 持续观察入站帧计数，只要新进来一帧就立刻判 `"alive"`；
3. `hostAnswersWhileSilent` 并行发一条全新的 HTTP `checkHost` 探测。如果连 HTTP 都连不上（手机真断网或服务器真宕机），它绝不会误判；只有当**全新 HTTP 请求能通（证明主机活着且网络通畅），但原 WebSocket 过了阈值（本机 500ms、远端 2500ms）依然一帧未收**，竞速才返回 `"silent"`，监管器这才动手替换 Socket。

## 7.3 按需投影同步与 O(1) 替换提示源码

同步层拆成两轨：

- **Shell Sync（`state/shell.ts`）**：默认开启 `omitIdleSubagents` 和 `omitOlderSettled`（所以 Shell 里缺失某条线程绝不能用来断定它已被删除）；连接时 HTTP 抢跑快照（`EARLY_LOAD_GRACE = "3 seconds"`）与 WS 竞速，12 小时内且服务端版本与迁移号未变时直接带 `afterSequence` 增量续传，并用 `reuseUnchangedThreadShells` 维持未变行引用稳定。
- **Thread Sync（`state/threads.ts`、`state/orchestrationV2Projection.ts`）**：把“订阅期（多视图共享一条实时流，最后卸载即退订）”和“缓存期（`ThreadResumeCache` 短时保留投影与游标以便秒切回）”分离；用 `owner` 令牌保证关闭中的旧 Scope 绝不覆盖新 Scope 缓存；所有已登录端、访客页、Peer Link 中继线程共享同一个 `applyOrchestrationV2ProjectionEvent`。

为了给第 8 章的 `useIncrementalTimelineRows` 提供零泄漏的 O(1) 增量修补提示，`packages/client-runtime/src/state/orchestrationV2Projection.ts:27-55` 用了一对嵌套 `WeakMap`：

```ts
// packages/client-runtime/src/state/orchestrationV2Projection.ts:27-55
// Only this exact pair differs at one index. Both keys are weak so hints
// neither retain streaming history nor apply to replacement snapshots.
const arrayReplacements = new WeakMap<
  ReadonlyArray<unknown>,
  WeakMap<ReadonlyArray<unknown>, number>
>();

export function getProjectionArrayReplacementIndex(
  previous: ReadonlyArray<unknown>,
  next: ReadonlyArray<unknown>,
): number | undefined {
  return arrayReplacements.get(previous)?.get(next);
}

function replaceProjectionArrayItem<T>(
  items: ReadonlyArray<T>,
  index: number,
  item: T,
): ReadonlyArray<T> {
  const next = items.slice();
  next[index] = item;
  let replacements = arrayReplacements.get(items);
  if (replacements === undefined) {
    replacements = new WeakMap();
    arrayReplacements.set(items, replacements);
  }
  replacements.set(next, index);
  return next;
}
```

因为内外两层键都是弱引用，只有精确匹配 `(previousArray, nextArray)` 这一对引用时才会命中唯一变动的 `index`：既不会像数组历史表那样把流式输出期间的旧数组全部钉死在内存里造成泄漏，又不会在全量快照替换后误命中。

## 7.4 受保护的写操作：`createEnvironmentRpcCommand` 双点鉴权源码

前端所有写操作必须经由 `packages/client-runtime/src/state/runtime.ts:1158-1195` 构建，配套 `t3code/no-rpc-permission-bypass` 禁止业务代码裸调 `.client` 或绕过权限边界：

```ts
// packages/client-runtime/src/state/runtime.ts:1159-1195
const permissions = createCommandPermissions(runtime, options.tag);
const command = createEnvironmentCommand(runtime, {
  label: options.label,
  ...(options.scheduler === undefined ? {} : { scheduler: options.scheduler }),
  ...(options.concurrency === undefined ? {} : { concurrency: options.concurrency }),
  execute: (input: Input, registry, environmentId) => {
    const target = { environmentId, input };
    let started: Started | undefined;
    // Routing requires consent on the origin as well as the actual destination.
    // The transport check below deliberately checks the destination again.
    return permissions.authorize(registry, environmentId, input).pipe(
      Effect.andThen(() => {
        started = options.onStart?.(target, registry);
        return (
          options.execute?.(input, registry, environmentId) ?? requestGuarded(options.tag, input)
        );
      }),
      Effect.provideService(RpcPermissionGuard, {
        authorize: (id, method, payload) =>
          createCommandPermissions(runtime, method).authorize(registry, id, payload),
      }),
      Effect.tap(
        (result) => options.onSuccess?.(target, registry, result, started) ?? Effect.void,
      ),
      Effect.onExit((exit) => options.onSettled?.(target, registry, exit) ?? Effect.void),
    );
  },
});
return {
  ...command,
  requiredScopes: permissions.requiredScopes,
  permissionAtom: permissions.permissionAtom,
};
```

这段代码的四层结构非常清晰：

1. **四档并发泳道**：`options.concurrency` 通过 `AtomCommandScheduler` 控制 `parallel` / `serial` / `singleFlight` / `latest`，且断线重连永不自动重放写命令。
2. **UI 响应式门控**：直接返回 `permissionAtom`，组件用它提前禁用或隐藏按钮。
3. **入口与传输双点校验（L1170-1182）**：执行前先对发起环境 `permissions.authorize` 校验（没通过连 `onStart` 乐观更新都不触发），再向 Effect 上下文注入 `RpcPermissionGuard`；当 `requestGuarded`（`rpc/client.ts:245`）真正把请求送到目标环境 Session 时，会再次针对**实际目标环境**核验一次，防止自定义 `options.execute` 把命令路由到了另一台无权限的环境。

有了这套契约和跨端运行时，下一章（第 8 章）呈现 Web、Desktop 与 Mobile 三端如何把全部精力集中在各自的原生约束与界面体验上。
