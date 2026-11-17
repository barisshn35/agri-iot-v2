# Placement

`PLACEMENT=edge|fog|cloud` selects where the decision runs. The rule, its thresholds and the anomaly parameters are identical in all three. All VMs stay on in every run; only the active decision service and the gateway routing change.

`infra/compose/placement.tsv` is the single table read by `infra/compose/switch-placement.sh`.

| PLACEMENT | Edge VM | Fog VM | Cloud VM |
|---|---|---|---|
| `edge` | vsensors, gateway, decision | mosquitto | mosquitto |
| `fog` | vsensors | mosquitto, gateway, decision | mosquitto |
| `cloud` | vsensors | mosquitto, gateway | mosquitto, decision |

## Message paths

Devices are the virtual sensors on an Edge VM. `P` is `raw/agri/<EDGE_ID>`.

| Step | `edge` | `fog` | `cloud` |
|---|---|---|---|
| Reading | device → Fog broker `P/sensors/<id>` → Edge gateway → Fog broker `agri/sensors/<id>` | device → Fog broker `P/sensors/<id>` → Fog gateway → Fog broker `agri/sensors/<id>` | device → Fog broker `P/sensors/<id>` → Fog gateway → TLS → Cloud broker `agri/sensors/<id>` |
| Decision | Edge decision service | Fog decision service | Cloud decision service |
| Command | Fog broker `agri/cmd/<id>` → Edge gateway → Fog broker `P/cmd/<id>` | Fog broker `agri/cmd/<id>` → Fog gateway → Fog broker `P/cmd/<id>` | Cloud broker `agri/cmd/<id>` → TLS → Fog gateway → Fog broker `P/cmd/<id>` |
| Confirmation | same path as a reading, topic `actuator` | same path as a reading, topic `actuator` | same path as a reading, topic `actuator` |
| Result | Fog broker `agri/results/edge` | Fog broker `agri/results/fog` | Cloud broker `agri/results/cloud` |

Each Edge decision service and each Edge gateway handles only its own devices, selected by `DEVICE_FILTER=vs-<EDGE_ID>-*`, the default when `EDGE_ID` is set. The Fog gateway subscribes to `raw/agri/+/...` and returns each command on the prefix of the device.

## What crosses the WAN

| PLACEMENT | Across the router |
|---|---|
| `edge` | Nothing from the decision path |
| `fog` | Nothing from the decision path |
| `cloud` | Readings, confirmations and commands |

With `UPSTREAM_SYNC=on`, events and per-device summaries also cross the router in `edge` and `fog`: decision service, Fog broker, Fog gateway, wan-a, router, wan-b, Cloud broker. Raw readings never do. In `edge` this adds the gateway on the Fog VM, in a forwarding-only role, from `infra/compose/placement-sync.tsv`. In `cloud` the setting has no effect. See `docs/upstream-sync.md`.

## Known limit of the edge placement

There is no broker on the Edge VM, so in `edge` the Edge services talk over the Fog broker on field-net. Raw readings reach the Fog broker but do not go further. Field-net has no netem and the same delay in every placement. The thesis text should state this as a threat to validity: the edge latency includes one field-net round trip to the broker.

## Server power by placement

All VMs stay on in every run, so each placement has the same machines. What differs is which of them the architecture needs. The server power estimate in `analysis/rq3.py` applies one rule: an Edge VM counts in the architecture total when it runs an architecture service in that placement, the decision service, the broker or the gateway, per `infra/compose/placement.tsv`. Otherwise the whole VM belongs to the load generator.

| PLACEMENT | Edge VMs | Fog and Cloud VMs |
|---|---|---|
| `edge` | In the total, without the CPU of `vsensors`, which goes to `load_generator_w_tahmini` | In the total, they run the broker |
| `fog` | All of it in `load_generator_w_tahmini`, because they run only `vsensors`. `edge_w_tahmini` is 0 | In the total |
| `cloud` | All of it in `load_generator_w_tahmini`, because they run only `vsensors`. `edge_w_tahmini` is 0 | In the total |

This matches `resources_roles`, `rq3_cpu` and `rq3_memory`, where the `edge` row is also 0 in `fog` and `cloud`. The Router and Monitoring VMs stay in their own columns outside the total. So the `edge` total carries the idle power and the monitoring tools of every Edge VM, and the other two totals do not. A larger number of Edge VMs widens that gap, so read the total with the Edge VM count of the run. Details are in `analysis/README.md`.

### Expected behaviour

Both results below are intended. They are not defects.

The `edge` total is higher than the `fog` and `cloud` totals, and it grows with the number of Edge VMs. The `edge` placement means extra processing devices in the field, field controllers, so their idle power and the monitoring tools on them are a real cost of this architecture. In `fog` and `cloud` the Edge VMs only host the sensor fleet. Their real counterparts are sensor nodes that draw a few milliwatts, so they stay out of the total. Thesis section 3.6 states this, and results are reported together with the VM count.

`fog` and `cloud` totals exist without a `vsensors` series, because the whole Edge VM goes to the load generator in those placements. In the `edge` placement a missing series gives an empty total and the `no_vm_cpu` warning, because the data of that run is then incomplete.
