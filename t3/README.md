# T3 Code 源码架构精解

这本书拆解 T3 Code 源码仓库的真实架构。它不是接口清单，也不是代码翻译，而是按子系统讲清三件事：每个模块是什么，它在运行时如何运转，以及维护者为什么把它设计成这样。

## 全书目录

| 章节 | 文件 | 主题 |
| --- | --- | --- |
| 第 1 章 | [01-architecture-and-boundaries.md](./01-architecture-and-boundaries.md) | 全局架构与边界划分：Environment 模型、四层所有权、配置归属与一次 Turn 的端到端预演 |
| 第 2 章 | [02-orchestration-and-event-sourcing.md](./02-orchestration-and-event-sourcing.md) | 事件溯源编排引擎：Orchestrator 纯决策、EventSink 单事务提交、Outbox 与 EffectWorker、有界日志 |
| 第 3 章 | [03-effect-services-and-server-runtime.md](./03-effect-services-and-server-runtime.md) | 服务端 Effect 架构、生命周期与更新：Effect.fn、Layer 依赖注入、薄传输层、崩溃恢复与事务式自更新 |
| 第 4 章 | [04-providers-and-acp.md](./04-providers-and-acp.md) | Provider 适配层与 ACP 协议：Driver/Instance/Adapter/Session 分层、能力声明、Codex/Claude/ACP 实现 |
| 第 5 章 | [05-checkpoints-git-and-settlement.md](./05-checkpoints-git-and-settlement.md) | Checkpoint、Git 隔离与线程结算：隐藏 Git Ref、completed 与 waiting 分离、对话与文件联动回滚 |
| 第 6 章 | [06-auth-remote-and-t3-connect.md](./06-auth-remote-and-t3-connect.md) | 认证授权、远程环境与 T3 Connect：配对与 DPoP、方法级权限守卫、Peer Links、中继代理与隧道 |
| 第 7 章 | [07-contracts-and-client-runtime.md](./07-contracts-and-client-runtime.md) | 强类型契约与跨端 Client Runtime：Effect Schema 兼容演进、单重试所有者、按需订阅与权限门控 |
| 第 8 章 | [08-multi-surface-clients.md](./08-multi-surface-clients.md) | 三端客户端实现：Web（React Compiler 与内存卫生）、Desktop（进程隔离）、Mobile（五层自适应布局） |
| 第 9 章 | [09-performance-testing-and-engineering.md](./09-performance-testing-and-engineering.md) | 性能工程、测试体系与静态治理：线协议预算、服务端压测、无 sleep 确定性测试、Scenarios 与 36 条 Oxlint 规则 |

## 阅读路线

- 想先建立全局心智模型：顺序阅读第 1、2、7 章。
- 想理解服务端如何把外部 CLI 封装成可靠后台服务：重点看第 2、3、4、5 章。
- 想研究远程连接、移动端控制本地开发机与安全边界：重点看第 6、7、8 章。
- 想参考大型 TypeScript Monorepo 的性能卡点与工程治理：直接看第 8、9 章。

## 阅读约定与证据标注

书中对“为什么这样设计”的解释区分三种来源：

1. 文档记录：直接来自仓库内 `docs/internals/*.md`、`SECURITY.md` 与 `AGENTS.md` 中维护者写下的原因。
2. 源码推断：从代码结构、类型约束或注释反推的取舍，文中会明确写出“从源码实现推断”。
3. 记录缺失：当前仓库工作区未包含早期历史讨论或未在文档交代的细节，文中会如实指出。

## 全书统一术语表

全书沿用原仓库 `docs/internals/00_glossary.md` 的命名，首次出现时给出中文释义，之后保持一致。

| 术语 | 含义 |
| --- | --- |
| Environment（环境） | 一个运行中的 T3 服务端实例，连同它所在的机器、凭据、工作区文件与 SQLite 状态库。 |
| Client（客户端） | 连接到某个 Environment 的 Web、Desktop 或 Mobile 界面。Desktop 内置了一个本地服务端，但渲染层仍按客户端边界通信。 |
| Project（项目） | 绑定到某台 Environment 本地目录的工作区记录。 |
| Worktree（工作树） | 线程使用的独立 Git 检出目录，避免与项目主工作区互相覆盖。 |
| Thread（线程） | 隶属于某个 Project 的持久化对话与工作历史，生命周期长于任何一次 Provider 进程。 |
| Turn / Run（轮次 / 运行） | 一次“用户输入到 Agent 执行结束”的周期。Provider 轮次结束与后续 Checkpoint、Diff 结算属于两个独立阶段。 |
| Command（命令） | 修改领域状态的请求。命令被接受只代表意图落盘，不代表外部副作用已完成。 |
| Event（事件） | 命令经纯逻辑决策后产生的持久化事实。 |
| Projection（投影 / 读模型） | 当前状态的持久化视图，与事件在同一数据库事务内同步提交。 |
| Command Receipt（命令回执） | 记录某次命令处理结果的持久化行，用于保证重试幂等。 |
| Outbox Effect（发件箱副作用） | 与事件同事务写入的异步副作用意图，例如启动 Provider 轮次或抓取 Checkpoint。 |
| Effect Worker（副作用执行器） | 事务提交后拉取并执行 Outbox 副作用的后台协程，执行结果通过新命令回流状态机。 |
| Provider / Driver / Instance / Adapter / Session | 依次指外部 Agent 类型、静态驱动工厂、带独立配置与密钥的实例、协议翻译适配器、以及运行中的进程会话。 |
| Runtime Mode（运行权限模式） | 线程的权限策略（如 `approval-required`、`auto-accept-edits`、`auto`、`full-access`）。 |
| Interaction Mode（交互模式） | Agent 处理任务的方式（如 `default` 与 `plan`），与权限策略正交。 |
| Checkpoint（检查点） | 存放在隐藏 Git Ref 中的工作区快照，用于展示 Diff 与安全回滚。 |
