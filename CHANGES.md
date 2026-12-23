# Crosstrek fork on stable openpilot v1.0

The release base is `8773a6b3` with opendbc `66b40028`. The port carries the three
features from `xt` (`d33c1780`, opendbc `86ab3c2c`). EyeSight still controls speed
and braking on the 2019 Crosstrek. Autospeed is unavailable.

All three features default to **off**. Existing persistent preferences survive upgrades.
Check them before testing. The switches live in Settings → Driving on comma four and
Settings → Toggles on 3/3X. The switches take effect at car initialization. The AOL
brake pause speed can change during a drive.

The paths below are relative to `openpilot/` for openpilot code and `opendbc_repo/`
for car interfaces and safety checks. The panda firmware is based on the release pin
`2ac5253d` with a separate steering-only heartbeat signal. Use all three pinned revisions together.
The release runs the safety hooks on two copies of the state. Each copy holds its own
AOL permission and Subaru configuration. Only the torque steering check uses AOL.
The release's always-on sleep detection is independent of the fork's engaged driver
monitoring during AOL.

## Staging an upgrade from xt

Keep the working xt checkout, its stock Git LFS objects, a settings backup and a
verified recovery image for AGNOS 20.1. Rehearse the switch and recovery on a bench
before replacing an installation. The target needs AGNOS 20.8. The old updater can
leave pointer files in place of the models and updater. Use only a separately staged checkout
with network access and enough disk for both versions.

```bash
set -e
GIT_LFS_SKIP_SMUDGE=1 git clone --branch xt-v1 https://github.com/jordanbyron/openpilot.git openpilot-v1
cd openpilot-v1
git rev-parse HEAD
git submodule sync --recursive
git submodule update --init --recursive
git submodule status --recursive
./tools/lfs.sh pull --exclude=''
./tools/lfs.sh verify
```

Compare HEAD to the reviewed PR revision. Stop if any submodule has a leading
`-`, `+` or `U`. Expect panda `fa2218ce` and opendbc `5a440347`. Verification
checks the size and SHA-256 of each regular file represented by an indexed pointer
(245 in this revision). On AGNOS, Git checkouts run `tools/lfs.sh ensure` before
OS initialization. It can hydrate intact pointers despite the legacy exclusion.
Network recovery tries one missing object before queuing the rest. A failed
recovery stops startup before the UI and prints a diagnostic to the terminal.
Preserve local edits and restage a clean copy.

Use the verified tree with the device's normal installation and boot process on
the bench. Confirm the OS version, matching panda firmware, successful modeld
and dmonitoringmodeld startup and fresh model outputs. Check all three switches
before connecting to a vehicle. Measure alert timing, torque cutoff, siren and
relay behavior under supervisor loss and USB loss separately.

For rollback, power down and use the saved recovery image to restore AGNOS 20.1
and the separate xt checkout at `d33c1780`. Restore its pinned submodules
(including opendbc `86ab3c2c`), run `git lfs pull` and `git lfs fsck` with its
stock filters and confirm its own panda firmware and both models load. Recheck
preferences. A branch switch alone leaves OS and firmware recovery unresolved.
Device installation and rollback have not been validated.

## 1. Impreza/Crosstrek increased steer torque

Raises the LKAS torque cap on `SUBARU_IMPREZA` from 2047 to 3071 (1.5x) and divides the PID gains
(`kf`, `kpV`, `kiV`) by 1.5, so torque per unit of error is unchanged and only the saturation point
moves. Gen2 and all other platforms keep their stock limits.

| | |
|---|---|
| Param | `SubaruImprezaTorque` `{PERSISTENT, BOOL}` |
| `SubaruSafetyFlags.IMPREZA_TORQUE` | `8` (into `safetyParam`) |
| `SubaruFlags.IMPREZA_TORQUE` | `512` (into `CP.flags`, runtime-only) |
| C | `SUBARU_PARAM_IMPREZA_TORQUE = 8`, `subaru_impreza_torque` |

Panda holds the real limit: `SUBARU_IMPREZA_STEERING_LIMITS` is selected in `subaru_tx_hook` only
when the safetyParam bit is set, and only on gen1. Rate (50/70), RT delta, driver
allowance/multiplier (60/50) and steer-req tolerance are untouched.

The flag is read **outside** `#ifdef ALLOW_DEBUG` in `subaru_init`, deliberately: a hypothetical
RELEASE build with the read gated would cap at 2047 while openpilot commanded 3071, rejecting every
LKAS frame.

## 2. Subaru stop-and-go auto-resume

On gen1 global cars running stock cruise, openpilot mirrors `Throttle` (0x40) and `Brake_Pedal`
(0x139) onto the camera bus, pulsing throttle and releasing brake so EyeSight resumes from a stop
instead of requiring a driver input. Panda blocks the stock copies through the relay for the whole
drive, so the mirror must transmit continuously — it cannot be gated on `controls_allowed`.

| | |
|---|---|
| Param | `SubaruSNG` `{PERSISTENT, BOOL}` |
| `SubaruSafetyFlags.SNG` | `16` |
| `SubaruFlags.SNG` | `256` |
| C | `SUBARU_PARAM_SNG = 16` (inside `ALLOW_DEBUG`), `subaru_sng` |

**FrogPilot parity (branch `crosstrek-fp-parity`).** The panda side matches FrogPilot's
`safety_subaru.h`: the two mirrors are on the SNG TX allowlist, `subaru_tx_hook` rejects them only
when SNG is off, and a `subaru_fwd_hook` blocks the stock 0x40/0x139 main->cam while SNG is on. No
field bounds, no `Brake_Pedal` RX check, and the mirror entries are not relay-checked, exactly as in
FrogPilot. The car side matches FrogPilot's `carcontroller.stop_and_go` and `subarucan` builders:
`Throttle_Pedal = 5` and `Brake_Pedal = 5` replace the reported values outright, `Speed = 3` km/h
(FrogPilot's value; an earlier revision of this fork sent 3 raw counts, 0.17 km/h, by mistake),
the throttle mirror re-bases its counter off the last stock frame, and the resume pulse uses
FrogPilot's `sng_acc_resume` state machine including its rest-at-minus-one quirk. The pulse is not
masked on a driver gas press.

The stricter panda bounding that this fork originally added (rolling-max limits on the mirrored
fields plus a 50 Hz `Brake_Pedal` RX check) lives in the `crosstrek-fp` branch history if it is
ever wanted back. It was dropped so the road-tested FrogPilot behavior is what gets driven first.

Eligibility (`CarInterface.enable_stop_and_go`) excludes gen2, hybrid, preglobal, LKAS-angle, and
any car with openpilot longitudinal.

## 3. Always On Lateral (AOL)

Keeps openpilot steering whenever the car's cruise main switch is on, even when openpilot is not
engaged or after a brake press. Scoped to Subaru — the only mode it has been validated on.

| | |
|---|---|
| Params | `AlwaysOnLateral` `{PERSISTENT, BOOL}`, `AlwaysOnLateralPauseSpeed` `{PERSISTENT, FLOAT, "0.0"}` (m/s) |
| Alt experience | `ALT_EXP_ALWAYS_ON_LATERAL` / `ALTERNATIVE_EXPERIENCE.ALWAYS_ON_LATERAL` = `32` |
| cereal | `SelfdriveState.alwaysOnLateral @14 :Bool` |
| C | `aol_allowed`, `aol_supported`; accessor `get_aol_allowed` |

**Panda.** The may-steer gate in `lateral.h` becomes `(aol_allowed || controls_allowed)`.
`aol_allowed` requires `aol_supported` (set only by `subaru_init`) AND alt-experience bit 32 AND ACC
main on AND valid RX checks AND a fresh lateral request AND no steering disengage. Every torque, rate, driver-override and
steer-req limit is untouched, and longitudinal checks still key off `controls_allowed` alone — AOL
never enables longitudinal.

`safety_tick` also closes `aol_allowed` directly whenever the RX checks go invalid: the gate is
otherwise only recomputed on RX, so total CAN loss would leave a stale "allowed" in place.

The `!steering_disengage` term is carried for future modes; Subaru never sets `steering_disengage`,
so on this car driver override is handled entirely by the unchanged driver-torque limits.

**openpilot.** `selfdrived` is the sole authority for "AOL active" and publishes
`SelfdriveState.alwaysOnLateral`; controlsd, driver monitoring and the UI consume it. No new
sockets. While AOL steers and openpilot is disengaged, `ui_state` sets `always_on_lateral_only` and
reports `UIStatus.ENGAGED`, so both UIs draw the full engaged lateral view (path, lane lines, wheel,
torque bar, camera saturation, driver-monitoring icon). The comma 3/3X swaps its green border for teal
to tell the modes apart; the comma 4 has no status border, so it looks exactly as when engaged.

The AOL gate in `selfdrive/selfdrived/helpers.py` blocks steering for invalid CAN,
temporary or permanent steering faults, cruise unavailable,
park/reverse/neutral/unknown gear, `extrinsicsCalibration.calPerc < 1`, any `ET.IMMEDIATE_DISABLE` event
other than `speedTooLow`, and brake pressed below `AlwaysOnLateralPauseSpeed` while moving.

The 1.0 port also checks that the panda state is current and matches the requested
safety model, parameters and alternative experience before allowing AOL. The startup
grace period for alerts never grants steering permission. Losing that match while
steering triggers a takeover alert, as do other immediate faults that cut AOL.
Normal brake pauses and cruise-main cancellation do not trigger the fault alert.
The panda reports a confirmed main-off (`PandaState.accMainOff`) in the same health packet as
`aolAllowed`. `selfdrived` treats it like main off in `carState`, because the two arrive separately
and comparing them raised a false Controls Mismatch. After main comes back on, the next panda report
can take 100 ms. A SET pressed before it is rejected and canceled, and must be pressed again.

Steering feedback follows `carControl.latActive`. The restart locks and relay shutdown
treat AOL as engaged. Heartbeat request `0xf3` carries ordinary engagement in parameter 1
and `lateralRequested` in parameter 2. Either arms the backup siren. Each permission
expires independently after three missed positive checks in both safety copies.
Vehicle traffic alone cannot renew the lateral request. On each new request AOL waits for two
distinct panda health samples, since the first can predate the heartbeat.
The second must confirm `aolAllowed` before steering. Older firmware lacks that confirmation.

Missing or invalid supervisor state stops host commands and triggers a takeover
warning if the last valid state was engaged or steering with AOL. Driver monitoring
lockout prevents starting or resuming AOL. Already active assistance continues
with warnings only while the gate stays open and fresh feedback confirms steering.

### Fault handling during steering-only operation

- A slow but live and valid panda message stream uses the normal communication rate
  warning. A missing, invalid or mismatched safety state still blocks steering immediately.
- Recoverable soft faults warn the driver and allow up to three seconds for recovery.
  Canceling cruise during that countdown preserves the time remaining. Steering
  cannot start or restart while a soft fault persists.
- Leaving a driving gear, opening a door or unbuckling at a braked stop ends AOL silently, because it
  isn't steering a stopped car. The same actions still warn while rolling, off the brake, as cruise
  ends, alongside another soft fault or during a countdown that is already running. Like any other
  pause, AOL stays off until they clear, and a fault in the meantime doesn't lock it.
- Steering loss, missing processes, unavailable model data, camera malfunction, excessive
  actuation, invalid calibration and active stability control require immediate takeover.
- When a fault ends steering, at once or after its countdown, AOL stays off until cruise main is
  switched off and then on. A temporary or permanent steering fault counts even when `carEvents`
  shows a milder warning, and even if cruise carries on. A soft fault that clears inside its
  countdown does not lock AOL.
  - The driver pausing AOL, canceling cruise or switching main off never locks it. Neither does
    leaving a driving gear, or a door or seatbelt opened at a braked stop.
  - Only main off seen after the fault counts, in a new valid `carState` or a new `accMainOff`
    report from a ready panda.
  - SET still engages cruise. With AOL locked, cruise engages and handles lost panda permission as if
    AOL were switched off. If the panda withdraws cruise permission without another fault, the 2 s
    mismatch check catches it. When cruise ends, steering ends too.
  - `StateMachine` keeps the lock in memory, so restarting `selfdrived` clears it.
- **A gas-pedal press (`ET.USER_DISABLE`) does not stop AOL**, and the default pause speed is `0.0`,
  meaning a brake press never pauses steering. Pause options are 0/5/10/15 mph.
- With AOL enabled, one invalid checked frame sets
  the shared `safety_rx_checks_invalid` until the next `safety_tick`. That flag reaches
  `pandaState.safetyRxChecksInvalid`, which is what lets openpilot drop AOL and re-ramp torque from
  zero in step with the panda's own `desired_torque_last` reset. An earlier revision used a private
  latch here; review showed it left LKAS silently blocked after a bad frame during AOL-only steering,
  and that the engaged-mode `controlsMismatch` it was meant to avoid happens on stock anyway (the
  safety core clears `controls_allowed` on any invalid frame), just two seconds later.
- The dash LKAS indicator and lane-line enables in `ES_LKAS_State` key on `latActive` rather than
  `enabled`, as in FrogPilot stable, so the cluster shows LKAS while AOL steers.
- The SNG throttle mirror carries every stock bit: the 0.11.1 DBC had no signal for bits 29-30 of
  `Throttle`, so a `Signal2` was added to the generator source to mirror them as FrogPilot's DBC does.

The stricter gating this fork originally had (SOFT_DISABLE cut, 1 s steer-fault cooldown, full
calibration required) is in the `crosstrek-fp` branch history.

---

## Bit allocation

`SubaruSafetyFlags` 1/2/4 (GEN2 / LONG / PREGLOBAL_REVERSED_DRIVER_TORQUE) are untouched.
Bit 128 in `SubaruFlags` belongs to blind-spot monitoring. Older xt builds reused it for
raised torque, so detecting blind-spot monitoring could select 3071 in the controller
while panda still enforced 2047. Both flag enums now reject duplicate values.

| Feature | `SubaruSafetyFlags` | `SubaruFlags` |
|---|---|---|
| Impreza torque | `8` | `512` |
| SNG | `16` | `256` |

All three on ⇒ `safetyParam == 24`, `alternativeExperience == 32`, `CP.flags` includes `768`.
This is the pair `selfdrived.py` compares against `pandaStates` every cycle; a mismatch raises
`controlsMismatch`.

Runtime `SubaruFlags` bits are set only in `interface.py` / `card.py`, never via
`platform.config.flags` — `opendbc/car/interfaces.py` ORs that for every brand, so a user bit there
would corrupt other brands' `CarParams`.

---

## On-device validation order

**Do not reorder, and do not skip to public roads.** Enable one feature per drive; only after each
has passed alone should all three run together.

**0. All toggles off.** With and without blind-spot monitoring, confirm a 2047
controller limit on the 2019 Crosstrek and stock safety settings: `safetyParam == 0`,
`alternativeExperience == 0`, no `controlsMismatch`, no `relayMalfunction`, no EyeSight
`Cruise_Fault`, `pandaStates[0]` matching `carParams`.

**1. AOL.** Confirm pandad reflashed and `pandaStates[0].alternativeExperience == 32`. Cruise main
on and not engaged ⇒ engaged-style onroad view (teal border on a 3X), `carControl.latActive` true, ES_LKAS torque non-zero. Brake press
keeps steering (pause speed honored, standstill exempt); park/reverse/main-off/uncalibrated ⇒ no
steering; toggle off ⇒ bit clear and stock behavior. **Before wide use**, run a controlled session
(bench or empty road) watching `Steer_Warning` / `Steer_Error_1` with ACC main on and cruise
inactive across speeds and steering inputs, checking whether a marginal EPS fault chatters (FrogPilot
has no cooldown; if chatter shows up on this car, that is the one place a deviation is justified).

**2. SNG.** Toggle off first: confirm no 0x40/0x139 from openpilot on bus 2 (`can_printer.py -b 2`).
Toggle on: bus 2 carries openpilot's 0x40 at 100 Hz and 0x139 at 50 Hz with monotonic counters and
no gaps; no `controlsMismatch`, `relayMalfunction`, or `Cruise_Fault`. Soak at least one full 30+
minute drive with varied throttle and braking, watching `accFaulted` / `Cruise_Fault` / blocked-TX
counts. Only then the parking-lot test: stop behind a cooperative lead, the car should creep off
when the lead moves; after a driver-braked stop with no lead it must not.

**3. Impreza torque.** Toggle on, restart, confirm `pandaStates[0].safetyParam & 8` and no
`controlsMismatch`. Then the **required hardware gate**: 3071 is an empirical community value, not
an OEM EPS spec, and no software test can show the EPS tolerates sustained torque above 2047 without
faulting or thermally derating. Validate empty-lot / low-speed first, then a tight curve that
saturates stock 2047, watching `LKAS_Output` vs commanded torque, `steerSaturated`, and both steer
fault flags. Only after a clean run at sustained saturation should the toggle be used in normal
driving.

---

## Test commands

opendbc (`opendbc_repo`, its own venv, `unittest` — pytest is not installed there):

```bash
source opendbc_repo/.venv/bin/activate && export PYTHONPATH=$PWD/opendbc_repo && cd opendbc_repo
unittest-parallel -j4                              # whole suite; required, lateral.h is shared by every brand
python -m unittest opendbc.safety.tests.test_subaru
python -m unittest discover -s opendbc/car/subaru/tests -t .
bash opendbc/safety/tests/test.sh                  # all modes + 100% line coverage gate
bash opendbc/safety/tests/misra/test_misra.sh
python opendbc/safety/tests/mutation.py
ruff check opendbc/car opendbc/safety && ty check opendbc/car opendbc/safety
```

`test.sh` needs `llvm-cov` on PATH (macOS: `/Library/Developer/CommandLineTools/usr/bin`). It reads
**every** `.gcno` in `opendbc/safety/tests/libsafety/`, and only deletes `.gcda` between runs — stale
`.gcno` files from earlier builds merge into the report and produce bogus sub-100% coverage. Clear
them first:

```bash
find opendbc/safety/tests/libsafety -maxdepth 1 \( -name 'tmp*.gcno' -o -name 'tmp*.gcda' -o -name 'tmp*.os' \) -delete
```

Panda firmware (must stay warning-free; `-Wall -Wextra -Werror`):

```bash
export PATH=<arm-gnu-toolchain>/bin:$PATH
source opendbc_repo/.venv/bin/activate && cd panda && scons -j8
```

openpilot:

```bash
source .venv/bin/activate
python tools/test_runner.py openpilot/selfdrive/selfdrived/tests openpilot/selfdrive/car/tests \
                            openpilot/common/tests/test_params.py openpilot/selfdrive/ui/tests/test_translations.py
ruff check . && ty check openpilot/selfdrive/selfdrived openpilot/selfdrive/controls openpilot/selfdrive/car
```

`selfdrive/car/tests/test_subaru_feature_integration.py` is the cross-feature guard: all three
toggles off ⇒ stock, all three on ⇒ `safetyParam == 24` / `alternativeExperience == 32`, and the two
`SubaruFlags` bits are disjoint.

On the safety side `TestSubaruGen1ImprezaTorqueSngSafety` is the only class matching the real device
config (AOL via alt-experience + torque + SNG). It pins the cross-feature behaviors: the Impreza
3071 cap still applies under `aol_allowed` with `controls_allowed` false, and AOL is independent of
whether `Brake_Pedal` (0x139) was ever received, since SNG adds no RX check.
