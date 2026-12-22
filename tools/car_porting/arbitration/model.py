"""Offline specification of command ownership. No vehicle interfaces or command generation."""
from dataclasses import dataclass
from enum import Enum, auto
from itertools import permutations


class Owner(Enum):
  STOCK = auto()
  HOST = auto()
  EMERGENCY = auto()
  UNRESOLVED = auto()


@dataclass(frozen=True)
class Cycle:
  """One observation at a decision boundary. Unknown inputs must be marked unhealthy.

  A fresh host proposal belongs to the current session. An arm event represents a
  new driver action, never a persistent cruise-enabled level. A clear cycle needs
  a complete, contiguous stock observation with no emergency or warning.
  """
  stock_valid: bool = True
  host_fresh: bool = False
  arm: bool = False
  emergency: bool = False
  override: bool = False
  cruise_active: bool = False
  pending_host: bool = False
  stronger_host_brake: bool = False


@dataclass(frozen=True)
class State:
  owner: Owner = Owner.STOCK
  qualified: bool = False
  clear_seen: bool = False

  def advance(self, c: Cycle) -> 'State':
    """Choose a source for analysis or stop if the physical outcome is unknown.

    UNRESOLVED is terminal for this trace. It specifies no fallback action.
    """
    if self.owner == Owner.UNRESOLVED or not c.stock_valid:
      return State(Owner.UNRESOLVED)

    if c.emergency:
      if c.pending_host or c.stronger_host_brake:
        return State(Owner.UNRESOLVED)
      return State(Owner.EMERGENCY)

    if self.owner == Owner.HOST and c.host_fresh and not c.override:
      return self

    # Neither active stock cruise nor an unretired command is a neutral handback.
    if c.pending_host or c.stronger_host_brake or (c.cruise_active and self.owner != Owner.STOCK):
      return State(Owner.UNRESOLVED)

    if self.owner == Owner.EMERGENCY:
      # Two clear observations are a model parameter, not a measured timeout.
      if not self.clear_seen:
        return State(Owner.EMERGENCY, clear_seen=True)
      return State()

    if c.override or c.cruise_active or not c.host_fresh:
      return State()
    if self.qualified and c.arm:
      return State(Owner.HOST)
    return State(qualified=True)


def complete_group(frames: list[tuple[str, int]]) -> bool:
  """Compare a buffered alternative with brake-first streaming on a single bounded observation window.

  The caller supplies only validated frames from one window. Counter equality
  alone cannot disambiguate a wrap. Missing data has no implied default.
  """
  return (len(frames) == 3 and {kind for kind, _ in frames} == {'brake', 'drive', 'rpm'}
          and len({counter for _, counter in frames}) == 1 and 0 <= frames[0][1] < 16)


def decision_prefixes():
  """Find the indistinguishable prefix of ordinary and emergency message sequences.

  The brake message alone reveals the event. Earlier messages are identical
  between the two worlds. They cannot be routed differently without waiting.
  """
  for order in permutations(('brake', 'drive', 'rpm')):
    yield order, order[:order.index('brake')]


class BurstMonitor:
  """Check a brake-first assumption in a trace without joining unrelated cycles.

  A complete burst requires three ordered, validated frames with the same
  counter. A gap, duplicate or timeout breaks continuity. The first complete
  burst after a break establishes a baseline but cannot confirm recovery.
  """
  def __init__(self, max_span: int, max_gap: int):
    if not 0 < max_span < max_gap:
      raise ValueError("expected 0 < max_span < max_gap")
    self.max_span = max_span
    self.max_gap = max_gap
    self._last_time = None
    self._reset()

  def _reset(self):
    self._previous = None
    self._opening = None
    self._expected = 'brake'

  def observe(self, time: int, kind: str, counter: int, valid: bool) -> bool:
    """Return True only at the end of a complete burst contiguous with its predecessor."""
    if self._last_time is not None and time < self._last_time:
      raise ValueError("non-monotonic trace")
    self._last_time = time
    if not valid or not 0 <= counter < 16:
      self._reset()
      return False
    if kind != self._expected:
      self._reset()
      if kind != 'brake':
        return False
    if kind == 'brake':
      self._opening = (time, counter)
      self._expected = 'drive'
      return False

    start, first = self._opening
    if first != counter or time - start > self.max_span:
      self._reset()
      return False
    if kind == 'drive':
      self._expected = 'rpm'
      return False

    previous = self._previous
    self._previous, self._opening = self._opening, None
    self._expected = 'brake'
    if previous is None:
      return False
    last, old = previous
    return 0 < start - last <= self.max_gap and counter == (old + 1) % 16


if __name__ == '__main__':
  for order, prefix in decision_prefixes():
    print(' '.join(order), ' | messages before decision:', len(prefix))
