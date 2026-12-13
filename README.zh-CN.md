# Coordination Skills

[English](README.md)

让主 Agent 协调多条开发线：按依赖并行派发，分层合并代码，验证组合结果。专注软件开发，不接管研究、写作等非编码任务。

| 技能 | 用途 |
| --- | --- |
| [coding-coordination](skills/coding-coordination/SKILL.md) | 拆分开发任务、组织子 Agent、审查实际改动、联调、验收和交接。 |
| [git-workspace](skills/git-workspace/SKILL.md) | 提供本地 CLI，管理隔离的 Git 工作树、交接记录、已验证提交的快进合入和归档释放。 |

## 安装

在**准备使用技能的项目**中运行，把路径替换为本仓库的位置：

```sh
npx skills add /path/to/coordination-skills --list
npx skills add /path/to/coordination-skills --skill coding-coordination git-workspace
```

按提示选择宿主，默认安装至当前项目。需要全局安装时加 `-g`。安装可能覆盖同名 `git-workspace`，已有同名技能时建议先在空目录试用。仓库托管后可将路径替换为 GitHub 的 `owner/coordination-skills` 或 Git URL，不需要发布 npm 包。

不支持 [skills CLI](https://github.com/vercel-labs/skills) 的宿主可以把相应 `SKILL.md` 作为工作指令载入，并保留同目录的配套文件。使用 Git 工具需要 POSIX shell、Python 3.8+ 和 Git，详见[依赖与测试](skills/git-workspace/scripts/README.md)。

## 怎么使用

**在现有仓库中启动**，例如：

> 用 coding-coordination 开发日期筛选和 CSV 导出。以 dev 为基准，在隔离工作区开发，覆盖时间边界，给我一份已联测的候选版本，不推进 dev、不推送。

简单修改可以就地完成；有隔离或交接需要时，在主工作树的 `.workspace/` 下管理分支和工作区。

**在独立的非 Git 需求目录中启动**，例如：

> 这里是订单需求目录。后端仓库在 /src/orders-api，基线 dev；前端在 /src/orders-web，基线 main。用 git-workspace 在这里组织工作区。先定筛选契约，独立部分并行开发，联调两个候选版本后交我验收，暂不合入目标分支。

目录随工作推进按需生成：

```text
订单需求/
├── TASK.md                       # 主 Agent 维护目标、决策、依赖、联调和验收记录
├── .git-workspace.json           # CLI 保存本机仓库映射，不记录动态进度
├── work/
│   ├── api/
│   │   ├── int/                  # 后端集成候选
│   │   ├── query/
│   │   └── export/
│   │       ├── NOTES.md          # 切片交接与验证证据
│   │       └── worktree/         # 真正的 Git 工作树
│   └── web/ui/
└── archives/                     # 已验证的归档资料，不是代码备份
```

**依赖图决定何时开工，分支树决定往哪里合并。** 契约确定后，前端和后端查询可以并行。查询通过审查并合入后，就能派发依赖它的导出实现，不等前端完成。联调时记录两仓的精确提交组合。跨仓更新不是原子操作，要逐仓核对实际落点。

## 适用边界

协调技能不依赖特定角色、工具名或运行时。能逐项交回结果的宿主可以即时解锁下一项；只能阻塞调用的宿主受其原生批处理或串行能力限制。工作目录不共享时，用可取回的补丁和验证证据交接；无法隔离写入时，只并行只读工作。

技能不会赋予新权限，也不会替宿主实现子 Agent 或调度器。仅在可信仓库和需求目录操作。工作树共用 Git 元数据，但不会继承主目录中的未提交改动；宿主也未必自动加载每个子目录的项目策略。先核对适用规则和授权。本地合入不等于获准推送或部署。
