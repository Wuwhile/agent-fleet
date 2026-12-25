# Agent Fleet

同机多智能体协作 Skill。用本地队列分派任务，核对模型身份，管理原生子智能体和 DeepSeek Harness 委派。

安装与用法见 [SKILL.md](SKILL.md)。

## 启动

```powershell
python scripts/fleet.py init
python scripts/fleet.py web --open
```

队列保存在项目目录的 `.agent-fleet/queue.sqlite3`。网页调度台只监听本机。
