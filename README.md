# agri-iot-v2

Software for the thesis "An Experimental Comparison of Edge, Fog, and Cloud Computing Architectures in Agricultural IoT Applications" (Işık University MISY; Y. B. Şahin, F. Örüklü, B. Avşar; advisor Dr. Şahin Aydın).

One application, a threshold irrigation rule plus Isolation Forest anomaly detection, runs from one code base at three tiers. The only change between runs is where the decision is made:

```
PLACEMENT=edge | fog | cloud
```

## Environments

| Environment | Used for |
|---|---|
| Virtual testbed (vCloud Director) | RQ1 performance and scalability; RQ2 cloud outage and store-and-forward; RQ3 traffic, resources, anomaly detection |
| Physical field system (two ESP32 nodes, desktop hub behind a MikroTik access point, Cloud VM) | RQ2 component failures; RQ3 node energy, security, TLS cost |

```mermaid
flowchart LR
    S["Virtual sensors on Edge VMs"] --> F["Fog VM"]
    F -- "wan-a, netem" --> R["Router VM"]
    R -- "wan-b, netem, TLS" --> C["Cloud VM"]
    N["ESP32 N1 and N2"] --> H["Hub desktop"]
    H -- "TLS 8883" --> C
```

## Documents

- [Architecture and names](docs/architecture.md)
- [Message contract](docs/message-contract.md)
- [Placement](docs/placement.md)
- [Virtual testbed](docs/testbed.md)
- [Field system](docs/field-system.md)
- [Monitoring panel](docs/monitoring.md)
- [Analysis](analysis/README.md)
- [Anomaly detection: limit of the method](docs/anomaly-detection.md)
- [Progress](docs/PROGRESS.md)

## Quick start

No test needs Docker, a VM or a device. Each package gets its own `.venv`.

Linux:

```bash
make test
```

Windows, where `make` is usually missing:

```powershell
py -3.12 tools\run_tests.py
```

Run one package with `py -3.12 tools\run_tests.py decision` or `make test-decision`.

Firmware tests need PlatformIO: `cd firmware` then `pio test -e native`.
