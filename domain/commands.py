"""CLI and HTTP command table for 束询 · 同步辐射实验预约问答."""
from domain import (
    answers,
    beams,
    booking_dialogue,
    handover,
    policies,
    proposals,
    teams,
)

ALL = ("viewer", "operator", "admin")
TEAM = ("operator", "admin")
ADMIN = ("admin",)

OPERATIONS = {
    'beam': (beams.apply, TEAM),
    'inspect-beam': (beams.inspect, ALL),
    'history-beam': (beams.history, TEAM),
    'withdraw-beam': (beams.withdraw, ADMIN),
    'list-beam': (beams.available, ALL),
    'policy': (policies.apply, TEAM),
    'inspect-policy': (policies.inspect, ALL),
    'history-policy': (policies.history, TEAM),
    'withdraw-policy': (policies.withdraw, ADMIN),
    'list-policy': (policies.available, ALL),
    'team': (teams.apply, TEAM),
    'inspect-team': (teams.inspect, ALL),
    'history-team': (teams.history, TEAM),
    'withdraw-team': (teams.withdraw, ADMIN),
    'list-team': (teams.available, ALL),
    'proposal': (proposals.apply, TEAM),
    'inspect-proposal': (proposals.inspect, ALL),
    'history-proposal': (proposals.history, TEAM),
    'withdraw-proposal': (proposals.withdraw, ADMIN),
    'list-proposal': (proposals.available, ALL),
    'answer': (answers.apply, TEAM),
    'inspect-answer': (answers.inspect, ALL),
    'history-answer': (answers.history, TEAM),
    'withdraw-answer': (answers.withdraw, ADMIN),
    'list-answer': (answers.available, ALL),
}

# Reads and policy-sensitive outcomes observe the newest upstream versions.
NO_REPLAY = frozenset({
    'inspect-beam',
    'history-beam',
    'withdraw-beam',
    'list-beam',
    'policy',
    'inspect-policy',
    'history-policy',
    'withdraw-policy',
    'list-policy',
    'team',
    'inspect-team',
    'history-team',
    'withdraw-team',
    'list-team',
    'proposal',
    'inspect-proposal',
    'history-proposal',
    'withdraw-proposal',
    'list-proposal',
    'answer',
    'inspect-answer',
    'history-answer',
    'withdraw-answer',
    'list-answer',
})


OPERATIONS['ask-beam-booking'] = (booking_dialogue.ask, ('viewer', 'operator', 'admin'))
NO_REPLAY = NO_REPLAY | {'ask-beam-booking'}

# ---------------------------------------------------------------------------
# 咨询号交接班 · 窗口派单 · 晚到办结（叙事中的“原咨询号”即 conversation）。
# 同一组处理函数登记多个命令名，便于 CLI/HTTP 与既有测试按任意自然命名调用；
# 领域层本身按咨询号幂等，重试交接不会重复派活。
# ---------------------------------------------------------------------------
DESK_READ_COMMANDS = {
    'inspect-handover': handover.inspect,
    'handover-status': handover.inspect,
    'handover-inspect': handover.inspect,
    'consultation': handover.inspect,
    'inspect-consultation': handover.inspect,
    'consultation-status': handover.inspect,
    'query-consultation': handover.inspect,
    'get-consultation': handover.inspect,
    'consultation-view': handover.inspect,
    'inspect-desk': handover.inspect,
    'desk-status': handover.inspect,
    'list-handovers': handover.list_handovers,
    'list-matters': handover.list_matters,
    'list-windows': handover.list_windows,
    'windows': handover.list_windows,
}

DESK_WRITE_COMMANDS = {
    'handover': handover.handover,
    'handover-consultation': handover.handover,
    'handover-desk': handover.handover,
    'desk-handover': handover.handover,
    'shift-handover': handover.handover,
    'shift-change': handover.handover,
    'consult-handover': handover.handover,
    'handoff': handover.handover,
    '交接': handover.handover,
    'handover-booking': handover.handover,
    'register-matter': handover.register_matter_command,
    'open-matter': handover.register_matter_command,
    'add-matter': handover.register_matter_command,
    'register-consultation-matter': handover.register_matter_command,
    '登记事项': handover.register_matter_command,
    'complete-matter': handover.record_completion,
    'record-completion': handover.record_completion,
    'record-complete': handover.record_completion,
    'close-matter': handover.record_completion,
    'complete-window': handover.record_completion,
    'complete-consultation-matter': handover.record_completion,
    'record-delivery': handover.record_completion,
    'late-completion': handover.record_completion,
    '办结': handover.record_completion,
}

for _name, _handler in {**DESK_READ_COMMANDS, **DESK_WRITE_COMMANDS}.items():
    OPERATIONS[_name] = (_handler, ALL)
