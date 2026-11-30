# Verify an imported board

Circuit Weaver imports editable KiCad projects and reads vendor Gerber and
drill files. KiCad Manager performs the conversion of an Altium project.

1. Open **File → Import Non-KiCad Project → Altium Project** in KiCad Manager.
   Choose the original .PrjPcb, select a separate destination, and verify the
   layer mappings against the vendor's layer report. Save the imported PCB and
   schematic. Save any converter messages to a text file for the review.
2. Run the Circuit Weaver import and native verification.

       circuit-weaver import-design ./converted --analyze
       circuit-weaver analyze-design ./converted/board.kicad_pro --native-report verification.json --import-report conversion.txt

   Omit the import-report option if you have no converter messages to record.
   The JSON includes complete ERC and DRC reports, unconnected items,
   schematic parity, and source hashes. Exit 2 means review is required.
3. Import the vendor Gerber release separately to compare its fabrication data.

       circuit-weaver import-design ./vendor-release --project-dir ./vendor-review --analyze

   An Altium release can pair a Gerber directory with a sibling NC Drill
   directory. Circuit Weaver recognizes its round and slot Excellon files and
   reads the Altium layer-extension report when one is supplied. An empty or
   ambiguous profile leaves the board dimensions unverified.
4. To show actual tracks and vias without pads and fills, install Pillow
   with python -m pip install "circuit-weaver[preview]" and export a routing
   PNG. The viewer uses KiCad pcbnew for the board geometry.

       circuit-weaver preview-pcb ./converted/board.kicad_pcb --appearance routing -o routing.png

   All views use top-side orientation. A via is drawn on the layers it spans.
   Set the KiCad Python path explicitly with the kicad-python-path option if
   Circuit Weaver cannot discover it automatically.

Treat the vendor fabrication files, the editable conversion, the visual
preview, and the native check reports as separate evidence. Verify connectivity
and resolve native findings before sending files from the conversion to a fab.
