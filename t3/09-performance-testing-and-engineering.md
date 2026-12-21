# 第 9 章：性能工程、测试体系与静态规则治理

很多开源项目刚起步时架构很漂亮，跑了一年之后就会慢慢变慢、变脆：WebSocket 快照越塞越大、测试里到处是 `sleep(500)` 导致 CI 随机红灯、新贡献者随手绕过权限边界或者在前端加了一个 `useEffect` 同步状态。

T3 Code 用四道自动化工程护栏把这些退化挡在合并之前：可量化的线协议预算与服务端压测、零 `sleep` 确定性测试与真实应用 Scenarios、面向大模型指令的 Evals，以及直接写进 AST 检查的 36 条自定义 Oxlint 规则。

## 9.1 性能回归防线：线协议预算与服务端基准

### 线协议与 SQL 语句数预算（`transferBudgetV2`）

维护者在 `docs/internals/16_performance-regressions.md` 里列出了最容易拖垮客户端的几类回归，并把它们锁进了集成测试 `apps/server/integration/transferBudgetV2.integration.test.ts`（通过 `vp run test:perf:v2-wire` 运行）：

- 测试启动真实的 V2 投影、本地 HTTP/WS 通道和客户端 Reducer，同时断言**传输字节数上限**和 **SQL 语句执行次数**（`SqlStatementCounter.integration.ts`），并在 CI 生成报告。
- **防漏测的类型陷阱**：测试里的客户端选项对象（`CLIENT_BOUNDED_OPT_INS`、`CLIENT_HISTORY_OPT_INS`、`CLIENT_SHELL_OPT_INS` 等）全部用 `satisfies Required<...>` 绑定到 `packages/contracts`。只要有人在契约里加了一个新的线协议开关却没写进预算测试，TypeScript 编译直接报错。

预算背后守着四条硬不变量：

1. **有界窗口**：冷打开线程、历史翻页和断线续传都在解码完整载荷前强制卡死行数和字节上限，剔除窗口外的旧 Run 与冗余消息表。
2. **快照不带原始工具正文**：命令行输出、动态工具大返回体和内联文件修改正文全部在传输边界剥离，点开 Diff 或导出记录时再按需拉取。
3. **实时命令输出彻底绕开事件溯源**：Adapter 把正在刷屏的命令 stdout 直接推给内存里的 `apps/server/src/orchestration-v2/CommandOutputHub.ts`，只有客户端把对应命令卡片展开时才订阅。文档点出了原因：如果把每秒几百行的编译日志塞进 `turn_item.updated` 事件流，一次 `npm build` 就会淹没事件库并拖垮同服所有线程。
4. **增量 Shell 同步**：初始列表只传活跃导航行，重连只发增量。

### 服务端真实压测（`scripts/server-metrics.ts`）

光靠合成单测测不出内存泄漏和事件循环抖动。`vp run report:server` 对着一台伪造的 Anthropic API + 伪造 GitHub 服务端，跑起**真实的 `claude` CLI**，度量服务端 CPU、唤醒次数、RSS/堆内存与残留对象（retainers）、事件循环延迟（p50/p99/max）、GC 耗时和首请求延迟：

- 支持四类工作负载：`scaling`（区分每线程增量成本与固定开销）、`working`（5/10/20 条 Worktree 线程并发改文件，若增加线程后每分钟 Turn 数不再上涨说明瓶颈在服务端）、`reconnect`（默认模拟单个用户的 3 台设备各持 10 条线程，`--stress` 测 20 客户端并发重连），以及 `--soak` 长时间浸泡抓堆斜率泄漏。
- 对比性能变化时要求在同一台机器上跑 `ab <checkoutA> <checkoutB>`，并用 `--no-agent-scope` 专门验证没有 Linux systemd 进程组支持时的跨平台轮询路径（macOS / Windows）。

### 客户端渲染与动画专项纪律

- Web 端除了用 `observeVisibleAnimation` 暂停不可见微光，还在 `apps/web/vite.config.ts` 配了独立的 Playwright `renders` 项目（`test/*.renders.tsx`，通过 `vp run report:renders` 统计每次交互触发的 React 提交次数）。
- Mobile 端踩过一个极深的 React Native 底层坑（`16_performance-regressions.md`）：因为 `apps/mobile/package.json` 为了 iOS 键盘避让开启了 Reanimated 的 `DISABLE_COMMIT_PAUSING_MECHANISM: true`，如果再在重内容旁边跑 Reanimated 的 `withRepeat` 循环动画，每一帧都会向 ShadowTree 提交，最终饿死 React 的 JS 提交导致屏幕冻住（开发模式直接触发 `ShadowTree.cpp: assertion failed`）。因此移动端明确规定，伴随重内容的循环动画必须用 React Native 原生 `Animated` 配合 `useNativeDriver: true`。

此外，产品分析埋点（`docs/internals/08_product-analytics.md`）完全由服务端掌控（`AnalyticsService.ts`），客户端零 PostHog SDK、关闭用户画像，设备身份用随机 `installId` 的 SHA-256 哈希（永不用 Provider 账号），载荷只允许封闭契约枚举与目录模型名（未知模型一律上报 `custom:<driver>`），且在开发与 CI 环境默认关闭。

## 9.2 测试哲学：零 sleep 确定性与真实应用证明

T3 Code 的测试体系（`docs/internals/15_testing.md`）围绕一条反直觉但极其高效的核心原则展开：**全局 `retry: 0`，绝不靠重试掩盖脆弱测试，绝不靠 `sleep` 等异步完成**。

```mermaid
flowchart LR
    Unit["1. 纯逻辑单测 (*.logic.test.ts / it.effect TestClock)"] --> Browser["2. Web 浏览器单测 (*.browser.test.tsx + await using)"]
    Browser --> Replay["3. 真实协议回放夹具 (真实 Orchestrator + Adapter + Projection)"]
    Replay --> Scenario["4. 真实应用 Scenarios (Replay dev + scenarios:prove)"]
```

### 每一层解决什么问题

1. **服务端确定性测试（`it.effect` + `TestClock`）**：因为服务端是事件溯源的，副作用在命令提交后异步执行。测试里必须调用 `OrchestrationEffectWorkerV2.drain` 排空队列，或等待特定的持久化事件、`Deferred`、`Queue` 里程碑，严禁写轮询循环、真实延时或比对 `Date.now()` / `performance.now()` 耗时差（除非真实子进程或网络夹具才用 `it.live`）。
2. **Web 浏览器测试（`apps/web/test/render.tsx`）**：只在真正需要真实浏览器布局、滚动、焦点、指针或 Worker 时才写 `*.browser.test.tsx`（普通组件逻辑拆到旁边的 `*.logic.test.ts`，毫秒级跑完）。浏览器测试强制采用 ES 显式资源管理语法 `await using screen = await render(<Comp />, { router: "/..." })`，用 `AsyncDisposable` 保证用例无论通过还是报错都自动卸载清理 DOM、还原假时钟与全局桩（同时内置无模块级可变状态约束，且用 `expect.element` / `vi.waitFor` 替代 `requestAnimationFrame` 和 `transitionend`）。
3. **真实应用端到端证明（`scripts/scenarios/*.e2e.ts`）**：启动完整的真实服务端、HTTP/WS 传输和真实浏览器（或 Simlock 池里的 iOS 模拟器），使用免费的 `Replay (dev)` 模拟 Provider，并通过真实 CLI/HTTP API（`t3.project`、`t3.thread`）造数，绝不直接插数据库行。最亮眼的是 `vp run scenarios:prove <file> --base main`：它会在 `base` 分支和当前 `head` 分支各跑一遍，**只有当用例在 `base` 上稳定失败、在 `head` 上稳定通过时才返回退出码 `0`**，并自动配对修复前后的截图作为 PR 证据。

### 面向大模型文案的评测体系（`evals/`）

T3 Code 自己也在大量调用或配合大模型（MCP 工具描述与 Schema、线程标题生成、PR 内容、语音转写整理、测试信号、工作流编写）。修改这些给模型看的提示词或工具描述时，单元测试看不出模型是不是变笨了。

`evals/` 目录维护了 6 套模型评测套件（`evals/README.md`）：

- 直接从源码导入真实提示词和工具 Schema，绝不复制粘贴，避免评测与生产脱节。
- 对每个用例跑多样本采样（失败率达到 50% 判失败），并与同模型的 `--baseline` 对比，同时内置对照组（Control Cases）防止为了修一个坏例导致过度纠偏。

## 9.3 把架构规则写进编译器：36 条自定义 Oxlint 规则

光靠 `AGENTS.md` 和内部文档提醒开发者“不要绕过权限检查”“不要乱写 `useEffect`”，在多人和大量 AI Agent 并发协作的仓库里很快就会失效。

T3 Code 把架构纪律直接编译成了 `oxlint-plugin-t3code/index.ts` 中的 36 条自定义 AST 规则（叠加 `@shadcn/lint`、`no-restricted-imports`、`knip` 死代码检测，以及 `reportUnusedDisableDirectives: "error"` 和强制 `-- reason` 豁免理由），按关注点分成五大防线：

| 防线 | 代表规则 | 守住的架构不变量 |
| --- | --- | --- |
| 服务端与安全边界 | `no-rpc-permission-bypass`、`no-raw-mcp-registration`、`no-layout-command-approval-writes`、`no-global-process-runtime`、`prefer-effect-fn`、`prefer-catch-tags`、`no-inline-schema-compile` | 封死权限绕过、强制 MCP 工具声明访问等级、禁止 MCP 写布局命令审批、保持 Effect 追踪与错误处理一致。 |
| Web 与 React Compiler | `no-manual-memo`、`no-hookless-use-function`、`no-unreasoned-state-sync`、`no-raw-resize-observer`、`shadcn/no-restyle` | 确保全量编译优化无跳过，把 `useEffect` 限制在同步外部系统（且必须写明理由），禁止调用点篡改 UI 原语样式。 |
| Mobile 与 Hermes 兼容 | `no-hermes-unsupported-apis`、`no-ambiguous-detail-navigation`、`require-registered-list-scroll`、`no-mobile-uniwind-theme-escape-hatches` | 防止共享包引入 Hermes 不支持的 API，封杀歧义导航 `navigate`，强制滚动视图按 bounds origin 注册。 |
| 确定性测试纪律 | `require-disposable-render`、`no-frame-waits-in-browser-tests`、`no-polling-loop-in-tests`、`no-real-time-wait-in-tests`、`no-wall-clock-in-tests`、`no-test-timeout-or-unreasoned-skip`、`no-manual-effect-runtime-in-tests` | 从语法层面根绝脆弱测试与资源泄漏。 |
| 文案、国际化与代码卫生 | `no-untranslated-copy`、`no-em-dash-copy`、`no-low-value-comments`、`require-suppression-reason` | 保证用户可见文案不漏翻、注释只解释代码本身说不清的约束或外部怪癖、禁止无理由关闭检查。 |

回看全书九章，T3 Code 的工程风格前后高度一致：复杂性全部收拢到适配器与运行时边界，编排层保持纯函数与单事务原子性，UI 保持薄与克制，而每一条来之不易的架构约定，最终都通过类型约束、预算测试、真实场景证明或自定义 AST 规则固化下来，不靠人的记忆力维持。
