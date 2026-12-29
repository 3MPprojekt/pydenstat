# pydenstat — Specification v0.10

## Changelog

**v0.10** (2026-12-23)
- Firmware update: `ENTER_LOADER`, the bootloader with `LDR_BEGIN`, `_CHUNK`, `_END`, `_BOOT`
  and `LDR_INFO`, the signed image format and anti-rollback (§4.11). `INFO.features`
  `"fw_update"`; `NACK` `DOWNGRADE` in use.
- A device in its bootloader answers `GET_INFO` with `LDR_INFO`; `connect()` raises
  `InLoaderError` (§3, §6.5).
- Simulator: `SimUnit`, the device that outlives connections, and a simulated bootloader;
  `denstat.sim.make_firmware` (§7).

**v0.9** (2026-12-23)
- Backup and restore of the signed calibration: `CAL_READ`, `CAL_WRITE_BEGIN`, `_CHUNK`, `_END`,
  `CAL_DATA` (§4.3, §4.10). Creating or signing a calibration stays out of scope (§1).
- `INFO.features` lists optional firmware functions; `INFO.cal.sha256` (§4.4).
- `NACK` codes 11–16 (§4.7).
- Simulator: calibration signed with a public test key, `SimConfig(calibration=…,
  cal_min_counter=…)`, `denstat.sim.make_calibration` (§7).

**v0.8.1** (2026-12-22)
- Discovery: USB VID/PID 0x16C0/0x05E1 and product string prefix `DenStat` defined; the
  bootloader's port (`… Loader`) is skipped (§3).

**v0.8** (2026-12-20)
- `INFO.cal.due`: date until which the calibration may be used (§4.4).
- `INFO.temps` is a list of named sensors with limits instead of their number (§4.4).
- `STATUS.control`: mode, setpoint, range and bandwidth that the cell sees, or will see when
  it is switched on (§4.3).

**v0.7** (2026-12-20)
- Discovery: matching and behaviour for busy or foreign ports (§3, §6.1).
- I/O: `IO_SET` accepts null per output and, like `IO_GET`, works during a run. Power-up and
  end-of-run states defined (§4.3).
- Trigger: start trigger, pulse length, edge, flag bit 4 and the `trigger_in` event defined
  (§4.5, §4.8, §5.0). `wait_trigger` behaves like `hold`; a timeout continues the run (§5.1.1).
- Multiplexer: all channels open at power-up, a selected channel stays selected (§5.0).
- Ctrl+C while waiting on a `RunHandle` also aborts the run (§4.9).
- `SimConfig`: `mux_channels`, `io_loopback`, `trigger_period` (§7).

**v0.6** (2026-12-20)
- Trains: sampling independent of other segments, common averaging window, meaning of `E`
  and `E_set` (§5.1.3).
- DPV, SWV: `E_pulse` and `amplitude` are positive and follow the scan direction. CCD gets
  `t_interval`. PAD averages the last 20 % of each sampled step (§5.2).
- EIS: frequency grid, number of cycles and result columns defined (§5.3, §6.4).
- Simulator: what `extra_techniques` do when run (§7).

**v0.5** (2026-12-20)
- CV records no turning point twice; `cycle` column derived for CV, CA and CP (§5.2).
- Recipe helpers, file format of saved recipes and version rule (§6.3).
- `RedoxCouple`: SI units made explicit, default `c` is now 1 mol/m³ (= 1 mM) instead of
  1e-3; initial state defined (§7).

**v0.4** (2026-12-20)
- Safety: heartbeat and USB-loss rules now apply whenever the cell is on, not only during
  a run; the driver sends heartbeats for as long as it is connected (§4.9).
- `SEQUENCE` details defined: sampling times, staircase levels, `from: null`, numbering of
  segments and loops, `set_range` nulls, default `avg` (§5.1).
- Results: `data_gap` fields, `message`, partial result after a lost connection (§6.4).
- Simulator: time resolution of stop conditions (§7).

**v0.3.1** (2026-12-20)
- `STATUS.t` defined (§4.3); simulator behaviour for single readings defined (§7).

**v0.3** (2026-12-20)
- Protocol: frame size limit, empty payloads, COBS edge case and handling of unknown,
  fragmented and malformed messages defined (§4.1–4.3, §4.6.1).
- New INFO fields `sequence.max_method_bytes`, `heartbeat_s`, optional `columns`;
  default `sequence.max_segments` lowered from 256 to 64 (§4.4).
- Safety: USB-loss abort, host heartbeat, `ABORT` / `CELL off` always accepted (§4.9).
- `overtemp` event: temperature key renamed from `t` to `temp` (§4.8).
- `pulse_train`: base first, pulse at the **end** of each period; optional `pulse_step` /
  `n_pulses` for NPV (§5.1.1). `tag` values defined (§5.1.3).
- `hold.t` may be null with a stop condition; sampling inheritance clarified (§5.1).
- Recipes: `compile()` returns a `Sequence`, new `to_payload()`; CV, NPV, CCD and EIS
  details (§5.2, §5.3, §6.3).
- Exceptions renamed `DenstatConnectionError` / `DenstatTimeoutError`, short names kept
  as aliases (§6.5).

**v0.2** — first published version.

---

Source-available ([MITNC-1.1](LICENSE)) Python driver for the **DenStat** isolated potentiostat/galvanostat.
This document defines the hardware model, the USB protocol, the Python API and the
built-in simulator. It is the single source of truth for both this driver and the
device firmware.

> Status: draft. Items marked **[TBD-HW]** must be confirmed on real hardware.

---

## 1. Scope

**In scope (open, this repo)**
- Discover, connect and identify devices
- Upload a measurement method, run / abort it, stream data back
- Manual control (cell on/off, set potential/current, single readings)
- Auxiliary I/O: digital in/out, analog out, trigger, multiplexer channel select
- Read-only device info, calibration status and temperatures
- Backup and restore of the calibration signed by the factory (§4.10); the device checks
  the signature
- Firmware update with signed images (§4.11); the bootloader checks the signature, the
  hardware and the anti-rollback counter
- A simulator that speaks the same protocol (`simulate=True`)
- Data export (CSV + JSON metadata)

**Out of scope (closed, not in this repo)**
- Creating or signing a calibration or a firmware image, factory commands
- GUI, EIS fitting, peak analysis, reports
- Message type range `0xE0–0xFF` is reserved for vendor commands; the driver must
  never send them and must ignore them if received.

---

## 2. Hardware model (what the driver needs to know)

All values below are reported by the device in `INFO` (§4.4). The driver must use
the reported values for validation, never hard-coded ones. The numbers here are the
v1 hardware defaults, used by the simulator.

| Property | v1 value |
|---|---|
| Model | `DenStat` |
| Variants | `HR`, `LR`, `WR` |
| Electrodes | WE, SE (WE sense), RE (with driven guard), CE, GND |
| Modes | potentiostat, galvanostat |
| Applied potential range | −5.0 … +5.0 V (WE vs RE) |
| Setpoint resolution | 16-bit DAC, ≈153 µV |
| Compliance (CE) | ±12 V **[TBD-HW]** (±11 V if LDOs lowered) |
| Current ranges | 4 per variant, see below |
| Current measurement | full scale ±FS per range, 12-bit ADC + oversampling |
| Control bandwidth settings | 4 (index 0 = slowest … 3 = fastest) |
| EIS frequency range | 10 mHz … 100 kHz **[TBD-HW]** |
| EIS AC amplitude | ≤ 33 mV peak |
| Isolation | 1 kV (USB/IO side ↔ measurement side) |
| Temperature sensors | 4 (°C) |
| Aux I/O | 4 digital out, 4 digital in, 1 analog out (0–5 V), trigger in/out (SMA), RS-485, external I²C |

**Current ranges (full scale, ±A):**

| Variant | Range 0 | Range 1 | Range 2 | Range 3 |
|---|---|---|---|---|
| HR | 12.5e-3 | 1.25e-3 | 125e-6 | 12.5e-6 |
| LR | 1.25e-3 | 125e-6 | 12.5e-6 | 1.25e-6 |
| WR | 12.5e-3 | 1.25e-3 | 12.5e-6 | 1.25e-6 |

Range index 0 is always the largest current.

### 2.1 Conventions (mandatory everywhere)
- **SI units only** in the API, protocol and files: V, A, s, Hz, Ω, °C.
- **Potential** = E(WE) − E(RE).
- **Current sign: IUPAC** — anodic (oxidation) current is positive.
- **Impedance**: Z = Ũ/Ĩ, `Z_im` reported with its true sign (capacitive → negative).
  Nyquist plots conventionally show −Z_im; that is a plotting concern only.
- **AC amplitude** is given as **peak** voltage (not RMS).
- Calibration and range scaling are applied **in firmware**; the device streams
  calibrated physical values. The driver never sees raw ADC counts.

---

## 3. Transport

- USB Full-Speed CDC-ACM (virtual serial port). Baud rate is ignored by the device.
- Discovery: match USB VID 0x16C0 / PID 0x05E1 and a USB product string that starts with
  `DenStat` (v1 hardware: `DenStat V1`). This VID/PID pair is shared by many CDC-ACM devices.
  A product string ending in ` Loader` is the bootloader (§4.11), which `connect()` skips and
  `connect_loader()` looks for. Allow explicit `port=` override. Windows does not report the
  product string; ports without one are candidates for both. A candidate counts as a
  DenStat only if it answers `GET_INFO`: with `INFO` a device, with `LDR_INFO` a bootloader.
- One host connection at a time; the driver opens the port exclusively.

---

## 4. Protocol

### 4.1 Framing
Every message is one frame:

```
COBS( header | payload | crc16 ) 0x00
```

- **COBS** encoding, frames delimited by a single `0x00` byte. If the data ends on a full
  254-byte non-zero run, the encoder emits no trailing `0x01` code; decoders accept both
  forms. Empty frames (consecutive delimiters) are skipped silently.
- **header** (little-endian, 5 bytes):

| Field | Type | Meaning |
|---|---|---|
| `ver` | u8 | protocol version, `1` |
| `type` | u8 | message type (§4.3) |
| `seq` | u16 | host: incrementing per request; device: echoes request `seq` in replies, own counter for unsolicited messages |
| `flags` | u8 | bit0 = more fragments follow (reserved, unused in v1; such frames are dropped with a warning). Other bits: send 0, ignore on receipt |

- **crc16**: CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, no reflection, xorout 0)
  over header + payload, appended little-endian.
- Max decoded frame size: 4096 bytes including header and CRC, i.e. payload ≤ 4089 bytes.
  Encoders must refuse larger frames; receivers drop them.
- Frames with bad CRC or unknown `ver` are dropped; the driver logs a warning. If no
  valid `INFO` arrives on connect but a frame with a valid CRC and another `ver` was
  seen, the driver raises `ProtocolError` naming both versions instead of a timeout.

### 4.2 Payload encoding
- **Control messages** (commands, replies, events, info): **MessagePack** map with
  string keys.
- **Data blocks** (`DATA`): packed binary (§4.6) for throughput.
- An empty payload (shown as "—" in §4.3) is sent as zero bytes. Receivers treat zero
  bytes and an empty map alike, as `{}`.

### 4.3 Message types

Host → device:

| Type | Name | Payload | Reply |
|---|---|---|---|
| 0x01 | `GET_INFO` | — | `INFO` |
| 0x02 | `GET_STATUS` | — | `STATUS` |
| 0x03 | `PING` | — | `ACK` |
| 0x10 | `CELL` | `{"on": bool}` | `ACK`/`NACK` |
| 0x11 | `MANUAL_SET` | `{"mode": "pot"\|"gal", "value": float, "current_range": int\|"auto", "bandwidth": int\|"auto"}` | `ACK`/`NACK` |
| 0x12 | `READ` | `{"n_avg": int}` | `READING` |
| 0x20 | `METHOD_LOAD` | method map (§5) | `ACK {"method_id": int, "est_duration": float\|null, "est_points": int\|null}` (null = unbounded) / `NACK` |
| 0x21 | `RUN` | `{"method_id": int}` | `ACK`, then `DATA`/`EIS_POINT`/`EVENT`, then `DONE` |
| 0x22 | `ABORT` | — | `ACK`, then `DONE {"reason": "aborted"}`; if no run is active, `ACK` only (§4.9) |
| 0x30 | `IO_SET` | `{"dout": [bool\|null ×4]?, "aout": float?}` (null = unchanged) | `ACK`/`NACK` |
| 0x31 | `IO_GET` | — | `IO_STATE` |
| 0x32 | `TRIGGER_CFG` | `{"out_on_start": bool, "out_pulse_s": float, "in_start": bool, "in_edge": "rising"\|"falling"}` | `ACK`/`NACK` |
| 0x33 | `MUX_SELECT` | `{"channel": int\|null}` (null = all open) | `ACK`/`NACK` |
| 0x40 | `GET_TEMPS` | — | `TEMPS` |
| 0x41 | `CAL_READ` | `{"offset": int, "length": int}` | `CAL_DATA` / `NACK` (§4.10) |
| 0x42 | `CAL_WRITE_BEGIN` | `{"size": int, "sha256": bin(32)}` | `ACK` / `NACK` |
| 0x43 | `CAL_WRITE_CHUNK` | `{"offset": int, "data": bin}` | `ACK` / `NACK` |
| 0x44 | `CAL_WRITE_END` | — | `ACK {"cal": <as INFO.cal>}` / `NACK` |
| 0x50 | `ENTER_LOADER` | — | `ACK`, then the device restarts in its bootloader (§4.11) |

Device → host:

| Type | Name | Payload |
|---|---|---|
| 0x81 | `ACK` | map (may be empty) |
| 0x82 | `NACK` | `{"code": int, "msg": str}` (§4.7) |
| 0x83 | `INFO` | §4.4 |
| 0x84 | `STATUS` | `{"state": "idle"\|"loaded"\|"running"\|"error", "cell_on": bool, "method_id": int\|null, "t": float, "control": {...}}` |
| 0x85 | `READING` | `{"E": float, "I": float, "E_ce": float, "current_range": int, "flags": int}` |
| 0x86 | `IO_STATE` | `{"dout": [bool×4], "din": [bool×4], "aout": float, "trig_in": bool}` |
| 0x87 | `TEMPS` | `{"t": [float]}`, one per entry of `INFO.temps`, in °C |
| 0x88 | `CAL_DATA` | `{"total": int, "offset": int, "data": bin, "sha256": bin(32)}` (§4.10) |
| 0x89 | `LDR_INFO` | bootloader only, §4.11 |
| 0x90 | `DATA` | packed block, §4.6 |
| 0x91 | `EIS_POINT` | §4.6.2 |
| 0x92 | `EVENT` | `{"t": float, "kind": str, ...}` (§4.8) |
| 0x93 | `DONE` | `{"method_id": int, "reason": "completed"\|"aborted"\|"error"\|"compliance"\|"overtemp"\|"disconnected", "n_points": int, "msg": str?}` |
| 0x9F | `LOG` | `{"level": "debug"\|"info"\|"warn", "msg": str}` |

Request/response: the driver waits for the reply with matching `seq`
(timeout 2 s default; `METHOD_LOAD` and `CAL_WRITE_END` 5 s). Unsolicited messages (`DATA`, `EIS_POINT`,
`EVENT`, `DONE`, `LOG`) may arrive at any time and are dispatched to the active run.
Since the device's own counter can coincide with a request `seq`, a frame is a reply only
if its type is in `0x81–0x8F` **and** its `seq` matches.

`STATUS.t` is the time since run start, 0 if no run is active.

`STATUS.control` is what the control loop applies while the cell is on, and will apply when it
is switched on with `CELL`. It has the fields of `MANUAL_SET` (`mode`, `value`,
`current_range`, `bandwidth`). `value` is the requested setpoint, not rounded to the DAC
resolution. During a run it follows the method; afterwards it keeps the last values. An `ocp`
segment does not change it. At power-up it is `{"mode": "pot", "value": 0.0,
"current_range": "auto", "bandwidth": "auto"}`. A host should compare it with what it
requested before it switches the cell on.

Received messages of an unknown type are dropped with a warning. Received vendor types
(`0xE0–0xFF`) are ignored (debug log); the encoder must refuse to build them.

Auxiliary I/O:
- `IO_SET` and `IO_GET` are accepted during a run. `TRIGGER_CFG` and `MUX_SELECT` are answered
  with `BUSY` during a run.
- At power-up all digital outputs are low, the analog output is 0 V, all multiplexer channels
  are open and `TRIGGER_CFG` is `{out_on_start: false, out_pulse_s: 0.001, in_start: false,
  in_edge: "rising"}`.
- Outputs keep their state at the end of a run, on abort and on disconnect; only the cell is
  opened.

### 4.4 INFO
```json
{
  "model": "DenStat", "hw_rev": "A", "variant": "HR", "serial": "DS-000123",
  "fw_version": "0.1.0", "protocol_version": 1,
  "features": ["cal_backup", "fw_update"],
  "cal": {"valid": true, "date": "2027-01-15", "due": "2028-01-15", "temp_c": 23.4,
          "sha256": "e83595a144312ede3c9fba04a077c8517fc2e7e028fb6cea9190457fcf4ee9e7"},
  "potential_range": [-5.0, 5.0],
  "compliance_v": 12.0,
  "current_ranges": [0.0125, 0.00125, 0.000125, 0.0000125],
  "bandwidth_settings": 4,
  "techniques": {
    "SEQUENCE": {"schema": "builtin/sequence/1"},
    "EIS": {"params": {
      "E_dc":            {"type": "float|str", "unit": "V", "min": -5.0, "max": 5.0, "enum": ["ocp"]},
      "amplitude":       {"type": "float", "unit": "V", "min": 0.0001, "max": 0.033, "default": 0.01},
      "f_start":         {"type": "float", "unit": "Hz", "min": 0.01, "max": 100000.0},
      "f_end":           {"type": "float", "unit": "Hz", "min": 0.01, "max": 100000.0},
      "points_per_decade": {"type": "int", "min": 1, "max": 50, "default": 10},
      "min_cycles":      {"type": "int", "min": 1, "max": 1000, "default": 3},
      "min_t_per_point": {"type": "float", "unit": "s", "min": 0.0, "default": 0.0},
      "t_equilibrate":   {"type": "float", "unit": "s", "min": 0.0, "default": 0.0}
    }, "output": "eis_point"}
  },
  "sequence": {"max_segments": 64, "max_loop_depth": 4, "max_stop_conditions": 4,
               "max_method_bytes": 4000},
  "heartbeat_s": 3.0,
  "eis": {"f_min": 0.01, "f_max": 100000.0, "amp_max": 0.033},
  "max_sample_rate": 10000.0,
  "io": {"dout": 4, "din": 4, "aout": [0.0, 5.0], "trigger": true, "rs485": true, "i2c_ext": true, "mux_channels": 0},
  "temps": [
    {"name": "analog", "limit_c": 60.0},
    {"name": "output stage", "limit_c": 85.0},
    {"name": "mcu", "limit_c": 85.0},
    {"name": "power supply", "limit_c": 85.0}
  ]
}
```
`cal.date` is the day on which the calibration was done. `cal.due` is the last day on which it
may be used; from the next day on it is overdue. It is null if there is no such date. Both are
ISO 8601 dates. The device does not compare `due` with the present date, as it has no clock:
the host warns. `cal.valid` is unaffected by it.

`cal.sha256` is the SHA-256 of the calibration blob (§4.10) as 64 lowercase hex digits, a
string and not `bin`, because hosts store `INFO` as JSON. It is null without a calibration and
absent if the firmware cannot back it up. A host compares it with a stored backup.

`features` (optional, absent = none) lists optional firmware functions: `"cal_backup"` for
§4.10, `"fw_update"` for §4.11. Unknown names are ignored. A host
offers a function only if it is listed; older firmware answers its commands with
`UNKNOWN_TYPE`.

`temps` lists the temperature sensors in the order of `TEMPS.t`. Names are chosen by the
firmware and are for display, except `"analog"`: that is the sensor at the analog front end,
which matters for drift. At most one sensor has this name. `limit_c` is the highest permitted
temperature in °C; the host warns above it. **[TBD-HW: the other names and all limits]**

`mux_channels` is 0 when no multiplexer is attached.

`sequence.max_method_bytes` limits the MessagePack-encoded `METHOD_LOAD` payload of any
technique, including `meta`. The driver checks the encoded size and raises
`ParameterError` stating actual and allowed size. It applies in addition to
`max_segments`: a method can hit the byte limit first.

`heartbeat_s` is the device's heartbeat timeout during a run (§4.9).

`columns` (optional, absent = none) announces extra DATA columns, see §4.6.1.

**Technique schemas.** `techniques` maps each *firmware-native* technique name to
either a reference to a built-in schema (`"schema": "builtin/<name>/<version>"`,
known to the driver) or an inline parameter schema (`"params"`). Inline schema
field keys: `type` (`float`, `int`, `bool`, `str`, `list`, or `a|b` unions), `unit`,
`min`, `max`, `enum`, `default`, `required` (default true if no `default`), `doc`.
`output` is `"data"` (DATA blocks, default) or `"eis_point"`.
The driver must be able to validate and run any technique described inline, even
one it has no dedicated class for (§6.3, generic `Method`). Future firmware adds
techniques here without requiring a driver release.

### 4.5 Flags bitfield (u16), used in `DATA`, `READING`
| Bit | Meaning |
|---|---|
| 0 | current overload (> FS of active range) |
| 1 | potential out of range |
| 2 | compliance limit reached (CE saturated) |
| 3 | range changed at this point |
| 4 | trigger-in seen (`in_edge` of `TRIGGER_CFG`) since the previous point |
| 5 | point excluded from analysis (e.g. settling after range change) |

### 4.6 Data blocks

#### 4.6.1 `DATA` (0x90), little-endian
```
u16  method_id
u32  block_index        # starts at 0, increments by 1; gaps = lost data
u16  n_points
u8   n_cols
u8   col_id[n_cols]
...  column data, column-major, each column n_points of its dtype
```
Column ids and dtypes:

| id | name | dtype | unit |
|---|---|---|---|
| 0 | `t` | float64 | s since run start |
| 1 | `E` | float32 | V, measured WE vs RE |
| 2 | `I` | float32 | A |
| 3 | `E_set` | float32 | V, applied setpoint (pot mode) |
| 4 | `I_set` | float32 | A, applied setpoint (gal mode) |
| 5 | `E_ce` | float32 | V, counter electrode voltage (compliance monitor) |
| 6 | `current_range` | uint8 | index |
| 7 | `flags` | uint16 | §4.5 |
| 8 | `cycle` | uint16 | CV cycle / step index; not sent by `SEQUENCE`, derived in the driver from `loop` and `segment` |
| 9 | `I_fwd` | float32 | A, end of pulse (DPV/NPV) or forward half-cycle (SWV) |
| 10 | `I_rev` | float32 | A, base just before the pulse (DPV/NPV) or reverse half-cycle (SWV) |
| 11 | `Q` | float64 | C, charge integrated since run start |
| 12 | `segment` | uint16 | index of the SEQUENCE segment that produced the point |
| 13 | `loop` | uint16 | iteration count of the innermost active loop |
| 14 | `tag` | uint8 | sample tag (§5.1.3): 0 = none, 1 = pulse/forward, 2 = base/reverse |

Ids 15–127 are reserved for future standard columns; 128–255 for device-specific
columns. Both are announced in `INFO.columns`
(`{"<id>": {"name": str, "dtype": str, "unit": str}}`, id as decimal string).
Allowed dtypes: `float32`, `float64`, `uint8`, `uint16`, `uint32`, `int8`, `int16`, `int32`.
The driver decodes any column whose dtype it knows from either table. Announcements for
ids 0–14, with an unknown dtype, or reusing the name of another column are ignored with
a warning.

Each technique defines which columns it sends (§5). The driver must accept any
column set. A column id with no known dtype makes the block undecodable: drop the
block, record a `data_gap` event and warn. The dropped block's `block_index` counts as
received, so it is reported as one gap, not two.

A block whose length does not match its header exactly, or that repeats a column id, is
malformed (`ProtocolError` in the codec) and handled the same way. `n_points = 0` is valid.

#### 4.6.2 `EIS_POINT` (0x91), MessagePack
```json
{"index": 0, "f": 1000.0, "Z_re": 101.2, "Z_im": -15.9, "E_dc": 0.2, "I_dc": 1.2e-6,
 "E_ac": 0.0099, "I_ac": 9.7e-5, "current_range": 1, "n_cycles": 20, "t": 12.3, "flags": 0}
```
`E_ac`/`I_ac` are measured peak amplitudes. `|Z|` and phase are derived in the driver.

### 4.7 Error codes (`NACK.code`)
| Code | Name |
|---|---|
| 1 | `BAD_FRAME` |
| 2 | `UNKNOWN_TYPE` |
| 3 | `BAD_PARAM` (msg names the parameter) |
| 4 | `OUT_OF_RANGE` |
| 5 | `BUSY` (method running) |
| 6 | `NOT_LOADED` |
| 7 | `UNSUPPORTED` (technique/feature not available on this device) |
| 8 | `HW_FAULT` |
| 9 | `OVERTEMP` |
| 10 | `CAL_INVALID` (never used to reject a measurement; `CAL_READ` without a calibration. The driver warns on connect if `INFO.cal.valid` is false) |
| 11 | `BAD_SIGNATURE` (invalid signature, or unknown or revoked key; msg says which) |
| 12 | `WRONG_DEVICE` (a calibration for another serial, hw_rev or variant) |
| 13 | `FLASH_ERROR` (erasing, writing or verifying flash failed) |
| 14 | `DOWNGRADE` (a firmware image with a lower security counter than the installed one) |
| 15 | `BAD_STATE` (command out of order, e.g. a chunk without a begin or at the wrong offset) |
| 16 | `CAL_WITHDRAWN` (the factory has withdrawn this calibration) |

### 4.8 Events (`EVENT.kind`)
`range_change {"from": int, "to": int}`, `overload`, `compliance`, `cycle_start {"cycle": int}`,
`step_start {"step": int}`, `eis_freq_start {"index": int, "f": float}`, `trigger_in`,
`cell_on`, `cell_off`, `overtemp {"sensor": int, "temp": float}` (°C),
`segment_start {"segment": int, "label": str?}`, `loop_iter {"loop": int, "iter": int}`,
`stop_condition {"segment": int, "condition": int, "action": str}`.
`t` in every event is the time since run start. `cycle_start` and `step_start` are reserved
for future native techniques; `SEQUENCE` does not emit them.
`trigger_in` is sent when a trigger arrives that was waited for, by a start trigger (`t` = 0)
or `wait_trigger`. Other triggers during a run only set flag bit 4.
Unknown event kinds are kept in the result and passed to the user unchanged.

### 4.9 Safety requirements (firmware and driver)
Firmware (and simulator):
- **USB loss**: on USB disconnect, reset or suspend while a run is active or the cell is
  on, abort the run and open the cell. The resulting `DONE {"reason": "disconnected"}` is
  normally lost; that is fine.
- **Heartbeat**: if no valid frame arrives from the host for `INFO.heartbeat_s` (default
  3 s) while a run is active or the cell is on, abort the run (`DONE` reason
  `"disconnected"`) and open the cell. This includes a cell switched on manually or left on
  by `cell_off_at_end: false`. The timer is paused while the device is processing a request
  (e.g. a long `READ`).
- `ABORT` and `CELL {"on": false}` are always accepted, never answered with `BUSY`.
  `CELL {"on": false}` during a run also aborts it. `PING` is also accepted during a run.
- An abort always opens the cell, regardless of `cell_off_at_end`.

Driver:
- While connected, send `PING` at least every 1 s (every `heartbeat_s / 3` if that is
  shorter), from a background thread, so slow user code cannot stall it. If two heartbeats
  in a row are not answered, the connection counts as lost.
- On any exception or `KeyboardInterrupt` during a run, send `ABORT`, then
  `CELL {"on": false}`, before propagating. This includes `KeyboardInterrupt` while waiting on
  a `RunHandle`, and an interrupt that arrives while the run is being started.
- If sending a frame was interrupted, the next one is preceded by an extra `0x00`, so that an
  `ABORT` is not lost.

### 4.10 Calibration backup and restore
The factory signs every calibration; the device accepts only signed ones. A host can therefore
save the calibration and write it back, for instance after flash corruption, but never create
or change one. Firmware that supports this lists `"cal_backup"` in `INFO.features`.

**Blob.** The calibration is transferred as one blob, at most 2032 bytes (one 2 KB flash page
minus its header; typically 300–500 bytes):

```
blob = msgpack {"body": bin, "sig": bin(64)}
body = msgpack {"format": int, "serial": str, "hw_rev": str, "variant": str,
                "date": str, "due": str|nil, "temp_c": float|nil,
                "counter": int, "key_id": int, "data": bin}
sig  = Ed25519 over b"DENSTAT-CAL-v1" + body
```

`format` is the layout version of the body, `data` the coefficients, private to the firmware.
`date`, `due` and `temp_c` mean the same as in `INFO.cal`. `counter` numbers the calibrations
of a device; the device refuses a counter below the lowest it accepts, which the factory raises
to withdraw a calibration. `key_id` names the key that signed it; the public keys are in the
firmware. The host reads the fields for display, does not check the signature and never
changes a blob. `INFO.cal.sha256` is the SHA-256 of the whole blob.

**Backup.** `CAL_READ` returns at most 2048 bytes from `offset`, in `CAL_DATA`; `total` is the
size of the blob and `sha256` its hash, in every reply. The host reads from 0 until it has
`total` bytes and checks the hash. Without a calibration: `NACK CAL_INVALID`.

**Restore.** `CAL_WRITE_BEGIN` with the size and SHA-256 of the blob, then `CAL_WRITE_CHUNK`s of
at most 2048 bytes at consecutive offsets from 0, then `CAL_WRITE_END`.
- `BEGIN` refuses a size above the slot with `OUT_OF_RANGE`. A `BEGIN` while a write is open
  discards that write.
- A `CHUNK` without `BEGIN` or at another offset gets `BAD_STATE`, one beyond `size`
  `OUT_OF_RANGE`; both discard the write. The host starts again with `BEGIN`.
- `END` checks in this order: all bytes received (`BAD_STATE`); SHA-256 (`BAD_PARAM`);
  the blob decodes (`BAD_PARAM`); key known and signature valid (`BAD_SIGNATURE`); `serial`,
  `hw_rev`, `variant` of this device (`WRONG_DEVICE`); `format` readable by this firmware
  (`UNSUPPORTED`); counter not withdrawn (`CAL_WITHDRAWN`). The device then writes the
  inactive one of two slots, verifies it and switches (`FLASH_ERROR`), so that power loss at any
  moment leaves the old or the new calibration. Only then it replies `ACK {"cal": ...}`, with
  `INFO.cal` of the new calibration, which is in use from then on.
- After `END`, successful or not, no write is open. Restoring the active calibration succeeds.
- A disconnect, or `heartbeat_s` without a frame while a write is open, discards the write.
  The old calibration stays in use.

All four commands are answered with `BUSY` while a run is active or the cell is on.
A firmware update never erases the calibration.

### 4.11 Firmware update
Firmware that supports this lists `"fw_update"` in `INFO.features`. The device has a bootloader
that is never updated. It checks every image before it erases anything, and starts the firmware
only if a complete, verified image is installed. An interrupted update therefore leaves the
device in its bootloader, from where the update is simply repeated.

**Image.** A file of a 512-byte header followed by the payload (at most 88 064 bytes in all on
v1 hardware). Header, little-endian:

| Offset | Size | Field |
|---|---|---|
| 0 | 4 | `magic` = `DSFW` |
| 4 | 2 | `header_version` = 1 |
| 6 | 2 | `header_size` = 512 |
| 8 | 2 | `model` (1 = DenStat V1) |
| 10 | 2 | `hw_rev_mask` (bit 0 = rev A, bit 1 = rev B, …) |
| 12 | 2 | `variant_mask` (bit 0 = HR, bit 1 = LR, bit 2 = WR) |
| 14 | 2 | reserved, 0 |
| 16 | 8 | version: major, minor, patch, build (u16 each) |
| 24 | 4 | `security_counter` |
| 28 | 2 | `min_cal_format` |
| 30 | 2 | `max_cal_format` |
| 32 | 4 | `payload_size` |
| 36 | 32 | `payload_sha256` |
| 68 | 8 | `build_time` (Unix seconds) |
| 76 | 4 | `key_id` |
| 80 | 64 | `sig`: Ed25519 over `b"DENSTAT-FW-v1"` + bytes 0–79 |
| 144 | 368 | zero |

The version is written `"major.minor.patch"`; the build number is not part of it. The firmware
key differs from the calibration key; the bootloader holds the public keys.

**Entering the bootloader.** `ENTER_LOADER` (only while no run is active and the cell is off,
otherwise `BUSY`) is answered with `ACK`; then the device restarts and its port disappears. The
bootloader appears as a port with the product string `DenStat V1 Loader` within about 3 s.
It also starts if the installed firmware is not valid or failed to start three times in a row.

**Bootloader protocol.** The same framing (§4.1, §4.2) and `ACK` / `NACK` (§4.7). The bootloader
has no heartbeat and never switches the cell on.

| Type | Name | Payload | Reply |
|---|---|---|---|
| 0x01 | `GET_INFO` | — | `LDR_INFO` |
| 0x03 | `PING` | — | `ACK` |
| 0x60 | `LDR_BEGIN` | `{"header": bin(512)}` | `ACK` / `NACK` (timeout 5 s) |
| 0x61 | `LDR_CHUNK` | `{"offset": int, "data": bin}` | `ACK` / `NACK` |
| 0x62 | `LDR_END` | — | `ACK {"version": str}` / `NACK` (timeout 5 s) |
| 0x63 | `LDR_BOOT` | — | `ACK`, then the firmware starts |

```
LDR_INFO = {"loader_version": str, "model": str, "hw_rev": str, "variant": str, "serial": str,
            "app_valid": bool, "app_version": str|nil, "min_version": str|nil,
            "pending": bool, "max_image_size": int, "chunk_size": int,
            "reason": "no_app"|"invalid"|"boot_failed"|"requested"|"button"}
```

`app_version` is the installed firmware, also if it is not valid. `min_version` is the version
that belongs to the stored security counter, for display. `pending` is true while a new
firmware is installed but has not confirmed that it runs. `max_image_size` includes the header;
`chunk_size` is the largest `LDR_CHUNK` data (2048 on v1 hardware). `reason` says why the
bootloader runs; unknown reasons are shown as they are.

- `LDR_BEGIN` checks, in this order and before anything is erased: the header (`BAD_PARAM`);
  key known and signature valid (`BAD_SIGNATURE`); model, hardware revision and variant of
  this device (`WRONG_DEVICE`); `security_counter` not below the stored one (`DOWNGRADE`;
  the same counter is allowed, so that a version can be installed again); the format of the
  stored calibration within `min_cal_format` … `max_cal_format` (`WRONG_DEVICE`); the size
  (`OUT_OF_RANGE`). Then it erases the firmware, which is invalid from now on, and replies.
- `LDR_CHUNK`s carry the payload at consecutive offsets from 0. A chunk without `LDR_BEGIN`
  or at another offset gets `BAD_STATE`, one beyond `payload_size` `OUT_OF_RANGE`; both end the
  install. The host starts again with `LDR_BEGIN`.
- `LDR_END` checks that the payload is complete (`BAD_STATE`) and its SHA-256 (`BAD_PARAM`),
  then marks the firmware valid and replies with its version.
- `LDR_BOOT` without a valid firmware: `BAD_STATE`.
- A disconnect during an install leaves it incomplete; the firmware stays invalid.

**Anti-rollback.** The bootloader stores a security counter. A newly started firmware raises it
to its own counter once it has checked itself, and clears `pending`. Until then, the previous
version can still be installed.

A firmware update keeps the calibration and the identity of the device.

---

## 5. Methods

### 5.0 Architecture
The firmware implements only a few **native techniques**:

| Native technique | Purpose |
|---|---|
| `SEQUENCE` | generic waveform engine: segments, loops, sampling rules, stop conditions (§5.1) |
| `EIS` | potentiostatic impedance (sine excitation + demodulation) (§5.3) |

Every classic technique (OCP, CA, CP, LSV, CV, DPV, SWV, NPV, …) is a **recipe in the
driver** that compiles to a `SEQUENCE` (§5.2). New techniques requested by users are
therefore normally a driver release only, with no firmware update. Future firmware
may add more native techniques; they are announced with a schema in `INFO.techniques`
(§4.4) and the driver can run them generically.

`METHOD_LOAD` payload:
```json
{
  "technique": "SEQUENCE",          // a native technique name from INFO.techniques
  "params": { ... },
  "common": {
    "current_range": "auto",        // or int index
    "auto_range_min": 1,            // optional: lowest-current range allowed in auto
    "bandwidth": "auto",            // or 0..3
    "cell_off_at_end": true,
    "trigger": {"wait_in": false, "pulse_out": false},
    "mux_channel": null
  },
  "meta": {"recipe": "CV", "recipe_version": 1, "recipe_params": { ... }}  // informational, echoed into results
}
```
All times in s, potentials in V (vs RE), currents in A, rates in V/s, charge in C.

- `trigger.wait_in`: after `RUN` is acknowledged, the run starts only when a trigger arrives.
  Until then the state is `"running"` with `t` = 0, the cell stays as it was, and the run can be
  aborted. `trigger.pulse_out`: send a trigger pulse at `t` = 0.
- `in_start` and `out_on_start` of `TRIGGER_CFG` do the same for every run. Edge and pulse
  length always come from `TRIGGER_CFG`.
- `mux_channel`: select this channel before the start; null = leave the selection unchanged.
  The channel stays selected after the run.

### 5.1 `SEQUENCE` (schema `builtin/sequence/1`)

```json
{
  "mode": "pot",                    // initial control mode: "pot" | "gal"
  "columns": [0, 1, 2, 3, 6, 7, 12],// DATA columns to stream (§4.6.1)
  "items": [ <segment | loop>, ... ]
}
```

#### 5.1.1 Segments
Every segment has `"seg"` (kind), optional `"label"` (str, echoed in `segment_start`),
optional `"mode"` (`"pot"`/`"gal"`, switches control mode at segment start),
optional `"record"` (bool, default true; false = conditioning, no data),
optional `"sample"` (§5.1.3) and optional `"stop"` (§5.1.4).

| `seg` | Fields | Behaviour |
|---|---|---|
| `hold` | `value`, `t` | hold E (pot) or I (gal) at `value` for `t`. `t: null` = until a stop condition fires (requires `stop`) |
| `ramp` | `from`, `to`, `rate`, `step` | staircase ramp from `from` to `to`, increment `step` > 0 (sign follows direction), at `rate` > 0 (V/s or A/s), see below. `from: null` = continue from current value |
| `pulse_train` | `base_from`, `base_to`, `base_step`, `pulse`, `t_pulse`, `t_period`, `pulse_step?`, `n_pulses?` | staircase of base values; each period holds `base` for `t_period − t_pulse`, then applies `base + pulse` for the final `t_pulse`. `pulse_step` (signed, default 0) is added to `pulse` after every period. `n_pulses` sets the number of periods and is required if `base_step` is 0; otherwise it follows from the staircase. Covers DPV/NPV-style waveforms |
| `square_train` | `base_from`, `base_to`, `base_step`, `amplitude`, `frequency` | Osteryoung square wave: on each base level, forward half-cycle at `base + amplitude`, reverse at `base − amplitude`. `amplitude` may be negative, for cathodic scans |
| `ocp` | `t` | open circuit (cell relay open or CE high-Z, **[TBD-HW]**), measure E only |
| `set_io` | `dout: [bool\|null ×4]`, `aout: float\|null`, `trigger_pulse_s: float\|null` | zero-duration: change aux outputs and send a trigger pulse (null or missing = unchanged) |
| `wait_trigger` | `edge` (default `"rising"`), `timeout` (default 0) | hold the current value until an edge arrives at trigger in, sampling like `hold`; after `timeout` continue with the next item; 0 = wait forever |
| `set_range` | `current_range`, `bandwidth` | zero-duration: change range/bandwidth (`"auto"` allowed, null = unchanged) |

Ramps: every level lasts `step / rate`. The first level is `from` itself if given, or one
step after the current value for `from: null`, so chained ramps do not repeat the turning
point. The last level is exactly `to`, even if that makes the last step smaller. The
"current value" is the last setpoint in the same control mode; at the start of a run, after
a mode change and after `ocp` it is the measured value.

Segments are numbered from 0 in order of description (loops not counted); this is the
`segment` column and event field. Loops are numbered likewise (`loop_iter.loop`).
Iterations count from 0; the `loop` column is 0 outside loops.

#### 5.1.2 Loops
```json
{"loop": 3, "label": "cycles", "items": [ <segment | loop>, ... ]}
```
`loop: 0` = repeat until a stop condition with action `"end_loop"` or `"end"` fires.
Nesting depth ≤ `INFO.sequence.max_loop_depth`. Total segments after expansion of
loops is not limited; the *description* is limited to `INFO.sequence.max_segments` and
`INFO.sequence.max_method_bytes`.

#### 5.1.3 Sampling
```json
"sample": {"interval": 0.01}                       // periodic, s: at interval, 2·interval, …
                                                   // after segment start
"sample": {"per_step": "end", "avg": 0.2}          // ramps/trains: one point per step,
                                                   // averaging the last 20 % of each step
"sample": {"points": ["pulse_end", "base_end"], "avg": 0.2}   // pulse/square trains
```
- `per_step`: `"end"` | `"start"` | `"all"` (all ADC samples, decimated to `max_sample_rate`).
- `avg`: fraction of the step to average over, > 0 … 1, default 0.2. `t` is the end of the
  averaging window.
- For `pulse_train` / `square_train` the device emits one row per period with
  `I_fwd` and `I_rev` samples and `I = I_fwd − I_rev`. For `pulse_train`, `I_rev` is the
  base sampled just before the pulse and `I_fwd` the end of the pulse.
  Both are averaged over the same time: `avg` × the pulse duration (or half-cycle).
  `E` and `E_set` are the base value (for `square_train` the level between both
  half-cycles); if `base_step` is 0 they are the pulse value. `t` is the end of the period.
- Trains have their own sampling setting: they accept `{"per_step": "end"}` (default) or
  `points`, inherit it only from the previous train, and do not affect other segments.
- If `"points"` is given, the device instead emits one row per listed sample, with `I` the
  sampled current and `tag` 1 = pulse/forward (`"pulse_end"`) or 2 = base/reverse
  (`"base_end"`). `tag` is 0 for all other rows.
- If omitted: segment inherits the previous segment's sampling; first segment
  default `{"interval": 0.01}`. `hold` and `ocp` have no steps: they inherit the most
  recent `interval` instead (or the default), and an explicit `per_step` or `points` on
  them is invalid. This does not change what later segments inherit.

#### 5.1.4 Stop conditions
```json
"stop": [{"if": "I", "op": ">", "value": 1e-3, "action": "next"},
         {"if": "Q", "op": ">=", "value": 0.5, "action": "end"}]
```
- `if`: `"E"`, `"I"`, `"Q"` (charge since run start), `"Q_seg"` (charge in this
  segment), `"t_seg"`, `"E_ce"`, `"dEdt"`, `"dIdt"`, `"din0"`…`"din3"`.
- `op`: `>`, `>=`, `<`, `<=`.
- `action`: `"next"` (go to next item), `"end_loop"` (leave innermost loop),
  `"end"` (finish run, reason `"completed"`), `"abort"` (finish, reason `"error"`).
- Up to `INFO.sequence.max_stop_conditions` per segment; evaluated on every ADC sample
  (not only recorded points). A fired condition emits a `stop_condition` event.

### 5.2 Driver recipes
Each recipe is a driver class that compiles to a `Sequence` (§6.3). Reference definitions:

| Recipe | Parameters | Compiles to |
|---|---|---|
| `OCP` | `t_run`, `t_interval` | `ocp(t_run)`, sample interval |
| `CA` | `steps: [(E, t)]`, `t_interval` | one `hold` per step (pot) |
| `CP` | `steps: [(I, t)]`, `t_interval`, `E_limits` | `hold` per step (gal) + stop on E outside limits (`action: "end"`) |
| `LSV` | `E_begin`, `E_end`, `scan_rate`, `E_step` | `ramp`, `per_step: "end"` |
| `CV` | `E_begin`, `E_vertex1`, `E_vertex2`, `scan_rate`, `E_step`, `n_cycles`, `E_end?` | loop `n_cycles` × [`ramp` → v1, `ramp` → v2, `ramp` → begin]; last leg ends at `E_end` if given (compiled as a loop of `n_cycles − 1` plus the last cycle written out) |
| `DPV` | `E_begin`, `E_end`, `E_step`, `E_pulse`, `t_pulse`, `scan_rate` | `pulse_train` with `t_period = E_step/scan_rate`; `E_pulse` > 0, applied in scan direction |
| `SWV` | `E_begin`, `E_end`, `E_step`, `amplitude`, `frequency` | `square_train`; `amplitude` > 0, forward half-cycle in scan direction |
| `NPV` | `E_base`, `E_begin`, `E_end`, `E_step`, `t_pulse`, `t_period` | `pulse_train` with `base_step` 0, `pulse = E_begin − E_base`, `pulse_step` = ±`E_step`, `n_pulses` from the range |
| `CCD` (galvanostatic charge–discharge) | `I_charge`, `I_discharge`, `E_max`, `E_min`, `n_cycles`, `t_rest`, `t_interval` | loop: `hold`(gal, +I) stop E≥E_max → `hold` rest → `hold`(gal, −I) stop E≤E_min → rest. Both currents are given as positive magnitudes; charge/discharge holds use `t: null`; rest is a 0 A hold, omitted if `t_rest` is 0 |
| `PAD` (pulsed amperometric detection) | `[(E, t, sample?)]`, `n_repeats` | loop of `hold`s with `record: false`; flagged steps are ramps with a single level, giving one point averaged over the last 20 % |

Common recipe options (all recipes): `current_range`, `bandwidth`, `pretreatment`
(list of `(E, t)` → `hold`s with `record: false`), `equilibration_t` (`hold` at the
first value, `record: false`), `cell_off_at_end`, `trigger`, `mux_channel`.

Rules:
- For CV, if `E_end` is omitted the last cycle ends at `E_begin`. One point is recorded at
  `E_begin`; all ramps then use `from: null`, so no turning point is recorded twice.
- The driver adds the column `cycle`, counting from 0: the cycle for CV and CCD, the
  repetition for PAD, the step index for CA and CP.
- CP applies `E_limits` during `equilibration_t` as well; `E_limits: null` disables them.
- `pretreatment` is always potentiostatic. `OCP` does not support `equilibration_t`.
- For DPV/SWV/NPV `I` = `I_fwd − I_rev`.
- The **driver validates** recipe parameters (fast, clear error messages) and then
  validates the compiled SEQUENCE against `INFO` (potential window, current ranges,
  `max_segments`, `max_method_bytes`, loop depth, `interval ≥ 1/max_sample_rate`,
  `rate/step ≤ max_sample_rate`). The firmware validates again and may `NACK`.
- Galvanostatic segments require a fixed `current_range` (not `"auto"`) and
  |I| ≤ full scale of that range.
- Recipe name and parameters go into `meta` so results record what the user asked
  for, not only the compiled sequence.

### 5.3 `EIS` (native)
Params per the `INFO.techniques.EIS.params` schema: `E_dc` (float or `"ocp"`),
`amplitude` (V peak), `f_start`, `f_end`, `points_per_decade`, `min_cycles`,
`min_t_per_point`, `t_equilibrate`. Frequencies are log-spaced from `f_start` to `f_end`
(either direction), both included: n = ⌈|log10(f_end/f_start)| · points_per_decade⌉ equal
intervals. Each frequency is measured for a whole number of cycles, at least `min_cycles`
and at least `min_t_per_point`. Output: `EIS_POINT` messages. Future `GEIS` (galvanostatic) uses
the same output and would be announced in `INFO.techniques`.
`EIS` does not support the recipe options `pretreatment` and `equilibration_t`; setting
them raises `ParameterError`. Use `t_equilibrate`.

---

## 6. Python API

Package: `pydenstat`, import name `denstat`. Python ≥ 3.10.
Dependencies: `pyserial`, `numpy`, `msgpack`. Optional: `pandas` (for `to_dataframe`).
Pure Python, no compiled extensions.

### 6.1 Top level
```python
import denstat

denstat.list_devices() -> list[DeviceDescriptor]      # port, serial, variant (via INFO)
denstat.connect(port: str | None = None, *, simulate: bool | SimConfig = False,
                timeout: float = 2.0) -> Device       # None = first that answers
denstat.connect_loader(port: str | None = None, *, simulate: bool | SimConfig = False,
                       timeout: float = 2.0) -> Loader   # §4.11
denstat.FirmwareImage.from_bytes(data) -> FirmwareImage # header fields, checks the payload hash
```

`Loader` has `info: LoaderInfo`, `check(image) -> str` (why it does not fit, or empty),
`install(image, progress=None) -> str` (the version; `progress(done, total)` after each chunk),
`boot()`, `refresh() -> LoaderInfo` and `close()`; it is a context manager. Unlike `Device`, it
is used from one thread.

`list_devices()` opens every candidate port briefly. Ports that are in use or do not answer
are skipped with a logged warning. If `connect()` finds nothing, its error lists the ports
tried and the reasons.

### 6.2 Device
```python
class Device:                     # also a context manager (closes, cell off)
    info: DeviceInfo              # parsed INFO (dataclass)
    def status(self) -> Status
    def ping(self) -> float       # round-trip seconds
    def cell(self, on: bool) -> None
    def set_potential(self, E: float, *, current_range="auto", bandwidth="auto") -> None
    def set_current(self, I: float, *, current_range: int, bandwidth="auto") -> None
    def read(self, n_avg: int = 1) -> Reading
    def temperatures(self) -> list[float]
    def read_calibration(self) -> CalibrationBlob          # backup, §4.10
    def write_calibration(self, cal: CalibrationBlob | bytes) -> Calibration  # restore
    def enter_loader(self) -> None                          # restart in the bootloader, §4.11

    def run(self, method: Method) -> Iterator[Chunk]       # load + run, yields as data arrives
    def run_blocking(self, method: Method, *, progress: Callable[[Chunk], None] | None = None) -> Result
    def start(self, method: Method) -> RunHandle            # non-blocking, background thread
    def abort(self) -> None
    @property
    def last_result(self) -> Result | None

    io: IO                        # .state(), .dout, .din, .aout, .trigger_in,
                                  # .trigger_cfg(...), .mux_select(ch); dout, aout assignable
    def close(self) -> None
```
- `run()` is a generator; breaking out of the loop aborts the run.
- `Ctrl+C` during a run must send `ABORT` and turn the cell off before re-raising.
- All public methods are thread-safe (one internal lock per device, held per
  request/reply, never for a whole run, so `abort()` works from any thread).

### 6.3 Methods (dataclasses with validation)
Three layers, all producing a `Method` that `Device.run()` accepts:

**a) Recipes** — dataclasses for the classic techniques (§5.2):
```python
denstat.OCP(t_run, t_interval=0.1)
denstat.CA(steps=[(E, t), ...], t_interval=0.01, **common)
denstat.CP(steps=[(I, t), ...], t_interval=0.01, E_limits=(-5, 5), current_range=..., **common)
denstat.LSV(E_begin, E_end, scan_rate, E_step=0.001, **common)
denstat.CV(E_begin, E_vertex1, E_vertex2, scan_rate, E_step=0.001, n_cycles=1, E_end=None, **common)
denstat.DPV(E_begin, E_end, E_step, E_pulse, t_pulse, scan_rate, **common)
denstat.SWV(E_begin, E_end, E_step, amplitude, frequency, **common)
denstat.NPV(E_base, E_begin, E_end, E_step, t_pulse, t_period, **common)
denstat.CCD(I_charge, I_discharge, E_max, E_min, n_cycles=1, t_rest=0.0, t_interval=0.1,
            current_range=..., **common)
denstat.PAD(steps=[(E, t, sample), ...], n_repeats=1, **common)
denstat.EIS(E_dc, amplitude, f_start, f_end, points_per_decade=10, min_cycles=3,
            min_t_per_point=0.0, t_equilibrate=0.0, **common)
# common: current_range="auto", bandwidth="auto", pretreatment=None,
#         equilibration_t=0.0, cell_off_at_end=True, trigger=None, mux_channel=None
```
Each recipe has `.compile(info) -> Sequence`. Every `Method` has `.to_payload(info) -> dict`
returning the native `METHOD_LOAD` payload.

**b) Sequence builder** — for anything not covered by a recipe:
```python
from denstat.sequence import Sequence, hold, ramp, pulse_train, ocp, loop, stop, sample

seq = Sequence(mode="pot", columns=["t", "E", "I", "current_range", "flags", "segment"], items=[
    hold(0.0, t=5, record=False, label="condition"),
    loop(10, [
        ramp(None, 0.8, rate=0.1, step=0.001, sample=sample(per_step="end")),
        hold(0.8, t=2, stop=[stop("I", ">", 1e-3, "end")]),
        ramp(None, 0.0, rate=0.1, step=0.001),
    ], label="cycles"),
], current_range="auto")
dev.run(seq)
```
Columns may be given by name; the builder maps them to ids.

**c) Generic method** — for a native technique the driver has no class for:
```python
denstat.Method("NEWTECH", params={...}, **common)    # validated against INFO schema
```

**Extension point.** Recipes are registered in a registry:
```python
@denstat.register_recipe("MYTECH", version=1)
@dataclass
class MyTech(denstat.Recipe):
    ...
    def compile(self, info: DeviceInfo) -> Sequence: ...
```
Built-in recipes use the same mechanism. `denstat.recipes()` lists them;
`Method.from_dict()` uses the registry so saved methods of any registered recipe reload.
`compile()` should return `self.build_sequence(items, mode=…, columns=…, initial=…)`, which
adds the common options. A recipe may override `derive_columns(columns)` to add computed
columns to each block of data.

Saved form: `{"recipe": str, "recipe_version": int, "params": {…}, "common": {…}}`; other
methods use `"technique"` instead of the recipe fields. A recipe saved with a newer version
than the registered one is refused, an older one loads with a warning.

Common to all:
- `Method.validate(info: DeviceInfo)` raises `denstat.ParameterError` with a clear message
  (recipe-level checks first, then the compiled native payload against INFO / schema).
- `Method.to_dict()` / `Method.from_dict()` round-trip; methods can be saved as JSON
  (recipe name + params, not the compiled sequence).
- `Method.estimate(info)` → `(duration_s, n_points)` computed locally from the compiled
  sequence (loops with `loop: 0` or stop conditions → upper bound or `None`).

### 6.4 Results
```python
@dataclass
class Chunk:          # one DATA block or EIS point, for live plotting
    columns: dict[str, np.ndarray]
    events: list[Event]

class Result:
    method: Method
    info: DeviceInfo
    started_at: datetime; finished_at: datetime
    reason: str                       # DONE.reason
    message: str                      # DONE.msg, "" if absent
    data: dict[str, np.ndarray]       # concatenated columns
    events: list[Event]
    def to_dataframe(self) -> "pandas.DataFrame"
    def save(self, path) -> None      # writes <path>.csv + <path>.json
    @classmethod
    def load(cls, path) -> "Result"
```
- For EIS, `data` has `f, Z_re, Z_im, Z_abs, phase_deg, E_dc, I_dc, E_ac, I_ac, current_range, flags,
  n_cycles, t`.
- **File format**: CSV with a header row of column names (SI units in the header,
  e.g. `t [s]`), plus a JSON sidecar containing method, device info, calibration
  status, timestamps (ISO 8601, UTC), driver version, events, and `"format": "denstat-result/1"`.
- Lost data (gap in `block_index`) → warning + event
  `data_gap {"first_block": int, "n_blocks": int|null}` in the result (null = unknown).
- If the connection is lost during a run, the driver raises `DenstatConnectionError`; the
  data received until then is available as `Device.last_result`, reason `"disconnected"`.

### 6.5 Exceptions
`DenstatError` (base) → `DenstatConnectionError`, `DenstatTimeoutError`, `ProtocolError`,
`DeviceError` (has `.code`, `.msg` from NACK), `ParameterError`, `BusyError`, `InLoaderError`
(the device waits in its bootloader; `.info` is its `LDR_INFO`).

`DenstatConnectionError` and `DenstatTimeoutError` also inherit from the Python builtins
`ConnectionError` and `TimeoutError`. `denstat.ConnectionError` and `denstat.TimeoutError`
are aliases for them; driver code and docs use the long names.

---

## 7. Simulator

`denstat.connect(simulate=True)` returns a normal `Device` whose transport is an
in-process fake that implements this protocol byte-for-byte (frames, COBS, CRC,
MessagePack, packed `DATA`). The same driver code path is used as with hardware.

```python
denstat.SimConfig(variant="HR", cell=denstat.sim.Randles(Rs=100, Rct=1e3, Cdl=1e-6),
                  noise_rel=1e-3, noise_abs=1e-9, speed=0.0, seed=0)
```
- `speed=0` → as fast as possible; `speed=1` → real time.
- Cell models (`denstat.sim`): `Resistor(R)`, `RC(R, C)` (series), `Randles(Rs, Rct, Cdl)`,
  `RedoxCouple(E0, n=1, c=1.0, D=1e-9, A=1e-5, k0=1e-2, alpha=0.5, Rs=0, Cdl=0)` for
  CV/LSV/DPV/SWV/CA via a simple 1-D finite-difference diffusion simulation (Butler–Volmer).
  Units: mol/m³, m²/s, m², m/s, Ω, F. Initially only the reduced form is present, with a
  trace (1e-6) of the oxidised form defining the open-circuit potential.
- EIS on any model uses its analytic impedance plus noise.
- The simulator must emulate: range limits and overload flag, auto-ranging with
  `range_change` events, compliance limit, `BUSY`, `ABORT`, `NACK` on invalid params, and
  the §4.9 safety rules. The heartbeat timeout runs on wall-clock time at any `speed`;
  `SimConfig(heartbeat_s=3.0)` sets it for tests. Because the simulator runs in the
  host's process, a run counts the host's silence only while the run itself was being
  scheduled: after a pause of the run thread longer than `heartbeat_s/2` (the whole
  process stalled), the timeout starts again. As a run can also crowd out the host's
  threads, it pauses for up to 1 s at the timeout and goes on if a frame arrives.
- The simulator implements the **native** techniques only (`SEQUENCE` with all segment
  kinds, loops, sampling modes and stop conditions; `EIS`) — exactly like the firmware.
  Recipes are never special-cased in the simulator. This guarantees recipes are tested
  through the same path as on hardware.
- `SimConfig(extra_techniques={...})` lets tests announce an extra native technique
  with an inline schema, to test the generic `Method` path. The simulator validates the
  parameters; running it holds 0 V for 1 s and sends 10 points of `t`, `E`, `I`.
- `SimConfig(mux_channels=0, io_loopback=False, trigger_period=None)`: number of multiplexer
  channels, each with its own copy of the cell; digital outputs wired to the inputs (otherwise
  low); time between simulated trigger-in pulses, which arrive at run times `k × trigger_period`
  and, for a start trigger, one period after `RUN`. With no channel selected, the simulated
  cell is 1 TΩ.
- Single readings: the cell state advances in wall-clock time. With the cell off, I = 0 and
  E is the open-circuit potential. `E_ce` is modelled as −E (no drop between RE and CE).
  `noise_rel` applies to E and I, `noise_abs` (A) to I only. Current beyond full scale is
  clipped and flagged as overload.
- Stop conditions use noise-free values and are evaluated at least 10 times per recorded
  point or step, limited to `max_sample_rate` and to at most 0.1 s apart (real firmware:
  every ADC sample).
- `INFO` returns the §4.4 example adapted to the chosen variant, `serial="SIM-0001"`.
- Calibration (§4.10): `SimConfig(calibration=True, cal_min_counter=0)`. `True` is a
  calibration for the simulated device, `False` none, a `bytes` blob is used unchecked.
  The simulator accepts blobs signed with its test key (`key_id` 0x51), whose secret key is
  public in `denstat.sim.calibration`; real devices never accept it.
  `denstat.sim.make_calibration(...)` makes such blobs for tests. It accepts `format` 1 only
  and counters from `cal_min_counter` on; the write to flash never fails.
- Firmware (§4.11): `SimConfig(unit=SimUnit())` makes connections reach the same simulated
  device, whose firmware version, security counter (1 at first), calibration and mode
  (firmware or bootloader) persist; without a unit each connection gets a new device.
  `ENTER_LOADER` ends the connection, and the next one with the same unit reaches the
  bootloader. `SimUnit.power_cycle()` restarts the device. The bootloader accepts images signed
  with the public test key `key_id` 0x52 (`denstat.sim.make_firmware(...)`); the firmware
  confirms itself when it starts. The bootloader takes no time to erase or write.

---

## 8. Open items

**Future extensions**
- `METHOD_LOAD` fragmentation using header `flags` bit0, to lift the single-frame limit
  (`INFO.sequence.max_method_bytes`)

**[TBD-HW]**
- Real EIS frequency limits per range; max sample rate; max scan rate
- Compliance voltage after final LDO setting
- Whether OCP measurement opens the cell relay or holds CE at high impedance
- Behaviour of auto-ranging (thresholds, settling exclusion) — firmware decides,
  driver only reports
- Real limits for `INFO.sequence` (max segments, loop depth, stop conditions) and the
  shortest achievable `t_pulse` / highest SWV frequency
