import unittest
from math import inf, nan

from response import Command, Knot, Motion, Response

ZERO = Command(0, 0)
TABLE = [Knot(0, 0, 1), Knot(20, 0, 1)]


class TestResponse(unittest.TestCase):
  def test_constant_acceleration(self):
    model = Response(TABLE, 0, Motion(5, 0), ZERO)
    for _ in range(20):
      model.step(Command(2, 0), 0, .05)
    self.assertAlmostEqual(model.motion.speed, 7)
    self.assertAlmostEqual(model.motion.distance, 6)

  def test_interpolate_and_filter(self):
    table = [Knot(0, 1, 2, .001), Knot(10, 2, 3, .002), Knot(20, 0, 0)]
    model = Response(table, .1, Motion(5, 0), ZERO)
    sample = model.step(Command(2, 2000), .1, .1)
    self.assertAlmostEqual(sample.acceleration, 1.5 + 2.5 + 1.5 - .981)

  def test_speed_feedback(self):
    model = Response(TABLE, .2, Motion(5, 0), ZERO)
    for _ in range(100):
      model.step(Command(10 - model.motion.speed, 0), 0, .05)
    self.assertAlmostEqual(model.motion.speed, 10, delta=.02)

  def test_boundaries(self):
    for speed in (0, 20):
      model = Response(TABLE, 0, Motion(speed, 0), ZERO)
      self.assertEqual(model.step(ZERO, 0, .05).speed, speed)

  def test_rejection_keeps_filter_and_motion(self):
    model = Response(TABLE, 1, Motion(10, 0), ZERO)
    for command, grade, dt in [(Command(30, 0), 0, 1), (Command(nan, 0), 0, 1), (ZERO, inf, 1), (ZERO, 0, 0), (ZERO, 2, 1)]:
      with self.assertRaises(ValueError):
        model.step(command, grade, dt)
    self.assertEqual(model.step(ZERO, 0, 1), Motion(10, 0, 10))

  def test_invalid_parameters(self):
    for table in [[], TABLE[:1], TABLE[::-1], [TABLE[0]] * 2, [TABLE[0], Knot(20, nan, 1)]]:
      with self.assertRaises(ValueError):
        Response(table, .5, Motion(5, 0), ZERO)
    for tau in (nan, -1):
      with self.assertRaises(ValueError):
        Response(TABLE, tau, Motion(5, 0), ZERO)
