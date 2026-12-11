# 请求字段和参照关系

- `beam` 读取 station, energy，关联 无外部记录。示例请求 `{"ref": "beam-7", "station": "B7", "energy": 840}`。
- `policy` 读取 beam_key, edition, active，关联 beams。示例请求 `{"ref": "policy-7", "beam_key": "beam-7", "edition": 3, "active": true, "beams": "beam-7"}`。
- `team` 读取 team, policy_key, allowed，关联 policies。示例请求 `{"ref": "team-7", "team": "氢谱组", "policy_key": "policy-7", "allowed": true, "policies": "policy-7"}`。
- `proposal` 读取 team_key, beam_key, hours，关联 teams, beams。示例请求 `{"ref": "proposal-7", "team_key": "team-7", "beam_key": "beam-7", "hours": 6, "teams": "team-7", "beams": "beam-7"}`。
- `answer` 读取 proposal_key, evidence, cited，关联 proposals。示例请求 `{"ref": "answer-7", "proposal_key": "proposal-7", "evidence": "P7-3", "cited": true, "proposals": "proposal-7"}`。

## 咨询号续问与交接班

- `ask-beam-booking` 读取 proposal, team, team_phrase, conversation（原咨询号）, question；返回 status、beam、policy_revision、answer、citations(section/edition/record_revision)。“它呢/还要呢”等指问继承该咨询号的主题问题。
- `handover` 读取 conversation（或 consultation/consult_id）、from（交班人，缺省“交班人”）、to（接班人，缺省“接班人”）、可选 handover_key；返回 successor_window、matters（含 matter_key/section/window/window_code/status/owner/assignee/assigned_role）、assignments、pending_windows、completed_matters、all_completed、dispatch_count、replayed。同咨询号重复调用幂等。
- `inspect-handover`（别名 `consultation`、`query-consultation`、`handover-status`）读取 conversation；返回原咨询号的完整台账视图，不存在时 404 `not_found`。
- `record-completion`（别名 `complete-matter`、`complete-window`、`办结`）读取 conversation 与 matter（可填 matter_key `hours-change`/`crossnight-sign`、section `P7-3`/`P7-4`、window_code `scheduling`/`duty` 或中文窗口名 `排班室`/`值班室`），可选 note、record_id；返回更新后的视图与 completion 摘要。重复办结返回 `replayed=true`。
- `register-matter` 显式登记事项；`list-handovers`、`list-matters`、`list-windows` 提供台账列表。命令别名与端到端示例见 [handover.md](handover.md)。
