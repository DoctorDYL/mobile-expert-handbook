# 第 6 章：认证授权、远程环境与 T3 Connect 隧道

让手机浏览器隔着公网操控家里开发机上的编程 Agent，最容易翻车的不是网络连不上，而是安全模型崩塌。只要有一个接口没查权限、一个隧道允许 SSRF，或者一次撤销没踢掉活着的 WebSocket，攻击者就拿到了开发机用户的完整 Shell。

这一章结合 `SECURITY.md`、`docs/internals/{04,05,06}_*.md` 与核心鉴权源码，逐行拆解方法级权限中间件、活 Socket 吊销竞速、跨机 `linkOrigin` 围栏，以及“中继不进数据面”的 T3 Connect 双向 Ed25519 签发协议。

## 6.1 信任模型：Environment 不是沙盒

`SECURITY.md` 开篇点明了最核心的前提：一个 Environment 是以操作系统普通用户身份运行的 T3 服务端，它**不是沙盒**。一个全权限客户端会话（`AuthStandardClientScopes`）等价于该用户的 Shell（`terminal:operate` 可开 PTY，`orchestration:operate` 可启 `full-access` Agent），因此默认配对直接包含 `access:write` 管理作用域。

安全体系真正守卫的是四条边界：无凭据绝不发会话、窄主体绝不越权（窄客户端 / MCP / Peer Link / 访客 / 签名资源 URL）、管理员 `ManagedPolicy` 与 `RuntimeMode` 上限全程有效、以及撤销立即切断活跃连接（唯一例外是已签发的 1 小时签名资源 URL，按 `stat.dev`/`stat.ino` 钉死单文件并有效至过期）。

## 6.2 配对、DPoP、方法级权限守卫与活连接即时踢出

新设备通过一次性配对凭据（只缩不扩，原始凭据仅创建时返回一次；托管站 `app.t3.codes` 把密钥放在 URL `#token=...` 片段中避免经过静态服务器并立刻擦除历史）换取会话：同源浏览器换 `HttpOnly` + `SameSite=Lax` Cookie 并校验 `Origin`；跨源/移动端按 RFC 8693 换 Bearer 或 DPoP 令牌。DPoP 绑定客户端 JWK 指纹（`proofKeyThumbprint`），错误证明直接失败绝不回退 Bearer，且持久化 `sha256(thumbprint:jti)` 防重放。

### 载荷敏感的 RPC 权限中间件（`RpcAuthorization.ts`）

通过 `/ws` 握手只证明了身份，不授予调用任何 RPC 的权限。每条连接都挂载 `apps/server/src/auth/RpcAuthorization.ts:317-378`：

```ts
// apps/server/src/auth/RpcAuthorization.ts:317-378 (节选)
const requiredScopesForRpcCall = (
  method: string,
  payload: unknown,
): ReadonlyArray<AuthEnvironmentScope> => {
  if (method === WS_METHODS.assetsCreateUrl) {
    const { resource } = decodeAssetCreateUrlInput(payload);
    return [
      resource._tag === "workspace-file" ||
      resource._tag === "media-file" ||
      resource._tag === "draft-workspace-file" ||
      (resource._tag === "native-app-icon" && resource.app._tag === "app-path")
        ? AuthFilesystemReadScope
        : AuthOrchestrationReadScope,
    ];
  }
  if (method === WS_METHODS.serverUpdateSettings) return requiredScopesForSettingsUpdate(payload);
  // These send the credential they are given to a URL the caller names, as a saved setting would.
  if (
    (method === WS_METHODS.deviceSimlockIdentity ||
      method === WS_METHODS.deviceEasAccount ||
      method === WS_METHODS.serverListTextGeneratorModels) &&
    containsSecretReference(payload)
  ) {
    return [AuthSettingsWriteScope, AuthProvidersManageScope];
  }
  // A reference answer has the server read a secret the caller names, as a saved reference does.
  if (
    method === WS_METHODS.secretsAnswerRequest &&
    decodeSecretRequestAnswer(payload).answer.type === "reference"
  ) {
    return [AuthOrchestrationOperateScope, AuthProvidersManageScope];
  }
  if (method === WS_METHODS.projectsMutate) {
    return requiredScopesForProjectMutation(decodeProjectMutation(payload));
  }
  const guarded = clientRpcRequiredScopes(method, payload);
  const scopes = guarded.length > 0 ? guarded : [requiredScopeForRpcMethod(method)];
  return sendsProviderSignOutPrompt(method, payload)
    ? [...scopes, AuthProvidersManageScope]
    : scopes;
};

export const layer = (
  scopes: ReadonlyArray<AuthEnvironmentScope>,
  onAuthorized?: (method: string, payload: unknown) => Effect.Effect<void>,
) =>
  Layer.succeed(RpcScopeAuthorization)((effect, { rpc, payload }) => {
    const requiredScopes = requiredScopesForRpcCall(rpc._tag, payload);
    const requiredScope = requiredScopes.find((scope) => !scopes.includes(scope));
    if (requiredScope !== undefined) return Effect.fail(rpcAuthorizationError(requiredScope));
    return onAuthorized === undefined
      ? effect
      : Effect.tap(effect, () => onAuthorized(rpc._tag, payload));
  });
```

看这三层防御如何咬合：

1. **静态全覆盖**：所有方法必须出现在 `RPC_REQUIRED_SCOPES`（L45，编译期 `satisfies Readonly<Record<WsRpcMethod, AuthEnvironmentScope>>` 校验，运行期缺项直接报错）。
2. **载荷级动态提权**：只要请求里藏着密钥库引用（`containsSecretReference(payload)` 或 `answer.type === "reference"`），立刻叠加 `AuthProvidersManageScope`，堵死窄会话借服务端去读取 1Password 密钥的漏洞；保存项目脚本叠加 `AuthOrchestrationOperateScope`（因为宿主机将执行它）；发 `/logout` 登出提示词同样叠加 `AuthProvidersManageScope`。
3. **统一观测钩子**：L376-378 的 `onAuthorized` 让每次获批调用在完成后无需改每个 Handler 即可统一记录。

### 活 WebSocket 与会话撤销竞速（`ws.ts`）

Bearer/DPoP 客户端先用受认证 HTTP 在路径区分用途的端点（`use: "rpc" | "media"`，确保 DPoP 的 `htu` 锁死用途）换取短期票据，`/ws` 握手时再验证 `?dpop=` 单次证明。建立连接后，看 `apps/server/src/ws.ts:3941-3970` 如何保证“撤销立刻断流”：

```ts
// apps/server/src/ws.ts:3941-3970
const splitFrames = url.value.searchParams.has(SOCKET_FRAME_PARTS_QUERY_PARAM);
const framedRpcWebSocketHttpEffect = rpcWebSocketHttpEffect.pipe(
  Effect.provideService(
    HttpServerRequest.HttpServerRequest,
    // The RPC server upgrades the request itself, so its socket is
    // wrapped through the request it reads.
    Object.create(request, {
      upgrade: {
        value: Effect.map(request.upgrade, (socket) =>
          withSocketHeartbeat(splitFrames ? splitLargeSocketFrames(socket) : socket),
        ),
      },
    }),
  ),
);
return yield* Effect.acquireUseRelease(
  sessions.markConnected(session.sessionId),
  () =>
    Effect.raceFirst(
      framedRpcWebSocketHttpEffect,
      sessions.awaitInvalidation(session.sessionId, session.proofKeyThumbprint).pipe(
        Effect.as(HttpServerResponse.empty()),
        Effect.catchTags({
          SessionCredentialVerificationError: (error) =>
            failEnvironmentInternal("internal_error", error),
        }),
      ),
    ),
  () => sessions.markDisconnected(session.sessionId),
);
```

两处设计极其干净：一是通过 `Object.create(request, { upgrade: ... })` 在不改动上游 RPC 服务端源码的情况下，把心跳保活 `withSocketHeartbeat` 和大帧分片 `splitLargeSocketFrames` 注入底层的升级 Socket；二是用 `Effect.raceFirst` 把整条 WebSocket 服务协程和 `sessions.awaitInvalidation(sessionId, proofKeyThumbprint)` 放进竞速，一旦该会话或对应设备密钥被撤销，`awaitInvalidation` 胜出，Effect 结构化并发自动中断并关闭 WebSocket，并由 `acquireUseRelease` 保证调用 `markDisconnected`。

## 6.3 非标准主体与跨机 Peer Link 围栏源码

除了常规客户端，三类非标准主体各自隔离：

- **访客链接（`GuestShareService.ts`）**：无状态 HMAC 令牌（不入 `SessionStore`），所有普通 HTTP/WS/`/mcp` 一律拒绝；每次访问核对实时 `thread.guestShare` 且核对 `managedEndpoint.inspectConnector` 激活域名（不轻信 `Host` 头），剥离文件 Diff 正文。
- **外部 MCP 客户端（`McpOAuth.ts`、`McpToolAccess.ts`）**：无状态 HMAC 签名 `client_id` 注册（防未认证打爆 DB）+ PKCE `S256` 审批；`rejectMcpClientAudience` 封杀一切非 `/mcp` 路由；每个 MCP 工具必须通过 `McpToolAccess` 静态声明等级（`t3code/no-raw-mcp-registration` 强制检查），写线程在编排锁内由 `DispatchModeLimit` 二次复核。工作树布局命令 `t3.json` 只能由持有 `terminal:operate` 的人类客户端审批精确文本（`t3code/no-layout-command-approval-writes` 禁止 MCP 写入审批）。
- **跨机 Peer Links（`PeerLinks.ts`、`PeerForwarding.ts`、`mcp/linkOrigin.ts`）**：环境 A 以标准 PKCE OAuth（`software_id: "t3code-peer-link"`）登录环境 B 的 `/mcp`。调用头 `T3-Mode-Limit` 只向下取交集，幂等键在 `PeerForwarding.ts:141` 哈希为 `fwd:${Hex.encode(digest)}`（混入 `requestNamespace + "\n" + clientRequestId` 防撞键），只读线程流走 `PeerThreadRelay` 复用同一套 `OrchestrationV2ThreadStreamItem` 契约。

看 `apps/server/src/mcp/linkOrigin.ts:19-63` 如何用 45 行代码锁死非全权限跨机工作：

```ts
// apps/server/src/mcp/linkOrigin.ts:19-63
/** The link a caller acts for: its own session, or the link that started its thread. */
export const callerLinkOrigin = (
  caller: Pick<Caller, "scope" | "caller">,
): OrchestrationV2LinkOrigin | undefined =>
  caller.caller?.linkOrigin ??
  (caller.scope.client?.linked === true
    ? {
        sessionId: caller.scope.client.sessionId,
        label: caller.scope.client.label,
        access: caller.scope.client.access,
      }
    : undefined);

/** The link that fences a caller, if any: one paired below full access. */
export const fencingLinkOrigin = (caller: Pick<Caller, "scope" | "caller">) => {
  const origin = callerLinkOrigin(caller);
  return origin !== undefined && linkOriginIsFenced(origin) ? origin : undefined;
};

/** A thread a fenced caller may change: one its own link started. */
export const assertSameLink = (
  caller: Pick<Caller, "scope" | "caller">,
  target: Pick<OrchestrationV2ThreadShell, "id" | "linkOrigin">,
) => {
  const origin = fencingLinkOrigin(caller);
  return origin === undefined || target.linkOrigin?.sessionId === origin.sessionId
    ? Effect.void
    : Effect.fail(outsideLink(origin, `it may change only threads that link started.`));
};

/** Fenced work never changes what the environment already has: projects, settings, scheduled runs. */
export const assertNotLinked = (caller: Pick<Caller, "scope" | "caller">, what: string) => {
  const origin = fencingLinkOrigin(caller);
  return origin === undefined
    ? Effect.void
    : Effect.fail(outsideLink(origin, `it cannot ${what}.`));
};
```

这套围栏具有传染性：非全权限 Peer Link 启动的线程及其所有 Fork 与子代理都会继承不可变的 `linkOrigin`，受围栏约束的调用方只能改自己发起的线程（`assertSameLink`），绝不能改项目、设置、定时任务或发起下一跳 Peer Link（`assertNotLinked`，彻底堵死传递跳板），并自动跳过项目 setup 脚本与布局命令。

同时在桌面端远程预览中，因为 Chromium 会忽略回环地址的 PAC 脚本（`05_remote.md`），Electron 用固定本地 SOCKS5 代理通过 `/api/preview/tunnel` 隧道远程 `localhost`（绝不回退本机回环），渲染进程按连接下发 `"media"` 票据，Linux（`/proc/net/tcp`）与 macOS（`lsof`）还会核对来连 socket 是否归属当前操作系统用户。

## 6.4 T3 Connect 双向验签与 DPoP 引导签发源码

T3 Connect 的核心原则是**Cloudflare Worker 中继只做控制面经纪人，常规 HTTP/WS 流量直连环境专属 Cloudflare 隧道主机名，中继永不见会话令牌**（`docs/internals/06_t3-connect.md`）。

先看三段式协议全貌：

```mermaid
sequenceDiagram
    participant Client as 远程 Client (本地 DPoP 密钥对)
    participant Relay as T3 Connect Relay (EnvironmentConnector.ts)
    participant Env as 开发机 Environment (CloudLink.ts via Tunnel)

    Client->>Relay: 1. Clerk JWT + { environmentId, clientProofKeyThumbprint }
    Relay->>Env: 2. POST 2分钟短时 Ed25519 JWT (typ=RELAY_MINT_REQUEST, cnf.jkt, nonce, jti)
    Env->>Env: 3. 验签 + 原子消费 jti/nonce + 签发绑定指纹的一次性 bootstrap 凭据
    Env-->>Relay: 4. 返回环境私钥签名的响应 JWT (绑定 requestNonce + 指纹 + credential)
    Relay->>Relay: 5. 用 link.environmentPublicKey 验签响应，确认无隧道冒充
    Relay-->>Client: 6. 返回 { endpoint, credential, expiresAt }
    Client->>Env: 7. 绕开中继，直连 /oauth/token + DPoP 证明换取环境会话令牌
```

直接看中继侧 `infra/relay/src/environments/EnvironmentConnector.ts:623-690`：

```ts
// infra/relay/src/environments/EnvironmentConnector.ts:623-690 (节选)
const payload = {
  // ... iss, aud, sub, jti
  iat: Math.floor(now.epochMilliseconds / 1_000),
  exp: Math.floor(expiresAt.epochMilliseconds / 1_000),
  environmentId: link.environmentId,
  clientProofKeyThumbprint: input.clientProofKeyThumbprint,
  cnf: { jkt: input.clientProofKeyThumbprint },
  nonce,
  scope: ["environment:connect"],
} satisfies RelayCloudMintCredentialProofPayload;
const proof = yield* mint.sign({ typ: RELAY_MINT_REQUEST_TYP, payload });
const environmentClient = yield* makeEnvironmentClient(endpoint.httpBaseUrl);
const decoded = yield* environmentClient.connect
  .t3MintCredential({ payload: { proof } })
  .pipe(
    withoutRedirects, // 禁止跟随 3xx 重定向，堵死 SSRF
    /* 错误诊断与超时 */
  );
const verified = yield* verifyEnvironmentResponse({
  response: decoded,
  environmentId: input.environmentId,
  requestNonce: nonce,
  clientProofKeyThumbprint: input.clientProofKeyThumbprint,
  environmentPublicKeys: [link.environmentPublicKey],
  relayIssuer,
});
if (!verified) return yield* new EnvironmentMintResponseInvalid({ environmentId: input.environmentId });
```

再对照开发机环境侧 `apps/server/src/cloud/CloudLink.ts:1619-1672` 的接收与回签逻辑：

```ts
// apps/server/src/cloud/CloudLink.ts:1619-1672 (节选)
const proofOption = yield* verifyRelayJwt(RelayCloudMintCredentialProofPayload, {
  publicKey: cloudMintPublicKey,
  token: request.proof,
  typ: RELAY_MINT_REQUEST_TYP,
  issuer: normalizeRelayIssuer(relayIssuer),
  audience: `t3-env:${environmentId}`,
}).pipe(Effect.provideService(Signature.Signature, signature), Effect.option);
if (
  Option.isNone(proofOption) ||
  proofOption.value.environmentId !== environmentId ||
  proofOption.value.sub !== linkedCloudUserId ||
  proofOption.value.cnf.jkt !== proofOption.value.clientProofKeyThumbprint ||
  !hasBoundedCloudProofLifetime({ ...proofOption.value, nowSeconds }) ||
  !hasExactScope({ scopes: proofOption.value.scope, expected: "environment:connect" })
) {
  return yield* new CloudLinkProofRejectedError({ request: "mint" });
}
const proof = proofOption.value;

const jtiSecretName = yield* replayMarkerName(CLOUD_MINT_JTI_PREFIX, proof.jti);
const nonceSecretName = yield* replayMarkerName(CLOUD_MINT_NONCE_PREFIX, proof.nonce);
const consumedReplayGuards = yield* consumeCloudReplayGuards({
  secrets,
  names: [jtiSecretName, nonceSecretName],
  value: stringToBytes(DateTime.formatIso(now)),
});
if (!consumedReplayGuards) {
  return yield* new CloudLinkProofReplayedError({ request: "mint" });
}

const settings = yield* serverSettings.getSettings;
const issued = yield* environmentAuth.issueConnectCredential({
  proofKeyThumbprint: proof.clientProofKeyThumbprint,
  requireApproval: settings.requireConnectDeviceApproval,
});
const responsePayload = {
  iss: `t3-env:${environmentId}`,
  aud: normalizeRelayIssuer(relayIssuer),
  sub: environmentId,
  jti: yield* random.uuidV4(),
  iat: nowSeconds,
  exp: Math.floor(issued.expiresAt.epochMilliseconds / 1_000),
  environmentId,
  clientProofKeyThumbprint: proof.clientProofKeyThumbprint,
  requestNonce: proof.nonce,
  credential: issued.credential,
} satisfies RelayEnvironmentMintResponseProofPayload;
const responseProof = yield* signingKey.sign({
  typ: RELAY_MINT_RESPONSE_TYP,
  payload: responsePayload,
});
```

把两端代码并排看完，整条安全链条一目了然：

1. **反 SSRF 与反冒充**：中继只从自有 `cloudflare_tunnel` 分配记录取端点，请求带 `withoutRedirects`（不跟重定向）；环境侧核对 `iss`/`aud`/`sub`（必须是绑定云账号）/`cnf.jkt`/短有效期/精确作用域，并原子消费 `jti` 和 `nonce` 双防重放；回包由环境私钥签上 `requestNonce` 与客户端指纹，中继用预存的 `link.environmentPublicKey` 验签，确保隧道后方无人掉包。
2. **中继失陷兜底**：开启 `settings.requireConnectDeviceApproval` 后，`issueConnectCredential` 签出的未信任指纹凭据必须由持有 `access:write` 的现有设备人工批准，撤销设备密钥连带吊销全部会话。
3. **代际防误删与 Webhook 例外**：隧道分配变更递增 `generation` 号，延迟回收不会误删重启复用的新隧道；唯一经中继转发的流量是自动化 Webhook（`HookForwarder.ts` + 每链接独立 Durable Object `HookInboxObject.ts` 暂存离线请求）。另外 Tailscale（`packages/tailscale`）仅提供可达地址，SSH（`packages/ssh/src/tunnel.ts`）仅停止由自己拉起的 `managed` 远端服务，绝不误杀已存在的 `external` 服务。

下一章，我们切到客户端一侧，拆解 `packages/contracts` 的兼容编码器与 `packages/client-runtime` 的单重试监管状态机源码。
