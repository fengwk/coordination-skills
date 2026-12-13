# CLI 维护

`git-workspace-cli` 是启动入口，`git_workspace.py` 实现 workspace 操作。入口在加载实现前检查解释器版本；操作命令在访问仓库前检查 Git，缺少依赖时返回简明错误和退出码 2。

CLI 使用隔离的 Python 模块搜索路径，避免当前仓库或 `PYTHONPATH` 覆盖自身使用的标准库。

运行依赖：`/bin/sh`、Python 3.8+（`python3`）和 Git（`git`）。两个命令须在 PATH 中；`--help` 不需要 Git 或仓库。Python 下限由生成确认命令所用的 `shlex.join` 决定，该 API 从 3.8 开始提供。

## 回归

在任意目录执行，将 `<skill-dir>` 替换为技能绝对目录：

```bash
python3 -m unittest discover -s <skill-dir>/scripts/tests -v
```

测试使用临时仓库，不操作调用方的 Git 状态。覆盖启动失败、创建、嵌套 workspace 与任务树、串行集成、归档校验、释放后的分支配置清理、释放失败后的资料保留及完整 CLI 生命周期。
