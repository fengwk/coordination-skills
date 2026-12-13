---
name: git-workspace
description: 管理隔离 Git worktree、持久记录、已验证提交的安全集成和归档释放；需要并行写入、跨会话恢复或安全清理 workspace 时加载。
---
# git-workspace

workspace 为任务提供独立分支、代码目录和一份记录 NOTES.md。调用方决定任务是否完成、能否合入或取消；本技能负责 Git 状态与资料安全，不运行项目测试，不推送或发布。

简单、短暂且无需隔离或续接的任务不必创建 workspace。

## 工作目录与记录

```text
.workspace/<name>/
├── worktree/       # 代码与构建目录；分支 worktree/<name>
└── NOTES.md        # 创建者与执行者之间的交接记录
```

- 一个 workspace 同一时刻只交给一个写入者；构建目录、端口、测试数据也要隔离。
- 代码和构建留在 `worktree/`。需要归档的报告、契约等保存在 `.workspace/<name>/` 下、`worktree/` 之外，名称不限。

NOTES.md 由 `create` 生成。执行者只读这一份文件就能开工；中断后，接手者读它和 Git 状态就能继续：

| 部分 | 谁写 | 内容 |
|---|---|---|
| 开头几行 | CLI | 给执行者的说明、基准；以另一个 workspace 为基准时，还有 Shared context 路径 |
| Goal、Acceptance、Boundaries、Context | 创建者 | 目标、可验证的完成条件、约束（写入范围、端口、测试数据），以及只属于本任务、会影响实现或验收的已知信息 |
| Progress | 执行者 | 已完成、下一步、阻塞；停止前更新 |
| Delivery | 执行者 | 交付提交、验证命令与结果、偏离约定之处、对其他任务有用的发现 |

多个 workspace 共用的信息只写在它们共同基准 workspace 的 Context 里。执行者只读 Shared context 记录中的 Context 部分，所以 Context 只保留当前有效的信息，过时内容直接改写或删除。只记录开工和判断完成所需的事实：代码只写位置（文件、符号），不抄内容；不堆完整日志。取消任务时记录原因，保留原始目标，不改写成“已完成”。

## 创建与检查

以下 `<skill-dir>` 是本技能的绝对目录，命令在目标仓库内执行：

```bash
<skill-dir>/scripts/git-workspace-cli list
<skill-dir>/scripts/git-workspace-cli create \
  --workspace-name <name> --base-ref <ref> \
  --goal "<目标>" --acceptance "<可验证的完成条件>" \
  --boundary "<约束>" --context "<已知信息>"
<skill-dir>/scripts/git-workspace-cli status --workspace-name <name>
```

| 参数 | 含义 |
|---|---|
| `--workspace-name` | 不重复的简单标识，使用字母、数字、`.`、`_`、`-`，须符合 Git 分支命名；检查、集成、释放时可在 workspace 内省略 |
| `--base-ref` | 创建基准，解析后固定到具体提交；是本地分支时同时设为任务分支的上游 |
| `--goal`、`--acceptance` | 必填；Acceptance 可重复 |
| `--boundary`、`--context` | 可重复，可省略 |

使用输出的 `Workspace workdir` 作为代码工作目录。`.workspace/` 仅在本地忽略，不修改项目 `.gitignore`。

以另一个 workspace 的分支 `worktree/<name>` 为基准创建时，NOTES.md 写入 Shared context 路径，`list` 把它缩进显示在基准 workspace 下方，形成任务树。

`status` 和 `list` 检查 Git 结构，展示 clean/dirty 和相对基准的状态：`no commits yet`、`ahead N, behind M`，或已合入基准时的 `merged, release when no longer needed`。它们不判断 NOTES 内容或业务验收。`list` 会显示异常 workspace 而不终止枚举；写操作遇到异常返回非零，保留现场供检查。

## 集成已验证提交

调用方先在独立 workspace 完成合并、冲突处理和验证，记录两个完整提交 ID：

- `T`：候选已经包含的目标分支提交。
- `C`：通过验证的候选 HEAD。

候选或目标变化后，旧验证不能直接用于新的合并结果。

```bash
<skill-dir>/scripts/git-workspace-cli integrate \
  --workspace-name <candidate> --target <local-branch> \
  --expected-target <T> --expected-head <C>
```

命令只做 fast-forward：核对候选仍是 C、目标仍是 T、T 是 C 的祖先，拒绝未提交修改和进行中的 Git 操作。目标分支已检出时，也会更新对应工作树和索引。不自动解决冲突、stash、reset、push 或释放。

所有 CLI 写操作共用同一仓库锁，进程退出即解锁。同时发出的写操作会排队执行；等锁超过 60 秒才失败，通常是另一个写操作卡住了，先检查它，不要删除锁文件。多个 Agent 应统一使用此入口更新目标分支；锁不能约束绕过它的 Git 命令，也不能代替 workspace 写入所有权。

目标已推进时，将最新目标合入候选、复核并验证新提交，再使用新的 T、C 调用。不要直接刷新参数来绕过检查。

## 归档与释放

workspace 合入基准后及时释放，否则残留的 workspace 会不断累积。`list` 显示 merged 或 no commits yet 的 workspace，分支已被基准包含，用 `--merged-into <基准分支>` 释放，分支一并删除。先释放以某个 workspace 分支为基准的下层 workspace，再释放该 workspace 本身：`--merged-into` 引用的分支必须仍然存在。

释放前先停止执行者、服务和后台构建，保存修改并检查资料去向。释放与任务验收是两件事：完成、取消的任务都可回收，记录应如实保留。

```bash
# 已集成：释放现场，并删除被目标分支完整包含的任务分支
<skill-dir>/scripts/git-workspace-cli release \
  --workspace-name <name> --merged-into <local-branch>

# 尚未集成或已取消：释放现场，保留任务分支
<skill-dir>/scripts/git-workspace-cli release --workspace-name <name>
```

先核对计划，再执行它输出的 `--confirm <token>` 命令。代码、资料、目标或丢弃清单变化后，需重新生成计划，不能跳过检查或强制释放。

计划会列出：

- 将归档的全部 workspace 资料：`worktree/` 之外的文件和目录，包括额外契约、报告和隐藏文件。
- 将删除的 workspace，以及 `worktree/` 中被 Git 忽略、不会归档的文件或目录。需要保留的内容先复制到 `worktree/` 之外；确认无保留价值的构建产物和缓存可丢弃。
- 分支保留还是删除；删除仅限 `--merged-into` 指定的本地分支包含任务分支 HEAD。

CLI 逐文件校验归档、发布成功后才移除工作树。未提交修改、错误分支、记录中的符号链接或特殊文件都会阻止释放。复制或校验失败保留源资料；后续删除失败会报告已发布归档和剩余现场，不自动强删。

归档结构：

```text
.workspace/.archives/<timestamp>-<name>/
├── archive.json    # 提交、恢复目标、文件 SHA256 和丢弃路径
└── records/        # workspace 中除 worktree/ 外的全部资料
```

归档不是代码备份。代码由保留的任务分支或集成目标分支持有，可用归档中的提交 ID 执行 `git worktree add -b <recovery-branch> <path> <commit>` 恢复。不要在没有其他恢复载体时删除唯一保留代码的分支；必须删除未集成分支时，先经授权保存并验证 Git bundle，再单独处理。CLI 不自动保存未提交草稿。

只释放本任务拥有的 workspace 和分支。多仓任务可使用同名 workspace，各仓独立确定基准和集成目标；联调与归档完成后再分别释放。

维护 CLI 时读取 `scripts/README.md`，按其中入口运行回归。
