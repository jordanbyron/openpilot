"""Offline, single-regime vehicle response model. No CAN or vehicle interfaces."""
from bisect import bisect_right
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class Motion:
  speed: float  # m/s
  acceleration: float  # m/s²
  distance: float = 0.0  # m


@dataclass(frozen=True)
class Command:
  demand: float
  rpm: float


@dataclass(frozen=True)
class Knot:
  """Affine response at one speed, using the same units as the supplied commands."""
  speed: float
  bias: float
  demand_gain: float
  rpm_gain: float = 0.0

  def acceleration(self, command: Command) -> float:
    return self.bias + self.demand_gain * command.demand + self.rpm_gain * command.rpm


class Response:
  """Roll forward one continuous interval, without reading future vehicle states.

  Supply a separate table and initial filtered command for each operating regime.
  The caller owns input support checks, including transitions and command limits.
  """
  def __init__(self, table: list[Knot], tau: float, motion: Motion, filtered: Command):
    self._table = tuple(table)
    self._speeds = tuple(row.speed for row in table)
    if len(table) < 2 or any(a >= b for a, b in zip(self._speeds, self._speeds[1:], strict=False)):
      raise ValueError("expected at least two increasing speed knots")
    if not all(isfinite(x) for row in table for x in vars(row).values()):
      raise ValueError("non-finite coefficient")
    if not isfinite(tau) or tau < 0 or self._speeds[0] < 0:
      raise ValueError("invalid response time or speed domain")
    if not all(isfinite(x) for x in (*vars(motion).values(), *vars(filtered).values())):
      raise ValueError("non-finite initial condition")
    self._check_speed(motion.speed)
    self._tau = tau
    self._motion = motion
    self._filtered = filtered

  def _check_speed(self, speed: float) -> None:
    if not self._speeds[0] <= speed <= self._speeds[-1]:
      raise ValueError("speed outside fitted domain")

  @property
  def motion(self) -> Motion:
    return self._motion

  def step(self, command: Command, grade: float, dt: float) -> Motion:
    """Advance by dt seconds. Grade is sine of road angle, positive uphill.

    The first-order filter uses backward Euler to match discrete fitted models.
    Reject invalid steps before committing either the motion or filter state.
    """
    if not all(map(isfinite, (command.demand, command.rpm, grade, dt))) or abs(grade) > 1 or dt <= 0:
      raise ValueError("invalid observation")
    prev = self._motion
    old = self._filtered
    weight = dt / (self._tau + dt)
    filtered = Command(old.demand + weight * (command.demand - old.demand), old.rpm + weight * (command.rpm - old.rpm))
    i = min(bisect_right(self._speeds, prev.speed), len(self._table) - 1)
    left, right = self._table[i - 1], self._table[i]
    blend = (prev.speed - left.speed) / (right.speed - left.speed)
    accel = (1 - blend) * left.acceleration(filtered) + blend * right.acceleration(filtered) - 9.81 * grade
    speed = prev.speed + dt * accel
    self._check_speed(speed)
    distance = prev.distance + 0.5 * dt * (prev.speed + speed)
    if not isfinite(distance):
      raise ValueError("distance overflow")
    self._motion = Motion(speed, accel, distance)
    self._filtered = filtered
    return self._motion
