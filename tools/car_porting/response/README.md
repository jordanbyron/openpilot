# Short longitudinal response experiments

Use this offline model to compare recorded motion with a feedback simulation over a continuous operating interval. It reads no vehicle data on its own. The example uses an invented acceleration response and a simple speed controller.

From the repository root run

```sh
python tools/car_porting/response/example.py
python -m unittest discover -s tools/car_porting/response -v
```

The synthetic example starts at 5 m/s. At each step the controller reads the simulated speed and requests the difference from 10 m/s. With a 50 ms sample period the final speed after five seconds is approximately 9.995 m/s.

## Model

At each speed knot the flat-road acceleration is the bias plus demand times its gain and RPM times its gain. Use coefficients in physical acceleration units per command unit. For a fit with normalized inputs, incorporate centering into the bias and scaling into the gains before creating the table.

The model filters both inputs with a first-order lag using the backward Euler update. It interpolates between neighboring knot predictions at the simulated speed, subtracts gravity along the road and integrates speed and distance. Supply the sine of the slope angle, positive uphill. Initialize with the last filtered inputs before the interval. The initial acceleration is available to the caller for feedback. It is not an extra hidden lag.

## Experiment design

- Validate stock command rollouts on whole drives withheld from fitting. Measure endpoint speed and distance errors by horizon and regime.
- Start each pair with identical controller and model state. Keep the requested trajectory fixed. Feed recorded motion to one controller and simulated motion to the other.
- Reject gaps, unsupported command combinations, mixed braking and power, and changes of operating regime. Report exclusions alongside paired results.
- Test sensitivity to coefficient choice, grade and response timing. Do not infer physical differences smaller than model error.

The class checks finite inputs and the fitted speed range. It cannot detect an unsupported demand or RPM combination without a separate coverage analysis. It has no model of lead motion, driver behavior, command delivery, emergency handling, stopping or holding. It cannot establish real vehicle performance.
