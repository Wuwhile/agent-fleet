# Agent Fleet

多智能体协作 Skill。用本地队列分派任务，核对模型身份，管理原生子智能体和 DeepSeek Harness 委派。其他设备可以通过私有 GitHub 仓库加入同一队列。

安装与用法见 [SKILL.md](SKILL.md)。

## 启动

```powershell
python scripts/fleet.py init
python scripts/fleet.py web --open
```

队列保存在项目目录的 `.agent-fleet/queue.sqlite3`。网页调度台只监听本机。

跨设备时，各设备登录 GitHub CLI 后执行：

```powershell
python scripts/fleet.py init
python scripts/fleet.py remote OWNER/REPO --path queue.json --branch main
python scripts/fleet.py sync
```

队列仓库必须是私有仓库。各设备使用不同的会话编号。GitHub 不可用时不要继续领取任务。
