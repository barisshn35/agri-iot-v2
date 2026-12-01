#include <Adafruit_BME280.h>
#include <Adafruit_INA219.h>
#include <Arduino.h>
#include <BH1750.h>
#include <DallasTemperature.h>
#include <MQTT.h>
#include <OneWire.h>
#include <Preferences.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <Wire.h>
#include <esp_sntp.h>
#include <esp_wifi.h>
#include <esp_task_wdt.h>
#include <esp_timer.h>
#include <sys/time.h>

#include "backoff.h"
#include "byte_ring.h"
#include "calibration.h"
#include "node_core.h"
#include "secrets.h"

using namespace agri;

namespace {

const int COMMAND_QUEUE = 4;
const size_t MQTT_BUFFER_BYTES = 768;
const size_t TOPIC_BYTES = 64;
const uint8_t BME_CHIP_ID_REGISTER = 0xD0;
const uint32_t TLS_HANDSHAKE_TIMEOUT_S = 8;
const uint32_t TCP_TIMEOUT_S = 5;

struct PendingCommand {
    size_t length;
    char json[PAYLOAD_CAPACITY];
};

class HubSecureClient : public WiFiClientSecure {
public:
    int connect(const char* host, uint16_t port) override {
        IPAddress address;
        if (!address.fromString(host)) return 0;
        return WiFiClientSecure::connect(address, port, HUB_TLS_NAME, secrets::MQTT_CA_PEM, nullptr, nullptr);
    }
};

NodeConfig makeConfig() {
    NodeConfig value = defaultNodeConfig();
    value.soil10.dryRaw = calibration::SOIL10_DRY_RAW;
    value.soil10.wetRaw = calibration::SOIL10_WET_RAW;
    value.soil30.dryRaw = calibration::SOIL30_DRY_RAW;
    value.soil30.wetRaw = calibration::SOIL30_WET_RAW;
    value.pulsesPerLitre = calibration::PULSES_PER_LITRE;
    value.rainSensor = calibration::RAIN_SENSOR;
    return value;
}

NodeConfig config = makeConfig();

volatile uint32_t flowPulses = 0;
volatile uint64_t flowFirstUs = 0;
volatile bool clockSynced = false;

void IRAM_ATTR onFlowPulse() {
    if (flowFirstUs == 0) flowFirstUs = esp_timer_get_time();
    flowPulses = flowPulses + 1;
}

void onTimeSync(struct timeval*) {
    clockSynced = true;
}

class EspHost : public NodeHost {
public:
    explicit EspHost(ByteRing& ring) : ring_(ring) {}

    uint64_t monotonicUs() override {
        return static_cast<uint64_t>(esp_timer_get_time());
    }

    uint64_t epochMs() override {
        if (!clockSynced) return 0;
        struct timeval now;
        gettimeofday(&now, nullptr);
        if (now.tv_sec < 1000000000L) return 0;
        return static_cast<uint64_t>(now.tv_sec) * 1000ULL + static_cast<uint64_t>(now.tv_usec) / 1000ULL;
    }

    void setRelay(bool on) override {
        if (on) {
            noInterrupts();
            flowPulses = 0;
            flowFirstUs = 0;
            interrupts();
        }
        digitalWrite(PIN_RELAY, on ? HIGH : LOW);
        if (!on && flowPulses > 0) Serial.printf("pump stopped, %.2f L this run\n", litresFromPulses(flowPulses, config.pulsesPerLitre));
    }

    void emit(MessageKind kind, const char* json, size_t length) override {
        ring_.push(kind, json, length);
    }

private:
    ByteRing& ring_;
};

Role role = Role::Invalid;
Mode mode = Mode::Invalid;
bool tlsEnabled = false;

uint8_t ringStorage[BUFFER_BYTES];
ByteRing ring(ringStorage, sizeof(ringStorage));
EspHost host(ring);
NodeCore* core = nullptr;

WiFiClient plainClient;
HubSecureClient secureClient;
MQTTClient mqtt(MQTT_BUFFER_BYTES);
Backoff wifiBackoff(RECONNECT_BASE_MS, RECONNECT_MAX_MS);
Backoff mqttBackoff(RECONNECT_BASE_MS, RECONNECT_MAX_MS);
bool linkUp = false;
bool ntpStarted = false;
bool wifiJoined = false;
char commandTopic[TOPIC_BYTES];
char configTopic[TOPIC_BYTES];
RuntimeConfig runtime;
char pendingConfig[CONFIG_JSON_CAPACITY];
size_t pendingConfigLength = 0;
bool configPending = false;

PendingCommand commands[COMMAND_QUEUE];
int commandHead = 0;
int commandCount = 0;

OneWire oneWire(PIN_DS18B20);
DallasTemperature soilThermometer(&oneWire);
Adafruit_INA219 ina219(I2C_INA219);
Adafruit_BME280 bme;
BH1750 lightMeter(I2C_BH1750);
bool ina219Ok = false;
bool bmeOk = false;
bool luxOk = false;
bool thermometerArmed = false;

uint32_t lastReadingMs = 0;
uint32_t lastPowerMs = 0;
uint32_t lastHeartbeatMs = 0;

void haltOnBadBuild(const char* what) {
    while (true) {
        Serial.printf("error: invalid build flag %s\n", what);
        delay(1000);
    }
}

uint32_t nextBootCount() {
    Preferences preferences;
    if (!preferences.begin("agri", false)) return 0;
    uint32_t boot = preferences.getUInt("boot", 0) + 1;
    preferences.putUInt("boot", boot);
    preferences.end();
    return boot;
}

bool runtimeConfigEnabled() {
    return RUNTIME_CONFIG == 1;
}

RuntimeConfig loadRuntimeConfig(Mode buildMode, bool buildTls) {
    RuntimeConfig loaded = buildDefaultRuntimeConfig(buildMode, buildTls);
    if (!runtimeConfigEnabled()) return loaded;
    Preferences preferences;
    if (!preferences.begin("agri-cfg", true)) {
        Serial.println("config: no stored configuration, using the build flags");
        return loaded;
    }
    char json[CONFIG_JSON_CAPACITY];
    size_t length = preferences.getString("json", json, sizeof(json));
    preferences.end();
    RuntimeConfig selected = selectRuntimeConfig(json, length > 0 ? length - 1 : 0, buildMode, buildTls);
    if (selected.cfg[0] != '\0') {
        Serial.printf("config: stored cfg %s\n", selected.cfg);
    } else {
        Serial.println("config: no valid stored configuration, using the build flags");
    }
    return selected;
}

bool saveRuntimeConfig(const char* json) {
    Preferences preferences;
    if (!preferences.begin("agri-cfg", false)) return false;
    bool saved = preferences.putString("json", json) > 0;
    preferences.end();
    return saved;
}

void serviceConfig() {
    if (!configPending) return;
    configPending = false;
    RuntimeConfig incoming;
    if (!parseRuntimeConfig(pendingConfig, pendingConfigLength, incoming)) {
        Serial.println("config: invalid configuration ignored");
        return;
    }
    switch (compareRuntimeConfig(runtime, incoming, secrets::MQTT_CA_PEM[0] != '\0')) {
        case ConfigAction::Keep:
            return;
        case ConfigAction::Ignore:
            Serial.printf("config: cfg %s needs TLS and MQTT_CA_PEM is empty, ignored\n", incoming.cfg);
            return;
        case ConfigAction::Restart:
            break;
    }
    if (!saveRuntimeConfig(pendingConfig)) {
        Serial.println("config: NVS write failed, configuration not applied");
        return;
    }
    Serial.printf("config: cfg %s mode %s tls %s stimulus %s, restarting\n", incoming.cfg, modeName(incoming.mode), incoming.tls ? "on" : "off", incoming.stimulus.on ? "on" : "off");
    mqtt.disconnect();
    delay(200);
    ESP.restart();
}

void onMqttMessage(MQTTClient*, char* topic, char* bytes, int length) {
    if (runtimeConfigEnabled() && strcmp(topic, configTopic) == 0) {
        if (length <= 0 || static_cast<size_t>(length) >= sizeof(pendingConfig)) return;
        memcpy(pendingConfig, bytes, static_cast<size_t>(length));
        pendingConfig[length] = '\0';
        pendingConfigLength = static_cast<size_t>(length);
        configPending = true;
        return;
    }
    if (length <= 0 || static_cast<size_t>(length) >= PAYLOAD_CAPACITY || commandCount >= COMMAND_QUEUE) return;
    PendingCommand& slot = commands[(commandHead + commandCount) % COMMAND_QUEUE];
    memcpy(slot.json, bytes, static_cast<size_t>(length));
    slot.json[length] = '\0';
    slot.length = static_cast<size_t>(length);
    ++commandCount;
}

uint8_t readChipId(uint8_t address) {
    Wire.beginTransmission(address);
    Wire.write(BME_CHIP_ID_REGISTER);
    if (Wire.endTransmission() != 0) return 0;
    if (Wire.requestFrom(address, static_cast<uint8_t>(1)) != 1) return 0;
    return static_cast<uint8_t>(Wire.read());
}

void beginFieldSensors() {
    pinMode(PIN_FLOW, INPUT);
    attachInterrupt(digitalPinToInterrupt(PIN_FLOW), onFlowPulse, FALLING);
    soilThermometer.begin();
    soilThermometer.setWaitForConversion(false);
    ina219Ok = ina219.begin();
    if (!ina219Ok) Serial.println("error: INA219 not found at 0x40, power messages are withheld");
}

void beginClimateSensors() {
    if (config.rainSensor) pinMode(PIN_RAIN_DO, INPUT);
    ina219Ok = ina219.begin();
    uint8_t address = I2C_BME280_LOW;
    uint8_t chipId = readChipId(address);
    if (chipId == 0) {
        address = I2C_BME280_HIGH;
        chipId = readChipId(address);
    }
    BmeKind kind = classifyBmeChip(chipId);
    Serial.printf("chip id 0x%02X at 0x%02X: %s\n", chipId, address, bmeKindMessage(kind));
    bmeOk = kind == BmeKind::Bme280 && bme.begin(address, &Wire);
    luxOk = lightMeter.begin(BH1750::CONTINUOUS_HIGH_RES_MODE, I2C_BH1750, &Wire);
    if (!luxOk) Serial.println("warning: BH1750 not found at 0x23, lux is omitted");
}

const char* wifiPsName() {
    wifi_ps_type_t ps;
    if (esp_wifi_get_ps(&ps) != ESP_OK) return "unknown";
    switch (ps) {
        case WIFI_PS_NONE:
            return "none";
        case WIFI_PS_MIN_MODEM:
            return "min_modem";
        case WIFI_PS_MAX_MODEM:
            return "max_modem";
        default:
            return "unknown";
    }
}

bool wifiSecretsPresent() {
    return secrets::WIFI_SSID[0] != '\0' && secrets::WIFI_PASSWORD[0] != '\0';
}

void serviceWifi(uint32_t nowMs) {
    if (WiFi.status() == WL_CONNECTED) {
        if (!wifiJoined) {
            wifiJoined = true;
            esp_wifi_set_ps(WIFI_PS_NONE);
            Serial.printf("wifi ps %s\n", wifiPsName());
        }
        wifiBackoff.succeeded();
        if (!ntpStarted) {
            ntpStarted = true;
            sntp_set_time_sync_notification_cb(onTimeSync);
            sntp_set_sync_interval(NTP_SYNC_INTERVAL_MS);
            configTime(0, 0, HUB_HOST);
        }
        return;
    }
    wifiJoined = false;
    if (!wifiSecretsPresent() || !wifiBackoff.ready(nowMs)) return;
    wifiBackoff.attempted(nowMs);
    WiFi.disconnect();
    WiFi.begin(secrets::WIFI_SSID, secrets::WIFI_PASSWORD);
}

void setLink(bool up) {
    if (up == linkUp) return;
    linkUp = up;
    Serial.printf("broker link %s\n", up ? "up" : "down");
    core->onLinkChanged(up);
}

void serviceMqtt(uint32_t nowMs) {
    if (WiFi.status() != WL_CONNECTED || host.epochMs() == 0) {
        setLink(false);
        return;
    }
    if (mqtt.connected()) {
        mqtt.loop();
    }
    if (mqtt.connected()) {
        mqttBackoff.succeeded();
        setLink(true);
        return;
    }
    setLink(false);
    if (!mqttBackoff.ready(nowMs)) return;
    mqttBackoff.attempted(nowMs);
    if (tlsEnabled && secrets::MQTT_CA_PEM[0] == '\0') {
        Serial.println("error: MQTT_TLS is on and MQTT_CA_PEM is empty, not connecting");
        return;
    }
    if (mqtt.connect(core->deviceId(), core->deviceId(), secrets::MQTT_PASSWORD)) {
        if (acceptsCommands(mode) && role == Role::Field) mqtt.subscribe(commandTopic, 1);
        if (runtimeConfigEnabled()) mqtt.subscribe(configTopic, 1);
        setLink(true);
    }
}

void drainCommands() {
    while (commandCount > 0) {
        PendingCommand& slot = commands[commandHead];
        core->onCommand(slot.json, slot.length);
        commandHead = (commandHead + 1) % COMMAND_QUEUE;
        --commandCount;
    }
}

void tickPump() {
    noInterrupts();
    uint32_t pulses = flowPulses;
    uint64_t firstUs = flowFirstUs;
    interrupts();
    core->tick(pulses, firstUs);
}

int readAdcAverage(int pin) {
    long sum = 0;
    for (int i = 0; i < 8; ++i) sum += analogRead(pin);
    return static_cast<int>(sum / 8);
}

void sampleField(uint64_t sampledUs) {
    bool soilTempPending = !thermometerArmed;
    double soilTemp = soilTempPending ? NAN : soilThermometer.getTempCByIndex(0);
    soilThermometer.requestTemperatures();
    thermometerArmed = true;
    FieldInputs inputs;
    inputs.rawSoil10 = readAdcAverage(PIN_SOIL_10CM);
    inputs.rawSoil30 = readAdcAverage(PIN_SOIL_30CM);
    Serial.printf("raw soil10=%d soil30=%d\n", inputs.rawSoil10, inputs.rawSoil30);
    inputs.soilTempC = soilTemp;
    inputs.soilTempPending = soilTempPending;
    core->onReading(buildFieldReading(inputs, config), sampledUs);
}

void sampleClimate(uint64_t sampledUs) {
    ClimateInputs inputs;
    inputs.bmeOk = bmeOk;
    inputs.tempC = bmeOk ? bme.readTemperature() : NAN;
    inputs.humidity = bmeOk ? bme.readHumidity() : NAN;
    inputs.pressureHpa = bmeOk ? bme.readPressure() / 100.0 : NAN;
    inputs.lux = luxOk ? lightMeter.readLightLevel() : -1.0;
    inputs.luxOk = luxOk && inputs.lux >= 0.0;
    inputs.rainRaw = 0;
    inputs.rainWet = false;
    if (config.rainSensor) {
        inputs.rainRaw = readAdcAverage(PIN_RAIN_AO);
        inputs.rainWet = digitalRead(PIN_RAIN_DO) == LOW;
        Serial.printf("raw rain=%d do=%d\n", inputs.rainRaw, inputs.rainWet ? 1 : 0);
    }
    core->onReading(buildClimateReading(inputs, config), sampledUs);
}

void serviceSensors(uint32_t nowMs) {
    uint32_t interval = role == Role::Field ? FIELD_READING_INTERVAL_MS : CLIMATE_READING_INTERVAL_MS;
    if (nowMs - lastReadingMs >= interval) {
        lastReadingMs = nowMs;
        uint64_t sampledUs = host.monotonicUs();
        if (role == Role::Field) {
            sampleField(sampledUs);
        } else {
            sampleClimate(sampledUs);
        }
    }
    if (ina219Ok && nowMs - lastPowerMs >= POWER_SAMPLE_INTERVAL_MS) {
        lastPowerMs = nowMs;
        double voltage = ina219.getBusVoltage_V() + ina219.getShuntVoltage_mV() / 1000.0;
        core->onPowerSample(ina219.getCurrent_mA(), voltage);
    }
}

void publishHeartbeat(uint32_t nowMs) {
    if (!linkUp || nowMs - lastHeartbeatMs < HEARTBEAT_INTERVAL_MS) return;
    char json[PAYLOAD_CAPACITY];
    size_t length = core->buildHeartbeat(json, sizeof(json), ring.count(), WiFi.RSSI(), wifiPsName());
    if (length == 0) return;
    lastHeartbeatMs = nowMs;
    char topic[TOPIC_BYTES];
    topicFor(topic, sizeof(topic), MessageKind::Status, core->deviceId());
    mqtt.publish(topic, json, static_cast<int>(length), false, 1);
}

void drainRing() {
    if (!linkUp || host.epochMs() == 0) return;
    char json[PAYLOAD_CAPACITY];
    char topic[TOPIC_BYTES];
    for (uint32_t i = 0; i < DRAIN_PER_LOOP && !ring.empty(); ++i) {
        MessageKind kind;
        size_t length = ring.peek(kind, json, sizeof(json));
        if (length == 0) {
            ring.pop();
            continue;
        }
        topicFor(topic, sizeof(topic), kind, core->deviceId());
        if (!mqtt.publish(topic, json, static_cast<int>(length), false, 1)) return;
        ring.pop();
    }
}

}

void setup() {
    pinMode(PIN_RELAY, OUTPUT);
    digitalWrite(PIN_RELAY, LOW);
    Serial.begin(115200);
    esp_task_wdt_init(WATCHDOG_TIMEOUT_S, true);
    esp_task_wdt_add(nullptr);

    role = parseRole(NODE_ROLE);
    Mode buildMode = parseMode(MODE);
    bool buildTls = false;
    if (role == Role::Invalid) haltOnBadBuild("NODE_ROLE");
    if (buildMode == Mode::Invalid) haltOnBadBuild("MODE");
    if (!parseTls(MQTT_TLS, buildTls)) haltOnBadBuild("MQTT_TLS");
    runtime = loadRuntimeConfig(buildMode, buildTls);
    mode = runtime.mode;
    tlsEnabled = runtime.tls;

    Identity identity;
    identity.role = role;
    identity.mode = mode;
    identity.tls = tlsEnabled;
    identity.boot = nextBootCount();
    strcpy(identity.cfg, runtime.cfg);
    static NodeCore instance(host, identity, config);
    core = &instance;
    core->begin();
    core->setStimulus(runtime.stimulus);
    if (role == Role::Climate) pinMode(PIN_RELAY, INPUT);

    Serial.printf("node %s role %s mode %s tls %s boot %lu mac %s cfg %s\n", core->deviceId(), NODE_ROLE, modeName(mode), tlsEnabled ? "on" : "off", static_cast<unsigned long>(identity.boot), WiFi.macAddress().c_str(), runtime.cfg[0] != '\0' ? runtime.cfg : "build");
    if (!wifiSecretsPresent()) Serial.println("error: secrets are empty, the node stays offline");

    Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
    analogReadResolution(12);
    if (role == Role::Field) {
        beginFieldSensors();
    } else {
        beginClimateSensors();
    }

    commandTopicFor(commandTopic, sizeof(commandTopic), core->deviceId());
    configTopicFor(configTopic, sizeof(configTopic), core->deviceId());
    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(false);
    WiFi.setSleep(false);
    Serial.printf("wifi ps %s at boot\n", wifiPsName());
    mqtt.setOptions(MQTT_KEEPALIVE_S, true, MQTT_TIMEOUT_MS);
    mqtt.onMessageAdvanced(onMqttMessage);
    if (tlsEnabled) {
        secureClient.setHandshakeTimeout(TLS_HANDSHAKE_TIMEOUT_S);
        secureClient.setTimeout(TCP_TIMEOUT_S);
        mqtt.begin(HUB_HOST, MQTT_PORT_TLS, secureClient);
    } else {
        plainClient.setTimeout(TCP_TIMEOUT_S);
        mqtt.begin(HUB_HOST, MQTT_PORT_PLAIN, plainClient);
    }
}

void loop() {
    esp_task_wdt_reset();
    uint32_t nowMs = millis();
    tickPump();
    serviceWifi(nowMs);
    serviceMqtt(nowMs);
    serviceConfig();
    drainCommands();
    tickPump();
    serviceSensors(nowMs);
    publishHeartbeat(nowMs);
    drainRing();
    delay(2);
}
