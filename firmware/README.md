# Firmware

ESP32 firmware for the two field nodes, built with PlatformIO and the Arduino framework. See `docs/field-system.md` and `docs/message-contract.md`.

| Node | Device id | Role | Sensors and outputs |
|---|---|---|---|
| N1 | `n1` | `field` | Soil moisture GPIO34 (10 cm), GPIO35 (30 cm), DS18B20 GPIO4 with 4.7 kOhm pull-up, YF-S201 GPIO27 through a divider, relay GPIO26 active high to the 5 V pump on its own supply, INA219 at 0x40 on GPIO21/22 |
| N2 | `n2` | `climate` | BME280 at 0x76 or 0x77, BH1750 at 0x23, rain AO GPIO34 and DO GPIO25 |

Add a 10 kOhm pull-down on GPIO26 so the relay stays off while the chip is in reset. Pure logic lives in `lib/agri_core` and compiles natively; `src/main.cpp` holds only the hardware glue.

## Build settings

| Setting | Values | Where |
|---|---|---|
| `NODE_ROLE` | `field`, `climate` | PlatformIO environment |
| `MQTT_TLS` | `off` (1883), `on` (8883) | PlatformIO environment |
| `MODE` | `edge`, `fog`, `cloud`, default `fog` | `AGRI_MODE` environment variable, otherwise `custom_mode` in `platformio.ini` |

The environments are `field-tls-off`, `field-tls-on`, `climate-tls-off`, `climate-tls-on`, plus `native` for tests. `pio run` builds the four ESP32 environments.

`MODE` is a build flag and not a runtime setting. The `cmd` schema carries only `open` and `close` and rejects unknown fields, so the hub has no contract-valid way to switch a node, and TLS already needs a reflash between runs. `scripts/build_config.py` rejects an invalid value at build time, and the build fails instead of producing a node in an unknown mode. Changing the mode means reflashing both nodes.

## Behaviour

| MODE | Rule | Readings | Commands | Link lost |
|---|---|---|---|---|
| `edge` | On the node, same thresholds as the decision service | First value, a sparse value when a field moves past its delta, a mean over 60 s otherwise, and the reading behind every rule action | Not subscribed, ignored | Irrigation continues |
| `fog`, `cloud` | None | Every reading, raw | Acted on, repeats dropped by `msg_id` | Pump closes |

Common to all modes:

- All MQTT goes to the hub broker at QoS 1 under `raw/agri`, client id and user `n1` or `n2`. `reason` is always `threshold`.
- `msg_id` is `<device>.<boot>.<epoch_s>.<seq>`. The boot counter is kept in NVS and the time part keeps ids unique after a full flash erase. Readings cause commands under the contract, so in `edge` the actuator message reuses the `msg_id` of the reading behind it, which lets analysis join `t_sensor` and `t_actuator`.
- A device-side stop carries a fresh `msg_id` with suffix `.link_lost`, `.max_run` or `.no_flow`. Power messages use suffix `.p`.
- `t_actuator` for `open` is the first pulse of the flow, accepted after 2 pulses to ignore noise. For `close` it is the moment the relay drops.
- No flow within 10 s closes the pump and sends no `open` confirmation, so the decision service counts an acknowledgement timeout rather than a false latency.
- The pump stops after 10 min of continuous running and then stays locked out for 10 min. It is off at boot.
- The clock is valid only after an NTP sync from the hub. Until then nothing is published or buffered and the broker is not contacted. The edge rule still runs, on the monotonic timer.
- Messages pass through a 48 KB ring buffer, oldest dropped first, about 11 min of N1 traffic. Heartbeats go every 10 s and are never buffered, because a replayed heartbeat would hide a lost node. `queue_len` and `buffer_len` both report the buffer length. `wan_state` is always `up`: a node sees only its own link, and it sends a heartbeat only when that link is up.
- Wi-Fi and MQTT reconnect with exponential backoff from 1 s to 60 s. The hardware watchdog resets the node after 30 s without a loop pass.
- A blocking MQTT connect can delay a safety check by up to about 15 s. Hardware failure of the loop is covered by the watchdog.

## Fields each node sends

A node sends only what it measures. No value is invented for a sensor it does not have.

| Node | Role | Fields |
|---|---|---|
| N1 | `field` | `soil_moisture`, `soil_moisture_30`, `soil_temp_c` |
| N2 | `climate` | `temp_c`, `humidity`, `pressure_hpa`, `lux`, `rain` |

N1 has no air sensor, so it sends no `temp_c` and no `humidity`; the DS18B20 value goes in `soil_temp_c` only. N2 has no soil sensor, so it sends no `soil_moisture`.

A failed sensor is treated the same way: its field is left out and the rest of the reading is published, with the field named in `sensor_faults`. A field never has both a value and an entry in `sensor_faults`. A value the node reads as NaN, infinite or outside the schema range counts as failed too. With a failed 10 cm probe N1 sends no `soil_moisture` and `"sensor_faults":["soil_moisture"]`, so no rule runs on that reading, at the edge or at the decision service. With no BME280 or a BMP280, N2 omits `temp_c`, `humidity` and `pressure_hpa` and names all three. The first N1 reading after a boot has no `soil_temp_c` and no fault entry, because the first DS18B20 conversion has not finished. An edge summary names a field only when it had a failed read and no valid value in the window. A reading with no value at all is not published, even when it has failed sensors. Heartbeats continue. Flow volume has no schema field, so the node prints it on the serial port at each pump stop.

## Secrets

Only `include/secrets.h.example` is committed, with empty values. If `include/secrets.h` is missing, `scripts/build_config.py` copies the example into the build folder, so `pio run` works in CI. Such a firmware stays offline and says so on the serial port. With TLS on and an empty CA it refuses to connect; verification is never skipped.

## TLS

mbedTLS in this framework does not match IP address entries in a certificate, so verifying `192.168.50.1` fails even with a correct IP SAN. The firmware connects to the IP address and verifies the name `hub.agri-field`, with no DNS needed. Issue the hub certificate with that name:

```
broker/gen-server-cert.sh hub --san hub.agri-field --san 192.168.50.1
```

## Upload and operator steps

1. Install PlatformIO: `pip install platformio==6.1.18`.
2. Create the hub users: `broker/add-user.sh hub n1 device` and `broker/add-user.sh hub n2 device`.
3. `cp include/secrets.h.example include/secrets.h`, then fill in the Wi-Fi password, the MQTT password of that node, and for TLS the content of the broker `ca.crt` as a raw string, such as `R"PEM(...)PEM"`. Each node has its own MQTT password, so edit the file before each upload.
4. Calibrate: read the raw soil and rain values in dry and wet conditions, then set `dryRaw` and `wetRaw` in `defaultNodeConfig()` in `lib/agri_core/src/node_config.h`. The committed values are typical starting points, not measurements. Measure the YF-S201 and adjust `pulsesPerLitre` if it differs from 450.
5. Upload, choosing mode and TLS. Linux:

```
cd firmware
AGRI_MODE=fog pio run -e field-tls-off -t upload --upload-port /dev/ttyUSB0
AGRI_MODE=fog pio run -e climate-tls-off -t upload --upload-port /dev/ttyUSB1
```

Windows PowerShell:

```
cd firmware
$env:AGRI_MODE = "fog"; pio run -e field-tls-off -t upload --upload-port COM5
$env:AGRI_MODE = "fog"; pio run -e climate-tls-off -t upload --upload-port COM6
```

Use `field-tls-on` and `climate-tls-on` for port 8883, and `edge` or `cloud` for the other modes.

6. Read the serial port with `pio device monitor`. The boot line prints node, role, mode, TLS, boot count and MAC. Give the MAC addresses to the hub as fixed leases: N1 192.168.50.10, N2 192.168.50.11.
7. Check that `raw/agri/status/n1` and `raw/agri/status/n2` arrive every 10 s on the hub.

## Tests

Linux:

```
cd firmware
pio test -e native
pio run
```

```
python3.12 tools/run_tests.py firmware
```

Windows, from the repository root, for the Python-level tests:

```
py -3.12 tools/run_tests.py firmware
```

`pio test -e native` needs a host `g++`. On Windows without one, run `pio pkg install --global --tool platformio/toolchain-gccmingw32` and put its `bin` folder first on `PATH`. Keep `PLATFORMIO_CORE_DIR` on a short path, because deep paths exceed the Windows limit while unpacking. The native tests read `services/common/agri_common/testdata/rule_vectors.json` and the schema files at run time, so it gives the same rule results as the decision service tests, and every message the core emits is checked against the schema file for its kind. `tests/payloads` holds the expected encoder output: the native tests compare byte for byte and the Python tests validate the same files with `agri_common.schema`.
