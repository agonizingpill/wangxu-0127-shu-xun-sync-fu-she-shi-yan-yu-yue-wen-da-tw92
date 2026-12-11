"""原咨询号交接班：窗口路由、幂等重试、晚到办结与归属保持。"""
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from tests.support import BusinessCase
from domain import answers, booking_dialogue, handover, proposals
from runtime import dispatch, storage


def ask_hours(conn, conversation, question='怎么填预约时数？'):
    return booking_dialogue.ask(conn, {
        'proposal': 'proposal-7', 'team': 'team-7',
        'team_phrase': 'demo-group-7',
        'conversation': conversation, 'question': question,
    }, 'viewer')


class HandoverDeskTests(BusinessCase):
    kind = 'answers'

    def make_eight_hour_proposal(self):
        """八小时提案让 P7-4（min_hours=8）同时可答；并把回执重核到新版次。"""
        proposal = proposals.apply(self.conn, {
            'ref': 'proposal-7', 'team_key': 'team-7', 'beam_key': 'beam-7',
            'hours': 8, 'teams': 'team-7', 'beams': 'beam-7',
            'expected_revision': 1, 'source': 'eight-hour proposal',
        }, 'operator')
        self.assertEqual(proposal['hours'], 8)
        answers.apply(self.conn, {
            'ref': 'answer-7', 'proposal_key': 'proposal-7', 'evidence': 'P7-3',
            'cited': True, 'proposals': 'proposal-7',
            'expected_revision': 1, 'source': 'repin answer to rev 2',
        }, 'operator')

    def test_two_matters_assign_urgent_scheduling_window_to_successor(self):
        self.make_eight_hour_proposal()
        hours = ask_hours(self.conn, 'consult-1')
        crossnight = ask_hours(self.conn, 'consult-1', '跨夜签收怎么办？')
        self.assertEqual(hours['citations'][0]['section'], 'P7-3')
        self.assertEqual(crossnight['citations'][0]['section'], 'P7-4')

        view = handover.inspect(self.conn, {'conversation': 'consult-1'}, 'operator')
        self.assertEqual({m['matter_key'] for m in view['matters']},
                         {'hours-change', 'crossnight-sign'})
        self.assertTrue(all(m['status'] == 'open' for m in view['matters']))

        result = handover.handover(self.conn, {
            'conversation': 'consult-1',
            'from': '交班人老周', 'to': '接班人小吴',
        }, 'operator')

        # 接班人只跑一个窗口：赶本次改时数 -> 排班室（最紧急）。
        self.assertEqual(result['successor_window']['window'], '排班室')
        self.assertEqual(result['successor_window']['matter_key'], 'hours-change')
        self.assertEqual(result['window'], '排班室')
        self.assertEqual(result['dispatch_count'], 1)

        by_key = {m['matter_key']: m for m in result['matters']}
        self.assertEqual(by_key['hours-change']['window'], '排班室')
        self.assertEqual(by_key['hours-change']['assigned_role'], 'successor')
        self.assertEqual(by_key['hours-change']['assignee'], '接班人小吴')
        # 另一件跨夜签收（值班室）仍归交班人。
        self.assertEqual(by_key['crossnight-sign']['window'], '值班室')
        self.assertEqual(by_key['crossnight-sign']['assigned_role'], 'handover')
        self.assertEqual(by_key['crossnight-sign']['assignee'], '交班人老周')

        # 凭原咨询号查询得到同样结论。
        queried = handover.inspect(self.conn, {'consultation': 'consult-1'}, 'viewer')
        self.assertEqual(queried['successor_window']['window'], '排班室')
        self.assertEqual(queried['from'], '交班人老周')
        self.assertEqual(queried['to'], '接班人小吴')
        self.assertEqual(queried['pending_count'], 2)

    def test_single_open_matter_is_taken_by_successor(self):
        self.make_eight_hour_proposal()
        ask_hours(self.conn, 'consult-solo', '跨夜签收怎么办理？')
        result = handover.handover(self.conn, {
            'conversation': 'consult-solo', 'from_person': '老周', 'to_person': '小吴',
        }, 'operator')
        self.assertEqual(result['dispatch_count'], 1)
        self.assertEqual(result['successor_window']['window'], '值班室')
        self.assertEqual(result['successor_window']['matter_key'], 'crossnight-sign')
        self.assertEqual(result['matters'][0]['assignee'], '小吴')

    def test_retry_handover_does_not_duplicate_dispatch(self):
        ask_hours(self.conn, 'consult-retry')
        body = {'conversation': 'consult-retry', 'from': '老周', 'to': '小吴'}
        first = handover.handover(self.conn, body, 'operator')
        second = handover.handover(self.conn, body, 'operator')
        third = handover.handover(self.conn, {**body, 'to': '小吴'}, 'operator')

        self.assertFalse(first['replayed'])
        self.assertTrue(second['replayed'])
        self.assertEqual(second['dispatch_count'], 0)
        self.assertTrue(third['duplicate'])
        handover_rows = self.conn.execute(
            'SELECT COUNT(*) c FROM consultation_handovers WHERE consultation=?',
            ('consult-retry',),
        ).fetchone()['c']
        assignment_rows = self.conn.execute(
            'SELECT COUNT(*) c FROM handover_assignments WHERE consultation=?',
            ('consult-retry',),
        ).fetchone()['c']
        successor_rows = self.conn.execute(
            "SELECT COUNT(*) c FROM handover_assignments WHERE consultation=? AND assignment_role='successor'",
            ('consult-retry',),
        ).fetchone()['c']
        self.assertEqual(handover_rows, 1)
        self.assertEqual(assignment_rows, 1)
        self.assertEqual(successor_rows, 1)
        # 第一次重试（second）后重试计数为 1，第三次调用后为 2。
        self.assertEqual(second['handover']['retries'], 1)
        self.assertEqual(third['handover']['retries'], 2)

    def test_late_completion_updates_original_number_and_keeps_owner(self):
        self.make_eight_hour_proposal()
        ask_hours(self.conn, 'consult-late')
        ask_hours(self.conn, 'consult-late', '跨夜签收怎么办？')
        handover.handover(self.conn, {
            'conversation': 'consult-late', 'from': '交班人老周', 'to': '接班人小吴',
        }, 'operator')

        # 交接后收到一条晚到的办结记录：值班室跨夜签收办完。
        completed = handover.record_completion(self.conn, {
            'conversation': 'consult-late', 'matter': '值班室',
            'note': '夜班已完成签收', 'record_id': 'late-record-1',
        }, 'operator')
        self.assertEqual(completed['status'], 'partially_completed')
        self.assertEqual(completed['completed_matters'], ['crossnight-sign'])
        self.assertEqual(completed['pending_matters'], ['hours-change'])
        remaining = next(m for m in completed['matters'] if m['matter_key'] == 'hours-change')
        self.assertEqual(remaining['status'], 'open')
        self.assertEqual(remaining['window'], '排班室')
        # 余下的仍由原定的接班人跟进，没有因为办结而改派。
        self.assertEqual(remaining['assignee'], '接班人小吴')
        self.assertEqual(remaining['assigned_role'], 'successor')
        self.assertEqual(completed['pending_windows'][0]['window'], '排班室')

        # 同一条办结记录重试：幂等，不重复结算。
        again = handover.record_completion(self.conn, {
            'conversation': 'consult-late', 'matter_key': 'crossnight-sign',
            'record_id': 'late-record-1',
        }, 'operator')
        self.assertTrue(again['replayed'])
        done_rows = self.conn.execute(
            "SELECT COUNT(*) c FROM consultation_matters WHERE consultation=? AND status='completed'",
            ('consult-late',),
        ).fetchone()['c']
        self.assertEqual(done_rows, 1)

        # 重试交接依然不重复派活，且能查到哪件已办完。
        retry_ho = handover.handover(self.conn, {
            'conversation': 'consult-late', 'from': '交班人老周', 'to': '接班人小吴',
        }, 'operator')
        self.assertTrue(retry_ho['replayed'])
        self.assertEqual(retry_ho['completed_matters'], ['crossnight-sign'])
        self.assertEqual(retry_ho['pending_matters'], ['hours-change'])
        self.assertEqual(
            self.conn.execute('SELECT COUNT(*) c FROM handover_assignments WHERE consultation=?',
                              ('consult-late',)).fetchone()['c'], 2)

        # 另一件也办结后，原号下没有待跑窗口。
        final = handover.record_completion(self.conn, {
            'consultation': 'consult-late', 'section': 'P7-3',
        }, 'operator')
        self.assertEqual(final['status'], 'completed')
        self.assertTrue(final['all_completed'])
        self.assertEqual(final['pending_windows'], [])
        self.assertEqual(final['pending_count'], 0)
        self.assertEqual(final['completed_count'], 2)

    def test_completion_unknown_matter_is_404(self):
        ask_hours(self.conn, 'consult-missing')
        with self.assertRaises(Exception) as ctx:
            handover.record_completion(self.conn, {
                'conversation': 'consult-missing', 'matter': '不存在的窗口',
            }, 'operator')
        self.assertEqual(getattr(ctx.exception, 'status', None), 404)

    def test_explicit_register_and_window_lists(self):
        registered = handover.register_matter_command(self.conn, {
            'conversation': 'consult-custom', 'matter_key': 'custom-a',
            'title': '自定义窗口事项', 'window': '三号窗口', 'owner': '甲',
        }, 'operator')
        self.assertEqual(registered['status'], 'registered')
        self.assertEqual(registered['matter']['window'], '三号窗口')
        self.assertEqual(registered['matter']['window_code'], '三号窗口')

        windows = handover.list_windows(self.conn, {}, 'viewer')
        codes = {entry['code']: entry for entry in windows['entries']}
        self.assertIn('scheduling', codes)
        self.assertIn('duty', codes)
        self.assertEqual(codes['scheduling']['label'], '排班室')

        matters = handover.list_matters(self.conn, {'status': 'open'}, 'viewer')
        self.assertIn('custom-a', [m['matter_key'] for m in matters['entries']])

        handover.handover(self.conn, {'conversation': 'consult-custom', 'to': '乙'}, 'operator')
        listed = handover.list_handovers(self.conn, {'limit': 10}, 'operator')
        self.assertIn('consult-custom', [entry['consultation'] for entry in listed['entries']])

        done = handover.record_completion(self.conn, {
            'conversation': 'consult-custom', 'matter': '自定义',
        }, 'operator')
        self.assertTrue(done['all_completed'])
        self.assertEqual(done['pending_windows'], [])


class DispatchIdempotencyTests(unittest.TestCase):
    """经 dispatch/CLI 入口的重试：幂等键与领域幂等双层保护。"""

    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.path = str(Path(self.directory) / 'desk.sqlite3')
        with storage.transaction(self.path) as conn:
            from domain.seed import seed
            seed(conn)
        self.ask_body = {
            'proposal': 'proposal-7', 'team': 'team-7',
            'team_phrase': 'demo-group-7', 'conversation': 'dispatch-consult',
            'question': '怎么填预约时数？',
        }
        dispatch.invoke('ask-beam-booking', self.ask_body, 'viewer', self.path)

    def assignment_count(self):
        with storage.transaction(self.path, write=False) as conn:
            return conn.execute(
                'SELECT COUNT(*) c FROM handover_assignments WHERE consultation=?',
                ('dispatch-consult',),
            ).fetchone()['c']

    def test_idempotency_key_retry_returns_cached_handover(self):
        body = {'conversation': 'dispatch-consult', 'from': '老周', 'to': '小吴'}
        first = dispatch.invoke('handover', body, 'operator', self.path, request_key='ho-key-1')
        second = dispatch.invoke('handover', body, 'operator', self.path, request_key='ho-key-1')
        self.assertEqual(first['successor_window']['window'], '排班室')
        self.assertEqual(second, first)
        self.assertEqual(self.assignment_count(), 1)

    def test_retry_without_key_is_domain_idempotent(self):
        body = {'conversation': 'dispatch-consult', 'from': '老周', 'to': '小吴'}
        first = dispatch.invoke('handover', body, 'operator', self.path)
        second = dispatch.invoke('handover', body, 'operator', self.path)
        self.assertFalse(first['replayed'])
        self.assertTrue(second['replayed'])
        self.assertEqual(self.assignment_count(), 1)

    def test_cli_call_works_with_chinese_command_alias(self):
        body = {'conversation': 'dispatch-consult', 'to': '接班人'}
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = __import__('app').main([
                '--database', self.path, 'call', '交接',
                '--role', 'operator', '--body', json.dumps(body, ensure_ascii=False),
            ])
        self.assertEqual(rc, 0)
        outcome = json.loads(buf.getvalue())
        self.assertEqual(outcome['successor_window']['window'], '排班室')

    def test_command_table_exposes_all_aliases(self):
        commands = dispatch.list_for('operator')
        for name in ('handover', 'inspect-handover', 'record-completion',
                     'consultation', 'list-windows', 'complete-matter'):
            self.assertIn(name, commands)
