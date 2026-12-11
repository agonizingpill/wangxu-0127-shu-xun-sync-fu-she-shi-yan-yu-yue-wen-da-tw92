# 咨询号续问与交接班窗口

预约问答的 `conversation` 就是“原咨询号”。同一条咨询号下有两件互相独立的状态：

1. **对话主题**：首问的实质问题会记为该咨询号的主题。后续“它呢 / 还要呢”等指问只继承主题检索词，不把指问句本身滚进主题，因此连问任意多遍都接得上最初的事（例如先问“怎么填预约时数？”，再连问 32 次“它呢”，主答段始终是 `P7-3`）。
2. **未结事项与窗口**：每个主答规范段对应一件事项和一个线下窗口。问答命中后自动登记到原咨询号；交接班按咨询号派单，晚到办结按事项销项。

## 窗口与事项目录（种子数据）

| 规范段 | 事项 `matter_key` | 标题 | 窗口 | 优先级 |
|---|---|---|---|---|
| `policy-7` / edition 3 / `P7-3` | `hours-change` | 本次预约时数修改 | `排班室`（`scheduling`） | 10（更紧急，赶本次改时数） |
| `policy-7` / edition 3 / `P7-4` | `crossnight-sign` | 跨夜预约值班签收 | `值班室`（`duty`） | 20（可由夜班接续） |

`P7-4` 的 `min_hours=8`：只有八小时（及以上）提案才会同时答出跨夜签收段，这正是“八小时提案问过时数，又问跨夜签收”的前提。

## 命令

所有命令都走统一的 `POST /commands/<name>`（HTTP）或 `python3 -m app call <name>`（CLI），请求体为 JSON。下列命令在 `domain/commands.py` 中登记了多个别名，核心名称如下。

| 操作 | 命令 | 主输入 | 结果要点 |
|---|---|---|---|
| 续问 | `ask-beam-booking` | `proposal, team, team_phrase, conversation, question` | `status=answered`、`citations`；重复“它呢”继承主题 |
| 交接班派单 | `handover`（别名 `handover-consultation`、`inspect-handover` 之外的 `handover-desk`、`consult-handover`、`交接` 等） | `conversation`（或 `consultation`/`consult_id`）、`from`、`to` | `successor_window`、`matters`、`assignments`、`pending_windows`、`dispatch_count` |
| 查原咨询号 | `inspect-handover`（别名 `consultation`、`query-consultation`、`handover-status`、`inspect-desk`） | `conversation` | 每件事的 `status/window/owner/assignee/assigned_role` 与待跑窗口 |
| 晚到办结 | `record-completion`（别名 `complete-matter`、`complete-window`、`办结`） | `conversation`、`matter`（可填 `matter_key`/`section`/`window_code`/中文窗口名/事项别名）、`note`、`record_id` | 办结后视图；`all_completed`、`pending_windows` |
| 显式登记事项 | `register-matter`（别名 `open-matter`） | `conversation, matter_key, title, window` | `status=registered` |
| 台账列表 | `list-handovers`、`list-matters`、`list-windows` | `limit/after/status` | 分页或目录统计 |

## 派单规则

- 交接时读取该咨询号下全部 `open` 事项。
- 接班人下班前只跑一个窗口：在未结事项中取窗口优先级最高（`priority` 最小；排班室 10 优先于值班室 20）的一件，`assignment_role=successor`、`assignee=<to>`。
- 其余未结事项写成 `assignment_role=handover`、`assignee=<from>`，仍归交班人跟进。
- **只有一件未结就接那一件**：选择器在只有一个候选项时自然选中它，与窗口类型无关。
- 交接按 `conversation` 唯一落账（`consultation_handovers` 主键 + `handover_assignments` 的 `(consultation, matter_key)` 唯一约束）。重复调用 `handover` 返回既有派单并置 `replayed=true`、`dispatch_count=0`，不新增派活；HTTP/CLI 再带相同 `Idempotency-Key` 时由 `service_replies` 直接回放首次结果。

## 晚到办结

- `record-completion` 把指定事项置为 `completed` 并记录时间、备注与办结记录号；重复投递同一事项返回 `already_completed`/`replayed=true`，不重复结算。
- 办结只改该事项；其他事项的 `assignee` 与 `assigned_role` 保持交接时的原定归属（例如值班室事项晚到办结后，排班室时数件仍由接班人跟进）。
- 当 `matters` 全部 `completed` 时，视图 `all_completed=true`、`pending_windows=[]`、`pending_count=0`，即两件都办完就没有待跑窗口。

## 复现叙事场景

```sh
python3 -m app --database /tmp/desk.sqlite3 seed

# 八小时提案（proposal-7 出第 2 版），并把回执 answer-7 重新核权到新版次
python3 -m app --database /tmp/desk.sqlite3 call proposal --role operator \
  --body '{"ref":"proposal-7","team_key":"team-7","beam_key":"beam-7","hours":8,"teams":"team-7","beams":"beam-7","expected_revision":1}'
python3 -m app --database /tmp/desk.sqlite3 call answer --role operator \
  --body '{"ref":"answer-7","proposal_key":"proposal-7","evidence":"P7-3","cited":true,"proposals":"proposal-7","expected_revision":1}'

# 同一原咨询号问时数、问跨夜签收
python3 -m app --database /tmp/desk.sqlite3 call ask-beam-booking --role viewer \
  --body '{"proposal":"proposal-7","team":"team-7","team_phrase":"demo-group-7","conversation":"consult-1","question":"怎么填预约时数？"}'
python3 -m app --database /tmp/desk.sqlite3 call ask-beam-booking --role viewer \
  --body '{"proposal":"proposal-7","team":"team-7","team_phrase":"demo-group-7","conversation":"consult-1","question":"跨夜签收怎么办？"}'

# 交接：接班人应跑排班室（改时数），值班室仍归交班人
python3 -m app --database /tmp/desk.sqlite3 call handover --role operator \
  --body '{"conversation":"consult-1","from":"交班人老周","to":"接班人小吴"}'

# 晚到的跨夜签收办结，再办结时数件
python3 -m app --database /tmp/desk.sqlite3 call record-completion --role operator \
  --body '{"conversation":"consult-1","matter":"值班室","record_id":"late-1"}'
python3 -m app --database /tmp/desk.sqlite3 call record-completion --role operator \
  --body '{"conversation":"consult-1","matter":"P7-3"}'

# 原咨询号查询：无待跑窗口
python3 -m app --database /tmp/desk.sqlite3 call inspect-handover --role viewer \
  --body '{"conversation":"consult-1"}'
```

## 性能契约

`tests/test_dialogue_topic.py` 以 100 个咨询号各问一次时数、每号连问 32 次“它呢”（共 3200 次追问）计时：全部追问必须仍命中 `P7-3`，且至少 95% 在 6 ms 内答完。主题只保存原始问题、检索只做小规模词项交集，热路径无逐轮历史扫描。
