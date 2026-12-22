# Offline command arbitration study

This is a small reference model for evaluating a proposed change of command source during a car port. It cannot generate or transmit vehicle messages. Run from the repository root with Python 3.

```sh
python tools/car_porting/arbitration/model.py
python -m unittest discover -s tools/car_porting/arbitration -v
```

## Two questions

**Can a receiver identify the source for an entire burst without waiting?** The script enumerates the six possible orders of three messages. Assume only the brake message reveals an intervention. In four orders, at least one earlier message looks identical with and without an intervention. A receiver has to wait, accept a split burst, or establish a stronger ordering guarantee.

**When is a proposed handoff ambiguous?** Feed one observation per decision point to `State.advance`. Start with `State()`. The tests enumerate all Boolean observations at every reachable state. They check qualification before granting ownership, loss of host freshness, emergency priority and the requirement for a new driver action after release. A gap in the available evidence ends the trace with `UNRESOLVED`. In particular, a stronger outstanding brake request or an in-flight command can make a handoff ambiguous. That result does not specify what a vehicle should transmit.

## Using recorded inputs

`BurstMonitor(max_span, max_gap)` checks a brake-first hypothesis. Supply timestamps in the same units as both limits, the message kind, a four-bit sequence number and independent validity for every observed message. It reports continuity only at the final message of a complete burst following another complete burst. A skipped counter, excessive gap or incomplete burst breaks continuity. The first burst establishes a baseline.

An observer must separately track silence and actual delivery. A missing input cannot generate a callback. A complete burst cannot establish that a command reached an actuator. Do not delay an emergency decision until the last message merely to obtain a continuity result.

## Scope

This model assumes independent evidence of driver intent, stock health, session freshness and outstanding commands. It cannot infer those facts from cruise state alone. The two clear observations in the release example are a test assumption. No recovery time, physical response, or safety of a real handoff is established here.
