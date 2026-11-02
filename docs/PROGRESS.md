# Progress

## M0 Skeleton

Done: repository, `v2/initial` branch, layout documents, root README, Makefile, CI, test runner, comment check.

Tests: `tools` package.

Known gaps: Docker, PlatformIO, make and shellcheck are not installed on the development machine, so those checks run only in CI.

Next: M1 core services.

## Decisions and corrections

- `barisshn35/agri-iot-v2` did not exist at the start. It was created as a private repository at the owner's request.
- The old `storage` archiver service is not carried over. The orchestrator subscribes to both brokers during a run.
- The old full matrix had a virtual `energy` family. Node energy now belongs to the field F1 matrix, so the virtual full matrix has 324 runs (270 latency, 54 outage).
- Edge placement has no broker on the Edge VM, as in the old design. `docs/placement.md` records this as a threat to validity.
