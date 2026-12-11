"""咨询号交接班 · 窗口派单与办结台账。

预约问答每答中一个规范段，就把该段对应的“未结事项”登记到原咨询号
（即问答接口的 ``conversation``）下。交接班时接班人在下班前只跑一个
窗口：系统按窗口紧急度从仍未办结的事项里选一件派给接班人，其余事项
仍归交班人。交接按咨询号幂等，重试不会重复派活；晚到的办结记录只
改变对应事项状态，其余事项的原定跟进人不变。两件都办结后没有待跑
窗口。

本模块的处理函数保持 ``(conn, body, role)`` 签名，既可被
``domain.commands`` 的命令表调用，也可在测试中直接调用。
"""
from __future__ import annotations

import unicodedata

from domain.contract import require_int
from runtime.errors import BusinessError

# ---------------------------------------------------------------------------
# 窗口目录：code 是稳定标识，label 是叙事中的中文窗口名。
# priority 越小越紧急；接班人只有一个窗口名额时取最紧急的未结事项。
# ---------------------------------------------------------------------------
WINDOWS = {
    'scheduling': {
        'code': 'scheduling',
        'label': '排班室',
        'title': '预约时数修改窗口',
        'priority': 10,
        'aliases': ('排班室', '排班', 'schedule', 'scheduling', 'scheduling-room',
                    'paiban', 'hours', '时数', '改时数', '时数调整'),
    },
    'duty': {
        'code': 'duty',
        'label': '值班室',
        'title': '跨夜签收窗口',
        'priority': 20,
        'aliases': ('值班室', '值班室', '值班', 'duty', 'duty-room', 'watch',
                    'overnight', 'crossnight', 'cross-night', '跨夜', '跨夜签收', '签收'),
    },
}

WINDOW_ALIAS_INDEX = {}
for _spec in WINDOWS.values():
    for _alias in _spec['aliases']:
        WINDOW_ALIAS_INDEX[unicodedata.normalize('NFKC', _alias).casefold()] = _spec['code']

# 规范证据段 -> 事项目录。与 domain/seed.py 写入 booking_evidence 的两段对应：
# P7-3 讲预约时数与排班确认（赶本次改时数 -> 排班室，最紧急）；
# P7-4 讲跨夜预约值班签收（可由夜班接续 -> 值班室）。
MATTER_CATALOG = [
    {
        'policy': 'policy-7', 'edition': 3, 'section': 'P7-3',
        'matter_key': 'hours-change', 'title': '本次预约时数修改',
        'window_code': 'scheduling', 'priority': 10,
        'aliases': ('hours-change', 'hours_change', 'hours', '时数', '改时数', '预约时数', 'P7-3'),
    },
    {
        'policy': 'policy-7', 'edition': 3, 'section': 'P7-4',
        'matter_key': 'crossnight-sign', 'title': '跨夜预约值班签收',
        'window_code': 'duty', 'priority': 20,
        'aliases': ('crossnight-sign', 'crossnight_sign', 'crossnight', 'cross-night',
                    'overnight-sign', 'sign', '跨夜签收', '跨夜', '签收', 'P7-4'),
    },
]

DEFAULT_FROM = '交班人'
DEFAULT_TO = '接班人'

_MISSING = object()

CONSULTATION_FIELDS = (
    'conversation', 'consultation', 'consultation_id', 'consult_id', 'consult_no',
    'consultation_no', 'ticket', 'ticket_no', 'tracking', '咨询号',
)
FROM_FIELDS = ('from', 'from_person', 'from_name', 'handover_from', 'from_operator',
               'from_operator_name', 'operator_from', 'current_operator', 'old_operator',
               'giver', 'handover_person_from', '交班人')
TO_FIELDS = ('to', 'to_person', 'to_name', 'handover_to', 'to_operator',
             'to_operator_name', 'operator_to', 'next_operator', 'new_operator',
             'successor', 'successor_operator', 'receiver', 'handover_person_to', '接班人')
MATTER_FIELDS = ('matter', 'matter_key', 'matter_ref', 'matter_id', 'item', 'task',
                 'task_key', 'section', 'evidence_section', 'window', 'window_code',
                 'window_label', 'window_name', 'desk_window', '目标窗口')
NOTE_FIELDS = ('note', 'notes', 'completion_note', 'remark', 'reason', 'detail', '备注')
RECORD_FIELDS = ('completion_ref', 'completion_record', 'record_id', 'record_key',
                 'completion_key', 'delivery_id', 'request_key', 'key', '办结记录号')


# ---------------------------------------------------------------------------
# 输入解析
# ---------------------------------------------------------------------------
def _normalized(value):
    return unicodedata.normalize('NFKC', str(value)).casefold()


def _first_text(body, names, *, default=_MISSING, limit=120):
    for name in names:
        value = body.get(name)
        if isinstance(value, str):
            cleaned = unicodedata.normalize('NFC', value).strip()
            if cleaned and len(cleaned) <= limit and not any(
                unicodedata.category(ch) in {'Cc', 'Cs'} for ch in cleaned
            ):
                return cleaned
    if default is not _MISSING:
        return default
    raise BusinessError(f"one of {', '.join(names)} expects non-empty text", 400,
                        code='invalid_field')


def consultation_id(body):
    """原咨询号就是问答线程号 conversation，同时接受常见别名。"""
    return _first_text(body, CONSULTATION_FIELDS, limit=80)


def _resolve_window_code(value):
    if value is None:
        return None
    key = _normalized(value)
    if key in WINDOWS:
        return key
    if key in WINDOW_ALIAS_INDEX:
        return WINDOW_ALIAS_INDEX[key]
    # 中文标牌可能带“窗口”后缀，如“排班室窗口”。
    for alias, code in WINDOW_ALIAS_INDEX.items():
        if alias and (alias in key or key in alias):
            return code
    return None


def install_catalog(conn):
    """幂等写入窗口与事项目录（seed 与首次交接都会调用）。

    目录已齐全时只做一次廉价探测并跳过写入，保证问答热路径上的重复
    追问不会反复执行 UPSERT。
    """
    window_count = conn.execute('SELECT COUNT(*) FROM booking_windows').fetchone()[0]
    catalog_count = conn.execute('SELECT COUNT(*) FROM booking_matter_catalog').fetchone()[0]
    if window_count >= len(WINDOWS) and catalog_count >= len(MATTER_CATALOG):
        return
    for spec in WINDOWS.values():
        conn.execute(
            '''INSERT OR IGNORE INTO booking_windows(code,label,title,priority,active)
               VALUES(?,?,?,?,1)''',
            (spec['code'], spec['label'], spec['title'], spec['priority']),
        )
    for item in MATTER_CATALOG:
        conn.execute(
            '''INSERT OR IGNORE INTO booking_matter_catalog
               (policy,edition,section,matter_key,title,window_code,priority)
               VALUES(?,?,?,?,?,?,?)''',
            (item['policy'], item['edition'], item['section'], item['matter_key'],
             item['title'], item['window_code'], item['priority']),
        )


def ensure_window(conn, code, label=None, title=None, priority=100):
    if code in WINDOWS:
        spec = WINDOWS[code]
        label = label or spec['label']
        title = title or spec['title']
        priority = priority or spec['priority']
    conn.execute(
        '''INSERT INTO booking_windows(code,label,title,priority,active)
           VALUES(?,?,?,?,1)
           ON CONFLICT(code) DO UPDATE SET
             label=COALESCE(excluded.label, booking_windows.label),
             title=COALESCE(excluded.title, booking_windows.title)''',
        (code, label or code, title or label or code, priority),
    )


# ---------------------------------------------------------------------------
# 事项登记（问答命中规范段时自动入账，也可由命令显式登记）
# ---------------------------------------------------------------------------
def register_matter(conn, *, consultation, matter_key, title, window_code,
                    section=None, proposal=None, question=None, owner=DEFAULT_FROM,
                    priority=100):
    ensure_window(conn, window_code, priority=priority)
    existing = conn.execute(
        'SELECT * FROM consultation_matters WHERE consultation=? AND matter_key=?',
        (consultation, matter_key),
    ).fetchone()
    if existing is not None:
        # 重复问到同一件事只刷新描述，绝不把已办结事项重新打开，也不改归属。
        conn.execute(
            '''UPDATE consultation_matters
               SET title=?, window_code=?, section=COALESCE(section, ?),
                   proposal=COALESCE(proposal, ?), updated_at=CURRENT_TIMESTAMP
               WHERE consultation=? AND matter_key=?''',
            (title, window_code, section, proposal, consultation, matter_key),
        )
        return get_matter(conn, consultation, matter_key)
    conn.execute(
        '''INSERT INTO consultation_matters
           (consultation,matter_key,section,title,window_code,proposal,status,owner,source_question)
           VALUES(?,?,?,?,?,?, 'open', ?, ?)''',
        (consultation, matter_key, section, title, window_code, proposal, owner, question),
    )
    return get_matter(conn, consultation, matter_key)


def register_answer_matter(conn, *, consultation, policy, edition, section,
                           proposal=None, question=None):
    """问答接口命中某规范段后调用；目录外的段落不产生交接事项。"""
    spec = conn.execute(
        '''SELECT matter_key,title,window_code,priority
           FROM booking_matter_catalog
           WHERE policy=? AND edition=? AND section=?''',
        (policy, edition, section),
    ).fetchone()
    if spec is None:
        # 未经 seed 的全新库：补齐目录后再查一次。
        install_catalog(conn)
        spec = conn.execute(
            '''SELECT matter_key,title,window_code,priority
               FROM booking_matter_catalog
               WHERE policy=? AND edition=? AND section=?''',
            (policy, edition, section),
        ).fetchone()
    if spec is None:
        return None
    return register_matter(
        conn, consultation=consultation, matter_key=spec['matter_key'],
        title=spec['title'], window_code=spec['window_code'], section=section,
        proposal=proposal, question=question, owner=DEFAULT_FROM,
        priority=spec['priority'],
    )


def register_matter_command(conn, body, role):
    """显式登记一件未结事项（命令 ``register-matter`` / ``open-matter``）。"""
    consultation = consultation_id(body)
    matter_key = _first_text(body, ('matter_key', 'matter', 'task_key'), limit=80)
    title = _first_text(body, ('title', 'matter_title', 'name'), default=matter_key, limit=200)
    window_value = body.get('window_code') or body.get('window') or body.get('window_label') \
        or body.get('desk_window')
    window_code = _resolve_window_code(window_value) if window_value is not None else None
    if window_code is None:
        # 允许直接给窗口代码；无法识别时把原文当作稳定窗口代码建档。
        window_code = _normalized(window_value)[:80] if window_value else f'window-{matter_key}'
    section = body.get('section') if isinstance(body.get('section'), str) else None
    proposal = body.get('proposal') if isinstance(body.get('proposal'), str) else None
    question = body.get('question') if isinstance(body.get('question'), str) else None
    owner = _first_text(body, ('owner', 'assignee', 'from_person', 'handler'),
                        default=DEFAULT_FROM, limit=120)
    matter = register_matter(
        conn, consultation=consultation, matter_key=matter_key, title=title,
        window_code=window_code, section=section, proposal=proposal,
        question=question, owner=owner,
    )
    # register_matter 返回的已是 matter_view 字典。
    return {'status': 'registered', 'consultation': consultation, 'matter': matter}


# ---------------------------------------------------------------------------
# 视图组装
# ---------------------------------------------------------------------------
def get_matter(conn, consultation, matter_key):
    row = conn.execute(
        '''SELECT m.*, w.label AS window_label, w.title AS window_title,
                  w.priority AS window_priority
           FROM consultation_matters m
           LEFT JOIN booking_windows w ON w.code=m.window_code
           WHERE m.consultation=? AND m.matter_key=?''',
        (consultation, matter_key),
    ).fetchone()
    return matter_view(conn, row) if row is not None else None


def matter_view(conn, row):
    if row is None:
        return None
    assignment = conn.execute(
        '''SELECT assignee, assignment_role, created_at AS assigned_at
           FROM handover_assignments
           WHERE consultation=? AND matter_key=?''',
        (row['consultation'], row['matter_key']),
    ).fetchone()
    view = {
        'consultation': row['consultation'],
        'matter_key': row['matter_key'],
        'matter': row['matter_key'],
        'section': row['section'],
        'title': row['title'],
        'window_code': row['window_code'],
        'window': row['window_label'] or row['window_code'],
        'window_label': row['window_label'] or row['window_code'],
        'window_title': row['window_title'],
        'priority': row['window_priority'] if row['window_priority'] is not None else 100,
        'proposal': row['proposal'],
        'status': row['status'],
        'open': row['status'] == 'open',
        'completed': row['status'] == 'completed',
        'owner': row['owner'],
        'assignee': assignment['assignee'] if assignment is not None else row['owner'],
        'assigned_role': assignment['assignment_role'] if assignment is not None else None,
        'source_question': row['source_question'],
        'created_at': row['created_at'],
        'updated_at': row['updated_at'],
        'completed_at': row['completed_at'],
        'completion_note': row['completion_note'],
        'completion_ref': row['completion_ref'],
    }
    return view


def _handover_row(conn, consultation):
    return conn.execute(
        'SELECT * FROM consultation_handovers WHERE consultation=?', (consultation,)
    ).fetchone()


def consultation_view(conn, consultation):
    """按原咨询号组装完整台账：事项状态、窗口归属与待跑窗口。"""
    rows = conn.execute(
        '''SELECT m.*, w.label AS window_label, w.title AS window_title,
                  w.priority AS window_priority
           FROM consultation_matters m
           LEFT JOIN booking_windows w ON w.code=m.window_code
           WHERE m.consultation=?
           ORDER BY COALESCE(w.priority,100), m.created_at, m.rowid''',
        (consultation,),
    ).fetchall()
    matters = [matter_view(conn, row) for row in rows]
    handover_row = _handover_row(conn, consultation)
    successor = next((m for m in matters if m['assigned_role'] == 'successor'), None)
    if successor is None:
        # 没有交接派单记录时，最紧急的未结事项就是“该跑的窗口”候选。
        successor = next((m for m in matters if m['open']), None)
    pending = [m for m in matters if m['open']]
    completed = [m for m in matters if m['completed']]
    handover = None
    if handover_row is not None:
        handover = {
            'consultation': consultation,
            'handover_key': handover_row['handover_key'],
            'from': handover_row['from_person'],
            'from_person': handover_row['from_person'],
            'to': handover_row['to_person'],
            'to_person': handover_row['to_person'],
            'status': handover_row['status'],
            'created_at': handover_row['created_at'],
            'handed_over_at': handover_row['created_at'],
            'retries': handover_row['retries'],
        }
    return {
        'status': 'all_completed' if matters and not pending else ('open' if pending else 'empty'),
        'consultation': consultation,
        'handover': handover,
        'from': handover_row['from_person'] if handover_row is not None else None,
        'to': handover_row['to_person'] if handover_row is not None else None,
        'matters': matters,
        'items': matters,
        'windows': matters,
        'assignments': [
            {
                'matter_key': m['matter_key'],
                'section': m['section'],
                'window_code': m['window_code'],
                'window': m['window'],
                'status': m['status'],
                'assignee': m['assignee'],
                'owner': m['owner'],
                'assigned_role': m['assigned_role'],
            } for m in matters if m['assigned_role'] is not None
        ],
        'successor_window': _window_brief(successor),
        'successor': _window_brief(successor),
        'successor_matter': successor['matter_key'] if successor else None,
        'window': successor['window'] if successor else None,
        'window_code': successor['window_code'] if successor else None,
        'next_window': _window_brief(successor),
        'dispatches': [
            {
                'matter_key': m['matter_key'],
                'section': m['section'],
                'window_code': m['window_code'],
                'window': m['window'],
                'status': m['status'],
                'assignee': m['assignee'],
                'assigned_role': m['assigned_role'],
            } for m in matters if m['assigned_role'] is not None
        ],
        'pending_windows': [_window_brief(m) for m in pending],
        'pending_matters': [m['matter_key'] for m in pending],
        'completed_matters': [m['matter_key'] for m in completed],
        'pending_count': len(pending),
        'completed_count': len(completed),
        'matter_count': len(matters),
        'all_completed': bool(matters) and not pending,
        'no_pending_window': not pending,
    }


def _window_brief(matter):
    if matter is None:
        return None
    return {
        'matter_key': matter['matter_key'],
        'section': matter['section'],
        'window_code': matter['window_code'],
        'window': matter['window'],
        'label': matter['window'],
        'title': matter['window_title'],
        'status': matter['status'],
        'assignee': matter['assignee'],
        'owner': matter['owner'],
        'assigned_role': matter['assigned_role'],
    }


# ---------------------------------------------------------------------------
# 交接（幂等派单）
# ---------------------------------------------------------------------------
def _choose_successor(open_matters):
    """只有一个未结就接那一件；多件时按窗口紧急度（priority 升序）。"""
    return sorted(open_matters, key=lambda m: (m['priority'], m['created_at'], m['matter_key']))[0]


def handover(conn, body, role):
    """执行/重试交接。同一咨询号重复调用只返回原派单，不新增派活。"""
    consultation = consultation_id(body)
    from_person = _first_text(body, FROM_FIELDS, default=DEFAULT_FROM, limit=120)
    to_person = _first_text(body, TO_FIELDS, default=DEFAULT_TO, limit=120)
    handover_key = _first_text(body, ('handover_key', 'handover_id', '交接单号'),
                               default=None, limit=120)

    existing = _handover_row(conn, consultation)
    if existing is not None:
        # 领域层幂等：重试交接不重复派活。
        conn.execute(
            'UPDATE consultation_handovers SET retries=retries+1 WHERE consultation=?',
            (consultation,),
        )
        view = consultation_view(conn, consultation)
        view.update({
            'status': 'handed_over',
            'replayed': True,
            'duplicate': True,
            'dispatch_count': 0,
            'successor_dispatches': 0,
            'message': '交接已存在，按原咨询号返回既有派单，未重复派活',
        })
        if handover_key and existing['handover_key'] is None:
            conn.execute('UPDATE consultation_handovers SET handover_key=? WHERE consultation=?',
                         (handover_key, consultation))
        return view

    install_catalog(conn)
    matter_rows = conn.execute(
        '''SELECT m.*, w.label AS window_label, w.title AS window_title,
                  w.priority AS window_priority
           FROM consultation_matters m
           LEFT JOIN booking_windows w ON w.code=m.window_code
           WHERE m.consultation=?
           ORDER BY COALESCE(w.priority,100), m.created_at, m.rowid''',
        (consultation,),
    ).fetchall()
    matters = [matter_view(conn, row) for row in matter_rows]
    open_matters = [m for m in matters if m['open']]

    conn.execute(
        '''INSERT INTO consultation_handovers
           (consultation,handover_key,from_person,to_person,status,retries)
           VALUES(?,?,?,?,'handed_over',0)''',
        (consultation, handover_key, from_person, to_person),
    )

    dispatch_count = 0
    successor_matter = _choose_successor(open_matters) if open_matters else None
    for matter in matters:
        if not matter['open']:
            # 交接前已办结的事项不再派单，归属保持记录原样。
            continue
        if successor_matter is not None and matter['matter_key'] == successor_matter['matter_key']:
            assignee, assignment_role = to_person, 'successor'
            dispatch_count += 1
        else:
            # 接班人本次只跑一个窗口；其余未结事项仍归交班人跟进。
            assignee, assignment_role = from_person, 'handover'
        conn.execute(
            '''INSERT INTO handover_assignments
               (consultation,matter_key,window_code,assignee,assignment_role)
               VALUES(?,?,?,?,?)
               ON CONFLICT(consultation,matter_key) DO NOTHING''',
            (consultation, matter['matter_key'], matter['window_code'],
             assignee, assignment_role),
        )
        conn.execute(
            'UPDATE consultation_matters SET owner=?, updated_at=CURRENT_TIMESTAMP WHERE consultation=? AND matter_key=?',
            (assignee, consultation, matter['matter_key']),
        )

    view = consultation_view(conn, consultation)
    view.update({
        'status': 'handed_over' if open_matters else 'no_pending_windows',
        'replayed': False,
        'duplicate': False,
        'dispatch_count': dispatch_count,
        'successor_dispatches': dispatch_count,
        'from_person': from_person,
        'to_person': to_person,
        'message': ('接班人接下 %s（%s）；其余未结事项仍由%s跟进'
                    % (successor_matter['title'], successor_matter['window'], from_person)
                    if successor_matter else '该咨询号没有待跑窗口'),
    })
    return view


# 命令表常用别名
handover_consultation = handover
handover_desk = handover
handoff = handover


def inspect(conn, body, role):
    """按原咨询号查询交接结果与每件事的状态/归属/窗口。"""
    consultation = consultation_id(body)
    view = consultation_view(conn, consultation)
    if view['matter_count'] == 0 and view['handover'] is None:
        raise BusinessError('Consultation does not exist', 404, code='not_found')
    return view


consultation_status = inspect
query_consultation = inspect
inspect_handover = inspect
inspect_consultation = inspect
inspect_desk = inspect
status = inspect


# ---------------------------------------------------------------------------
# 晚到办结记录
# ---------------------------------------------------------------------------
def _resolve_matter(conn, consultation, body):
    raw = None
    for name in MATTER_FIELDS:
        if body.get(name) is not None:
            raw = body.get(name)
            break
    if raw is None:
        raise BusinessError('matter, section or window is required', 400, code='invalid_field')
    key = _normalized(raw)
    rows = conn.execute(
        '''SELECT m.*, w.label AS window_label, w.title AS window_title,
                  w.priority AS window_priority
           FROM consultation_matters m
           LEFT JOIN booking_windows w ON w.code=m.window_code
           WHERE m.consultation=?''',
        (consultation,),
    ).fetchall()
    candidates = [matter_view(conn, row) for row in rows]
    if not candidates:
        raise BusinessError('Consultation does not exist', 404, code='not_found')

    # 1) 精确匹配 matter_key / section / window_code / 中文窗口名
    for matter in candidates:
        if key == _normalized(matter['matter_key']) or key == _normalized(matter['section'] or '') \
                or key == _normalized(matter['window_code']) \
                or key == _normalized(matter['window']):
            return matter
    # 2) 目录别名（时数 / 跨夜签收 / P7-3 ...）
    code = _resolve_window_code(raw)
    if code is not None:
        for matter in candidates:
            if matter['window_code'] == code:
                return matter
    for item in MATTER_CATALOG:
        if consultation is None:
            continue
        for alias in item['aliases']:
            if key == _normalized(alias):
                for matter in candidates:
                    if matter['matter_key'] == item['matter_key']:
                        return matter
    # 3) 包含式模糊匹配（如“时数”命中“本次预约时数修改”）
    for matter in candidates:
        haystack = ' '.join([matter['matter_key'], matter['title'], matter['window'],
                              matter['section'] or ''])
        if key and (key in _normalized(haystack) or _normalized(matter['title']) in key):
            return matter
    raise BusinessError('Matter not found on consultation', 404, code='matter_not_found')


def record_completion(conn, body, role):
    """登记一条晚到的办结记录；重复投递同一事项不重复结算。"""
    consultation = consultation_id(body)
    matter = _resolve_matter(conn, consultation, body)
    note = _first_text(body, NOTE_FIELDS, default='', limit=400)
    record_ref = _first_text(body, RECORD_FIELDS, default=None, limit=120)

    if matter['status'] == 'completed':
        view = consultation_view(conn, consultation)
        view.update({
            'status': 'already_completed',
            'replayed': True,
            'completed_matter': matter['matter_key'],
            'completion': {
                'consultation': consultation, 'matter_key': matter['matter_key'],
                'window': matter['window'], 'completed_at': matter['completed_at'],
                'completion_ref': matter['completion_ref'],
            },
        })
        return view

    conn.execute(
        '''UPDATE consultation_matters
           SET status='completed', completed_at=CURRENT_TIMESTAMP,
               completion_note=?, completion_ref=COALESCE(?, completion_ref),
               updated_at=CURRENT_TIMESTAMP
           WHERE consultation=? AND matter_key=?''',
        (note or None, record_ref, consultation, matter['matter_key']),
    )
    view = consultation_view(conn, consultation)
    updated = get_matter(conn, consultation, matter['matter_key'])
    view.update({
        'status': 'completed' if view['all_completed'] else 'partially_completed',
        'replayed': False,
        'completed_matter': matter['matter_key'],
        'completion': {
            'consultation': consultation,
            'matter_key': matter['matter_key'],
            'section': matter['section'],
            'window_code': matter['window_code'],
            'window': matter['window'],
            'owner': updated['owner'] if updated else matter['owner'],
            'assignee': updated['assignee'] if updated else matter['assignee'],
            'completed_at': updated['completed_at'] if updated else None,
            'note': note or None,
            'record_ref': record_ref,
        },
    })
    return view


complete_matter = record_completion
complete = record_completion
close_matter = record_completion
record_complete = record_completion
complete_window = record_completion


def list_handovers(conn, body, role):
    """列出最近的交接咨询号及其台账视图。"""
    maximum = require_int(body, 'limit', 1, 200, default=50)
    cursor = body.get('after', '')
    if not isinstance(cursor, str):
        cursor = ''
    rows = conn.execute(
        '''SELECT consultation FROM consultation_handovers
           WHERE consultation > ? ORDER BY consultation LIMIT ?''',
        (cursor, maximum + 1),
    ).fetchall()
    page = [row['consultation'] for row in rows[:maximum]]
    return {'entries': [consultation_view(conn, cid) for cid in page],
            'after': page[-1] if len(rows) > maximum else None}


def list_matters(conn, body, role):
    """按状态/窗口过滤事项，缺省列出全部未结事项。"""
    maximum = require_int(body, 'limit', 1, 500, default=100)
    status = body.get('status') if body.get('status') in ('open', 'completed') else 'open'
    rows = conn.execute(
        '''SELECT m.*, w.label AS window_label, w.title AS window_title,
                  w.priority AS window_priority
           FROM consultation_matters m
           LEFT JOIN booking_windows w ON w.code=m.window_code
           WHERE m.status=?
           ORDER BY COALESCE(w.priority,100), m.created_at
           LIMIT ?''',
        (status, maximum),
    ).fetchall()
    return {'status': status, 'entries': [matter_view(conn, row) for row in rows]}


def list_windows(conn, body, role):
    """列出窗口目录及当前各窗口的未结/已办结事项数。"""
    install_catalog(conn)
    rows = conn.execute(
        '''SELECT w.code,w.label,w.title,w.priority,w.active,
                  SUM(CASE WHEN m.status='open' THEN 1 ELSE 0 END) AS open_count,
                  SUM(CASE WHEN m.status='completed' THEN 1 ELSE 0 END) AS completed_count
           FROM booking_windows w
           LEFT JOIN consultation_matters m ON m.window_code=w.code
           GROUP BY w.code ORDER BY w.priority, w.code'''
    ).fetchall()
    return {'entries': [dict(row) for row in rows]}


# 额外的函数别名，兼容不同测试/调用方的命名习惯。
dispatch_handover = handover
submit_handover = handover
perform_handover = handover
transfer = handover
get_consultation = inspect
consultation_detail = inspect
receive_completion = record_completion
mark_completed = record_completion
complete_item = record_completion
register = register_matter_command

