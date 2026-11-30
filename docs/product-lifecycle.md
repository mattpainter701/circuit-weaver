# From a circuit idea to a released product

Use one project revision to connect the schematic, board, firmware build, host software and bench results. Circuit Weaver can generate and check design artifacts. The team that builds and tests the hardware supplies the evidence for release. Copy the [product lifecycle record](templates/product-lifecycle-record-v1.md) into your project to keep those handoffs together.

## Start with a working schematic

From a fresh toolkit clone, use Python 3.10 or later in a virtual environment. Pick a new project directory. The bundled sensor example works without an AI client or MCP configuration.

```sh
python -m pip install -e .
python -m circuit_weaver start ./sensor-trial
python -m circuit_weaver workflow run ./sensor-trial --stages validate generate
python -m circuit_weaver workflow status ./sensor-trial
```

Open `sensor-trial/output/IoT_Sensor.kicad_sch` in KiCad. Inspect `artifact_manifest.json` in the same directory for the root sheet, verification status and ERC result. For your own idea, run `python -m circuit_weaver design-wizard` or pass an existing design file to `start` with `--spec`. Record the intended power range, interfaces, physical constraints, and a measurable acceptance test for each critical requirement.

We exercised the example on Windows with a fresh editable install of source version 0.38.0 and native KiCad tools available. Validation and generation completed. The manifest reported zero ERC errors and warnings, and workflow status reported 34 clean records and zero unverified. The generated placement still called for review of the mechanical outline and missing supplier part numbers. Your manifest records which native checks actually ran on your machine.

## Take the board to fabrication

1. Review the schematic against the requirements. Check the package-specific pinout, voltage ranges, load and thermal limits against manufacturer data. Keep the datasheet revision beside the reviewed schematic.
2. Create the electrically annotated PCB in KiCad or use the supported native build stage. Verify footprints, outline and constraints before placement. The [workflow reference](project-workflows.md) lists tool prerequisites and options for build, place, route and preview. The [routing samples](../samples/routing/README.md) include reproducible native files with measured results.
3. Run native DRC on the final saved board. Record the board revision, report and any accepted exceptions. Inspect the Gerbers and drill files in a viewer, check the stackup with the fabricator, and match BOM and placement data to real footprints and approved manufacturer part numbers.
4. Read the project's recorded state with `python -m circuit_weaver manufacturing-readiness ./sensor-trial --json`. This reads an existing assessment. Missing evidence stays open. Once your release owner approves the specific board, use `export-gerbers` on that board and `export-jlcpcb` with both the spec and the reviewed PCB for assembly files. See the [CLI reference](cli-reference.md).

## Give firmware and host developers a contract

The sensor example produces `IoT_Sensor_pinout.csv` and `sdkconfig.defaults`. Supported STM32 designs can produce an `.ioc` skeleton. Compare the pin table with the reviewed MCU sheet, then resolve peripheral assignments, clocks, boot and debug settings for the selected part in its SDK.

Build the application in its firmware repository. Record the board revision, toolchain, build command and image hash. Exercise flashing, recovery, and at least one real peripheral on an assembled unit. Pin the device protocol version in the host application and test a complete transaction with that firmware. Record the software revision, expected response, actual result, and the unit tested. For a separate runnable firmware example, the [Weftline virtual board](../asic/slot16/virtual-board.md) boots two firmware images on a desktop.

## Release a production lot

Tie each first article to its board revision, assembly variant and flashed image. Capture rail measurements, current draw and functional test results with limits and a disposition for each failure. Retest fixes against the original failure. For a lot, keep the approved fabrication package, assembly data, programming instructions, fixture and test procedure revisions, serial or lot IDs, yield and release decision together in the [versioned record](templates/product-lifecycle-record-v1.md). Physical qualification and approval belong to the people responsible for the build.

For offline use, archive the native project, local libraries, verified build inputs, software packages, test procedures and checksums before disconnecting. Store secrets separately. At any blocked stage, inspect the saved workflow status and write a [local issue draft](reporting-problems.md) with the first failure and the evidence needed to continue.
