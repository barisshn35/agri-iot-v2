# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

- The thesis author, watching experiment runs on a laptop: is anything unexpectedly down, which phase is running, is the field reporting.
- The advisor and the thesis jury, when the panel is shown live on a screen or in a meeting.
- Readers of the thesis and the defence slides, through screenshots taken in screenshot mode.
- The author in the field during the pilot (5 December 2026), on a phone or tablet.

## Product Purpose

Agri-IoT Monitor is the login-protected observation panel of an edge, fog and cloud agriculture IoT testbed: seven VMs (edge1, edge2, fog, router, cloud, monitoring, access), a field hub over WireGuard and two ESP32 field nodes. It shows what is running where, what is expected to be off, live run progress, field readings and infrastructure health. Success is that an unexpected failure is seen at a glance, and that nothing on the panel can be mistaken for a measured result.

## Positioning

A testbed panel that knows the experiment: it reads the active placement and phase and separates expected offs (standby) from unexpected failures, and it never interferes with a measurement (no broker connection outside idle).

## Operating Context

- Runs follow phases (warmup, measure, outage, recovery, drain) on a placement (edge, fog, cloud) and a netem WAN profile; campaigns are matrices of runs.
- Data comes from Prometheus, the orchestrator state files, and MQTT ingest while idle.
- Served behind Nginx on the Monitoring VM, reached at port 9443.

## Capabilities and Constraints

- Stack: React, Vite, Tailwind, TypeScript in `monitor/frontend`; FastAPI backend. No CDN or external font or asset at runtime.
- UI is bilingual, Turkish and English; every visible string goes through the locale files.
- Light and dark theme, including the 3D topology.
- Live values are indicative and labelled "Indicative values, not results".
- Pages: Overview with 3D topology, Run, Infrastructure, Network, Field, Alerts, plus Campaign and Comparison.
- No comments in source files.

## Brand Commitments

Name "Agri-IoT Monitor". No logo, colour or institutional identity is binding.

## Evidence on Hand

Demo scenarios in `monitor/dev/scenarios/`; no real run data in the repository.

## Product Principles

1. Unexpected beats expected: only what needs attention is loud; standby is calm.
2. Never pass a live value off as a result.
3. Readable from across a room and in a printed thesis figure.
4. The testbed's real shape (layers, links, placement) is the organising idea.

## Accessibility & Inclusion

State is never shown by colour alone (colour, icon and label). Keyboard navigation, `prefers-reduced-motion`, WCAG AA contrast in both themes.
