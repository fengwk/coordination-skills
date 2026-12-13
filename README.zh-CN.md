# Coordination Skills

[English](README.md) · [仓库模式](#仓库模式) · [需求目录模式](#需求目录模式) · [协作流程](#协作流程) · [开发中怎么接着说](#开发中怎么接着说)

让多个子 Agent 并行开发，由主 Agent 逐项审查代码、分层合并、验证最终结果。你只需说明**要做什么、从哪里开始、怎样算完成、允许合到哪里**。

![你确定目标和授权，主 Agent 负责拆分与验收，子 Agent 在独立工作区实现和测试。两种目录布局共用 Git 工具。](docs/diagrams/architecture.zh-CN.svg)

## 安装

在准备启动 Agent 的目录运行，按提示选择宿主和两个技能：

```sh
npx skills add fengwk/coordination-skills
```

- [coding-coordination](skills/coding-coordination/SKILL.md) 指导主 Agent 拆分依赖、派发、[审查代码](skills/coding-coordination/references/review-checklist.md)和联调。
- [git-workspace](skills/git-workspace/SKILL.md) 批量准备工作树、收集审查证据、预检本地合入。CLI 需要 POSIX shell、[uv](https://docs.astral.sh/uv/) 和 Git 2.36+。uv 负责提供 Python，并在自己的缓存环境中运行这个只用标准库的脚本，不改动项目和系统环境。见 [CLI 用法与 JSON 输出](skills/git-workspace/scripts/README.md)。

默认只安装到当前项目。经常切换需求目录时，可加 `-g` 全局安装。已有同名技能时先核对来源，安装可能覆盖它。其他宿主可直接加载对应的 `SKILL.md`，并保留配套文件。

## 选择启动目录

| 从哪里开始 | 适合什么工作 | 去哪里看进度 |
| --- | --- | --- |
| [现有 Git 仓库](#仓库模式) | 项目内的修复、功能或重构 | 集成工作区的 `NOTES.md` |
| [独立的非 Git 目录](#需求目录模式) | 想把一个需求的文档、分支和归档集中管理，涉及一个或多个仓库 | 需求根的 `TASK.md` |

方案已经讨论清楚时，直接说：**「用 coding-coordination 按刚才的方案开始开发，先交我审查。」** 技能会主动拆分可并行的工作，同仓也可以同时安排多名开发或前端 Agent。共享文件由一人负责，谁先交付就先审谁，有就绪任务就补派。无需每次重述协作规则。

新会话可直接套用以下示例。两段都允许在任务分支本地提交和内部合并，不授权更新目标分支。

### 仓库模式

在项目仓库里启动 Agent。小改动可以直接处理；需要并行写入时，每个切片使用独立的 `.workspace/<名称>/`，不必另建需求目录。

```text
使用 coding-coordination，在当前仓库从 dev 开始开发订单查询和 CSV 导出的日期筛选。
首尾两天都要包含，查询和导出结果必须一致。
仅在任务分支本地提交和合并，先交我审查，不更新 dev、不推送。
```

### 需求目录模式

在仓库外建一个普通目录，例如 `~/workspace/订单筛选/`，从这里启动 Agent。**不需要 `git init`。** 提供各仓库已有的本地主工作树路径，不要填远程 URL 或其他关联工作树。

```text
使用 coding-coordination，把当前非 Git 目录作为订单筛选的需求根。
后端 api：/src/orders-api，基线 dev；前端 web：/src/orders-web，基线 main。
验收：日期范围包含首尾两天；相同条件下，页面与 CSV 的订单编号集合一致。
仅在任务分支本地提交和合并。联调后交我审查，不更新 dev 或 main、不推送。
```

主 Agent 维护 `TASK.md`；CLI 管理仓库映射、工作树和归档。你不需要手工搭建下面的结构：

```text
订单筛选/
├── TASK.md                         # 需求总览和验收记录
├── .git-workspace.json             # 本机仓库映射
├── work/
│   ├── api/
│   │   ├── int/                    # 后端集成候选
│   │   ├── query/                  # 查询切片
│   │   └── export/
│   │       ├── NOTES.md            # 切片任务、进展和验证证据
│   │       └── worktree/           # 在这里改代码、执行测试
│   └── web/ui/                     # 前端只有一条线，可直接交付候选
└── archives/                       # 按仓库归档的记录，不是代码备份
```

## 协作流程

**依赖图（DAG）决定何时开工，分支树决定往哪里合并。** 例子里，导出 C 依赖查询 A，不依赖页面 B。即使 B 要返工，A 通过审查并合入后，C 就能开始。

![查询 A 和页面 B 并行；查询先合入后端集成分支，解锁导出 C。页面修复后复审，最后核对两个候选提交的订单结果。](docs/diagrams/workflow.zh-CN.svg)

`api/int`、`web/ui` 是工作区简称。主 Agent 将通过审查的切片合入所属任务线，验证后再向上一层合并。跨仓不合成一个 Git 分支，而是记录并联测一组确定的提交。目标分支或候选变化后，必须复核并重跑受影响的验证。

## 开发中怎么接着说

不用重发整段启动提示。只说发生了什么变化，以及这次允许做什么。

- **看进度：**「哪些切片在做、已交付、已通过审查或被阻塞？列出提交和验证证据。只汇报，不改变计划。」
- **补验收条件：**「再覆盖跨月日期范围。复用相关执行者的上下文，只调整受影响的实现和测试，其他工作继续。」
- **换会话续接：**「读取 TASK.md 或集成工作区的 NOTES.md，核对工作树、提交和仍在运行的任务。从未通过的验收项继续，不重复派发。」
- **批准本地合入：**「确认候选和目标未变化后，将已验收的 api 合入本地 dev、web 合入本地 main。若有变化先复验。归档并释放本需求已合入且不再使用的工作区，不推送。」

跨仓更新不是原子操作。若只有部分仓库推进成功，应说明各仓实际状态，保留未完成的候选，不自动回滚或强推。

## 宿主与可选快捷命令

技能使用宿主已有的子 Agent 能力，不要求特定角色名或 Pi 扩展。能逐项返回结果时就逐项推进；只能同步调用时使用宿主的批处理或串行执行。文件系统不共享时，交回可取回的补丁和测试证据。无法隔离写入时，只并行只读工作。更换工作目录不保证自动加载子仓库的指令与权限策略。

**Pi 用户可选：** 将 [start-coding-repo.md](examples/pi/prompts/start-coding-repo.md) 和 [start-coding-feature.md](examples/pi/prompts/start-coding-feature.md) 放入 `~/.pi/agent/prompts/`，或受信任项目的 `.pi/prompts/`。在活动会话运行 `/reload`。这两个模板独立于技能安装，`$@` 会展开为命令后的参数。

```text
/start-coding-repo 从 dev 开始修复日期边界，覆盖同一天的查询，交我审查
/start-coding-feature 按 TASK.md 开发订单筛选，联调前后端，不推进目标分支
```
