"""重复指问的主题继承与 100 咨询号 × 32 次“它呢”的时延契约。"""
import statistics
import time

from tests.support import BusinessCase
from domain import answers, booking_dialogue, proposals


ASK_BODY = {
    'proposal': 'proposal-7',
    'team': 'team-7',
    'team_phrase': 'demo-group-7',
    'question': '怎么填预约时数？',
}


class DialogueTopicTests(BusinessCase):
    kind = 'answers'

    def ask(self, conversation, question):
        return booking_dialogue.ask(
            self.conn,
            {**ASK_BODY, 'conversation': conversation, 'question': question},
            'viewer',
        )

    def test_two_consecutive_it_questions_keep_hours_topic(self):
        first = self.ask('chat-repeat', '怎么填预约时数？')
        self.assertEqual(first['status'], 'answered')
        self.assertEqual(first['citations'][0]['section'], 'P7-3')
        # 叙事中的缺陷：连问两遍“它呢”，第二遍曾接不上时数。
        for turn in range(1, 4):
            followup = self.ask('chat-repeat', '它呢')
            self.assertEqual(
                followup['status'], 'answered',
                msg=f'turn {turn} failed: {followup}',
            )
            self.assertEqual(followup['citations'][0]['section'], 'P7-3')
            self.assertEqual(followup['citations'], first['citations'])

    def test_arbitrary_repeated_anaphors_never_drift(self):
        self.ask('chat-forever', '预约时数怎么填')
        for _ in range(32):
            result = self.ask('chat-forever', '它呢')
            self.assertEqual(result['status'], 'answered')
            self.assertEqual(result['citations'][0]['section'], 'P7-3')

    def make_eight_hour_proposal(self):
        # P7-4 跨夜段 min_hours=8，需要八小时提案才会进入候选。
        proposals.apply(self.conn, {
            'ref': 'proposal-7', 'team_key': 'team-7', 'beam_key': 'beam-7',
            'hours': 8, 'teams': 'team-7', 'beams': 'beam-7',
            'expected_revision': 1, 'source': 'eight-hour proposal',
        }, 'operator')
        answers.apply(self.conn, {
            'ref': 'answer-7', 'proposal_key': 'proposal-7', 'evidence': 'P7-3',
            'cited': True, 'proposals': 'proposal-7',
            'expected_revision': 1, 'source': 'repin answer',
        }, 'operator')

    def test_new_subject_switches_topic(self):
        self.make_eight_hour_proposal()
        self.ask('chat-switch', '怎么填预约时数？')
        crossnight = self.ask('chat-switch', '跨夜签收需要什么手续')
        self.assertEqual(crossnight['status'], 'answered')
        self.assertEqual(crossnight['citations'][0]['section'], 'P7-4')
        # 新主题之后再问“它呢”，继承的是跨夜签收而不是旧时数。
        again = self.ask('chat-switch', '它呢')
        self.assertEqual(again['status'], 'answered')
        self.assertEqual(again['citations'][0]['section'], 'P7-4')

    def test_hundred_conversations_thirty_two_followups_sla(self):
        durations = []
        functional_failures = 0
        total = 0
        for number in range(100):
            conversation = f'perf-consult-{number:03d}'
            opening = self.ask(conversation, '怎么填预约时数？')
            self.assertEqual(opening['citations'][0]['section'], 'P7-3')
            for _ in range(32):
                started = time.perf_counter()
                result = self.ask(conversation, '它呢')
                durations.append((time.perf_counter() - started) * 1000.0)
                total += 1
                if result['status'] != 'answered' or result['citations'][0]['section'] != 'P7-3':
                    functional_failures += 1
        under_sla = sum(d < 6.0 for d in durations)
        ratio = under_sla / len(durations)
        ordered = sorted(durations)
        self.assertEqual(total, 3200)
        self.assertEqual(functional_failures, 0, 'every follow-up must stay on the hours section')
        self.assertGreaterEqual(ratio, 0.95,
                                msg=f'only {ratio:.2%} follow-ups under 6ms; '
                                    f'median={statistics.median(durations):.3f}ms '
                                    f'p95={ordered[int(0.95 * len(ordered))]:.3f}ms '
                                    f'max={ordered[-1]:.3f}ms')
