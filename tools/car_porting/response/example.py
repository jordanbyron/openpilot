"""Exercise a synthetic speed feedback loop without vehicle data or interfaces."""
from response import Command, Knot, Motion, Response


def run():
  table = [Knot(0, 0, 1), Knot(20, 0, 1)]
  model = Response(table, .2, Motion(5, 0), Command(0, 0))
  print("seconds speed_mps acceleration_mps2 distance_m")
  for step in range(1, 101):
    command = Command(10 - model.motion.speed, 0)
    state = model.step(command, 0, .05)
    if step % 20 == 0:
      print(f"{step * .05:.0f} {state.speed:.3f} {state.acceleration:.3f} {state.distance:.3f}")


if __name__ == '__main__':
  run()
