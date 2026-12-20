"""Impedance spectrum at the open-circuit potential."""

import os

import denstat

# Set DENSTAT_PORT, e.g. to COM3 or /dev/ttyACM0, to use a real device.
port = os.environ.get("DENSTAT_PORT")
simulate = denstat.SimConfig(cell=denstat.sim.Randles(Rs=100, Rct=1e3, Cdl=1e-6))

with denstat.connect(port) if port else denstat.connect(simulate=simulate) as dev:
    # The amplitude is the peak value, not rms.
    method = denstat.EIS("ocp", amplitude=0.01, f_start=1e5, f_end=1, points_per_decade=5)
    print("     f / Hz     |Z| / Ω   phase / °")
    for chunk in dev.run(method):
        if chunk.columns:  # other chunks contain only events
            point = {name: values[0] for name, values in chunk.columns.items()}
            print(f"{point['f']:11.1f} {point['Z_abs']:11.1f} {point['phase_deg']:11.1f}")

result = dev.last_result
assert result is not None
Z_re = result.data["Z_re"]
print(f"Series resistance about {Z_re[0]:.0f} Ω, charge transfer about {Z_re[-1] - Z_re[0]:.0f} Ω")
result.save("eis")
