"""Synthetic arithmetic fixtures only. Not observations of a board."""
from pathlib import Path
import tempfile
import unittest

import power


class PowerTest(unittest.TestCase):
    def setUp(self):
        self.rows = [[t*1000000, phase, 3, 1+t, 4, 2] for t,phase in
                     zip([0,1,3,4,5], (*power.PHASES, 'stop'))]

    def test_irregular_phases(self):
        report = power.integrate(self.rows, 2000000)
        self.assertEqual(report['samples'], 5)
        phase = report['phases']['wake']
        self.assertEqual(phase['duration_us'], 2000000)
        self.assertEqual(phase['ats'], dict(mean_mA=3, peak_mA=4, mC=6, mJ=18))
        self.assertEqual(phase['uma'], dict(mean_mA=2, peak_mA=2, mC=4, mJ=16))

    def test_voltage_and_current_change(self):
        self.rows[1][2] = 4
        self.assertEqual(power.integrate(self.rows, 2000000)['phases']['idle']['ats']['mJ'], 5.5)

    def test_bad_samples(self):
        for index, bad in [(0,0), (1,''), (1,'unknown'), (2,0), (3,'NaN'), (4,'inf')]:
            with self.subTest(index=index, value=bad), self.assertRaises(ValueError):
                rows = [list(r) for r in self.rows]
                rows[1][index] = bad
                power.integrate(rows, 2000000)
        with self.assertRaises(ValueError):
            power.integrate(self.rows, 1999999)
        with self.assertRaises(ValueError):
            power.integrate(self.rows[:-1], 2000000)

    def test_single_rail_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            f = Path(directory)/'single.csv'
            f.write_text('timestamp_us,current_fA\n0,1234\n')
            with self.assertRaises(ValueError):
                power.report(f, 2000)


if __name__ == '__main__':
    unittest.main()
