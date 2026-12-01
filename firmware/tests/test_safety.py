import re


def body_of(source, name):
    start = source.index(f"void {name}(")
    depth = 0
    for index in range(source.index("{", start), len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start:index]
    raise AssertionError(name)


def test_relay_is_driven_low_first_at_boot(main_source):
    setup = body_of(main_source, "setup")
    lines = [line.strip() for line in setup.splitlines()[1:] if line.strip()]
    assert lines[0] == "pinMode(PIN_RELAY, OUTPUT);"
    assert lines[1] == "digitalWrite(PIN_RELAY, LOW);"


def test_relay_is_active_high(main_source):
    assert "digitalWrite(PIN_RELAY, on ? HIGH : LOW);" in main_source


def test_hardware_watchdog_is_armed_and_fed(main_source):
    setup = body_of(main_source, "setup")
    assert "esp_task_wdt_init(WATCHDOG_TIMEOUT_S, true);" in setup
    assert "esp_task_wdt_add(nullptr);" in setup
    assert "esp_task_wdt_reset();" in body_of(main_source, "loop")


def test_tls_never_skips_verification(main_source):
    assert "setInsecure" not in main_source
    assert "secrets::MQTT_CA_PEM" in body_of(main_source, "serviceMqtt")
    assert "WiFiClientSecure::connect(address, port, HUB_TLS_NAME, secrets::MQTT_CA_PEM" in main_source


def test_client_timeouts_are_in_seconds_and_stay_below_the_watchdog(main_source):
    assert "secureClient.setTimeout(TCP_TIMEOUT_S);" in main_source
    assert "plainClient.setTimeout(TCP_TIMEOUT_S);" in main_source
    tcp = int(re.search(r"TCP_TIMEOUT_S = (\d+);", main_source).group(1))
    handshake = int(re.search(r"TLS_HANDSHAKE_TIMEOUT_S = (\d+);", main_source).group(1))
    assert tcp + handshake < 30


def test_port_follows_mqtt_tls(main_source):
    setup = body_of(main_source, "setup")
    assert "mqtt.begin(HUB_HOST, MQTT_PORT_TLS, secureClient);" in setup
    assert "mqtt.begin(HUB_HOST, MQTT_PORT_PLAIN, plainClient);" in setup


def test_mqtt_is_qos_1_and_connects_only_to_the_hub(main_source):
    publishes = re.findall(r"mqtt\.publish\([^;]*;", main_source)
    assert len(publishes) == 2
    assert all(", false, 1)" in call for call in publishes)
    assert "mqtt.subscribe(commandTopic, 1);" in main_source
    assert len(re.findall(r"mqtt\.begin\(", main_source)) == 2
    assert all("HUB_HOST" in call for call in re.findall(r"mqtt\.begin\([^;]*;", main_source))


def test_commands_are_subscribed_only_where_the_mode_accepts_them(main_source):
    assert "if (acceptsCommands(mode) && role == Role::Field) mqtt.subscribe(commandTopic, 1);" in main_source


def test_no_publishing_while_the_clock_is_unset(main_source):
    assert "if (!clockSynced) return 0;" in main_source
    assert "host.epochMs() == 0" in body_of(main_source, "drainRing")
    assert "host.epochMs() == 0" in body_of(main_source, "serviceMqtt")
    assert "sntp_set_time_sync_notification_cb(onTimeSync);" in main_source
    assert "configTime(0, 0, HUB_HOST);" in main_source


def test_wifi_and_mqtt_reconnect_use_backoff(main_source):
    wifi = body_of(main_source, "serviceWifi")
    assert "wifiBackoff.ready(nowMs)" in wifi
    assert "wifiBackoff.attempted(nowMs)" in wifi
    mqtt = body_of(main_source, "serviceMqtt")
    assert "mqttBackoff.ready(nowMs)" in mqtt
    assert "mqttBackoff.attempted(nowMs)" in mqtt


def test_wifi_power_save_is_forced_off_on_every_join(main_source):
    wifi = body_of(main_source, "serviceWifi")
    connected = wifi[wifi.index("if (WiFi.status() == WL_CONNECTED) {"):wifi.index("return;")]
    assert "if (!wifiJoined) {" in connected
    assert connected.index("wifiJoined = true;") < connected.index("esp_wifi_set_ps(WIFI_PS_NONE);")
    assert connected.index("esp_wifi_set_ps(WIFI_PS_NONE);") < connected.index(r'Serial.printf("wifi ps %s\n", wifiPsName());')
    assert "wifiJoined = false;" in wifi[wifi.index("return;"):]
    reader = main_source[main_source.index("const char* wifiPsName() {"):main_source.index("void serviceWifi(")]
    assert "if (esp_wifi_get_ps(&ps) != ESP_OK)" in reader
    for name in ("none", "min_modem", "max_modem", "unknown"):
        assert f'return "{name}";' in reader
    setup = body_of(main_source, "setup")
    assert "WiFi.setSleep(false);" in setup
    assert setup.index("WiFi.setSleep(false);") < setup.index(r'Serial.printf("wifi ps %s at boot\n", wifiPsName());')
    assert "wifiPsName());" in body_of(main_source, "publishHeartbeat")


def test_flow_interrupt_lives_in_iram_on_the_flow_pin(main_source):
    assert "void IRAM_ATTR onFlowPulse()" in main_source
    assert "attachInterrupt(digitalPinToInterrupt(PIN_FLOW), onFlowPulse, FALLING);" in main_source


def test_loop_checks_the_pump_around_network_work(main_source):
    loop = body_of(main_source, "loop")
    assert loop.count("tickPump();") >= 2
    assert loop.index("tickPump();") < loop.index("serviceWifi(nowMs);")


def test_bme280_identity_is_read_at_boot(main_source):
    climate = body_of(main_source, "beginClimateSensors")
    assert "classifyBmeChip(chipId)" in climate
    assert "bmeKindMessage(kind)" in climate
    assert "I2C_BME280_HIGH" in climate


def test_boot_counter_is_persisted(main_source):
    assert 'preferences.getUInt("boot", 0) + 1' in main_source
    assert 'preferences.putUInt("boot", boot);' in main_source
    assert "identity.boot = nextBootCount();" in main_source
