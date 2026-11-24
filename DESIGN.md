# Design

Visual system of Agri-IoT Monitor (`monitor/frontend`), written from the built panel. Product facts are in `PRODUCT.md`; the direction contract is in `.impeccable/surfaces/monitor-frontend.md`.

## Mark

A leaf whose veins carry three stations: agriculture first, network second. `src/components/LeafMark.tsx` draws it for the top bar (28 px, on the bar) and the sign-in page (220 px); `public/favicon.svg` is the same shape. It replaced a circle-and-bar mark that was too close to a transit operator's registered sign.

## World

The testbed is a transit network. Networks are lines with fixed colours, VMs are stations, the active placement is the line in service. The run is a calendar strip of phases. Everything else on screen is a standard working dashboard: top navigation, panels, tables, charts.

## Colour

All colours are CSS variables in `src/styles.css`, mapped to Tailwind with `@theme inline`. Light is the default; dark follows the system or the theme switch. Both themes define every token.

| Role | Light | Dark | Use |
|---|---|---|---|
| ground | `#eef0f1` | `#0b0c0e` | page |
| surface, surface-2, surface-3 | `#ffffff`, `#f3f4f5`, `#e6e8ea` | `#15181b`, `#1d2125`, `#282d32` | panels, tiles, done phases |
| ink, ink-2, muted | `#15171a`, `#464c53`, `#5f666d` | `#f1f3f4`, `#bcc3c9`, `#9aa2a9` | text levels |
| bar, bar-ink | `#121416`, `#f4f5f6` | `#000000`, `#f4f5f6` | top bar |
| good, warning, critical | `#176c33`, `#9a5a00`, `#d21f2b` | `#45c46e`, `#f0a53a`, `#ff5c63` | state, with `-soft` backgrounds |
| line colours | field-net `#2e9d4a`, wan-a `#ef7d00`, wan-b `#1f5fbf`, WireGuard `#7b4fb3`, mgmt-net `#a3a9af` | lifted for contrast | network identity on every page |
| focus | `#1d62d8` | `#6ea2ff` | focus rings |

Placement colour follows its line: edge green, fog orange, cloud blue. State colour is only for meaning and always comes with a glyph and a word. Line-tag text and the text on the critical count badge have their own tokens (`--tag-*`, `--on-critical`) so they stay above 4.5:1 in both themes.

## Type

Overpass (400, 600, 700, 800) for the interface and Overpass Mono (400, 600) for names, run ids and code, both bundled from `@fontsource`; no font is fetched at runtime. Tabular numerals everywhere. Page titles 2.1rem extrabold; panel titles bold; facts and figures extrabold 1.1 to 1.9rem; labels 0.75rem bold uppercase with 0.08em tracking.

## Components

- Top bar: black, roundel mark, navigation with a 3px underline on the active page, language and theme switches in their bar variant.
- Facts row: one bordered strip of label over value, divided by hairlines.
- Run calendar: five equal blocks (warmup, measure, outage, recovery, drain); done grey, current ink with a progress bar in the wan-a colour, next outlined, skipped dashed; countdown in clock format.
- Panel: white surface, 12px radius, 1px line border, bold title, optional meta line.
- Status badge: pill with glyph and word; tones good, warning, critical, neutral.
- Service chip: badge reading "Job · state".
- Service notices: list of alerts grouped by VM, each with severity, title and why it matters, standby count at the foot.
- Segmented control: ink fill for the selected option; arrow keys move.
- Tiles (Field): label, optional sensor tag, large value; a missing value is a muted dash.
- Server card (Resources): name and layer line, health badge, CPU figure with a 15 min trace and a bar, memory and disk bars, a definition list of rates and counters, the busiest containers, and the threshold badges; the card border takes the worst threshold colour.

## Signature views

- Map: SVG transit diagram from `lib/transit.ts`. Lines at 0, 45 and 90 degrees, thick when in service, a red cross on a broken WAN, interchange capsules for fog and router, a red ring on a station with a service down, a closed-station mark for a VM down, a dashed planned station for the hub.
- Layers: one lane per layer, the active placement lane lifted with an ink ring and shadow, standby a ply lower in grey.
- 3D: floors in a rising staircase from `lib/scene3d.ts`, translucent planes, stations coloured by health, particles at a rate set by counter rates, isometric, front and top cameras, side panel for a station. Loaded as its own chunk; falls back to Map without WebGL.
- Field line: N1 and N2 on Wi-Fi to the hub, WireGuard to access, the tunnel broken with a red cross when down.

## Motion

Little and functional: the now tick, the side panel entering from the right, particles and the selection halo in 3D, camera changes as a critically damped spring from the current position that a drag interrupts. `prefers-reduced-motion` and screenshot mode turn all of it off and make camera changes jump.

## Accessibility

State is never colour alone. Body text is at least 4.5:1 in both themes (muted on ground 5.1:1 light, 6.3:1 dark). Focus rings are visible on controls and on map stations. Every page has a skip link and an `h1`; tables have captions and header scopes; charts and the map have accessible names; the 3D view has a keyboard-reachable station list and the side panel takes focus and closes on Escape. The mgmt-net line is drawn below 3:1 on purpose because it is secondary and named in the legend.

## Screenshot mode

`#/<page>?screenshot=1` hides the top bar, time controls and mobile navigation and stops animation; on Overview `view=map|layers|3d|table` picks the view and 3D uses the fixed isometric camera. `monitor/dev/screenshots.py` renders light and dark at 1600 px from the demo.
