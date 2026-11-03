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

## Known limit of the edge placement

There is no broker on the Edge VM, so in `edge` the Edge services talk over the Fog broker on field-net. Raw readings reach the Fog broker but do not go further. Field-net has no netem and the same delay in every placement. The thesis text should state this as a threat to validity: the edge latency includes one field-net round trip to the broker.

## Server power by placement

All VMs stay on in every run, so each placement has the same idle power in total. What differs is which of it the architecture needs. The server power estimate in `analysis/rq3.py` applies one rule: The idle power of a VM counts in the architecture total when the VM runs an architecture service in that placement: the decision service, the broker or the gateway, per `infra/compose/placement.tsv`.

| PLACEMENT | Idle power of Edge VMs | Idle power of Fog and Cloud VMs |
|---|---|---|
| `edge` | In the total, Edge VMs run gateway and decision | In the total, they run the broker |
| `fog` | `load_generator_w_tahmini`, Edge VMs run only `vsensors` | In the total |
| `cloud` | `load_generator_w_tahmini`, Edge VMs run only `vsensors` | In the total |

The CPU of `vsensors` is always in `load_generator_w_tahmini`. The Router and Monitoring VMs stay in their own columns outside the total. So the `edge` total carries the idle power of every Edge VM, 3 W per vCPU, and the other two do not. A larger number of Edge VMs widens that gap, so read the total with the Edge VM count of the run. Details are in `analysis/README.md`.

