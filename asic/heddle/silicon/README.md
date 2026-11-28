# Heddle silicon tile

The tile targets a Tiny Tapeout IHP SG13G2 slot at the shuttle's 25 MHz clock.
It contains standard cells only. The shuttle supplies pads, clock, reset,
power and package. Pin functions are in [info.yaml](info.yaml) and the host
protocol is in the [design README](../README.md).

![Routed 4x2 tile rendered with circuit-weaver silicon preview](layout.png)

## Status

One complete layout run exists, on the 4x2 slot (854.40 × 313.74 µm). It is a
candidate, not a submission: the shuttle's precheck has not been run and
nothing has been sent to a provider.

| Check on the routed 4x2 layout | Result |
|---|---|
| Detailed routing | 0 violations after 5 iterations |
| KLayout DRC, Magic DRC, layout XOR | 0 errors each |
| LVS | 0 errors |
| Antenna | 0 violating nets |
| Setup slack, worst of three corners | +23.14 ns against the 40 ns clock (slow, 1.08 V, 125 °C) |
| Hold slack, worst of three corners | +0.061 ns (fast, 1.32 V, −40 °C) |
| Slew and capacitance limits | 0 violations at every corner |
| Fan-out guideline of 10 | exceeded on 20 nets, reported and not gated |
| Standard cells | 16,949 cells, 171,835 µm², 66.1% of the core |
| Host scenario on the routed netlist | all 18,114 clocks match the pin model, using the PDK cell models |

The hold margin is thin. The flow's power estimate is 0.66 mW at its default
switching activity; it is not a measurement.

How this result was produced, so it can be weighed correctly:

- The run used the pinned LibreLane image and the PDK checked out from the
  IHP repository at the pinned revision.
- The flow itself finished cleanly. The script then stopped at a fan-out gate
  inherited from the Weftline tile. That gate now reports the count instead,
  because slew and capacitance are the electrical limits and both are clean.
- The last two script steps, the routed-netlist replay and the export, were
  then run by hand on the same run directory. The replay ran inside the pinned
  image.
- A parallel 6x2 run finished routing with 0 violations but was interrupted
  during DRC. It has no result.
- The exported GDS has SHA-256
  `80216c4b72f8becf94afe2e4118c5cb383c9327db13ac5e5f0d03585ff4b0d1e`. The
  layout files are build outputs and are not stored in the repository.

## What the layout attempts showed

All runs used the pinned LibreLane 3.0.14 image and IHP PDK revision named in
`harden.sh`, with a 60% placement density target.

| Weight logic | Slot | Cells after timing repair | Placement congestion estimate | Global routing |
|---|---|---:|---:|---|
| Shared across columns | 3x2 | 11,523 cells, 140,328 µm² | 1.39 | Overflow remained after 50 repair iterations |
| Shared across columns | 4x2 | 12,161 cells, 146,876 µm² | 1.26 | Overflow remained after 50 repair iterations |
| Shared across columns | 6x2 | 13,247 cells, 157,764 µm² | 1.16 | Overflow remained after 50 repair iterations |
| One cone per column | 4x2 | 16,949 cells, 171,835 µm² | 0.73 | Passed, then routed clean |
| One cone per column | 6x2 | 16,939 cells, 171,702 µm² | 0.72 | Passed, routed with 0 violations, run interrupted |

A congestion estimate above 1 means the placer expects more wiring demand than
the metal stack offers.

The first structure let synthesis share row-decoding terms between all 128
weight columns. It was the smallest in cells, 100,621 µm² before timing
repair, but each shared term became a net that spans the datapath. Tripling the
slot area did not help, because the wiring demand comes from the netlist's
shape and not from its density.

The second structure gives each column its own weight logic. It is 37% larger
before timing repair, 137,633 µm², and it routes. The generator keeps each
column in its own module and the flow maps the modules separately
(`SYNTH_HIERARCHY_MODE` set to `deferred_flatten`).

Timing repair then adds cell area on top: 39 to 57% for the shared structure
and 25% for the per-column one.

## Reproduce

Run from the repository root on Linux with Docker. Choose a new build
directory for each run.

```sh
work=$(mktemp -d)
git clone -q https://github.com/TinyTapeout/tt-support-tools.git "$work/tt"
git -C "$work/tt" checkout -q 7d2d2ef5261eb1df16d0bc342834d48a8a276881
docker run --rm -v "$PWD:/repo:ro" -v "$work:/work" --entrypoint sh \
  ghcr.io/librelane/librelane@sha256:f91b21d75f79871f9ccf37451020b5d2f7b3236881a997ff709c561e8280a30f \
  /repo/asic/heddle/silicon/harden.sh /work/build /work/tt
```

The script stages the generated logic against the pinned slot template,
replays the host scenario on the RTL, runs the flow, replays the same scenario
on the routed gate netlist with the PDK cell models, and writes
`tt_submission`. Set `TILES=6x2` in the container environment to try another
slot. The 4x2 run took about an hour on two threads, half of it in detailed
routing.

## Still to do before a submission

- Run the shuttle's precheck on the exported layout.
- Repeat the run end to end with the corrected script, so every step comes
  from one unattended run.
- Decide whether the hold margin and the fan-out exceptions are acceptable or
  need another repair pass.
- Measure a fabricated sample. Timing, power and function are simulated.
