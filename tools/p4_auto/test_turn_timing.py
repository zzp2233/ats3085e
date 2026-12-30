import unittest

from turn_timing import timeline


class TurnTiming(unittest.TestCase):
    def events(self):
        for t, kind, key in [(0, 'task_started', ''), (1, 'custom_tool_call', 'a'),
                             (2, 'custom_tool_call', 'b'), (4, 'custom_tool_call_output', 'a'),
                             (5, 'custom_tool_call_output', 'b'), (7, 'task_complete', '')]:
            yield dict(timestamp=f'2026-12-30T08:00:0{t}.000Z',
                       payload=dict(type=kind, call_id=key, turn_id='12345678', input='private sample'))

    def test_overlap_and_redaction(self):
        rows, totals = timeline(self.events(), {'1234': {'label': 'L1'}})
        self.assertEqual(totals[0][3:9], [7, 2, 0, 4, 3, 2])
        self.assertEqual(sum(r[6]+r[7] for r in rows), 7)
        self.assertNotIn('private sample', str(rows))

    def test_missing_result(self):
        events = list(self.events())
        del events[4]
        with self.assertRaises(ValueError):
            timeline(events, {'1234': {'label': 'L1'}})

    def test_wrapper_and_desktop_wait(self):
        events = list(self.events())
        events[1]['payload'].update(input='eff_pipeline.py run --authorize ... tools.write_stdin')
        events[2]['payload'].update(name='wait', type='function_call')
        rows, totals = timeline(events, {'1234': {'label': 'L1'}})
        self.assertEqual(totals[0][4:6], [2, 1])
        self.assertEqual(rows[1][2], '等待原工具返回')
