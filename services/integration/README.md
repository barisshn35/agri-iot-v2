# integration

End-to-end tests across `vsensors`, `gateway`, `decision` and `sfqueue`, with the fake broker from `agri_common.testing`. No Docker, no sockets, no threads: one `FakeClock` drives every component, and the same environment variables a compose file would set build the real services. The broker for each client comes from its `MQTT_HOST` or `UPSTREAM_MQTT_HOST`, so a wrong route fails the test.

The default testbed has two Edge VMs with three devices each, one reading per second, in `replay` mode with a soil curve from 20 % to 55 % every 130 s, so each device crosses both thresholds in every short scenario.

| File | Covers |
|---|---|
| `test_e2e.py` | Parametrised over `edge`, `fog`, `cloud`: every reading reaches the decision service exactly once, every command gives exactly one result, topics follow `docs/placement.md`, all messages match their schema, timestamps are ordered, decisions are the same in all three placements |
| `test_duplicates.py` | Parametrised over the three placements: every delivery repeated at every broker, lost PUBACK with retransmission, decision link and gateway link drops |
| `test_outage.py` | `cloud`: WAN outage with store-and-forward on (nothing lost, in order, drain metrics) and off (only the outage lost, counted exactly, no database file), commands issued during the outage, confirmations during the outage, silent failure window, full queue, gateway restart, repeated outage |
| `test_dockerfiles.py` | Static checks of the three Dockerfiles, since Docker is not needed by the tests |

## Tests

Linux: `python3.12 tools/run_tests.py services/integration`

Windows: `py -3.12 tools\run_tests.py services/integration`
