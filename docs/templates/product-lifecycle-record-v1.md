# Product lifecycle and release record

**Record format:** `circuit-weaver-product-lifecycle/v1`
**Copy one record per product revision and production lot.** Store with the released source and evidence. Replace bracketed prompts; use `not applicable` or `blocked` with a reason instead of leaving ambiguous blanks.

## Identity and configuration

| Field | Value |
|---|---|
| Product / project ID | [name and durable identifier] |
| Product revision | [revision] |
| Release ID / date | [ID / ISO date] |
| Owner / approver | [names or role IDs] |
| Circuit Weaver version / Python | [version, interpreter] |
| KiCad / native tools | [versions; include Java/Freerouting, ngspice when used] |
| Hardware source revision | [Git commit or controlled archive ID; clean/dirty] |
| `design.yaml` SHA-256 | [hash] |
| KiCad schematic and PCB SHA-256 | [paths and hashes] |
| BOM / Gerber / drill / CPL SHA-256 | [paths and hashes] |
| Firmware version / image SHA-256 | [version / hash / not applicable] |
| Host software version / package SHA-256 | [version / hash / not applicable] |
| Hardware revision / serial or lot range | [revision / serials or lot] |
| Configuration / compatibility | [firmware, host, protocol, hardware matrix] |

## Requirements and design basis

- **Use case and operating environment:** [description]
- **Power input and rail limits:** [source, min/max, current, transients]
- **Interfaces and external systems:** [connectors, signals, protocol versions]
- **Safety/regulatory classification:** [requirements, standards, qualified reviewer]
- **Mechanical/enclosure constraints:** [dimensions, fit, thermal, ingress, mounting]
- **Acceptance criteria with IDs:** [requirement ID → measurable pass condition]
- **Assumptions and exclusions:** [owner, date, how to verify]

## Hardware evidence

| Evidence | Revision/path and SHA-256 | Result / findings | Reviewer and date |
|---|---|---|---|
| Validation report | [path/hash] | [pass/warn/block; scope] | [review] |
| Datasheet/pin-map review | [MPN, package, datasheet revision/hash per part or linked controlled BOM] | [pinout/rating/footprint disposition] | [review] |
| KiCad ERC | [report/hash, schematic hash] | [errors/warnings; disposition] | [review] |
| Placement/route review | [report/hash, board hash] | [constraints and unresolved items] | [review] |
| Native KiCad DRC | [report/hash, exact saved board hash, version] | [counts and disposition] | [review] |
| DFM/manufacturing readiness | [report/hash, evidence snapshot] | [ready/blocked and scope] | [review] |

## Prototype bring-up

| Step / requirement ID | Procedure revision | Board serial/revision | Instrument and calibration | Limit | Measured result and evidence path/hash | Pass, fail, or deviation; reviewer/date |
|---|---|---|---|---|---|---|
| Visual / shorts / polarity | [ ] | [ ] | [ ] | [ ] | [ ] | [ ] |
| First power / current limit | [ ] | [ ] | [ ] | [ ] | [ ] | [ ] |
| Power rail measurements | [ ] | [ ] | [ ] | [ ] | [ ] | [ ] |
| Reset / clock / programming | [ ] | [ ] | [ ] | [ ] | [ ] | [ ] |
| Interfaces / sensors / actuators | [ ] | [ ] | [ ] | [ ] | [ ] | [ ] |
| Fault / protection / thermal / RF as applicable | [ ] | [ ] | [ ] | [ ] | [ ] | [ ] |

**Open failures, deviations, corrective action, and retest links:** [details]
**Bench setup and environmental conditions:** [temperature, supply, fixtures, measurement uncertainty]

## Firmware record

- **Repository and commit:** [URL or local archive ID / commit / clean state]
- **Build environment:** [compiler, SDK, dependencies, flags, reproducible command]
- **Release image path, size, version, SHA-256:** [details]
- **Bootloader, configuration, signing/key reference:** [non-secret identifier only]
- **Tests and reports:** [unit, integration, hardware-in-loop, fault, upgrade, rollback]
- **Target hardware and compatibility range:** [board revisions, peripherals, protocol]
- **Programming/recovery procedure:** [offline steps and evidence]
- **Result / exceptions / approver:** [pass, fail, blocked, or approved deviation]

## Host software record

- **Repository and commit:** [URL or archive / commit / clean state]
- **Build and package environment:** [runtime, OS, dependencies, reproducible command]
- **Installer/package path, version, SHA-256:** [details]
- **Supported operating systems and device/protocol compatibility:** [matrix]
- **Install, functional, upgrade, migration, offline, and recovery results:** [reports]
- **Configuration/data backup and rollback:** [steps and evidence]
- **Result / exceptions / approver:** [pass, fail, blocked, or approved deviation]

## Production lot and supplier record

| Control | Approved value / evidence path and hash | Lot result / deviation and disposition |
|---|---|---|
| Approved BOM and exact MPN/package/alternate list | [controlled BOM and sourcing approval] | [ ] |
| PCB fabricator, stackup, material, finish, panel, revision | [quote/order and approved drawing] | [ ] |
| Gerber/drill/CPL package | [file hashes and independent viewer review] | [ ] |
| Assembly process, paste, polarity, workmanship criteria | [process rev and inspection plan] | [ ] |
| Incoming/final inspection and electrical test | [procedure rev, limits, raw results] | [ ] |
| Serial/lot traceability, yield, rework, scrap | [traveler and counts] | [ ] |
| Installed firmware/software configuration | [versions/hashes and programming record] | [ ] |
| Supplier acknowledgement and deviations | [controlled records] | [ ] |

## Offline release bundle

- [ ] Source spec and native KiCad project, schematic, PCB, libraries/tables and rules are included.
- [ ] Approved fabrication/assembly files, BOM, datasheets, reports, and source licenses are included.
- [ ] Firmware source/build instructions/binary and host installer/dependencies/recovery steps are included.
- [ ] Required Python packages, KiCad/native tools, libraries, SPICE models, and offline procedures are available or explicitly marked unavailable.
- [ ] SHA-256 inventory has been checked on the offline copy; no credentials or secret keys are included.
- **Bundle location, manifest path/hash, verification date/operator:** [details]

## Release decision and change history

- **Decision:** [approved / blocked / conditional]
- **Conditions or remaining risks:** [requirements, owner, due date]
- **Release authority and date:** [role/signature reference]
- **Containment, rollback, and field issue contact:** [procedure/reference]

| Record revision | Date | Author | Change | Supersedes |
|---|---|---|---|---|
| v1 | [date] | [author] | Initial record | [record ID or none] |
