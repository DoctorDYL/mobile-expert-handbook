# 第 8 章：三端客户端实现：Web、Desktop 与 Mobile

T3 Code 有三个面向用户的客户端表面：Web（既支持 `t3` 本地托管，也支持静态托管站 `app.t3.codes`）、Desktop（Electron 桌面端）和 Mobile（iOS / Android React Native 应用）。

因为连接、鉴权和领域状态已经沉进第 7 章的 `packages/client-runtime`，这三端代码各自聚焦于完全不同的工程难题：Web 在对抗 React 重渲染与 V8 闭包内存泄漏，Desktop 在对抗原生模块崩溃与不受信任网页预览的隔离，Mobile 在对抗从手机小屏、折叠屏到 iPadOS 26 原生分栏的五层自适应布局。

## 8.1 Web 端（`apps/web`）：React Compiler、内存卫生与流式虚拟化

### 启动链路与状态边界

`apps/web/src/main.tsx` 先启动键盘布局追踪和 `startAppServices()`（国际化、外观 CSS 变量、动态窗口标题、全局快捷键、通知协调），仅在配置了 Clerk 时动态加载云认证外壳，等路由与本地语言包准备完毕后再挂载 `AppRoot.tsx`。

`AppRoot.tsx` 把 `<ElectronBrowserHost />` 与 `<QuitHoldOverlay />` 刻意放在 TanStack Router **外层**，这样桌面端内嵌的 `<webview>` 预览标签页不会在切换路由时被卸载重建。在 `/guest` 访客页上，`apps/web/src/connection/runtime.ts` 刻意用 `Effect.die` 阻断 `connectionAtomRuntime`，防止浏览器利用同域残留 Cookie 替访客页偷偷连上已认证的 WebSocket。状态上，服务端领域数据放 `@effect/atom-react`（含 `runningThreadKeepAliveAtom` 保活运行中线程流），纯本机界面偏好放 Zustand（`uiStateStore.ts`、`composerDraftStore.ts`、`rightPanelStore.ts`）。

### V8 共享闭包内存泄漏与 `useStableCallback` 源码

`apps/web/src` 对 React Compiler 的要求是**零跳过（zero bailout）**：Lint 开启 React Compiler 规则并用 `t3code/no-manual-memo` 禁止手写 `useMemo`/`useCallback`，`apps/web/src/reactCompilerCoverage.test.ts` 还直接用 `oxc-transform-react` 扫描全量源码拦截 Lint 漏检的 `try/finally` 等跳过。

但在 `ChatView` 和 `ChatComposer` 这类长生命周期大组件里，即便开了 React Compiler，仍藏着 V8 引擎级内存泄漏（`docs/internals/10_web-ui.md`）：

```mermaid
flowchart TD
    R1["第 1 次渲染 (含旧 serverConfig + 旧 threadData)"] --> C1["V8 共享闭包 Context #1"]
    C1 --> H1["缓存的 handlerA (未变，继续持有 Context #1)"]
    R2["第 2 次渲染 (新 threadData)"] --> C2["V8 共享闭包 Context #2 (引用了 Context #1)"]
    C2 --> H2["缓存的 handlerB (持有 Context #2 -> 链式锁死旧渲染数据)"]
```

V8 会把同一次渲染中创建的所有闭包放进同一个共享作用域 Context。多个记忆化回调在不同轮次更新时，老回调死拽着老 Context 及其引用的旧线程快照，只要页面不卸载就永不释放。解法是在大组件内把处理器写成普通函数，只在**离开组件边界**的地方套上 `apps/web/src/hooks/useStableCallback.ts:1-20`：

```ts
// apps/web/src/hooks/useStableCallback.ts:1-20 (完整源码)
import { useInsertionEffect, useRef, useState } from "react";

/** Call only from handlers and effects; render sees the previous commit's fn. */
export function useStableCallback<Args extends ReadonlyArray<unknown>, Result>(
  fn: (...args: Args) => Result,
): (...args: Args) => Result {
  const latest = useRef(fn);
  // Insertion effects run before every layout effect in the commit, so a
  // child's layout effect already calls this render's fn.
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- updates the ref during commit, before any layout effect can call the stable callback
  useInsertionEffect(() => {
    latest.current = fn;
  });
  const [stable] = useState(
    () =>
      (...args: Args) =>
        latest.current(...args),
  );
  return stable;
}
```

看这 20 行里的两个关键点：

1. 用 `useInsertionEffect` 而不是 `useEffect` 更新 `latest.current`：Insertion Effect 在每次提交阶段早于所有子组件的 `useLayoutEffect` 运行，确保子组件布局副作用立刻拿到本次渲染的最新函数，且附带规范的 `oxlint-disable-next-line t3code/no-unreasoned-state-sync -- <原因>` 注释。
2. 用 `useState` 惰性初始化返回的 `stable` 函数永远只捕获 `latest` 这一个 ref，彻底斩断旧渲染闭包链。

### 流式增量行修补（`useTimelineRows.ts`）与组件纪律

聊天记录由 `MessagesTimeline.tsx` 交给 `LegendList` 虚拟化。为了避免每吐一个 Token 就把几百行聊天记录重新派生一遍，`apps/web/src/components/chat/useTimelineRows.ts:43-85` 与第 7 章的嵌套 `WeakMap` 替换下标配合实现增量修补：

```ts
// apps/web/src/components/chat/useTimelineRows.ts:43-85
export function useIncrementalTimelineRows(
  identity: string,
  input: MessagesTimelineRowsInput,
): MessagesTimelineRow[] {
  // Keyed on the locale: without a GTProvider, useMessages() returns a new function every render.
  const locale = useLocale();
  const resolve = useMessages();
  const [state, setState] = useState(() => ({
    identity,
    input,
    locale,
    projection: deriveMessagesTimelineRowsWithState(input, null, resolve),
  }));
  const reusable = state.identity === identity && state.locale === locale;
  if (reusable && sameRowsInput(state.input, input)) {
    return state.projection.rows;
  }
  const projection = deriveMessagesTimelineRowsWithState(
    input,
    reusable ? state.projection : null,
    resolve,
  );
  setState({ identity, input, locale, projection });
  return projection.rows;
}

export function useStableRows(
  rows: MessagesTimelineRow[],
  identity: string,
): MessagesTimelineRow[] {
  const [state, setState] = useState<{
    readonly identity: string;
    readonly source: MessagesTimelineRow[] | null;
    readonly stable: StableMessagesTimelineRowsState;
  }>({ identity, source: null, stable: { byId: new Map(), result: [] } });
  if (state.identity === identity && state.source === rows) return state.stable.result;
  const stable = computeStableMessagesTimelineRows(
    rows,
    state.identity === identity ? state.stable : { byId: new Map(), result: [] },
  );
  setState({ identity, source: rows, stable });
  return stable.result;
}
```

- 在渲染阶段直接按 `reusable`（同一线程 `identity` 且同一语言 `locale`）把上一次的 `state.projection` 传给 `deriveMessagesTimelineRowsWithState`，内部查 `getProjectionArrayReplacementIndex` 只重算变动的单条消息行，其余行复用旧对象；
- 紧接着 `useStableRows` 按行 ID 比对保住未变行的引用稳定性，避免虚拟列表项无谓重渲染。
- 其他 UI 纪律：`components/ui` 包装 `@base-ui/react` + Tailwind v4（`@shadcn/lint` 禁止调用点 `className` 魔改外观）；折叠工具日志走 `useDeferredWorkLoading` 按需加载；微光动画挂 `observeVisibleAnimation` 在不可见或后台标签页自动暂停；尺寸监听走多路复用 `observeResize`；多语言走纯离线 `gt-react` 哈希字典，由 `t3code/no-untranslated-copy` 兜底。

## 8.2 Desktop 端（`apps/desktop`）：IPC 信任守卫与进程隔离

Electron 主进程在 `apps/desktop/src/main.ts` 中全部写成可组合的 Effect `Layer`，渲染层直接复用 `apps/web` 的构建产物并通过沙盒化 `preload.ts` 暴露 `window.desktopBridge`。

### 拦截不可信 `<webview>` 的 `DesktopIpc` 源码

因为 Electron 的 `ipcMain` 是所有 `webContents` 共享的，一旦预览标签页加载了恶意网页，就可能试图调用主进程 IPC。看 `apps/desktop/src/ipc/DesktopIpc.ts:98-138` 如何在唯一注册入口把门焊死：

```ts
// apps/desktop/src/ipc/DesktopIpc.ts:98-138
// ipcMain is shared by every webContents, including preview guests that load arbitrary pages.
export const make = (
  ipcMain: DesktopIpcMain,
  isTrustedSender: DesktopIpcSenderGuard,
): DesktopIpc["Service"] =>
  DesktopIpc.of({
    handle: Effect.fn("desktop.ipc.registerInvoke")(function* <E, R>({
      channel,
      handler,
    }: DesktopIpcMethod<E, R>) {
      yield* Effect.annotateCurrentSpan({ channel });
      const context = yield* Effect.context<R>();
      const runPromise = Effect.runPromiseWith(context);

      yield* Effect.acquireRelease(
        Effect.try({
          try: () => {
            ipcMain.removeHandler(channel);
            ipcMain.handle(channel, (event, raw) =>
              runPromise(
                Effect.gen(function* () {
                  yield* Effect.annotateCurrentSpan({ channel });
                  if (!(yield* isTrustedSender(event))) {
                    return yield* new DesktopIpcUntrustedSenderError({ channel });
                  }
                  return yield* handler(raw, event);
                }).pipe(Effect.annotateLogs({ channel }), Effect.withSpan("desktop.ipc.invoke")),
              ),
            );
          },
          catch: (cause) =>
            new DesktopIpcRegistrationError({ handlerKind: "invoke", channel, cause }),
        }),
        () =>
          Effect.try({
            try: () => ipcMain.removeHandler(channel),
            catch: (cause) =>
              new DesktopIpcUnregistrationError({ handlerKind: "invoke", channel, cause }),
          }).pipe(Effect.orDie),
      );
    }),
```

每一条 `handle` 和 `handleSync` 通道都必须先过 `isTrustedSender(event)`（校验 `main.webContents.id === event.sender.id && main.webContents.mainFrame === event.senderFrame`），并用 `Effect.acquireRelease` 保证窗口或服务作用域关闭时自动反注册通道，不留僵尸监听。

### 原生模块零主进程导入与进程隔离

`docs/internals/01_architecture.md` 严禁在 Electron 主进程启动路径上顶层导入任何原生模块，所有高危本地能力全数拆进独立进程或 Worker 线程：

```mermaid
flowchart TD
    Main["Electron 主进程 (纯 JS + Effect Layer，不直接加载原生模块)"]
    Main -->|ELECTRON_RUN_AS_NODE=1 + fd3/stdin 传密钥| Server["内置 apps/server (DesktopBackendPool，含 WSL 回退)"]
    Main -->|NodeChildProcess.fork + SIGKILL 截止线| Recovery["DesktopBackendRecoveryWorker (清理残留孤儿服务)"]
    Main -->|独立 Node 子进程| Snap["RegionSnapShotWorker / SnapShotAccessibilityWorker (@crowecawcaw/xa11y)"]
    Main -->|独立子进程 / worker_threads| Win["GlobalShiftShortcutWorker (Windows ffi-rs) / WindowsForegroundFocusWorker"]
    Main -->|子进程调用独立编译二进制| Native["native/: Rust 资源监控 / Swift 端侧语音 / Linux 浏览器密钥"]
```

`DesktopBackendPool` 拉起内置 `apps/server` 时，通过 `fd3` 或 `stdin` 传递引导密钥（不进 `argv`/`env`），启动后做密码学就绪挑战（`DESKTOP_READINESS_PROOF_PATH`）核验身份并实时流式展示 SQLite 迁移进度；自动更新（`DesktopUpdates.ts` + 纯状态机 `updateMachine.ts`）安装前关闭 SSH 隧道并写 `DESKTOP_UPDATE_IN_PROGRESS_MARKER_FILE` 完成平稳交接。

## 8.3 Mobile 端（`apps/mobile`）：五层自适应布局与导航源码

手机端同时跑在竖屏手机、折叠屏（如 Surface Duo 铰链）、iPad 分屏和可自由缩放的 iPadOS 26 窗口上。`docs/internals/11_mobile-layout.md` 规定了五层职责切分，业务屏绝不判断平台或屏宽（`.ios`/`.android` 分叉只允许出现在第 1、2、4 层）：

1. **Router（`Stack.tsx`）**：唯一根原生栈就是全部布局状态，旋屏或展开折叠屏只是把同一个导航栈重新投影。
2. **Workspace Shell（`AdaptiveWorkspaceLayout.tsx`、`lib/layout.ts`）**：按窗口尺寸与原生铰链指标算 `compact` / `medium` / `expanded`。
3. **Feature Screens**：按语义角色声明 `AppBar`、主体内容与在 `focus`/`blur` 注册的 `<Inspector>`。
4. **Design System（`components/ui/`）**：通过 `PaneContext` 和 `useBarInset` 渲染对应栏位控件。
5. **Native**：iOS 26 用原生 `UISplitViewController`，Android 和 iPadOS 18 到 25 用 JS 分栏；高亮、Diff、终端、图片浏览器下沉为本地 Expo/Nitro 模块。

两张白板示意直观对比同一套五层架构在不同宽度下的空间投影：

![窄屏手机模式（Compact < 600pt）：五层架构投影为单栏入栈与底部 Sheet 检查器](./assets/mobile-layout-compact.jpg)

![宽屏平板模式（Expanded >= 720pt）：完全相同的五层架构投影为三栏并排，每栏各自拥有独立 AppBar](./assets/mobile-layout-expanded.jpg)

### 宽度分级与折叠屏铰链对齐源码（`apps/mobile/src/lib/layout.ts`）

直接看 `apps/mobile/src/lib/layout.ts:101-155` 的 `deriveLayout` 如何把 iOS Size Class、折叠屏铰链和 Android 平板统一收口：

```ts
// apps/mobile/src/lib/layout.ts:101-153
export function deriveLayout(input: {
  readonly width: number;
  readonly height: number;
  readonly nativeMetrics?: NativeLayoutMetrics | null;
  readonly nativeWorkspace?: boolean;
}): Layout {
  const { width, height } = input;
  const metrics = input.nativeMetrics;
  const usableWidth = width - (metrics?.safeArea.left ?? 0) - (metrics?.safeArea.right ?? 0);
  const hasDuoGeometry =
    metrics &&
    (metrics.hasHinge === true ||
      metrics.verticalBarEdge !== "none" ||
      metrics.reservedRegions.some((region) => region.kind === "division"));
  const variant: LayoutVariant =
    metrics && (input.nativeWorkspace || hasDuoGeometry)
      ? metrics.horizontalSizeClass === "regular" &&
        usableWidth >= SPLIT_SIDEBAR_MIN_WIDTH + 320 &&
        (input.nativeWorkspace || height >= 400)
        ? // The native split floats its sidebar over an unfolded portrait Duo.
          input.nativeWorkspace === true && metrics.hasHinge === true && width < height
          ? "medium"
          : "expanded"
        : "compact"
      : height < SPLIT_LAYOUT_MIN_HEIGHT || width < MEDIUM_LAYOUT_MIN_WIDTH
        ? "compact"
        : width >= EXPANDED_LAYOUT_MIN_WIDTH
          ? "expanded"
          : // Only the Android shell floats a sidebar over a page; iOS keeps its phone stack.
            metrics
            ? "compact"
            : "medium";
  if (variant === "compact") {
    return { variant, usesSplitView: false, listPaneWidth: null, shellPadding: 0 };
  }
  const division = metrics?.reservedRegions.find(
    (region) =>
      region.kind === "division" &&
      region.height >= height / 2 &&
      region.x - metrics.safeArea.left >= SPLIT_SIDEBAR_MIN_WIDTH &&
      width - region.x - region.width - metrics.safeArea.right >= 320,
  );
  // 若存在合法铰链分隔区 division，列表栏宽度自动对齐到铰链边缘
}
```

这里每一条三目分支都是真实硬件踩出来的规则：展开但竖屏拿着的双屏/折叠屏（`hasHinge === true && width < height`）落进 `"medium"` 浮动侧边栏；存在居中物理铰链（`region.kind === "division"` 且左右两侧都满足最小栏宽）时自动把侧边栏边线对齐到铰链，不把文字劈在折痕上。

### 原地选中 vs 下钻与 UIKit 竞态防护（`workspace-detail-selection.ts`）

移动端用自定义 Lint `t3code/no-ambiguous-detail-navigation` 封杀对 `Thread`/`PullRequest` 调用 `navigation.navigate`，强制区分为原地选中 `selectWorkspaceDetail` 与压栈下钻 `StackActions.push`。看 `apps/mobile/src/features/layout/workspace/workspace-detail-selection.ts:58-105`：

```ts
// apps/mobile/src/features/layout/workspace/workspace-detail-selection.ts:58-105
// UIKit pops a card by native Back before the router hears of it, so a row tapped meanwhile
// must not reuse the card on its way out.
let nativelyPoppingRoute: string | null = null;

function workspaceDetailState<
  State extends { readonly index: number; readonly routes: readonly RouteLike[] },
>(state: State, detail: WorkspaceDetail, sheet?: WorkspaceDetailSheet, popping?: string | null) {
  const { workspace } = workspaceRoutesOf(state.routes.slice(0, state.index + 1));
  const leaving = workspace.findIndex((route) => route.key !== undefined && route.key === popping);
  const live = leaving < 0 ? workspace : workspace.slice(0, leaving);
  const home = live.find((route) => route.name === "Home") ?? { name: "Home" };
  const page = live.find((route) => route.name !== "Home" && route.name !== "Settings");
  const reused =
    live.findLast((route) => showsDetail(route, detail)) ??
    (page?.name === detail.name ? page : undefined);
  const routes = [
    home,
    reused ? { ...reused, params: detail.params } : { name: detail.name, params: detail.params },
    ...(sheet ? [sheet] : []),
  ];
  return { ...state, index: routes.length - 1, routes };
}
```

这段逻辑解决了两个典型难题：一是当用户在分栏里切换线程时，`reused` 保留原有 `route.key` 只替换 `params`，让右栏原地刷新而不触发整屏 pop/push 闪烁；二是用 `nativelyPoppingRoute` 标记正在被 UIKit 原生右滑手势弹出的卡片，防止用户手速极快点击另一行时复用了一张正在退场的旧页面导致白屏。

### 热重载不断流：`hot-swappable-atom-runtime.ts`

开发 React Native 时，如果 Metro Fast Refresh 每次保存都重建 `Atom.runtime`，已挂载组件上的所有 WebSocket 订阅都会全部断掉。`apps/mobile/src/lib/hot-swappable-atom-runtime.ts:36-59` 用了一个巧妙的间接层：

```ts
// apps/mobile/src/lib/hot-swappable-atom-runtime.ts:36-59
const runtimes = hotAtomRuntimes(); // 挂在 globalThis[Symbol.for("t3.mobile.hot-atom-runtimes")]
const existing = runtimes.get(options.id);
let entry: HotAtomRuntimeEntry;

if (existing === undefined) {
  const layerAtom = Atom.make(options.layer);
  entry = {
    layerAtom: layerAtom as HotAtomRuntimeEntry["layerAtom"],
    runtime: Atom.runtime((get) => get(layerAtom)) as HotAtomRuntimeEntry["runtime"],
  };
  runtimes.set(options.id, entry);
} else {
  entry = existing;
  options.registry.set(entry.layerAtom, options.layer as /* ... */);
}
```

把 Effect `Layer` 装进一个挂在 `globalThis` 上的可变 `layerAtom`，`Atom.runtime((get) => get(layerAtom))` 保持对象身份跨 HMR 不变，热重载只需 `registry.set(entry.layerAtom, newLayer)` 原地替换服务实现，页面订阅丝滑不断流。

此外，移动端还在 `apps/mobile/src/connection/runtime.ts` 默认开启 `providerCatalogDigests` 与 `providerStatusDeltas` 压缩无线流量，强制用 `NativeScrollViewMarker`（按 bounds origin 偏移防布局重算跳滚）和 `LegendList`（禁 `FlatList`），并用 `reactCompilerCoverage.test.ts` 检查编译后的 AST 确认核心派生函数始终被编译器缓存。

三端客户端的源码深潜到此完成。最后一章，我们看 T3 Code 如何把“性能不妥协”和“架构不腐化”写进线协议预算、压测脚本、零 `sleep` 测试和 36 条自定义 Oxlint 规则。
