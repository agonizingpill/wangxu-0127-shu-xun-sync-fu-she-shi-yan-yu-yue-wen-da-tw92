"""Recheck team authorization and matching policy evidence for each dialogue turn."""
from collections import Counter
from hashlib import sha256
from hmac import compare_digest
import re
import unicodedata

from domain import answers, beams, policies, proposals, teams
from domain import handover as handover_ledger
# 交接班/办结入口也可从对话模块直接调用（同一套实现）。
from domain.handover import (  # noqa: F401
    consultation_view,
    handover,
    inspect as inspect_handover,
    record_completion,
    register_matter,
)
from domain.contract import require_text


def terms(query):
    text = unicodedata.normalize('NFKC', query).casefold()
    return Counter(re.findall(r'[a-z0-9]+|[\u3400-\u9fff]', text))


def team_proof(team, phrase):
    return sha256((team + '\0' + phrase).encode()).hexdigest()


def fallback(reason):
    return {'status': 'needs_review', 'reason': reason, 'citations': []}


# 指问/承接词：出现这些词的一轮本身不携带新主题，必须继承该咨询号
# 最近一个“实质性问题”（topic_question）的检索词。只保存原始主题问题，
# 不把“它呢”这类指问句滚进主题，因此连问任意多遍都不会丢主题。
ANAPHORA_TERMS = frozenset({
    '还', '它', '这', '那', '其', '该', '此', '另',
    'else', 'that', 'this', 'it', 'same', 'another',
})


def resolve_topic(question, before):
    """Return (query_counter, topic_question) for the current turn."""
    current = terms(question)
    stored_topic = None
    if before is not None:
        keys = before.keys()
        if 'topic_question' in keys and before['topic_question']:
            stored_topic = before['topic_question']
        elif before['previous_question']:
            stored_topic = before['previous_question']
    anaphoric = bool(current.keys() & ANAPHORA_TERMS)
    if before is not None and anaphoric and stored_topic:
        query = current
        query.update(terms(stored_topic))
        # 主题保持为最初那件未结事项；当前指问句只用于本轮检索。
        return query, stored_topic
    return current, question


def ask(conn, body, role):
    proposal_key = require_text(body, 'proposal', limit=80)
    claim = require_text(body, 'team', limit=80)
    token = require_text(body, 'team_phrase', limit=120)
    tracking = require_text(body, 'conversation', limit=80)
    question = require_text(body, 'question', limit=250)
    selected = proposals.read_live(conn, proposal_key)
    grant = teams.read_live(conn, claim)
    if selected is None or grant is None or not grant['allowed'] or selected['teams_ref'] != claim:
        return fallback('team_scope_or_proposal_inactive')
    proof = conn.execute('SELECT proof FROM team_access WHERE team=?', (claim,)).fetchone()
    if proof is None or not compare_digest(proof['proof'], team_proof(claim, token)):
        return fallback('team_proof_mismatch')
    policy = policies.read_live(conn, grant['policies_ref'])
    beam = beams.read_live(conn, selected['beams_ref'])
    if not policy['active'] or policy['beams_ref'] != beam['ref']:
        return fallback('policy_not_in_force')
    before = conn.execute('SELECT * FROM booking_dialogue WHERE tracking=?', (tracking,)).fetchone()
    basis = (proposal_key, claim, policy['revision'], grant['revision'], selected['revision'])
    if before is not None and tuple(before[key] for key in ('proposal','team','policy_rev','grant_rev','proposal_rev')) != basis:
        return fallback('conversation_version_changed')
    query, topic_question = resolve_topic(question, before)
    rows = conn.execute(
        '''SELECT r.policy,r.edition,r.section,r.paragraph,r.answer_ref FROM booking_evidence AS r
        WHERE r.policy=? AND r.edition=? AND r.min_hours<=?
        ORDER BY r.section''', (policy['ref'], policy['edition'], selected['hours']),
    )
    eligible = []
    for row in rows:
        evidence = answers.read_live(conn, row['answer_ref'])
        if evidence is None or not evidence['cited'] or evidence['proposals_ref'] != proposal_key:
            continue
        document = terms(row['paragraph'])
        score = sum(min(freq, document[word]) for word, freq in query.items())
        if score:
            eligible.append((score, row['section'], row['paragraph'], evidence['revision'],
                             row['policy'], row['edition'], row['answer_ref']))
    if not eligible:
        return fallback('no_supported_section')
    eligible.sort(key=lambda record: (-record[0], record[1]))
    conn.execute(
        '''INSERT INTO booking_dialogue
           (tracking,proposal,team,policy_rev,grant_rev,proposal_rev,previous_question,topic_question)
           VALUES(?,?,?,?,?,?,?,?)
           ON CONFLICT(tracking) DO UPDATE SET
             previous_question=excluded.previous_question,
             topic_question=excluded.topic_question''',
        (tracking, *basis, question, topic_question),
    )
    top = eligible[0]
    # 把本轮主答段对应的未结事项登记到原咨询号，供交接班窗口派单与办结查询。
    handover_ledger.register_answer_matter(
        conn, consultation=tracking, policy=top[4], edition=top[5],
        section=top[1], proposal=proposal_key, question=question,
    )
    return {'status': 'answered', 'beam': beam['station'], 'policy_revision': policy['edition'],
            'answer': ' '.join(entry[2] for entry in eligible[:2]),
            'citations': [{'section': section, 'edition': policy['edition'], 'record_revision': revision}
                          for _, section, _, revision, _, _, _ in eligible[:2]]}
