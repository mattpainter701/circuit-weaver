# Circuit Weaver design-to-fab workflow

Start with the [current product lifecycle guide](docs/product-lifecycle.md). It follows a project from requirements through KiCad generation, PCB verification, fabrication review, firmware and host-software bring-up, and production records.

For a working example, inspect the [routed KiCad projects](samples/routing/README.md). Each includes a placement, routed copper and the conditions under which the example passed DRC. Fabrication approval depends on the specific board revision, part and footprint checks, assembly data, and the manufacturer's review. Production release also needs physical test evidence.

The [original MVP proposal](https://github.com/mattpainter701/circuit-weaver/blob/a48948a25a73471d82465556178e44bb3a784376/MVP.md) records the early milestones and estimates. Use the [current validation scope](README.md#validated-scope) when evaluating the tool today.
