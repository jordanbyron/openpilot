import unittest
from itertools import permutations, product

from model import BurstMonitor, Cycle, Owner, State, complete_group, decision_prefixes


class TestOwnership(unittest.TestCase):
  def test_prefixes(self):
    prefixes = list(decision_prefixes())
    self.assertEqual(len({order for order, _ in prefixes}), 6)
    self.assertEqual(sorted(len(p) for _, p in prefixes), [0, 0, 1, 1, 2, 2])

  def test_grouping_requires_all_companions(self):
    for order, _ in decision_prefixes():
      group = [(kind, 15) for kind in order]
      self.assertTrue(complete_group(group))
      for i in range(3):
        self.assertFalse(complete_group(group[:i] + group[i + 1:]))
        self.assertFalse(complete_group([*group, group[i]]))
        self.assertFalse(complete_group([*group[:i], (order[i], 0), *group[i + 1:]]))

  def test_release_requires_new_qualification(self):
    state = State()
    ready = Cycle(host_fresh=True)
    arm = Cycle(host_fresh=True, arm=True)
    alarm = Cycle(emergency=True)
    for cycle, expected in [
      (ready, Owner.STOCK), (arm, Owner.HOST), (alarm, Owner.EMERGENCY),
      (arm, Owner.EMERGENCY), (alarm, Owner.EMERGENCY), (arm, Owner.EMERGENCY),
      (arm, Owner.STOCK), (ready, Owner.STOCK), (arm, Owner.HOST),
    ]:
      state = state.advance(cycle)
      self.assertEqual(state.owner, expected)

  def test_host_loss(self):
    host = State().advance(Cycle(host_fresh=True)).advance(Cycle(host_fresh=True, arm=True))
    self.assertEqual(host.owner, Owner.HOST)
    self.assertEqual(host.advance(Cycle()), State())
    self.assertEqual(host.advance(Cycle(cruise_active=True)).owner, Owner.UNRESOLVED)
    self.assertEqual(host.advance(Cycle(pending_host=True)).owner, Owner.UNRESOLVED)

  def test_stock_cruise_is_only_a_conflict_during_transfer(self):
    active = Cycle(cruise_active=True)
    self.assertEqual(State().advance(active), State())
    self.assertEqual(State(Owner.HOST).advance(active).owner, Owner.UNRESOLVED)

  def test_revocation_before_and_after_submission(self):
    # A proposal can be withdrawn. A submitted command has an unknown outcome.
    host = State(Owner.HOST)
    self.assertEqual(host.advance(Cycle(override=True)), State())
    self.assertEqual(host.advance(Cycle(override=True, pending_host=True)).owner, Owner.UNRESOLVED)
    self.assertEqual(host.advance(Cycle(emergency=True, stronger_host_brake=True)).owner, Owner.UNRESOLVED)

  def test_reachable_states(self):
    # Exhaust every Boolean input at every reachable state, including recovery paths.
    seen = set()
    todo = {State()}
    while todo:
      state = todo.pop()
      seen.add(state)
      for bits in product((False, True), repeat=len(Cycle.__dataclass_fields__)):
        c = Cycle(*bits)
        after = state.advance(c)
        if after not in seen:
          todo.add(after)
        if state.owner == Owner.UNRESOLVED or not c.stock_valid:
          self.assertEqual(after.owner, Owner.UNRESOLVED)
        elif c.emergency:
          expected = Owner.UNRESOLVED if c.pending_host or c.stronger_host_brake else Owner.EMERGENCY
          self.assertEqual(after.owner, expected)
        if after.owner == Owner.HOST:
          self.assertTrue(c.stock_valid and c.host_fresh)
          self.assertFalse(c.emergency or c.override)
          if state.owner != Owner.HOST:
            self.assertTrue(state.qualified and c.arm)
            self.assertFalse(c.pending_host or c.cruise_active)
        if after.owner == Owner.STOCK:
          self.assertFalse(c.pending_host or c.stronger_host_brake)
          if state.owner != Owner.STOCK:
            self.assertFalse(c.cruise_active)
    self.assertEqual({s.owner for s in seen}, set(Owner))


class TestBurstMonitor(unittest.TestCase):
  def setUp(self):
    self.monitor = BurstMonitor(max_span=2, max_gap=10)

  def burst(self, start, counter):
    return [self.monitor.observe(start + i, kind, counter, True) for i, kind in enumerate(('brake', 'drive', 'rpm'))]

  def test_wrap_and_missing_cycle(self):
    self.assertFalse(any(self.burst(0, 15)))
    self.assertEqual(self.burst(10, 0), [False, False, True])
    self.assertFalse(any(self.burst(20, 2)))
    self.assertFalse(any(self.burst(31, 3)))
    self.assertTrue(self.burst(41, 4)[-1])

  def test_broken_bursts(self):
    for order in permutations(('brake', 'drive', 'rpm')):
      if order == ('brake', 'drive', 'rpm'):
        continue
      monitor = BurstMonitor(2, 10)
      for i, kind in enumerate(('brake', 'drive', 'rpm')):
        monitor.observe(i, kind, 0, True)
      self.assertFalse(any(monitor.observe(10 + i, kind, 1, True) for i, kind in enumerate(order)))

  def test_corruption_timeout_counter_and_duplicate(self):
    for time, counter, valid in [(11, 1, False), (13, 1, True), (11, 2, True), (11, -1, True)]:
      monitor = BurstMonitor(2, 10)
      for kind in ('brake', 'drive', 'rpm'):
        monitor.observe(0, kind, 0, True)
      monitor.observe(10, 'brake', 1, True)
      self.assertFalse(monitor.observe(time, 'drive', counter, valid))
      self.assertFalse(monitor.observe(max(time, 12), 'rpm', 1, True))
    self.burst(0, 0)
    self.monitor.observe(10, 'brake', 1, True)
    self.assertFalse(any(self.burst(10, 1)))

  def test_non_monotonic(self):
    self.burst(10, 0)
    with self.assertRaises(ValueError):
      self.burst(0, 1)
