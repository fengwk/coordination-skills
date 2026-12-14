# Coordination Skills

[English](README.md) · [工作目录](#工作目录) · [协作流程](#协作流程) · [开发中怎么接着说](#开发中怎么接着说)

让多个子 Agent 并行开发，由主 Agent 逐项审查代码、分层合并、验证最终结果。你只需说明**要做什么、从哪里开始、怎样算完成、允许更新哪些分支**。

![你确定目标和授权，主 Agent 负责拆分与验收，子 Agent 在同一个根目录下独立开发。](docs/diagrams/architecture.zh-CN.svg)

## 安装

在准备启动 Agent 的目录运行，按提示选择宿主和两个技能：

```sh
npx skills add fengwk/coordination-skills
```

- [coding-coordination](skills/coding-coordination/SKILL.md) 指导主 Agent 梳理依赖、派发、[审查代码](skills/coding-coordination/references/review-checklist.md)和联调。
- [git-workspace](skills/git-workspace/SKILL.md) 批量准备工作树、收集审查证据、预检本地合入。CLI 需要 POSIX shell、[uv](https://docs.astral.sh/uv/) 和 Git 2.36+。uv 提供 Python，在自己的缓存环境中运行这个只用标准库的脚本，不改动项目和系统环境。见 [JSON 契约](skills/git-workspace/references/json-contract.md) 与 [维护说明](skills/git-workspace/scripts/README.md)。

默认只安装到当前项目。跨项目使用可加 `-g`。替换同名技能前先核对来源。不支持 [skills CLI](https://github.com/vercel-labs/skills) 的宿主可直接加载对应的 `SKILL.md`，并保留配套文件。

## 工作目录

**工作目录决定文件放在哪，仓库决定分支建在哪。** 在项目仓库里启动时，主工作树就是根目录（Root），该仓库自动可用。也可以在仓库外选一个普通目录作为根，不需要 `git init`。

从独立目录启动，或要加入其他仓库时，告诉 Agent 可信的本地主工作树路径。它可以在根目录登记多个仓库，已有工作区不用移动。`ws` 代表技能自带的 `git-workspace-cli`，以下示例将仓库命名为 `api` 和 `web`：

```sh
ws init --repo /src/api --repo web=/src/storefront
ws list
```

仓库名默认取目录名，重名时用 `NAME=PATH` 指定。使用前核对路径，不能用远程地址、符号链接或关联工作树。额外的仓库映射保存在 `.workspace/config.json`。

每个工作区直接放在 `.workspace/<name>/` 下，使用 `worktree/<name>` 分支。名称在根内唯一，分支名在所属仓库内也必须可用。创建时有歧义才需要 `--repo`；已有工作区可以按名称定位。每个工作区同时只交给一人写入，用 `NOTES.md` 交接，在 `worktree/` 里改代码、运行测试。归档放在 `.workspace/.archives/<stamp>-<name>/`，保留记录，不备份代码。无需隔离的小改动可以原地处理。

方案已定时，直接说：**「用 coding-coordination 按方案开发，先交我审查。」** 新会话可参考下面的说明：

```text
用 coding-coordination 在当前目录开发订单日期筛选。
后端 api：/src/api，从 dev 开始。前端 web：/src/storefront，从 main 开始。
包含首尾两天；筛选条件相同时，页面与 CSV 返回的订单编号集合一致。
只在工作区分支本地提交和合并。先交我审查，不更新 dev 或 main，不推送。
```

整体设计和协调记录可放在父工作区的 `NOTES.md` 或旁边任意文档。跨仓联测可复用根目录下现有的设计文档，记录候选提交和测试结果，无需另建任务说明文件。

## 协作流程

**依赖图（DAG）决定何时开工，集成树决定往哪里合并。** 查询 A 和页面 B 可以同时开始。导出 C 需要通过审查的查询改动，不依赖页面；A 一合入，即使 B 要返工，C 也能开始。

![查询 A 合入 order-results 后即可开发导出 C，不必等待页面 B。最后联测两个仓库的候选提交。](docs/diagrams/workflow.zh-CN.svg)

这个例子中，API 的工作区分三层。右栏所有目录都直接放在 `.workspace/` 下，不按仓库或上游分层。每个目录都有自己的 `NOTES.md` 和 `worktree/`。

| 集成关系（`ws list` 简图） | 实际目录 |
| --- | --- |
| <pre>api · dev<br>└── order-dates<br>    └── order-results<br>        ├── order-query (A)<br>        └── order-export (C)<br>web · main<br>└── order-ui (B)</pre> | <pre>.workspace/<br>├── order-dates/<br>├── order-results/<br>├── order-query/<br>├── order-export/<br>└── order-ui/</pre> |

`ws list` 按仓库分组，沿 Git upstream 展开。创建子工作区时，`--base-ref` 用父工作区的实际分支，例如创建 `order-query` 时用 `worktree/order-results`。任何工作区都可继续拆分。只有需要单独做联合验收时才加中间层：这里先在 `order-results` 验收查询与 CSV 的一致性，再在 `order-dates` 验收完整的 API 契约。

切片通过审查再合入，每组通过验证再向上一层合并。跨仓没有共用的 Git 分支：记录 `order-dates` 和 `order-ui` 的确切提交，再一起联测。目标分支或候选变化后，重验受影响的行为。

## 开发中怎么接着说

不用重发整段启动提示。只说发生了什么变化，以及这次允许做什么。

- **看进度：**「哪些切片在做、已交付、已通过审查或被阻塞？列出提交和验证证据。只汇报，不改变计划。」
- **补验收条件：**「再覆盖跨月日期范围。复用相关执行者的上下文，只调整受影响的实现和测试，其他工作继续。」
- **换会话续接：**「读取设计文档和相关 `NOTES.md`，核对工作树、提交和仍在运行的任务。按需恢复缺失的仓库绑定，先核对可信本地路径。从未通过的验收项继续，不重复派发。」
- **批准本地合入：**「核对候选和目标，若有变化先复验。将已验收的 `order-dates` 合入本地 `dev`、`order-ui` 合入本地 `main`。只归档和释放由本次协作管理、已合入且不再使用的工作区。不推送。」

预览每次本地快进，核实候选和目标的确切提交。仅在获授权后执行。确认释放前先审查计划；未合入的代码若无其他备份，保留恢复分支。跨仓更新不是原子操作。若只成功推进了部分仓库，应报告各目标的实际状态，保留未完成的候选以便恢复，不自动回滚或强推。

## 宿主与可选快捷命令

技能使用宿主已有的子 Agent 能力，不要求特定角色名或 Pi 扩展。能逐项返回结果时就逐项推进，否则使用宿主的批处理或串行执行。文件系统不共享时，交回可取回的补丁和测试证据。无法隔离写入时，只并行只读工作。更换工作目录不保证自动加载各仓库的指令与权限策略。

**Pi 用户可选：** 将 [start-coding.md](examples/pi/prompts/start-coding.md) 放入 `~/.pi/agent/prompts/` 或受信任项目的 `.pi/prompts/`。在活动会话运行 `/reload`。此模板独立于技能安装，`$@` 会展开为命令后的参数。

```text
/start-coding 从 dev 开始修复日期边界，覆盖同一天的查询，先交我审查。
```
