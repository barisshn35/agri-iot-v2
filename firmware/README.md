# Firmware

ESP32 firmware for the two field nodes, built with PlatformIO and the Arduino framework. See `docs/field-system.md` and `docs/message-contract.md`.

| Node | Device id | Role | Sensors and outputs |
|---|---|---|---|
| N1 | `n1` | `field` | Soil moisture GPIO34 (10 cm), GPIO35 (30 cm), DS18B20 GPIO4 with 4.7 kOhm pull-up, YF-S401 GPIO27 through a divider, D4184 MOSFET module on GPIO26, active high, switching the 5 V pump on its own supply, INA219 at 0x40 on GPIO21/22 |
| N2 | `n2` | `climate` | BME280 at 0x76 or 0x77, BH1750 at 0x23, optional INA219 at 0x40 on GPIO21/22. A rain sensor (AO GPIO34, DO GPIO25) is read only when `RAIN_SENSOR` is true in `calibration.h`; the testbed has none |

Add a 10 kOhm pull-down on GPIO26 so the MOSFET stays off while the chip is in reset. Pure logic lives in `lib/agri_core` and compiles natively; `src/main.cpp` holds only the hardware glue.

## Build settings

| Setting | Values | Where |
|---|---|---|
| `NODE_ROLE` | `field`, `climate` | PlatformIO environment |
| `MQTT_TLS` | `off` (1883), `on` (8883) | PlatformIO environment |
| `MODE` | `edge`, `fog`, `cloud`, default `fog` | `AGRI_MODE` environment variable, otherwise `custom_mode` in `platformio.ini` |
| `RUNTIME_CONFIG` | `on`, `off` | `custom_runtime_config` in the PlatformIO environment, default `off` |

The environments are `field` and `climate` with run-time configuration, the fixed builds `field-tls-off`, `field-tls-on`, `climate-tls-off`, `climate-tls-on`, and `native` for tests. `pio run` builds the six ESP32 environments. `scripts/build_config.py` rejects an invalid value at build time, so the build fails instead of producing a node in an unknown mode.

Flash `field` on N1 and `climate` on N2 once, at the first setup and when the firmware changes. Mode, TLS and the stimulus then come from the hub, see "Run-time configuration". The fixed builds ignore that topic and the stored configuration: they run on their build flags, for the flash path of the orchestrator (`--config-channel flash`).

## Run-time configuration

The hub publishes one retained message per node on `field/config/<device>` with `field/node-config.sh`, QoS 1:

```
{"cfg":"3f9a1c0e7b2d","arch":"fog","tls":true,"stimulus":{"on":true,"epoch":1790000000,"period_s":140,"dry_s":70,"dry_pct":20,"wet_pct":60}}
```

| Step | Node |
|---|---|
| Boot | Reads the last valid configuration from NVS (`agri-cfg`); with none it uses `MODE` and `MQTT_TLS` of the build |
| Connect | Port 1883 or 8883 from that TLS setting, then subscribes to `field/config/<device>` and gets the retained message |
| Same `cfg` | Nothing changes |
| New `cfg` | The message is checked (keys, `arch`, `cfg` of 12 lower-case hex digits, stimulus ranges), saved to NVS, and the node restarts into it |
| Invalid message, or TLS on with an empty CA | Ignored with a line on the serial port; the node keeps its configuration |
| Hub not reachable | The node keeps running on the stored configuration |

Both hub listeners, 1883 and 8883, are always open with the same users and ACL, whatever the TLS of the run. A node stored with TLS on reads a configuration with TLS off on 8883, restarts and connects to 1883, and the other way round. This was chosen over a fallback in the firmware: a node never switches its TLS state on its own, so a node in the wrong state shows up in the run checks instead of silently measuring with the other one. Both images hold the CA.

The ACL lets each node read only its own topic, and only the hub user `hub` writes it. The ports are open only to the field network. The node reads the topic once per connection: about 233 bytes of MQTT (subscribe 21, ack 5, retained message about 203, ack 4) before the run, and nothing during the measurement. It adds no keepalive and no polling. After a broker restart, as in the F2 hub fault, the retained message arrives again with the same `cfg` and changes nothing. A heartbeat carries `arch`, `tls` and `cfg`, so the orchestrator can check that the node runs what was published.

## Stimulus

With the stimulus on, N1 feeds the rule a square wave instead of the 10 cm probe: `dry_pct` for the first `dry_s` seconds of each `period_s`, then `wet_pct`, with the phase `(t - epoch) mod period_s` on the NTP clock. 20 % is below the open threshold of 30 %, 60 % is above the close threshold of 45 %. The period of 140 s (70 s dry, 70 s wet) keeps both halves above the 60 s minimum open and closed times plus the 5 s reading interval, so each half triggers one action: 6 full cycles in the 900 s F1 window. Before the first NTP sync the stimulus is off and the probe is used.

Readings then carry `"stimulus":true`, `soil_moisture` is the stimulus value, and the probe is still sent: `probe_moisture` (percent, 10 cm), `probe_raw` and `probe_raw_30` (ADC). `soil_moisture_30` stays the real value. The pump, MOSFET, flow sensor and INA219 are real, and `t_actuator` is still the first flow pulse. N2 ignores the stimulus.

## Behaviour

| MODE | Rule | Readings | Commands | Link lost |
|---|---|---|---|---|
| `edge` | On the node, same thresholds as the decision service | First value, a sparse value when a field moves past its delta, a mean over 60 s otherwise, and the reading behind every rule action | Not subscribed, ignored | Irrigation continues |
| `fog`, `cloud` | None | Every reading, raw | Acted on, repeats dropped by `msg_id` | Pump closes |

Common to all modes:

- All MQTT goes to the hub broker at QoS 1 under `raw/agri`, client id and user `n1` or `n2`. `reason` is always `threshold`.
- `msg_id` is `<device>.<boot>.<epoch_s>.<seq>`. The boot counter is kept in NVS and the time part keeps ids unique after a full flash erase. Readings cause commands under the contract, so in `edge` the actuator message reuses the `msg_id` of the reading behind it, which lets analysis join `t_sensor` and `t_actuator`.
- A device-side stop carries a fresh `msg_id` with suffix `.link_lost`, `.max_run` or `.no_flow`. Power messages use suffix `.p`.
- When the broker link drops, in every mode, the node buffers a status message `{"node":"n1",...,"event":"link_lost","target":"hub"}` with the moment of the loss. It is sent after the reconnect and gives the hub fault its detection time also in `edge`, where the pump keeps running.
- `t_actuator` for `open` is the first pulse of the flow, accepted after 2 pulses to ignore noise. For `close` it is the moment the MOSFET switches off.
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
| N2 | `climate` | `temp_c`, `humidity`, `pressure_hpa`, `lux`; `rain` only when `RAIN_SENSOR` is true |

N2 has no rain sensor in the testbed, so `rain` is left out, the rain pins are not read and no fault is named. N1 has no air sensor, so it sends no `temp_c` and no `humidity`; the DS18B20 value goes in `soil_temp_c` only. N2 has no soil sensor, so it sends no `soil_moisture`.

A failed sensor is treated the same way: its field is left out and the rest of the reading is published, with the field named in `sensor_faults`. A field never has both a value and an entry in `sensor_faults`. A value the node reads as NaN, infinite or outside the schema range counts as failed too. With a failed 10 cm probe N1 sends no `soil_moisture` and `"sensor_faults":["soil_moisture"]`, so no rule runs on that reading, at the edge or at the decision service. With no BME280 or a BMP280, N2 omits `temp_c`, `humidity` and `pressure_hpa` and names all three. The first N1 reading after a boot has no `soil_temp_c` and no fault entry, because the first DS18B20 conversion has not finished. An edge summary names a field only when it had a failed read and no valid value in the window. A reading with no value at all is not published, even when it has failed sensors. Heartbeats continue. Flow volume has no schema field, so the node prints it on the serial port at each pump stop.

## Secrets

Only `include/secrets.h.example` is committed, with empty values: `WIFI_SSID`, `WIFI_PASSWORD`, `MQTT_PASSWORD`, `MQTT_CA_PEM`. An older `secrets.h` without `WIFI_SSID` no longer compiles; add the line. An empty SSID or password keeps the node offline. `WIFI_SSID` is the SSID of the MikroTik (`render_rsc.py --ssid-file`), or, with the hostapd fallback, `FIELD_SSID` in `infra/compose/hub/.env`; the two must be the same.

Wi-Fi power save is off: `WiFi.setSleep(false)` at boot, and `esp_wifi_set_ps(WIFI_PS_NONE)` on every join, because modem sleep delays the actuator. The node prints `wifi ps none` at boot and after every join, and its heartbeats carry `"wifi_ps":"none"`; the analysis checks the first heartbeat of every run. Reconnection is unchanged: Wi-Fi and MQTT back off from 1 s to 60 s, and MQTT uses a clean session. If `include/secrets.h` is missing, `scripts/build_config.py` copies the example into the build folder, so `pio run` works in CI. Such a firmware stays offline and says so on the serial port. With TLS on and an empty CA it refuses to connect; verification is never skipped.

## TLS

mbedTLS in this framework does not match IP address entries in a certificate, so verifying `192.168.50.1` fails even with a correct IP SAN. The firmware connects to the IP address and verifies the name `hub.agri-field`, with no DNS needed. Issue the hub certificate with that name:

```
broker/gen-server-cert.sh hub --san hub.agri-field --san 192.168.50.1
```

## Upload and operator steps

1. Install PlatformIO: `pip install platformio==6.1.18`.
2. Create the hub users: `broker/add-user.sh hub n1 device` and `broker/add-user.sh hub n2 device`.
3. `cp include/secrets.h.example include/secrets.h`, then fill in the Wi-Fi SSID and password of the MikroTik field network, the MQTT password of that node, and for TLS the content of the broker `ca.crt` as a raw string, such as `R"PEM(...)PEM"`. Each node has its own MQTT password, so edit the file before each upload.
4. Calibrate: `cp include/calibration.h.example include/calibration.h`. N1 prints `raw soil10=<adc> soil30=<adc>` on the serial port at every reading (N2 prints `raw rain=<adc> do=<0|1>` when `RAIN_SENSOR` is true). Read the values with each probe in dry soil and in water, then set `SOIL10_DRY_RAW`, `SOIL10_WET_RAW`, `SOIL30_DRY_RAW` and `SOIL30_WET_RAW`. In the field runs the stimulus is on, so the calibration does not affect the irrigation decision: the real probe value is only recorded, in `probe_moisture` and `probe_raw`. `PULSES_PER_LITRE` is 5880 for the YF-S401; measure a known volume and adjust it. The example values are typical starting points, not measurements, and a build without `calibration.h` uses them with a warning. `calibration.h` is not committed.
5. Upload once. Fill the CA in `secrets.h` even when the first runs use TLS off, so the node can switch to 8883 later. Linux:

```
cd firmware
pio run -e field -t upload --upload-port /dev/ttyUSB0
pio run -e climate -t upload --upload-port /dev/ttyUSB1
```

Windows PowerShell:

```
cd firmware
pio run -e field -t upload --upload-port COM5
pio run -e climate -t upload --upload-port COM6
```

`AGRI_MODE` sets only the mode used until the hub sends a configuration. For the flash path use the fixed builds instead, for example `AGRI_MODE=fog pio run -e field-tls-on -t upload`.

6. Read the serial port with `pio device monitor`. The boot line prints node, role, mode, TLS, boot count, MAC and `cfg` (`build` before the first configuration). Give the MAC addresses to the hub as fixed leases: N1 192.168.50.10, N2 192.168.50.11. Unplug USB before a run, see `docs/field-runbook.md`.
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
