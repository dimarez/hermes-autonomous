# hermes-autonomous

**你的 agent 应该记得回来看你。**

大多数助手只会等：你问，它答，对话结束——于是你周二提过的事（你病了、你明天要见人、你刚买了个东西）再也不会被想起来。

`hermes-autonomous` 是给 [Hermes Agent](https://hermes-agent.nousresearch.com) 的主动性层：它会安静地读你们的对话，找出「过一阵子回来看一眼会让人有用、或者觉得被记得」的事，然后在合适的时候回来——有时带一条实用信息（天气、价格、截止日），有时只是问一句「喉咙好点没」。

它不是日报，不是任务清单，也不需要你配置「它该盯什么」。

[English README](README.md)

---

## 安装

此分支支持 Hermes Agent 0.23.5+，无需关闭 Docker 终端隔离。请在 **Hermes 主机**上使用目标 profile 运行以下命令。仓库里不存任何身份信息，你的 ID 只落在本机的
`~/.hermes/plugin-data/hermes-autonomous/settings.json`（权限 0600）。

```bash
PROFILE=default  # 改为目标 Hermes profile。
CONFIG_PATH=$(hermes --profile "$PROFILE" config path)
export HERMES_HOME="${CONFIG_PATH%/*}"
PLUGIN="$HERMES_HOME/plugins/hermes-autonomous"
git clone --branch docker-safe-followups https://github.com/dimarez/hermes-autonomous.git "$PLUGIN"
hermes --profile "$PROFILE" plugins enable hermes-autonomous
# 设置 OWNER_ID 和 CHAT_ID 为你的 Telegram 用户和私聊 ID。
python3 "$PLUGIN/scripts/followups.py" setup --owner-id "$OWNER_ID" --dm-target "telegram:$CHAT_ID"
hermes --profile "$PROFILE" followups-cron
```

- `hermes followups-cron` 安装唤醒和摘要脚本，复盘只使用插件开放的工具，不开放终端或原始 MCP 工具。要核查公开消息，需要配置 Hermes 网页搜索与提取。
- 普通结果与失败都存在本地 cron 日志。只有经过门控的私聊消息会发给配置的收件人。首次创建可用 `hermes followups-cron --paused` 暂停，随后用 `hermes cron resume <job-id>` 启用。现有任务保留原有计划和状态。
- 只有按计划触发的复盘可以调用这些工具，手动运行不能写跟进表或发私聊。
- 可选调试开关：`followups.py setup --dev-log` 让每次 run 回一段开发日志（默认关；`--no-dev-log` 关掉）。

不知道自己的 id？找 [@userinfobot](https://t.me/userinfobot)，或者直接问 Hermes——它知道当前会话的 id。


可选：如果当前 profile 已配置并授权名为 `byAir` 的 MCP，可在
`plugins.entries.hermes-autonomous` 下设置 `mcp_allowlist: [byAir]` 和
`settings.read_sources: [byair]`。复盘最多只读十个自己的活动行程与航班状态，
不会读取好友行程或修改预订。没有启用时仍只使用网页来源。

`context7`、`figma`、`VkusVill`、`obsidian`、`webapp` 和 `viajante` 也可以按需开启：
在 `mcp_allowlist` 和 `settings.read_sources` 中加入对应服务器名（区分大小写）。
定时任务只能调用 `MCP_READS` 中已审核的读取操作，不继承写入权限；普通聊天工具配置不变。

若希望以后新增的 MCP 也自动可读，可在
`plugins.entries.hermes-autonomous.settings` 设置 `auto_read_mcp: true`。
已审核的读取操作不变；自动加入的操作必须来自当前 profile 已启用的服务器，
并明确标注 `readOnlyHint: true`。禁用的服务器、被过滤的工具、写入和未标注操作
均不会自动授权。标注由服务器自己声明，只启用你信任的 MCP。

### 升级

更新这个分支后运行 `hermes followups-cron --existing`，把新复盘提示和工具配置写入现有任务。`followups.py doctor` 只检查；`doctor --fix` 原地更新唯一匹配的任务，不创建新任务。

---

## 它到底在做什么

```
每 15 分钟   一条纯脚本问「现在值得叫醒吗」                    ~0 token
值得         读最近几小时对话、更新跟进表
             查天气 / 价格 / 页面 / 日历
             判断：静默 · 做完再报 · 先问
             最多一条消息，最多三项
```

开口之前必须同时满足四条：

| 闸门 | 规则 |
|---|---|
| 到期 | 这件事**现在**值得回看，不是固定早上九点的摘要 |
| 变化 | 跟上次讨论相比有新信息；重复不算跟进 |
| 有据 | 引得出你当时的原话；没原话不发 |
| 配额 | 每条消息 ≤3 项、≤6 行，90 分钟冷却，23:00–08:00 静默 |

前三条是 agent 按规则做的判断；最后一条由代码强制：所有私聊都只经 `followups.py send` 发出，它在夜间、冷却期内、超过 3 项或超过 6 行时直接拒绝。被拒绝时消息不会发出、也不会被截短——这一轮就此结束、不发消息。冷却也意味着每次唤醒最多一条。

它不会变成噪音的核心原因：**你的反应会被回写**。每次复盘开始时，agent 先把你对最近 48 小时内发出的跟进点的反应记成 outcome（`accepted` / `ignored` / `annoyed` / `useless`）。30 天内，已发出的跟进点里同一类别（`care` / `utility` / `risk` / `curiosity`）出现 1 次 `annoyed` 或 3 次 `ignored`，整个类别就被静音：它到期的跟进点不再唤醒复盘，digest 里标成 held，`send` 也会拒绝。静音的前提是这些 outcome 被记录下来；`followups.py why` 可以看到哪些类别被静音。

## 两种价值（大多数助手漏掉的那一半）

- **实用** —— 明天要见人，这里是天气和出门时间。
- **关心** —— 你说过喉咙疼，两天后问一句「好点没」。零行动价值，却可能是最重要的一条消息。

所以判断跑两条独立的评分线：只按「可不可行动」打分，会把所有关心类消息悄悄删掉。

## 为什么是这个形状

这些产品的尸检报告我们已经替你读完了：ChatGPT Pulse 上线九个月后下线，它自己的说明里就承认「你可能收到一个已经完成项目的建议」，而且第一版没有总开关。死掉的主动式助手都死于同一组原因：固定日程、不回写完成状态、把配置成本丢给用户。

这个实现绑事件、回写每一次结果、只向你要一个「是/否」。完整拆解和研究数据（最好的模型判断「该不该开口」也只有约 66% F1、35–48% precision）见 [`docs/RESEARCH.md`](docs/RESEARCH.md) 与 [`docs/teardown.md`](docs/teardown.md)。

## 判断是怎么做的

- [`prompts/decide.md`](prompts/decide.md) —— 规则唯一来源：什么值得回访、两条评分线、三档动作。
- [`scripts/decide.py`](scripts/decide.py) —— 离线跑任意场景，看它到底怎么判：
  `python3 scripts/decide.py --scenario scenarios/01-throat.json`
- [`docs/DECIDER.md`](docs/DECIDER.md) —— 输入、闸门、输出结构。

`scenarios/` 里的对话都是虚构示例，不对应任何真实用户。

## 你的数据

- 只读属于**你的 user id** 的会话，默认只读你和 Hermes 的私聊：你发的消息加 Hermes 的回复。群聊、**话题（thread）**、**论坛话题（forum）**和**频道（channel）**默认不读——Hermes 把 Discord/Slack 的话题会话记成 `chat_type='thread'`、Telegram 论坛群的话题记成 `chat_type='forum'`，频道记成 `chat_type='channel'`，它们和群聊一样可能有多人发言（Telegram 私聊里的话题仍按 `dm` 记录）；`followups.py setup --include-groups` 打开后，群聊、话题、论坛话题与频道会话会整段读入——包括其他人说的话。
- 状态存在 `~/.hermes/plugin-data/hermes-autonomous/`（SQLite + 配置，权限 0600），不进仓库。
- 仓库里**没有**任何 id、名字、聊天记录或个人场景——都在本地配置。

## 它碰了什么（披露）

- **读**：Hermes 的会话库 `~/.hermes/state.db`，只读，且只读属于你 user id 的会话：私聊里的用户与助手消息；群聊、话题（thread）、论坛话题（forum）与频道（channel）会话（含其他成员的消息）仅在打开 `include_groups` 后读取。
- **读**：`doctor` 检查 Hermes 定时任务库；原生工具用调度器保存的本次任务定义检查权限。
- **写**：自己的数据目录 `~/.hermes/plugin-data/hermes-autonomous/`（SQLite 跟进表、配置、授权任务 ID 及 `send.lock`）。
- **配置 cron**：`hermes followups-cron` 将唤醒和摘要脚本装到当前 profile 的 `scripts/`，只创建或更新跟进任务。`doctor --fix` 用 `--existing` 调用此命令。
- **网络**：复盘使用 Hermes 已配置的网页后端查询公开信息。`followups_send` 通过发送门控后，用同一个 profile 把纯文字发给配置的收件人，不发送附件。
- **执行**：调度器在主机上运行唤醒和摘要脚本。`followups_send` 和 `followups_apply` 在 Hermes 主机运行固定的 Python 操作，不解释 shell 命令，也不向 Docker 容器挂载 profile。离线 `scripts/decide.py` 仍仅在手动运行时用 `hermes -z` 调用模型。
- **凭据**：没有。Telegram id 存在插件自己的 `settings.json`（0600），不读 `.env`、`auth.json` 或钥匙串。
- 无遥测、无统计上报。

## 文档

[English](README.md) · [设计](docs/DESIGN.md)（中文） · [调研](docs/RESEARCH.md)（中文） ·
[判断规范](docs/DECIDER.md)（中文） · [产品拆解](docs/teardown.md)（中文）

需要 Hermes Agent 0.23.5 或更高版本。

MIT。
