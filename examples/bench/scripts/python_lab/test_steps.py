"""在 Python 工程工具中选择 scripts/python_lab 作为测试目录。"""
import unittest

from demo import scan
from step_math import nearest_step


class StepTests(unittest.TestCase):
    def test_negative_angle(self):
        self.assertEqual(nearest_step(-1.6, 1.0), -2.0)

    def test_halfway_to_even(self):
        self.assertEqual(nearest_step(0.5, 1.0), 0.0)
        self.assertEqual(nearest_step(1.5, 1.0), 2.0)

    def test_grid(self):
        self.assertAlmostEqual(scan(2.0), 1.0)
        self.assertAlmostEqual(scan(0.5), 0.2)

    def test_invalid_spacing(self):
        for step in (0.0, -0.1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                nearest_step(1.0, step)


if __name__ == "__main__":
    unittest.main()
