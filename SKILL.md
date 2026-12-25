---
name: agent-fleet
description: 在共享项目里调度多个 AI 会话，用真实模型型号和租约领取任务，管理原生子智能体与 DeepSeek Harness (DSH) 委派权限、断点接管、网页派单和交付验收。同机共用本地队列；其他设备通过私有 GitHub 仓库同步同一队列。适用于用户要求多智能体协作、建立协作队列、接手 Fleet 任务、跨设备协作或打开调度台时。
---

# Agent Fleet

先确认项目根目录。在已有专用调度系统中遵守其锁和任务规则，避免同一文件被两套队列分派。此 Skill 使用 Python 3.10+ 标准库，每个项目独立保存 .agent-fleet/queue.sqlite3。同机可信协作者共享该文件。配置私有 GitHub 仓库后，其他设备以该仓库中的队列为准，领取、保存和交付都会先同步再写入。任务和历史是明文，不放密钥、真人画面、机器地址或原始日志。

## 启动

在目标目录执行，令 F 为本 Skill 目录下 scripts/fleet.py 的绝对路径。PowerShell 示例用变量 $F，其他终端替换为实际路径。

~~~powershell
python "$F" init
python "$F" web --open
~~~

init 可重复执行，保留队列和授权。web 是独立前台服务，另开终端或隐藏后台启动并记录输出网址。仅本机可访问，默认随机空闲端口，可用 --port 8770。页面支持建任务、指派给会话 ID、优先级、暂停、恢复和权限设置。网页排队不调用模型。查看状态用 list。所有命令都可在子命令前加 --root 绝对路径。

## 其他设备通过 GitHub 加入

跨设备队列必须放在私有仓库。公开仓库会被拒绝。每台设备先安装并登录 GitHub CLI，不要索要或发送密码。各设备使用不同的 --agent，例如 5060-main 与 laptop-main。两边时钟需大致准确，租约按墙上时间计算。

~~~powershell
python "$F" init
python "$F" remote OWNER/REPO --path queue.json --branch main
python "$F" sync
python "$F" list
~~~

第一台执行 remote 时，若仓库里还没有队列文件，会把当前本地队列写上去。其他设备执行同样的 init 和 remote 后会拉下这份队列，不要另建一套任务编号。之后 list、claim、next、save、done、release 都会先读 GitHub 再写回。写入冲突时自动重试；GitHub 不可用时停止领取和写入，避免两台设备各改各的。remote 不带参数可查看当前配置，remote off 只断开本机，不删除仓库里的队列。

网页调度台仍然只在本机打开，但它读写的是同步后的同一份队列。另一台设备用自己的调度台或命令行即可看到任务、租约和交接记录。代码仍按项目原有的 Git 分支协作，队列只负责任务归属，不代替提交和审查。

## 选择委派

按用户本次命令设置项目策略。新项目默认 off。仅在用户允许对应委派且宿主允许时调用。用户要求禁用时立即调整策略，并停止自己已启动的对应子会话。接手者不得自行放宽已有策略。开关约束本队列领取和 DSH 发送，对工具以外的模型调用靠参与者遵守。收紧后旧租约立即失效，已发送的请求无法撤回。降低并发只限制新增领取。

~~~powershell
python "$F" policy off
python "$F" policy native --limit 3
python "$F" policy dsh --limit 4
python "$F" policy both --limit 6
~~~

四行是互斥选项。上限 1–20 供两个子通道共享。主会话 main 可并行，禁用委派时也可由用户直接启动。不要将子会话当成 main 绕过限制。

## 领取与交接

每个会话用独立 ID 和宿主明确提供的真实型号。示例中的变量需先赋值，不能用工具名、猜测的版本或占位符。若无法确认型号，先查宿主或向操作者确认。原生身份为自报，和租约绑定。模型切换时先按原身份 release 再重新领取。

~~~powershell
python "$F" add T1 --title "修复导入并跑回归" --files src/importer tests/importer
python "$F" add T2 --title "验证兼容性" --deps T1
python "$F" --agent "$who" --model "$model" next
python "$F" --agent "$who" --model "$model" check T1 1
python "$F" --agent "$who" --model "$model" save T1 1 55 --note "已改解析器，单测通过" --next "验证旧格式"
python "$F" --agent "$who" --model "$model" done T1 1 --note "文件和测试结果"
~~~

- 也可用 claim T1。每次使用回执中的 id 和 epoch。文件范围填项目真实相对路径，含所有输出目录，空范围只做只读工作。范围冲突按路径前缀互斥，不解析链接。写入前 check 并确认上轮没有残留写进程。失锁立刻停止。每 5 分钟或阶段变化时 save，同步向用户输出简短成果。不要用独立心跳替停工会话续期。
- 15 分钟无保存自动过期。在线且获准持续协作的会话完成后循环 next，优先接管本通道过期项，读取 note、next 和历史后验证现状。空队列按用户要求结束或使用 next --wait 1000 每 5 秒检查一次，最多等 1800 秒，接手后返回。中断主动 release T1 1 --note "下一步"。暂停或停止时不再领取。无人在线时队列本身不会唤醒模型。
- 原生委派前 list 检查策略、容量、宿主权限。add N1 --kind native --parent T1 --title "..." 后用宿主原生子智能体工具分配，传入项目路径、Skill 路径、独立 ID、任务号和禁止再委派的约定。子会话用自己的型号 claim N1 --kind native 或 next --kind native，成功才开始工作。不要与主任务重叠写入。parent 仅关联，硬依赖用 --deps。主控审查子项交付后再完成父项。
- DSH 只发送用户许可的任务标题，需把必要的脱敏上下文和验收要求写进标题。add D1 --kind dsh --parent T1 --title "..." 后由授权主控运行 run D1。可加 --guard 可信的检查脚本绝对路径，发送前执行 python 脚本 --reserve 60，非零拒绝。项目强制检查时必须带上。禁止运行来源不明的检查脚本。无自动重试，过期或失败后核实费用与上次结果再 run。禁止直接运行内部 worker。
- DSH 适配器需 Windows、Node 22+ 和已配置 webtest 的 DeepSeek Harness，默认 D:/DeepSeek Harness，可设置 DSH_BIN。使用现有 OPENCODE_GO_API_KEY 凭据引用，固定 opencode-go/deepseek-v4.1-flash，单次限一个请求，隔离临时目录，禁用工具。未安装时保留队列并说明。候选仅作为待审文本，切勿直接执行。用独立主任务记录实际采纳、回归测试与缺口。

