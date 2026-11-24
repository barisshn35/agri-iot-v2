---
version: 1
slug: "monitor-frontend"
primary_target: "monitor/frontend"
related_targets: []
---

Scope: the whole monitor panel (monitor/frontend), every page. Mode: operate.
Audience and job: thesis author during runs on a laptop; advisor and jury on a shared screen; thesis figures via screenshot mode; field pilot on a phone. Job: see unexpected failures at a glance, follow the run, read the field.

## Direction contract

THESIS: The testbed is a transit network. Networks are lines, VMs are stations, the active placement is the line in service. It refuses the category default of a grid of identical status cards.

OWN-WORLD: White ground and near-black ink; line colours as identity (field-net green, wan-a orange, wan-b blue, WireGuard violet, mgmt-net grey dashed); stations as white discs with black rings, interchanges as capsules; closed station red mark; planned station dashed. Humanist transit sans, tabular numerals. Dark theme: near-black ground, same line colours lifted for contrast. State always colour plus glyph plus word.

STORY: The visitor sees the network, sees which line is in service and which station is closed, reads the service notices beside it, and knows where the run stands on the phase calendar.

FIRST VIEWPORT: Black top bar with navigation. Facts row (mode, phase, placement, profile, WAN, remaining) beside the phase calendar strip from the bulletin direction (phases as proportional blocks, now tick, remaining time). Below, the network panel owns about 60 % width with a view switch: Map (2D transit), Layers (bulletin layer lanes, active placement lane lifted, standby a ply lower), 3D, Table. Service notices panel on the right, grouped by VM.

FORM: Transit Diagram, position 1 on the ordered list, chosen by the user as the pick, fused with the bulletin's almanac phase strip and layer-lane view. seed:e945b05a38f122d5

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

Unresolved: exact face (system humanist stack, no external fonts); 3D view styling follows in its own PR.
