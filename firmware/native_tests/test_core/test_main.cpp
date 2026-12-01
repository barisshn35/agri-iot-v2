#include <ArduinoJson.h>
#include <math.h>
#include <string.h>
#include <unity.h>

#include <fstream>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "backoff.h"
#include "byte_ring.h"
#include "edge_reporter.h"
#include "measure.h"
#include "node_core.h"
#include "payload.h"
#include "pump.h"
#include "rule.h"
#include "runtime_config.h"
#include "types.h"

using namespace agri;

namespace {

const std::string FIRMWARE_DIR = AGRI_FIRMWARE_DIR;
const std::string COMMON_DIR = FIRMWARE_DIR + "/../services/common/agri_common";
const uint64_t EPOCH_BASE_MS = 1760000000000ULL;
const uint64_t SECOND_US = 1000000ULL;

std::string readFile(const std::string& path) {
    std::ifstream stream(path.c_str(), std::ios::binary);
    if (!stream.good()) {
        std::string message = "cannot read " + path;
        TEST_FAIL_MESSAGE(message.c_str());
    }
    std::stringstream buffer;
    buffer << stream.rdbuf();
    return buffer.str();
}

std::string trimmed(std::string text) {
    while (!text.empty() && (text.back() == '\n' || text.back() == '\r')) text.pop_back();
    return text;
}

std::string golden(const std::string& name) {
    return trimmed(readFile(FIRMWARE_DIR + "/tests/payloads/" + name + ".json"));
}

const char* schemaFor(MessageKind kind) {
    switch (kind) {
        case MessageKind::Sensor: return "sensor";
        case MessageKind::Actuator: return "actuator";
        case MessageKind::Power: return "power";
        default: return "status";
    }
}

void assertConforms(const std::string& schemaName, const std::string& json) {
    JsonDocument schema;
    TEST_ASSERT_TRUE(deserializeJson(schema, readFile(COMMON_DIR + "/schemas/" + schemaName + ".json")) == DeserializationError::Ok);
    JsonDocument message;
    TEST_ASSERT_TRUE_MESSAGE(deserializeJson(message, json) == DeserializationError::Ok, json.c_str());
    JsonObject properties = schema["properties"].as<JsonObject>();
    for (JsonVariant required : schema["required"].as<JsonArray>()) {
        TEST_ASSERT_TRUE_MESSAGE(message[required.as<const char*>()].is<JsonVariant>(), json.c_str());
    }
    if (!schema["anyOf"].isNull()) {
        bool satisfied = false;
        for (JsonObject option : schema["anyOf"].as<JsonArray>()) {
            bool complete = true;
            for (JsonVariant required : option["required"].as<JsonArray>()) {
                if (!message[required.as<const char*>()].is<JsonVariant>()) complete = false;
            }
            if (complete) satisfied = true;
        }
        TEST_ASSERT_TRUE_MESSAGE(satisfied, json.c_str());
    }
    for (JsonPair pair : message.as<JsonObject>()) {
        JsonObject property = properties[pair.key().c_str()].as<JsonObject>();
        TEST_ASSERT_FALSE_MESSAGE(property.isNull(), json.c_str());
        JsonVariant value = pair.value();
        const char* type = property["type"];
        if (strcmp(type, "string") == 0) {
            TEST_ASSERT_TRUE_MESSAGE(value.is<const char*>(), json.c_str());
            if (!property["enum"].isNull()) {
                bool found = false;
                for (JsonVariant option : property["enum"].as<JsonArray>()) {
                    if (strcmp(option.as<const char*>(), value.as<const char*>()) == 0) found = true;
                }
                TEST_ASSERT_TRUE_MESSAGE(found, json.c_str());
            }
            if (!property["maxLength"].isNull()) {
                TEST_ASSERT_TRUE_MESSAGE(strlen(value.as<const char*>()) <= property["maxLength"].as<size_t>(), json.c_str());
            }
            if (strcmp(pair.key().c_str(), "msg_id") == 0) {
                TEST_ASSERT_TRUE_MESSAGE(isValidMsgId(value.as<const char*>()), json.c_str());
            }
        } else if (strcmp(type, "array") == 0) {
            TEST_ASSERT_TRUE_MESSAGE(value.is<JsonArray>(), json.c_str());
            TEST_ASSERT_TRUE_MESSAGE(value.as<JsonArray>().size() >= property["minItems"].as<size_t>(), json.c_str());
            std::set<std::string> seen;
            for (JsonVariant item : value.as<JsonArray>()) {
                bool found = false;
                for (JsonVariant option : property["items"]["enum"].as<JsonArray>()) {
                    if (strcmp(option.as<const char*>(), item.as<const char*>()) == 0) found = true;
                }
                TEST_ASSERT_TRUE_MESSAGE(found, json.c_str());
                TEST_ASSERT_TRUE_MESSAGE(seen.insert(item.as<const char*>()).second, json.c_str());
                TEST_ASSERT_FALSE_MESSAGE(message[item.as<const char*>()].is<JsonVariant>(), json.c_str());
            }
        } else if (strcmp(type, "boolean") == 0) {
            TEST_ASSERT_TRUE_MESSAGE(value.is<bool>(), json.c_str());
        } else {
            TEST_ASSERT_TRUE_MESSAGE(value.is<double>() && !value.is<bool>(), json.c_str());
            if (strcmp(type, "integer") == 0) TEST_ASSERT_TRUE_MESSAGE(value.is<long>(), json.c_str());
            if (!property["minimum"].isNull()) TEST_ASSERT_TRUE_MESSAGE(value.as<double>() >= property["minimum"].as<double>(), json.c_str());
            if (!property["maximum"].isNull()) TEST_ASSERT_TRUE_MESSAGE(value.as<double>() <= property["maximum"].as<double>(), json.c_str());
        }
    }
}

struct Emitted {
    MessageKind kind;
    std::string json;
};

class FakeHost : public NodeHost {
public:
    FakeHost() : nowUs(1000), clockSet(true), relay(false), relayCalls(0) {}

    uint64_t monotonicUs() override { return nowUs; }
    uint64_t epochMs() override { return clockSet ? EPOCH_BASE_MS + nowUs / 1000ULL : 0; }

    void setRelay(bool on) override {
        relay = on;
        ++relayCalls;
    }

    void emit(MessageKind kind, const char* json, size_t length) override {
        Emitted item;
        item.kind = kind;
        item.json = std::string(json, length);
        assertConforms(schemaFor(kind), item.json);
        emitted.push_back(item);
    }

    int count(MessageKind kind) const {
        int total = 0;
        for (size_t i = 0; i < emitted.size(); ++i) {
            if (emitted[i].kind == kind) ++total;
        }
        return total;
    }

    std::string last(MessageKind kind) const {
        for (size_t i = emitted.size(); i > 0; --i) {
            if (emitted[i - 1].kind == kind) return emitted[i - 1].json;
        }
        return "";
    }

    uint64_t nowUs;
    bool clockSet;
    bool relay;
    int relayCalls;
    std::vector<Emitted> emitted;
};

double numberField(const std::string& json, const char* key) {
    JsonDocument document;
    deserializeJson(document, json);
    return document[key].as<double>();
}

std::vector<std::string> faultNames(const std::string& json) {
    JsonDocument document;
    deserializeJson(document, json);
    std::vector<std::string> names;
    for (JsonVariant name : document["sensor_faults"].as<JsonArray>()) names.push_back(name.as<const char*>());
    return names;
}

bool hasKey(const std::string& json, const char* key) {
    JsonDocument document;
    deserializeJson(document, json);
    return document[key].is<JsonVariant>();
}

std::string textField(const std::string& json, const char* key) {
    JsonDocument document;
    deserializeJson(document, json);
    return document[key].as<const char*>();
}

Identity identity(Role role, Mode mode) {
    Identity value;
    value.role = role;
    value.mode = mode;
    value.tls = false;
    value.boot = 7;
    return value;
}

Reading fieldReading(double soil) {
    Reading reading;
    reading.set(Field::Soil, soil);
    reading.set(Field::SoilTemp, 20.0);
    return reading;
}

std::string commandJson(const char* action, const char* msgId) {
    return std::string("{\"action\":\"") + action + "\",\"ts\":1760000000.5,\"msg_id\":\"" + msgId + "\"}";
}

void sendCommand(NodeCore& core, const char* action, const char* msgId) {
    std::string json = commandJson(action, msgId);
    core.onCommand(json.c_str(), json.size());
}

}

void setUp() {}
void tearDown() {}

void test_shared_rule_vectors_give_the_decision_service_results() {
    JsonDocument document;
    TEST_ASSERT_TRUE(deserializeJson(document, readFile(COMMON_DIR + "/testdata/rule_vectors.json")) == DeserializationError::Ok);
    JsonObject parameters = document["parameters"];
    RuleConfig config = defaultRuleConfig();
    TEST_ASSERT_EQUAL_DOUBLE(parameters["open_below"].as<double>(), config.openBelow);
    TEST_ASSERT_EQUAL_DOUBLE(parameters["close_above"].as<double>(), config.closeAbove);
    TEST_ASSERT_EQUAL_DOUBLE(parameters["min_open_s"].as<double>(), config.minOpenS);
    TEST_ASSERT_EQUAL_DOUBLE(parameters["min_closed_s"].as<double>(), config.minClosedS);
    TEST_ASSERT_EQUAL_STRING("closed", parameters["initial_state"].as<const char*>());
    int cases = 0;
    for (JsonObject item : document["cases"].as<JsonArray>()) {
        ++cases;
        IrrigationRule rule(config);
        for (JsonObject step : item["steps"].as<JsonArray>()) {
            RuleResult result = rule.evaluate(step["soil"].as<double>(), step["t"].as<double>());
            RuleResult expected = RuleResult::None;
            if (!step["expect"].isNull()) {
                expected = strcmp(step["expect"].as<const char*>(), "open") == 0 ? RuleResult::Open : RuleResult::Close;
            }
            TEST_ASSERT_TRUE_MESSAGE(result == expected, item["name"].as<const char*>());
        }
    }
    TEST_ASSERT_GREATER_THAN(0, cases);
}

void test_build_values_parse() {
    TEST_ASSERT_TRUE(parseRole("field") == Role::Field);
    TEST_ASSERT_TRUE(parseRole("climate") == Role::Climate);
    TEST_ASSERT_TRUE(parseRole("n1") == Role::Invalid);
    TEST_ASSERT_TRUE(parseMode("edge") == Mode::Edge);
    TEST_ASSERT_TRUE(parseMode("fog") == Mode::Fog);
    TEST_ASSERT_TRUE(parseMode("cloud") == Mode::Cloud);
    TEST_ASSERT_TRUE(parseMode("hub") == Mode::Invalid);
    bool tls = false;
    TEST_ASSERT_TRUE(parseTls("on", tls));
    TEST_ASSERT_TRUE(tls);
    TEST_ASSERT_TRUE(parseTls("off", tls));
    TEST_ASSERT_FALSE(tls);
    TEST_ASSERT_FALSE(parseTls("true", tls));
    TEST_ASSERT_EQUAL_STRING("n1", deviceIdOf(Role::Field));
    TEST_ASSERT_EQUAL_STRING("n2", deviceIdOf(Role::Climate));
}

void test_topics_use_the_raw_prefix() {
    char topic[64];
    topicFor(topic, sizeof(topic), MessageKind::Sensor, "n1");
    TEST_ASSERT_EQUAL_STRING("raw/agri/sensors/n1", topic);
    topicFor(topic, sizeof(topic), MessageKind::Actuator, "n1");
    TEST_ASSERT_EQUAL_STRING("raw/agri/actuator/n1", topic);
    topicFor(topic, sizeof(topic), MessageKind::Power, "n1");
    TEST_ASSERT_EQUAL_STRING("raw/agri/power/n1", topic);
    topicFor(topic, sizeof(topic), MessageKind::Status, "n2");
    TEST_ASSERT_EQUAL_STRING("raw/agri/status/n2", topic);
    commandTopicFor(topic, sizeof(topic), "n1");
    TEST_ASSERT_EQUAL_STRING("raw/agri/cmd/n1", topic);
}

void test_soil_calibration() {
    NodeConfig config = defaultNodeConfig();
    TEST_ASSERT_EQUAL_DOUBLE(0.0, percentFromRaw(config.soil10.dryRaw, config.soil10));
    TEST_ASSERT_EQUAL_DOUBLE(100.0, percentFromRaw(config.soil10.wetRaw, config.soil10));
    int middle = (config.soil10.dryRaw + config.soil10.wetRaw) / 2;
    TEST_ASSERT_EQUAL_DOUBLE(50.0, percentFromRaw(middle, config.soil10));
    TEST_ASSERT_EQUAL_DOUBLE(0.0, percentFromRaw(config.soil10.dryRaw + 300, config.soil10));
    TEST_ASSERT_EQUAL_DOUBLE(100.0, percentFromRaw(config.soil10.wetRaw - 300, config.soil10));
    TEST_ASSERT_TRUE(rawIsFault(0, config.soil10));
    TEST_ASSERT_TRUE(rawIsFault(4095, config.soil10));
    TEST_ASSERT_FALSE(rawIsFault(2000, config.soil10));
}

void test_rain_uses_digital_output_when_analog_is_at_a_rail() {
    NodeConfig config = defaultNodeConfig();
    TEST_ASSERT_EQUAL_DOUBLE(100.0, rainPercent(0, true, config.rain));
    TEST_ASSERT_EQUAL_DOUBLE(0.0, rainPercent(4095, false, config.rain));
    TEST_ASSERT_EQUAL_DOUBLE(50.0, rainPercent((config.rain.dryRaw + config.rain.wetRaw) / 2, false, config.rain));
}

void test_field_reading_has_no_air_values() {
    NodeConfig config = defaultNodeConfig();
    FieldInputs inputs;
    inputs.rawSoil10 = 2000;
    inputs.rawSoil30 = 2000;
    inputs.soilTempC = 20.0;
    Reading reading = buildFieldReading(inputs, config);
    TEST_ASSERT_TRUE(reading.has(Field::Soil));
    TEST_ASSERT_TRUE(reading.has(Field::Soil30));
    TEST_ASSERT_TRUE(reading.has(Field::SoilTemp));
    TEST_ASSERT_FALSE(reading.has(Field::Temp));
    TEST_ASSERT_FALSE(reading.has(Field::Humidity));
    char out[PAYLOAD_CAPACITY];
    TEST_ASSERT_GREATER_THAN(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, EPOCH_BASE_MS, reading, "m"));
    TEST_ASSERT_NULL(strstr(out, "\"temp_c\""));
    TEST_ASSERT_NULL(strstr(out, "\"humidity\""));
    TEST_ASSERT_NOT_NULL(strstr(out, "\"soil_temp_c\""));
    TEST_ASSERT_NULL(strstr(out, "sensor_faults"));
}

void test_faulty_soil_probe_omits_soil_and_keeps_the_other_values() {
    NodeConfig config = defaultNodeConfig();
    FieldInputs inputs;
    inputs.rawSoil10 = 4095;
    inputs.rawSoil30 = 2000;
    inputs.soilTempC = 20.0;
    Reading reading = buildFieldReading(inputs, config);
    TEST_ASSERT_FALSE(reading.has(Field::Soil));
    TEST_ASSERT_TRUE(reading.hasFault(Field::Soil));
    TEST_ASSERT_TRUE(reading.has(Field::Soil30));
    TEST_ASSERT_FALSE(reading.hasFault(Field::Soil30));
    TEST_ASSERT_TRUE(reading.publishable());
    inputs.rawSoil30 = 0;
    inputs.soilTempC = NAN;
    Reading allFailed = buildFieldReading(inputs, config);
    TEST_ASSERT_FALSE(allFailed.publishable());
    TEST_ASSERT_TRUE(allFailed.hasFault(Field::Soil30));
    TEST_ASSERT_TRUE(allFailed.hasFault(Field::SoilTemp));
    char out[PAYLOAD_CAPACITY];
    TEST_ASSERT_EQUAL(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, EPOCH_BASE_MS, allFailed, "m"));
}

void test_failed_read_names_the_field_and_carries_no_value() {
    NodeConfig config = defaultNodeConfig();
    FieldInputs inputs;
    inputs.rawSoil10 = 4095;
    inputs.rawSoil30 = 2000;
    inputs.soilTempC = -127.0;
    char out[PAYLOAD_CAPACITY];
    TEST_ASSERT_GREATER_THAN(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, EPOCH_BASE_MS, buildFieldReading(inputs, config), "m"));
    assertConforms("sensor", out);
    std::vector<std::string> names = faultNames(out);
    TEST_ASSERT_EQUAL(2, names.size());
    TEST_ASSERT_EQUAL_STRING("soil_moisture", names[0].c_str());
    TEST_ASSERT_EQUAL_STRING("soil_temp_c", names[1].c_str());
    TEST_ASSERT_FALSE(hasKey(out, "soil_moisture"));
    TEST_ASSERT_FALSE(hasKey(out, "soil_temp_c"));
    TEST_ASSERT_TRUE(hasKey(out, "soil_moisture_30"));
}

void test_a_later_value_clears_the_fault_and_a_later_fault_clears_the_value() {
    Reading reading;
    reading.markFault(Field::Lux);
    reading.set(Field::Lux, 10.0);
    TEST_ASSERT_TRUE(reading.has(Field::Lux));
    TEST_ASSERT_FALSE(reading.hasFault(Field::Lux));
    reading.markFault(Field::Lux);
    TEST_ASSERT_FALSE(reading.has(Field::Lux));
    TEST_ASSERT_TRUE(reading.hasFault(Field::Lux));
    reading.set(Field::Temp, NAN);
    TEST_ASSERT_FALSE(reading.has(Field::Temp));
    TEST_ASSERT_TRUE(reading.hasFault(Field::Temp));
}

void test_first_soil_temperature_after_boot_is_not_a_fault() {
    NodeConfig config = defaultNodeConfig();
    FieldInputs inputs;
    inputs.rawSoil10 = 2000;
    inputs.rawSoil30 = 2000;
    inputs.soilTempC = NAN;
    inputs.soilTempPending = true;
    Reading reading = buildFieldReading(inputs, config);
    TEST_ASSERT_FALSE(reading.has(Field::SoilTemp));
    TEST_ASSERT_FALSE(reading.hasFault(Field::SoilTemp));
    char out[PAYLOAD_CAPACITY];
    TEST_ASSERT_GREATER_THAN(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, EPOCH_BASE_MS, reading, "m"));
    TEST_ASSERT_NULL(strstr(out, "sensor_faults"));
    inputs.soilTempPending = false;
    TEST_ASSERT_TRUE(buildFieldReading(inputs, config).hasFault(Field::SoilTemp));
}

void test_reading_without_soil_runs_no_edge_rule() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Edge), defaultNodeConfig());
    core.begin();
    Reading reading;
    reading.set(Field::SoilTemp, 20.0);
    core.onReading(reading, host.nowUs);
    TEST_ASSERT_FALSE(host.relay);
    TEST_ASSERT_EQUAL(0, host.count(MessageKind::Actuator));
    TEST_ASSERT_EQUAL(1, host.count(MessageKind::Sensor));
    TEST_ASSERT_NULL(strstr(host.last(MessageKind::Sensor).c_str(), "\"soil_moisture\""));
}

void test_ds18b20_fault_values_are_rejected_and_the_field_is_omitted() {
    TEST_ASSERT_FALSE(ds18b20Valid(-127.0));
    TEST_ASSERT_FALSE(ds18b20Valid(85.0));
    TEST_ASSERT_FALSE(ds18b20Valid(NAN));
    TEST_ASSERT_TRUE(ds18b20Valid(22.5));
    NodeConfig config = defaultNodeConfig();
    FieldInputs inputs;
    inputs.rawSoil10 = 2000;
    inputs.rawSoil30 = 2000;
    inputs.soilTempC = 22.5;
    TEST_ASSERT_EQUAL_DOUBLE(22.5, buildFieldReading(inputs, config).get(Field::SoilTemp));
    inputs.soilTempC = -127.0;
    Reading reading = buildFieldReading(inputs, config);
    TEST_ASSERT_TRUE(reading.publishable());
    TEST_ASSERT_FALSE(reading.has(Field::SoilTemp));
    TEST_ASSERT_TRUE(reading.hasFault(Field::SoilTemp));
    TEST_ASSERT_FALSE(reading.has(Field::Temp));
    TEST_ASSERT_FALSE(reading.hasFault(Field::Temp));
}

void test_climate_reading_omits_what_it_cannot_measure() {
    NodeConfig config = defaultNodeConfig();
    config.rainSensor = true;
    ClimateInputs inputs;
    inputs.bmeOk = false;
    inputs.tempC = NAN;
    inputs.humidity = NAN;
    inputs.pressureHpa = NAN;
    inputs.luxOk = false;
    inputs.lux = -1.0;
    inputs.rainRaw = 3000;
    inputs.rainWet = false;
    Reading withoutBme = buildClimateReading(inputs, config);
    TEST_ASSERT_TRUE(withoutBme.publishable());
    TEST_ASSERT_FALSE(withoutBme.has(Field::Temp));
    TEST_ASSERT_FALSE(withoutBme.has(Field::Humidity));
    TEST_ASSERT_FALSE(withoutBme.has(Field::Pressure));
    TEST_ASSERT_TRUE(withoutBme.has(Field::Rain));
    TEST_ASSERT_TRUE(withoutBme.hasFault(Field::Temp));
    TEST_ASSERT_TRUE(withoutBme.hasFault(Field::Humidity));
    TEST_ASSERT_TRUE(withoutBme.hasFault(Field::Pressure));
    TEST_ASSERT_TRUE(withoutBme.hasFault(Field::Lux));
    TEST_ASSERT_FALSE(withoutBme.hasFault(Field::Rain));
    inputs.bmeOk = true;
    inputs.tempC = 18.0;
    inputs.humidity = 60.0;
    inputs.pressureHpa = 1010.0;
    Reading reading = buildClimateReading(inputs, config);
    TEST_ASSERT_TRUE(reading.publishable());
    TEST_ASSERT_FALSE(reading.has(Field::Lux));
    TEST_ASSERT_TRUE(reading.hasFault(Field::Lux));
    TEST_ASSERT_FALSE(reading.hasFault(Field::Temp));
    TEST_ASSERT_FALSE(reading.has(Field::Soil));
    TEST_ASSERT_FALSE(reading.hasFault(Field::Soil));
    TEST_ASSERT_FALSE(reading.has(Field::Soil30));
}

void test_climate_reading_without_a_rain_sensor_has_no_rain() {
    NodeConfig config = defaultNodeConfig();
    TEST_ASSERT_FALSE(config.rainSensor);
    ClimateInputs inputs;
    inputs.bmeOk = true;
    inputs.tempC = 18.0;
    inputs.humidity = 60.0;
    inputs.pressureHpa = 1010.0;
    inputs.luxOk = true;
    inputs.lux = 100.0;
    inputs.rainRaw = 0;
    inputs.rainWet = true;
    Reading reading = buildClimateReading(inputs, config);
    TEST_ASSERT_TRUE(reading.publishable());
    TEST_ASSERT_FALSE(reading.has(Field::Rain));
    TEST_ASSERT_FALSE(reading.hasFault(Field::Rain));
    TEST_ASSERT_TRUE(reading.has(Field::Temp));
    TEST_ASSERT_TRUE(reading.has(Field::Lux));
    char out[PAYLOAD_CAPACITY];
    TEST_ASSERT_GREATER_THAN(0, encodeSensor(out, sizeof(out), "n2", Mode::Fog, 1760000000009ULL, reading, "n2.3.1760000000.42"));
    TEST_ASSERT_NULL(strstr(out, "rain"));
    TEST_ASSERT_NULL(strstr(out, "sensor_faults"));
}

void test_flow_conversion() {
    NodeConfig config = defaultNodeConfig();
    TEST_ASSERT_EQUAL_DOUBLE(5880.0, config.pulsesPerLitre);
    TEST_ASSERT_EQUAL_DOUBLE(1.0, litresFromPulses(5880, config.pulsesPerLitre));
    TEST_ASSERT_EQUAL_DOUBLE(2.0, litresFromPulses(900, 450.0));
    TEST_ASSERT_EQUAL_DOUBLE(1.0, litresFromPulses(500, 500.0));
    TEST_ASSERT_EQUAL_DOUBLE(1.0, litresPerMinute(450, 60 * SECOND_US, 450.0));
    TEST_ASSERT_EQUAL_DOUBLE(2.0, litresPerMinute(450, 30 * SECOND_US, 450.0));
    TEST_ASSERT_EQUAL_DOUBLE(0.0, litresPerMinute(450, 0, 450.0));
}

void test_bme280_identity() {
    TEST_ASSERT_TRUE(classifyBmeChip(0x60) == BmeKind::Bme280);
    TEST_ASSERT_TRUE(classifyBmeChip(0x58) == BmeKind::Bmp280);
    TEST_ASSERT_TRUE(classifyBmeChip(0x00) == BmeKind::Unknown);
    TEST_ASSERT_TRUE(classifyBmeChip(0x61) == BmeKind::Unknown);
    TEST_ASSERT_NOT_NULL(strstr(bmeKindMessage(BmeKind::Bmp280), "warning"));
    TEST_ASSERT_NOT_NULL(strstr(bmeKindMessage(BmeKind::Bmp280), "BMP280"));
}

void test_encoders_match_the_golden_payloads() {
    char out[PAYLOAD_CAPACITY];
    Reading field = fieldReading(38.25);
    field.set(Field::SoilTemp, 21.5);
    field.set(Field::Soil30, 41.0);
    TEST_ASSERT_GREATER_THAN(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, 1760000000123ULL, field, "n1.7.1760000000.1"));
    TEST_ASSERT_EQUAL_STRING(golden("sensor_field").c_str(), out);

    Reading failed = fieldReading(38.25);
    failed.set(Field::Soil30, 41.0);
    failed.markFault(Field::SoilTemp);
    TEST_ASSERT_GREATER_THAN(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, 1760000000123ULL, failed, "n1.7.1760000000.1"));
    TEST_ASSERT_EQUAL_STRING(golden("sensor_field_fault").c_str(), out);

    Reading climate;
    climate.set(Field::Temp, 18.4);
    climate.set(Field::Humidity, 62.5);
    climate.set(Field::Pressure, 1013.2);
    climate.set(Field::Lux, 12000.0);
    TEST_ASSERT_GREATER_THAN(0, encodeSensor(out, sizeof(out), "n2", Mode::Edge, 1760000000009ULL, climate, "n2.3.1760000000.42"));
    TEST_ASSERT_EQUAL_STRING(golden("sensor_climate").c_str(), out);

    climate.set(Field::Rain, 5.5);
    TEST_ASSERT_GREATER_THAN(0, encodeSensor(out, sizeof(out), "n2", Mode::Edge, 1760000000009ULL, climate, "n2.3.1760000000.42"));
    TEST_ASSERT_EQUAL_STRING(golden("sensor_climate_rain").c_str(), out);

    TEST_ASSERT_GREATER_THAN(0, encodeActuator(out, sizeof(out), "n1", Mode::Cloud, 1760000001500ULL, Action::Open, 12.25, "n1.7.1760000000.1"));
    TEST_ASSERT_EQUAL_STRING(golden("actuator_open").c_str(), out);

    TEST_ASSERT_GREATER_THAN(0, encodeActuator(out, sizeof(out), "n1", Mode::Fog, 1760000600000ULL, Action::Close, 0.0, "n1.7.1760000600.9.link_lost"));
    TEST_ASSERT_EQUAL_STRING(golden("actuator_safety_close").c_str(), out);

    TEST_ASSERT_GREATER_THAN(0, encodePower(out, sizeof(out), "n1", Mode::Edge, 1760000002250ULL, true, 82.5, 5.012, 413.49, "n1.7.1760000002.2.p"));
    TEST_ASSERT_EQUAL_STRING(golden("power").c_str(), out);

    TEST_ASSERT_GREATER_THAN(0, encodeStatus(out, sizeof(out), "n2", 1760000010000ULL, 3, 125.0, -61));
    TEST_ASSERT_EQUAL_STRING(golden("status").c_str(), out);
}

void test_golden_payloads_conform_to_the_schema_files() {
    assertConforms("sensor", golden("sensor_field"));
    assertConforms("sensor", golden("sensor_field_fault"));
    assertConforms("sensor", golden("sensor_climate"));
    assertConforms("sensor", golden("sensor_climate_rain"));
    assertConforms("actuator", golden("actuator_open"));
    assertConforms("actuator", golden("actuator_safety_close"));
    assertConforms("power", golden("power"));
    assertConforms("status", golden("status"));
    assertConforms("cmd", golden("command"));
}

void test_timestamp_is_floored_to_milliseconds_with_three_decimals() {
    char out[PAYLOAD_CAPACITY];
    encodeStatus(out, sizeof(out), "n1", 1760000000007ULL, 0, 1.0, -50);
    TEST_ASSERT_NOT_NULL(strstr(out, "\"ts\":1760000000.007,"));
}

void test_encoders_refuse_values_outside_the_schema() {
    char out[PAYLOAD_CAPACITY];
    Reading reading = fieldReading(40.0);
    TEST_ASSERT_EQUAL(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, 999999999000ULL, reading, "m"));
    TEST_ASSERT_EQUAL(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, EPOCH_BASE_MS, reading, "-bad"));
    Reading hot = fieldReading(40.0);
    hot.set(Field::Temp, -127.0);
    TEST_ASSERT_GREATER_THAN(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, EPOCH_BASE_MS, hot, "m"));
    TEST_ASSERT_NULL(strstr(out, "\"temp_c\":"));
    TEST_ASSERT_NOT_NULL(strstr(out, "\"sensor_faults\":[\"temp_c\"]"));
    Reading onlyBad;
    onlyBad.set(Field::Temp, -127.0);
    TEST_ASSERT_EQUAL(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, EPOCH_BASE_MS, onlyBad, "m"));
    Reading empty;
    TEST_ASSERT_EQUAL(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, EPOCH_BASE_MS, empty, "m"));
    Reading bright = fieldReading(40.0);
    bright.set(Field::Lux, -1.0);
    TEST_ASSERT_GREATER_THAN(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, EPOCH_BASE_MS, bright, "m"));
    TEST_ASSERT_NULL(strstr(out, "\"lux\":"));
    TEST_ASSERT_NOT_NULL(strstr(out, "\"sensor_faults\":[\"lux\"]"));
    TEST_ASSERT_EQUAL(0, encodeSensor(out, 20, "n1", Mode::Fog, EPOCH_BASE_MS, reading, "m"));
    TEST_ASSERT_EQUAL(0, encodePower(out, sizeof(out), "n1", Mode::Fog, EPOCH_BASE_MS, false, 6000.0, 5.0, 10.0, "m"));
    TEST_ASSERT_EQUAL(0, encodeActuator(out, sizeof(out), "n1", Mode::Fog, EPOCH_BASE_MS, Action::Open, -1.0, "m"));
    encodeStatus(out, sizeof(out), "n1", EPOCH_BASE_MS, 0, 1.0, -300);
    TEST_ASSERT_NOT_NULL(strstr(out, "\"wifi_rssi\":-127"));
    TEST_ASSERT_TRUE(strlen(DEVICE_REASON) <= 64);
    TEST_ASSERT_EQUAL_STRING("threshold", DEVICE_REASON);
}

void test_command_parser_follows_the_schema() {
    Command command;
    std::string good = golden("command");
    TEST_ASSERT_TRUE(parseCommand(good.c_str(), good.size(), command));
    TEST_ASSERT_TRUE(command.action == Action::Open);
    TEST_ASSERT_EQUAL_STRING("n1.7.1760000000.1", command.msgId);
    const char* bad[] = {
        "{\"action\":\"open\",\"ts\":1760000000.5}",
        "{\"action\":\"open\",\"ts\":1760000000.5,\"msg_id\":\"m\",\"extra\":1}",
        "{\"action\":\"toggle\",\"ts\":1760000000.5,\"msg_id\":\"m\"}",
        "{\"action\":\"open\",\"ts\":5,\"msg_id\":\"m\"}",
        "{\"action\":\"open\",\"ts\":true,\"msg_id\":\"m\"}",
        "{\"action\":\"open\",\"ts\":\"1760000000\",\"msg_id\":\"m\"}",
        "{\"action\":\"open\",\"ts\":1760000000.5,\"msg_id\":\"bad id\"}",
        "{\"action\":1,\"ts\":1760000000.5,\"msg_id\":\"m\"}",
        "[1,2]",
        "not json",
    };
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); ++i) {
        TEST_ASSERT_FALSE_MESSAGE(parseCommand(bad[i], strlen(bad[i]), command), bad[i]);
    }
}

void test_msg_id_is_unique_across_reboots_and_valid() {
    char first[MSG_ID_CAPACITY];
    char second[MSG_ID_CAPACITY];
    char third[MSG_ID_CAPACITY];
    formatMsgId(first, sizeof(first), "n1", 1, EPOCH_BASE_MS, 1, "");
    formatMsgId(second, sizeof(second), "n1", 2, EPOCH_BASE_MS, 1, "");
    formatMsgId(third, sizeof(third), "n1", 1, EPOCH_BASE_MS + 5000, 1, "");
    TEST_ASSERT_TRUE(strcmp(first, second) != 0);
    TEST_ASSERT_TRUE(strcmp(first, third) != 0);
    TEST_ASSERT_TRUE(isValidMsgId(first));
    formatMsgId(first, sizeof(first), "n1", 4294967295UL, 4294967295000ULL, 4294967295UL, "link_lost");
    TEST_ASSERT_TRUE(isValidMsgId(first));
    TEST_ASSERT_EQUAL_STRING("n1.4294967295.4294967295.4294967295.link_lost", first);
    std::string tooLong(129, 'a');
    TEST_ASSERT_FALSE(isValidMsgId(tooLong.c_str()));
    std::string longest(128, 'a');
    TEST_ASSERT_TRUE(isValidMsgId(longest.c_str()));
}

void test_ring_buffer_keeps_order_and_wraps() {
    uint8_t storage[64];
    ByteRing ring(storage, sizeof(storage));
    char out[64];
    MessageKind kind;
    TEST_ASSERT_TRUE(ring.empty());
    TEST_ASSERT_EQUAL(0, ring.peek(kind, out, sizeof(out)));
    for (int round = 0; round < 50; ++round) {
        std::string first = "a" + std::to_string(round);
        std::string second = "b" + std::to_string(round);
        TEST_ASSERT_TRUE(ring.push(MessageKind::Sensor, first.c_str(), first.size()));
        TEST_ASSERT_TRUE(ring.push(MessageKind::Power, second.c_str(), second.size()));
        ring.peek(kind, out, sizeof(out));
        TEST_ASSERT_TRUE(kind == MessageKind::Sensor);
        TEST_ASSERT_EQUAL_STRING(first.c_str(), out);
        ring.pop();
        ring.peek(kind, out, sizeof(out));
        TEST_ASSERT_TRUE(kind == MessageKind::Power);
        TEST_ASSERT_EQUAL_STRING(second.c_str(), out);
        ring.pop();
    }
    TEST_ASSERT_TRUE(ring.empty());
    TEST_ASSERT_EQUAL(0, ring.usedBytes());
    TEST_ASSERT_EQUAL_UINT32(0, ring.dropped());
}

void test_ring_buffer_drops_oldest_when_full() {
    uint8_t storage[40];
    ByteRing ring(storage, sizeof(storage));
    char out[64];
    MessageKind kind;
    for (int i = 0; i < 6; ++i) {
        std::string text = "message" + std::to_string(i);
        TEST_ASSERT_TRUE(ring.push(MessageKind::Sensor, text.c_str(), text.size()));
    }
    TEST_ASSERT_TRUE(ring.dropped() > 0);
    TEST_ASSERT_TRUE(ring.usedBytes() <= sizeof(storage));
    std::vector<std::string> left;
    while (!ring.empty()) {
        ring.peek(kind, out, sizeof(out));
        left.push_back(out);
        ring.pop();
    }
    TEST_ASSERT_EQUAL(3, static_cast<int>(left.size()));
    TEST_ASSERT_EQUAL_STRING("message5", left.back().c_str());
    TEST_ASSERT_EQUAL_STRING("message3", left.front().c_str());
    std::string huge(100, 'x');
    TEST_ASSERT_FALSE(ring.push(MessageKind::Sensor, huge.c_str(), huge.size()));
}

void test_backoff_doubles_up_to_the_maximum_and_resets() {
    Backoff backoff(1000, 8000);
    uint64_t now = 0;
    TEST_ASSERT_TRUE(backoff.ready(now));
    const uint32_t expected[] = {1000, 2000, 4000, 8000, 8000, 8000};
    for (size_t i = 0; i < 6; ++i) {
        backoff.attempted(now);
        TEST_ASSERT_FALSE(backoff.ready(now + expected[i] - 1));
        TEST_ASSERT_TRUE(backoff.ready(now + expected[i]));
        now += expected[i];
    }
    backoff.succeeded();
    TEST_ASSERT_TRUE(backoff.ready(now));
    TEST_ASSERT_EQUAL_UINT32(1000, backoff.currentDelayMs());
}

void test_pump_is_off_at_boot() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Edge), defaultNodeConfig());
    host.relay = true;
    core.begin();
    TEST_ASSERT_FALSE(host.relay);
    TEST_ASSERT_FALSE(core.relayOn());
    TEST_ASSERT_EQUAL(1, host.relayCalls);
}

void test_mode_table() {
    TEST_ASSERT_TRUE(runsLocalRule(Mode::Edge));
    TEST_ASSERT_FALSE(acceptsCommands(Mode::Edge));
    TEST_ASSERT_FALSE(closesPumpOnLinkLoss(Mode::Edge));
    TEST_ASSERT_FALSE(sendsRawReadings(Mode::Edge));
    const Mode remote[] = {Mode::Fog, Mode::Cloud};
    for (int i = 0; i < 2; ++i) {
        TEST_ASSERT_FALSE(runsLocalRule(remote[i]));
        TEST_ASSERT_TRUE(acceptsCommands(remote[i]));
        TEST_ASSERT_TRUE(closesPumpOnLinkLoss(remote[i]));
        TEST_ASSERT_TRUE(sendsRawReadings(remote[i]));
    }
}

void test_edge_runs_the_rule_and_ignores_commands_and_link_loss() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Edge), defaultNodeConfig());
    core.begin();
    sendCommand(core, "open", "cmd1");
    TEST_ASSERT_FALSE(core.relayOn());
    TEST_ASSERT_EQUAL(0, host.count(MessageKind::Actuator));

    core.onReading(fieldReading(29.0), host.nowUs);
    TEST_ASSERT_TRUE(host.relay);
    std::string reading = host.last(MessageKind::Sensor);
    TEST_ASSERT_EQUAL_STRING("edge", textField(reading, "arch").c_str());

    host.nowUs += 500000;
    core.tick(2, host.nowUs - 100000);
    std::string confirmation = host.last(MessageKind::Actuator);
    TEST_ASSERT_EQUAL_STRING("open", textField(confirmation, "action").c_str());
    TEST_ASSERT_EQUAL_STRING(textField(reading, "msg_id").c_str(), textField(confirmation, "msg_id").c_str());

    core.onLinkChanged(false);
    TEST_ASSERT_TRUE_MESSAGE(host.relay, "irrigation continues without the hub in edge");
    sendCommand(core, "close", "cmd2");
    TEST_ASSERT_TRUE(host.relay);

    host.nowUs += 61 * SECOND_US;
    core.tick(500, host.nowUs - SECOND_US);
    core.onReading(fieldReading(46.0), host.nowUs);
    TEST_ASSERT_FALSE(host.relay);
    TEST_ASSERT_EQUAL_STRING("close", textField(host.last(MessageKind::Actuator), "action").c_str());
    TEST_ASSERT_EQUAL_STRING(textField(host.last(MessageKind::Sensor), "msg_id").c_str(), textField(host.last(MessageKind::Actuator), "msg_id").c_str());
}

void test_edge_rule_keeps_irrigating_while_the_clock_is_unset() {
    FakeHost host;
    host.clockSet = false;
    NodeCore core(host, identity(Role::Field, Mode::Edge), defaultNodeConfig());
    core.begin();
    core.onReading(fieldReading(20.0), host.nowUs);
    TEST_ASSERT_TRUE(host.relay);
    host.nowUs += SECOND_US;
    core.tick(3, host.nowUs - 1000);
    TEST_ASSERT_EQUAL(0, static_cast<int>(host.emitted.size()));
    TEST_ASSERT_TRUE(core.withheldMessages() > 0);

    host.clockSet = true;
    host.nowUs += 61 * SECOND_US;
    core.onReading(fieldReading(50.0), host.nowUs);
    TEST_ASSERT_FALSE(host.relay);
    TEST_ASSERT_TRUE(isValidMsgId(textField(host.last(MessageKind::Actuator), "msg_id").c_str()));
}

void test_no_publishing_while_the_clock_is_unset() {
    const Mode modes[] = {Mode::Edge, Mode::Fog, Mode::Cloud};
    for (int i = 0; i < 3; ++i) {
        FakeHost host;
        host.clockSet = false;
        NodeCore core(host, identity(Role::Field, modes[i]), defaultNodeConfig());
        core.begin();
        core.onReading(fieldReading(40.0), host.nowUs);
        for (uint32_t sample = 0; sample < POWER_PUBLISH_SAMPLES; ++sample) core.onPowerSample(80.0, 5.0);
        char out[PAYLOAD_CAPACITY];
        TEST_ASSERT_EQUAL(0, core.buildHeartbeat(out, sizeof(out), 0, -50));
        TEST_ASSERT_EQUAL(0, static_cast<int>(host.emitted.size()));
    }
}

void test_edge_sends_sparse_values_and_summaries() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Edge), defaultNodeConfig());
    core.begin();
    core.onReading(fieldReading(40.0), host.nowUs);
    TEST_ASSERT_EQUAL(1, host.count(MessageKind::Sensor));
    for (int i = 1; i <= 11; ++i) {
        host.nowUs += 5 * SECOND_US;
        core.onReading(fieldReading(40.5), host.nowUs);
    }
    TEST_ASSERT_EQUAL_MESSAGE(1, host.count(MessageKind::Sensor), "a stable value is not resent inside the window");
    host.nowUs += 5 * SECOND_US;
    core.onReading(fieldReading(40.5), host.nowUs);
    TEST_ASSERT_EQUAL_MESSAGE(2, host.count(MessageKind::Sensor), "summary at the end of the window");
    double mean = numberField(host.last(MessageKind::Sensor), "soil_moisture");
    TEST_ASSERT_DOUBLE_WITHIN(0.05, (40.0 + 12 * 40.5) / 13.0, mean);
    host.nowUs += 5 * SECOND_US;
    core.onReading(fieldReading(43.0), host.nowUs);
    TEST_ASSERT_EQUAL_MESSAGE(3, host.count(MessageKind::Sensor), "sparse value after a large change");
    TEST_ASSERT_EQUAL_DOUBLE(43.0, numberField(host.last(MessageKind::Sensor), "soil_moisture"));
}

void test_edge_summary_names_a_field_only_without_a_valid_value_in_the_window() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Edge), defaultNodeConfig());
    core.begin();
    Reading first = fieldReading(40.0);
    first.set(Field::Soil30, 41.0);
    first.markFault(Field::SoilTemp);
    core.onReading(first, host.nowUs);
    TEST_ASSERT_EQUAL(1, host.count(MessageKind::Sensor));
    TEST_ASSERT_EQUAL(1, faultNames(host.last(MessageKind::Sensor)).size());
    for (int i = 1; i <= 12; ++i) {
        host.nowUs += 5 * SECOND_US;
        Reading next = fieldReading(40.0);
        next.set(Field::Soil30, 41.0);
        next.markFault(Field::SoilTemp);
        if (i == 6) next.markFault(Field::Soil30);
        core.onReading(next, host.nowUs);
    }
    TEST_ASSERT_EQUAL(2, host.count(MessageKind::Sensor));
    std::string summary = host.last(MessageKind::Sensor);
    std::vector<std::string> names = faultNames(summary);
    TEST_ASSERT_EQUAL(1, names.size());
    TEST_ASSERT_EQUAL_STRING("soil_temp_c", names[0].c_str());
    TEST_ASSERT_TRUE(hasKey(summary, "soil_moisture_30"));
    TEST_ASSERT_FALSE(hasKey(summary, "soil_temp_c"));
}

void test_fog_and_cloud_send_raw_data_and_act_only_on_commands() {
    const Mode modes[] = {Mode::Fog, Mode::Cloud};
    for (int i = 0; i < 2; ++i) {
        FakeHost host;
        NodeCore core(host, identity(Role::Field, modes[i]), defaultNodeConfig());
        core.begin();
        for (int reading = 0; reading < 5; ++reading) {
            host.nowUs += 5 * SECOND_US;
            core.onReading(fieldReading(10.0), host.nowUs);
        }
        TEST_ASSERT_EQUAL(5, host.count(MessageKind::Sensor));
        TEST_ASSERT_FALSE_MESSAGE(host.relay, "no local rule outside edge");
        TEST_ASSERT_EQUAL_STRING(modeName(modes[i]), textField(host.last(MessageKind::Sensor), "arch").c_str());

        std::string id = textField(host.last(MessageKind::Sensor), "msg_id");
        sendCommand(core, "open", id.c_str());
        TEST_ASSERT_TRUE(host.relay);
        TEST_ASSERT_EQUAL_MESSAGE(0, host.count(MessageKind::Actuator), "no confirmation before the flow starts");
    }
}

void test_t_actuator_is_the_moment_the_flow_starts() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Fog), defaultNodeConfig());
    core.begin();
    host.nowUs = 10 * SECOND_US;
    sendCommand(core, "open", "cmd1");
    host.nowUs = 11 * SECOND_US;
    core.tick(0, 0);
    TEST_ASSERT_EQUAL(0, host.count(MessageKind::Actuator));
    host.nowUs = 12 * SECOND_US;
    core.tick(1, 11500000);
    TEST_ASSERT_EQUAL_MESSAGE(0, host.count(MessageKind::Actuator), "one pulse may be noise");
    host.nowUs = 13 * SECOND_US;
    core.tick(2, 11500000);
    std::string confirmation = host.last(MessageKind::Actuator);
    TEST_ASSERT_EQUAL_STRING("cmd1", textField(confirmation, "msg_id").c_str());
    TEST_ASSERT_EQUAL_STRING("threshold", textField(confirmation, "reason").c_str());
    double expected = (EPOCH_BASE_MS + 11500) / 1000.0;
    TEST_ASSERT_DOUBLE_WITHIN(0.0005, expected, numberField(confirmation, "ts"));
    core.tick(50, 11500000);
    TEST_ASSERT_EQUAL_MESSAGE(1, host.count(MessageKind::Actuator), "the start is confirmed once");
}

void test_decision_ms_matches_the_virtual_device_definition() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Fog), defaultNodeConfig());
    core.begin();
    core.onReading(fieldReading(10.0), host.nowUs);
    std::string reading = host.last(MessageKind::Sensor);
    std::string id = textField(reading, "msg_id");
    char json[256];
    double decisionTs = numberField(reading, "ts") + 0.25;
    snprintf(json, sizeof(json), "{\"action\":\"open\",\"ts\":%.3f,\"msg_id\":\"%s\"}", decisionTs, id.c_str());
    core.onCommand(json, strlen(json));
    host.nowUs += SECOND_US;
    core.tick(2, host.nowUs);
    TEST_ASSERT_DOUBLE_WITHIN(1.0, 250.0, numberField(host.last(MessageKind::Actuator), "decision_ms"));

    sendCommand(core, "close", "unknown-id");
    TEST_ASSERT_EQUAL_DOUBLE(0.0, numberField(host.last(MessageKind::Actuator), "decision_ms"));
}

void test_commands_repeat_is_dropped_and_close_is_always_confirmed() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Cloud), defaultNodeConfig());
    core.begin();
    sendCommand(core, "close", "cmd1");
    TEST_ASSERT_EQUAL_MESSAGE(1, host.count(MessageKind::Actuator), "close is confirmed when the pump is already off");
    sendCommand(core, "close", "cmd1");
    TEST_ASSERT_EQUAL_MESSAGE(1, host.count(MessageKind::Actuator), "a repeat is dropped by msg_id");
    sendCommand(core, "open", "cmd1");
    TEST_ASSERT_FALSE(host.relay);
    const char* invalid = "{\"action\":\"open\",\"ts\":1760000000.5,\"msg_id\":\"cmd2\",\"x\":1}";
    core.onCommand(invalid, strlen(invalid));
    TEST_ASSERT_FALSE_MESSAGE(host.relay, "an invalid command never moves the pump");
}

void test_open_command_while_running_confirms_at_once() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Fog), defaultNodeConfig());
    core.begin();
    sendCommand(core, "open", "cmd1");
    host.nowUs += SECOND_US;
    core.tick(5, host.nowUs - 1000);
    TEST_ASSERT_EQUAL(1, host.count(MessageKind::Actuator));
    host.nowUs += SECOND_US;
    sendCommand(core, "open", "cmd2");
    TEST_ASSERT_EQUAL(2, host.count(MessageKind::Actuator));
    TEST_ASSERT_EQUAL_STRING("cmd2", textField(host.last(MessageKind::Actuator), "msg_id").c_str());
}

void test_fog_and_cloud_close_the_pump_when_the_link_is_lost() {
    const Mode modes[] = {Mode::Fog, Mode::Cloud};
    for (int i = 0; i < 2; ++i) {
        FakeHost host;
        NodeCore core(host, identity(Role::Field, modes[i]), defaultNodeConfig());
        core.begin();
        core.onLinkChanged(true);
        sendCommand(core, "open", "cmd1");
        host.nowUs += SECOND_US;
        core.tick(5, host.nowUs - 1000);
        TEST_ASSERT_TRUE(host.relay);
        core.onLinkChanged(false);
        TEST_ASSERT_FALSE(host.relay);
        std::string closing = host.last(MessageKind::Actuator);
        TEST_ASSERT_EQUAL_STRING("close", textField(closing, "action").c_str());
        TEST_ASSERT_EQUAL_STRING("threshold", textField(closing, "reason").c_str());
        TEST_ASSERT_NOT_NULL(strstr(textField(closing, "msg_id").c_str(), ".link_lost"));
        int events = host.count(MessageKind::Actuator);
        core.onLinkChanged(false);
        TEST_ASSERT_EQUAL_MESSAGE(events, host.count(MessageKind::Actuator), "a closed pump reports nothing more");
    }
}

void test_link_loss_while_starting_closes_without_a_confirmation_of_open() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Fog), defaultNodeConfig());
    core.begin();
    sendCommand(core, "open", "cmd1");
    TEST_ASSERT_TRUE(host.relay);
    core.onLinkChanged(false);
    TEST_ASSERT_FALSE(host.relay);
    host.nowUs += SECOND_US;
    core.tick(5, host.nowUs);
    TEST_ASSERT_EQUAL_STRING("close", textField(host.last(MessageKind::Actuator), "action").c_str());
    TEST_ASSERT_EQUAL(1, host.count(MessageKind::Actuator));
}

void test_pump_stops_at_the_maximum_run_time_and_is_locked_out() {
    NodeConfig config = defaultNodeConfig();
    TEST_ASSERT_EQUAL_UINT64(600ULL * SECOND_US, config.pump.maxRunUs);
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Fog), config);
    core.begin();
    uint64_t started = host.nowUs;
    sendCommand(core, "open", "cmd1");
    host.nowUs += SECOND_US;
    core.tick(5, host.nowUs - 1000);
    TEST_ASSERT_TRUE(host.relay);
    host.nowUs = started + config.pump.maxRunUs - 1;
    core.tick(1000, started);
    TEST_ASSERT_TRUE(host.relay);
    host.nowUs = started + config.pump.maxRunUs;
    core.tick(1000, started);
    TEST_ASSERT_FALSE(host.relay);
    TEST_ASSERT_NOT_NULL(strstr(textField(host.last(MessageKind::Actuator), "msg_id").c_str(), ".max_run"));
    sendCommand(core, "open", "cmd2");
    TEST_ASSERT_FALSE_MESSAGE(host.relay, "locked out after a maximum run stop");
    host.nowUs += config.pump.lockoutUs;
    sendCommand(core, "open", "cmd3");
    TEST_ASSERT_TRUE(host.relay);
}

void test_edge_rule_recovers_after_a_maximum_run_stop() {
    NodeConfig config = defaultNodeConfig();
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Edge), config);
    core.begin();
    core.onReading(fieldReading(10.0), host.nowUs);
    host.nowUs += SECOND_US;
    core.tick(5, host.nowUs - 1000);
    host.nowUs += config.pump.maxRunUs;
    core.tick(1000, 1000);
    TEST_ASSERT_FALSE(host.relay);
    core.onReading(fieldReading(10.0), host.nowUs);
    TEST_ASSERT_FALSE_MESSAGE(host.relay, "locked out");
    host.nowUs += config.pump.lockoutUs + SECOND_US;
    core.onReading(fieldReading(10.0), host.nowUs);
    TEST_ASSERT_TRUE_MESSAGE(host.relay, "the rule is not stuck believing the pump is open");
}

void test_pump_closes_when_no_flow_starts() {
    NodeConfig config = defaultNodeConfig();
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Fog), config);
    core.begin();
    uint64_t started = host.nowUs;
    sendCommand(core, "open", "cmd1");
    host.nowUs = started + config.pump.flowTimeoutUs - 1;
    core.tick(1, started + 5);
    TEST_ASSERT_TRUE(host.relay);
    host.nowUs = started + config.pump.flowTimeoutUs;
    core.tick(1, started + 5);
    TEST_ASSERT_FALSE(host.relay);
    TEST_ASSERT_EQUAL(1, host.count(MessageKind::Actuator));
    std::string closing = host.last(MessageKind::Actuator);
    TEST_ASSERT_EQUAL_STRING("close", textField(closing, "action").c_str());
    TEST_ASSERT_NOT_NULL(strstr(textField(closing, "msg_id").c_str(), ".no_flow"));
}

void test_climate_node_has_no_pump_and_reports_power() {
    const Mode modes[] = {Mode::Edge, Mode::Fog, Mode::Cloud};
    for (int i = 0; i < 3; ++i) {
        FakeHost host;
        NodeCore core(host, identity(Role::Climate, modes[i]), defaultNodeConfig());
        core.begin();
        TEST_ASSERT_EQUAL(0, host.relayCalls);
        sendCommand(core, "open", "cmd1");
        core.onLinkChanged(false);
        core.tick(100, 1);
        for (uint32_t sample = 0; sample < POWER_PUBLISH_SAMPLES; ++sample) core.onPowerSample(80.0, 5.0);
        NodeConfig config = defaultNodeConfig();
        ClimateInputs inputs;
        inputs.bmeOk = true;
        inputs.tempC = 18.0;
        inputs.humidity = 60.0;
        inputs.pressureHpa = 1010.0;
        inputs.luxOk = true;
        inputs.lux = 100.0;
        inputs.rainRaw = 3000;
        inputs.rainWet = false;
        core.onReading(buildClimateReading(inputs, config), host.nowUs);
        TEST_ASSERT_EQUAL(0, host.relayCalls);
        TEST_ASSERT_EQUAL(0, host.count(MessageKind::Actuator));
        TEST_ASSERT_EQUAL(1, host.count(MessageKind::Power));
        TEST_ASSERT_EQUAL_STRING("n2", textField(host.last(MessageKind::Power), "device_id").c_str());
        TEST_ASSERT_EQUAL(1, host.count(MessageKind::Sensor));
        TEST_ASSERT_EQUAL_STRING("n2", textField(host.last(MessageKind::Sensor), "device_id").c_str());
    }
}

void test_power_is_averaged_and_carries_the_tls_flag() {
    FakeHost host;
    Identity id = identity(Role::Field, Mode::Edge);
    id.tls = true;
    NodeCore core(host, id, defaultNodeConfig());
    core.begin();
    core.onPowerSample(70.0, 5.0);
    core.onPowerSample(80.0, 5.0);
    core.onPowerSample(90.0, 5.0);
    core.onPowerSample(100.0, 5.0);
    TEST_ASSERT_EQUAL(0, host.count(MessageKind::Power));
    core.onPowerSample(110.0, 5.0);
    std::string power = host.last(MessageKind::Power);
    TEST_ASSERT_EQUAL_DOUBLE(90.0, numberField(power, "current_ma"));
    TEST_ASSERT_EQUAL_DOUBLE(450.0, numberField(power, "power_mw"));
    TEST_ASSERT_NOT_NULL(strstr(power.c_str(), "\"tls\":true"));
    for (uint32_t sample = 0; sample < POWER_PUBLISH_SAMPLES; ++sample) core.onPowerSample(-10.0, 5.0);
    TEST_ASSERT_EQUAL_DOUBLE(0.0, numberField(host.last(MessageKind::Power), "power_mw"));
}

void test_heartbeat_conforms_to_the_status_schema() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Fog), defaultNodeConfig());
    core.begin();
    char out[PAYLOAD_CAPACITY];
    host.nowUs = 90 * SECOND_US;
    size_t length = core.buildHeartbeat(out, sizeof(out), 4, -55);
    TEST_ASSERT_GREATER_THAN(0, length);
    assertConforms("status", out);
    TEST_ASSERT_EQUAL_STRING("n1", textField(out, "node").c_str());
    TEST_ASSERT_EQUAL_DOUBLE(4.0, numberField(out, "buffer_len"));
    TEST_ASSERT_EQUAL_DOUBLE(90.0, numberField(out, "uptime_s"));
}

void test_message_ids_of_one_boot_are_unique() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Fog), defaultNodeConfig());
    core.begin();
    for (int i = 0; i < 30; ++i) {
        core.onReading(fieldReading(40.0), host.nowUs);
        for (uint32_t sample = 0; sample < POWER_PUBLISH_SAMPLES; ++sample) core.onPowerSample(80.0, 5.0);
    }
    std::set<std::string> ids;
    for (size_t i = 0; i < host.emitted.size(); ++i) ids.insert(textField(host.emitted[i].json, "msg_id"));
    TEST_ASSERT_EQUAL(60, static_cast<int>(host.emitted.size()));
    TEST_ASSERT_EQUAL(60, static_cast<int>(ids.size()));
}

namespace {

const uint64_t STIMULUS_EPOCH_S = EPOCH_BASE_MS / 1000ULL + 10ULL;

std::string configJson(const char* cfg, const char* arch, bool tls, bool stimulus) {
    std::string text = std::string("{\"cfg\":\"") + cfg + "\",\"arch\":\"" + arch + "\",\"tls\":" + (tls ? "true" : "false") + ",\"stimulus\":";
    if (stimulus) {
        text += "{\"on\":true,\"epoch\":" + std::to_string(STIMULUS_EPOCH_S) + ",\"period_s\":140,\"dry_s\":70,\"dry_pct\":20,\"wet_pct\":60}}";
    } else {
        text += "{\"on\":false}}";
    }
    return text;
}

RuntimeConfig parsedConfig(const std::string& json) {
    RuntimeConfig config;
    TEST_ASSERT_TRUE_MESSAGE(parseRuntimeConfig(json.c_str(), json.size(), config), json.c_str());
    return config;
}

StimulusConfig labStimulus() {
    return parsedConfig(configJson("0123456789ab", "edge", false, true)).stimulus;
}

}

void test_runtime_config_is_parsed_and_checked() {
    RuntimeConfig config = parsedConfig(configJson("3f9a1c0e7b2d", "cloud", true, true));
    TEST_ASSERT_EQUAL_STRING("3f9a1c0e7b2d", config.cfg);
    TEST_ASSERT_TRUE(config.mode == Mode::Cloud);
    TEST_ASSERT_TRUE(config.tls);
    TEST_ASSERT_TRUE(config.stimulus.on);
    TEST_ASSERT_EQUAL_UINT32(140, config.stimulus.periodS);
    TEST_ASSERT_EQUAL_UINT32(70, config.stimulus.dryS);
    TEST_ASSERT_EQUAL_DOUBLE(20.0, config.stimulus.dryPct);
    TEST_ASSERT_EQUAL_DOUBLE(60.0, config.stimulus.wetPct);
    RuntimeConfig off = parsedConfig(configJson("3f9a1c0e7b2d", "fog", false, false));
    TEST_ASSERT_FALSE(off.stimulus.on);
    const char* bad[] = {
        "",
        "[]",
        "{\"cfg\":\"3F9A1C0E7B2D\",\"arch\":\"fog\",\"tls\":false,\"stimulus\":{\"on\":false}}",
        "{\"cfg\":\"3f9a1c0e7b\",\"arch\":\"fog\",\"tls\":false,\"stimulus\":{\"on\":false}}",
        "{\"cfg\":\"3f9a1c0e7b2d\",\"arch\":\"hub\",\"tls\":false,\"stimulus\":{\"on\":false}}",
        "{\"cfg\":\"3f9a1c0e7b2d\",\"arch\":\"fog\",\"tls\":\"off\",\"stimulus\":{\"on\":false}}",
        "{\"cfg\":\"3f9a1c0e7b2d\",\"arch\":\"fog\",\"tls\":false}",
        "{\"cfg\":\"3f9a1c0e7b2d\",\"arch\":\"fog\",\"tls\":false,\"stimulus\":{\"on\":false},\"extra\":1}",
        "{\"cfg\":\"3f9a1c0e7b2d\",\"arch\":\"fog\",\"tls\":false,\"stimulus\":{\"on\":false,\"period_s\":140}}",
        "{\"cfg\":\"3f9a1c0e7b2d\",\"arch\":\"fog\",\"tls\":false,\"stimulus\":{\"on\":true,\"epoch\":1760000010,\"period_s\":140,\"dry_s\":140,\"dry_pct\":20,\"wet_pct\":60}}",
        "{\"cfg\":\"3f9a1c0e7b2d\",\"arch\":\"fog\",\"tls\":false,\"stimulus\":{\"on\":true,\"epoch\":1760000010,\"period_s\":10,\"dry_s\":5,\"dry_pct\":20,\"wet_pct\":60}}",
        "{\"cfg\":\"3f9a1c0e7b2d\",\"arch\":\"fog\",\"tls\":false,\"stimulus\":{\"on\":true,\"epoch\":1760000010,\"period_s\":140,\"dry_s\":70,\"dry_pct\":60,\"wet_pct\":20}}",
        "{\"cfg\":\"3f9a1c0e7b2d\",\"arch\":\"fog\",\"tls\":false,\"stimulus\":{\"on\":true,\"epoch\":1760000010,\"period_s\":140,\"dry_s\":70,\"dry_pct\":20,\"wet_pct\":120}}",
        "{\"cfg\":\"3f9a1c0e7b2d\",\"arch\":\"fog\",\"tls\":false,\"stimulus\":{\"on\":true,\"epoch\":12,\"period_s\":140,\"dry_s\":70,\"dry_pct\":20,\"wet_pct\":60}}",
    };
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); ++i) {
        RuntimeConfig rejected = buildDefaultRuntimeConfig(Mode::Fog, false);
        TEST_ASSERT_FALSE_MESSAGE(parseRuntimeConfig(bad[i], strlen(bad[i]), rejected), bad[i]);
        TEST_ASSERT_EQUAL_STRING_MESSAGE("", rejected.cfg, bad[i]);
    }
    char topic[64];
    TEST_ASSERT_GREATER_THAN(0, configTopicFor(topic, sizeof(topic), "n1"));
    TEST_ASSERT_EQUAL_STRING("field/config/n1", topic);
}

void test_a_new_cfg_restarts_the_node_and_the_same_cfg_keeps_it() {
    RuntimeConfig current = parsedConfig(configJson("aaaaaaaaaaaa", "fog", false, true));
    TEST_ASSERT_TRUE(compareRuntimeConfig(current, parsedConfig(configJson("aaaaaaaaaaaa", "fog", false, true)), true) == ConfigAction::Keep);
    TEST_ASSERT_TRUE(compareRuntimeConfig(current, parsedConfig(configJson("bbbbbbbbbbbb", "fog", false, true)), true) == ConfigAction::Restart);
    TEST_ASSERT_TRUE(compareRuntimeConfig(current, parsedConfig(configJson("bbbbbbbbbbbb", "edge", false, false)), false) == ConfigAction::Restart);
    TEST_ASSERT_TRUE_MESSAGE(compareRuntimeConfig(current, parsedConfig(configJson("bbbbbbbbbbbb", "fog", true, true)), false) == ConfigAction::Ignore, "TLS without a CA is refused");
    RuntimeConfig build = buildDefaultRuntimeConfig(Mode::Fog, false);
    TEST_ASSERT_TRUE_MESSAGE(compareRuntimeConfig(build, parsedConfig(configJson("aaaaaaaaaaaa", "fog", false, false)), true) == ConfigAction::Restart, "the first configuration replaces the build flags");
}

void test_tls_change_is_read_in_both_directions() {
    RuntimeConfig onTls = parsedConfig(configJson("aaaaaaaaaaaa", "cloud", true, false));
    RuntimeConfig offTls = parsedConfig(configJson("bbbbbbbbbbbb", "cloud", false, false));
    TEST_ASSERT_TRUE_MESSAGE(compareRuntimeConfig(onTls, offTls, true) == ConfigAction::Restart, "stored tls=on, hub asks for tls=off");
    TEST_ASSERT_TRUE_MESSAGE(compareRuntimeConfig(offTls, onTls, true) == ConfigAction::Restart, "stored tls=off, hub asks for tls=on");
    std::string stored = configJson("bbbbbbbbbbbb", "cloud", false, false);
    RuntimeConfig after = selectRuntimeConfig(stored.c_str(), stored.size(), Mode::Fog, true);
    TEST_ASSERT_FALSE_MESSAGE(after.tls, "the node starts on the plain listener after the restart");
    stored = configJson("aaaaaaaaaaaa", "cloud", true, false);
    after = selectRuntimeConfig(stored.c_str(), stored.size(), Mode::Fog, false);
    TEST_ASSERT_TRUE_MESSAGE(after.tls, "the node starts on the TLS listener after the restart");
}

void test_stored_configuration_falls_back_to_the_build_flags() {
    std::string stored = configJson("0123456789ab", "edge", true, true);
    RuntimeConfig valid = selectRuntimeConfig(stored.c_str(), stored.size(), Mode::Fog, false);
    TEST_ASSERT_EQUAL_STRING("0123456789ab", valid.cfg);
    TEST_ASSERT_TRUE(valid.mode == Mode::Edge);
    TEST_ASSERT_TRUE(valid.tls);
    TEST_ASSERT_TRUE(valid.stimulus.on);
    const char* broken = "{\"cfg\":\"0123";
    RuntimeConfig fallback = selectRuntimeConfig(broken, strlen(broken), Mode::Fog, false);
    TEST_ASSERT_EQUAL_STRING("", fallback.cfg);
    TEST_ASSERT_TRUE(fallback.mode == Mode::Fog);
    TEST_ASSERT_FALSE(fallback.tls);
    TEST_ASSERT_FALSE(fallback.stimulus.on);
    RuntimeConfig empty = selectRuntimeConfig("", 0, Mode::Cloud, true);
    TEST_ASSERT_TRUE(empty.mode == Mode::Cloud);
    TEST_ASSERT_TRUE(empty.tls);
}

void test_stimulus_phase_follows_the_epoch() {
    StimulusConfig stimulus = labStimulus();
    uint64_t epochMs = STIMULUS_EPOCH_S * 1000ULL;
    double moisture = 0.0;
    TEST_ASSERT_TRUE(stimulusMoisture(stimulus, epochMs, moisture));
    TEST_ASSERT_EQUAL_DOUBLE(20.0, moisture);
    TEST_ASSERT_TRUE(stimulusMoisture(stimulus, epochMs + 69999ULL, moisture));
    TEST_ASSERT_EQUAL_DOUBLE(20.0, moisture);
    TEST_ASSERT_TRUE(stimulusMoisture(stimulus, epochMs + 70000ULL, moisture));
    TEST_ASSERT_EQUAL_DOUBLE(60.0, moisture);
    TEST_ASSERT_TRUE(stimulusMoisture(stimulus, epochMs + 140000ULL, moisture));
    TEST_ASSERT_EQUAL_DOUBLE(20.0, moisture);
    TEST_ASSERT_TRUE_MESSAGE(stimulusMoisture(stimulus, epochMs - 1000ULL, moisture), "before the epoch the wave continues backwards");
    TEST_ASSERT_EQUAL_DOUBLE(60.0, moisture);
    TEST_ASSERT_TRUE(stimulusMoisture(stimulus, epochMs - 71000ULL, moisture));
    TEST_ASSERT_EQUAL_DOUBLE(20.0, moisture);
    TEST_ASSERT_FALSE_MESSAGE(stimulusMoisture(stimulus, 0, moisture), "no stimulus while the clock is unset");
    StimulusConfig off = stimulus;
    off.on = false;
    TEST_ASSERT_FALSE(stimulusMoisture(off, epochMs, moisture));
}

void test_edge_stimulus_gives_six_full_cycles_in_the_f1_window() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Edge), defaultNodeConfig());
    core.begin();
    core.setStimulus(labStimulus());
    uint32_t pulses = 0;
    uint64_t firstUs = 0;
    bool wasOn = false;
    for (uint64_t second = 10; second < 910; ++second) {
        host.nowUs = second * SECOND_US;
        if (host.relay && !wasOn) {
            pulses = 0;
            firstUs = host.nowUs + SECOND_US / 2;
        }
        wasOn = host.relay;
        if (host.relay && host.nowUs > firstUs) pulses += 10;
        core.tick(pulses, host.relay ? firstUs : 0);
        if (second % 5 == 0) core.onReading(fieldReading(40.0), host.nowUs);
    }
    int opens = 0;
    int closes = 0;
    for (size_t i = 0; i < host.emitted.size(); ++i) {
        if (host.emitted[i].kind != MessageKind::Actuator) continue;
        std::string action = textField(host.emitted[i].json, "action");
        TEST_ASSERT_FALSE_MESSAGE(hasKey(host.emitted[i].json, "msg_id") && textField(host.emitted[i].json, "msg_id").find(".no_flow") != std::string::npos, "the real pump confirms the flow");
        if (action == "open") ++opens;
        if (action == "close") ++closes;
    }
    TEST_ASSERT_EQUAL_MESSAGE(7, opens, "dry halves start at 0, 140, ..., 840 s of the window");
    TEST_ASSERT_EQUAL_MESSAGE(6, closes, "six full cycles of 140 s in 900 s");
}

void test_stimulus_readings_carry_the_real_probe() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Fog), defaultNodeConfig());
    core.begin();
    core.setStimulus(labStimulus());
    host.nowUs = 15 * SECOND_US;
    FieldInputs inputs;
    inputs.rawSoil10 = 2300;
    inputs.rawSoil30 = 2500;
    inputs.soilTempC = 20.0;
    core.onReading(buildFieldReading(inputs, defaultNodeConfig()), host.nowUs);
    std::string reading = host.last(MessageKind::Sensor);
    TEST_ASSERT_EQUAL_DOUBLE(20.0, numberField(reading, "soil_moisture"));
    TEST_ASSERT_TRUE(hasKey(reading, "stimulus"));
    TEST_ASSERT_DOUBLE_WITHIN(0.01, 50.0, numberField(reading, "probe_moisture"));
    TEST_ASSERT_EQUAL_DOUBLE(2300.0, numberField(reading, "probe_raw"));
    TEST_ASSERT_EQUAL_DOUBLE(2500.0, numberField(reading, "probe_raw_30"));
    TEST_ASSERT_DOUBLE_WITHIN(0.01, 38.89, numberField(reading, "soil_moisture_30"));
    host.nowUs = 90 * SECOND_US;
    core.onReading(buildFieldReading(inputs, defaultNodeConfig()), host.nowUs);
    TEST_ASSERT_EQUAL_DOUBLE(60.0, numberField(host.last(MessageKind::Sensor), "soil_moisture"));
    FakeHost plainHost;
    NodeCore plain(plainHost, identity(Role::Field, Mode::Fog), defaultNodeConfig());
    plain.begin();
    plain.onReading(buildFieldReading(inputs, defaultNodeConfig()), plainHost.nowUs);
    std::string real = plainHost.last(MessageKind::Sensor);
    TEST_ASSERT_DOUBLE_WITHIN(0.01, 50.0, numberField(real, "soil_moisture"));
    TEST_ASSERT_FALSE(hasKey(real, "stimulus"));
    TEST_ASSERT_FALSE(hasKey(real, "probe_raw"));
}

void test_stimulus_waits_for_the_clock_and_skips_the_climate_node() {
    FakeHost host;
    host.clockSet = false;
    NodeCore core(host, identity(Role::Field, Mode::Edge), defaultNodeConfig());
    core.begin();
    core.setStimulus(labStimulus());
    TEST_ASSERT_FALSE(core.stimulusActive());
    host.clockSet = true;
    TEST_ASSERT_TRUE(core.stimulusActive());
    FakeHost climateHost;
    NodeCore climate(climateHost, identity(Role::Climate, Mode::Fog), defaultNodeConfig());
    climate.begin();
    climate.setStimulus(labStimulus());
    TEST_ASSERT_FALSE(climate.stimulusActive());
    ClimateInputs inputs = {true, 18.4, 62.5, 1013.2, true, 12000.0, 0, false};
    climate.onReading(buildClimateReading(inputs, defaultNodeConfig()), climateHost.nowUs);
    TEST_ASSERT_FALSE(hasKey(climateHost.last(MessageKind::Sensor), "stimulus"));
}

void test_heartbeat_carries_arch_tls_and_the_config_id() {
    FakeHost host;
    Identity id = identity(Role::Field, Mode::Cloud);
    id.tls = true;
    strcpy(id.cfg, "3f9a1c0e7b2d");
    NodeCore core(host, id, defaultNodeConfig());
    core.begin();
    char out[PAYLOAD_CAPACITY];
    TEST_ASSERT_GREATER_THAN(0, core.buildHeartbeat(out, sizeof(out), 0, -50));
    assertConforms("status", out);
    TEST_ASSERT_EQUAL_STRING("cloud", textField(out, "arch").c_str());
    TEST_ASSERT_NOT_NULL(strstr(out, "\"tls\":true"));
    TEST_ASSERT_EQUAL_STRING("3f9a1c0e7b2d", textField(out, "cfg").c_str());
    FakeHost buildHost;
    NodeCore build(buildHost, identity(Role::Climate, Mode::Fog), defaultNodeConfig());
    build.begin();
    TEST_ASSERT_GREATER_THAN(0, build.buildHeartbeat(out, sizeof(out), 0, -50));
    assertConforms("status", out);
    TEST_ASSERT_FALSE_MESSAGE(hasKey(out, "cfg"), "a node on its build flags has no config id");
    TEST_ASSERT_EQUAL_STRING("fog", textField(out, "arch").c_str());
    TEST_ASSERT_GREATER_THAN(0, encodeNodeStatus(out, sizeof(out), "n2", 1760000010000ULL, 3, 125.0, -61, Mode::Fog, false, "3f9a1c0e7b2d"));
    TEST_ASSERT_EQUAL_STRING(golden("status_node").c_str(), out);
}

void test_heartbeat_reports_the_wifi_power_save_mode_only_when_given() {
    FakeHost host;
    NodeCore core(host, identity(Role::Field, Mode::Fog), defaultNodeConfig());
    core.begin();
    char out[PAYLOAD_CAPACITY];
    TEST_ASSERT_GREATER_THAN(0, core.buildHeartbeat(out, sizeof(out), 0, -50, "none"));
    TEST_ASSERT_NOT_NULL(strstr(out, "\"wifi_ps\":\"none\""));
    assertConforms("status", out);
    const char* modes[] = {"min_modem", "max_modem"};
    for (size_t i = 0; i < 2; ++i) {
        TEST_ASSERT_GREATER_THAN(0, core.buildHeartbeat(out, sizeof(out), 0, -50, modes[i]));
        TEST_ASSERT_EQUAL_STRING(modes[i], textField(out, "wifi_ps").c_str());
        assertConforms("status", out);
    }
    TEST_ASSERT_GREATER_THAN(0, core.buildHeartbeat(out, sizeof(out), 0, -50));
    TEST_ASSERT_FALSE(hasKey(out, "wifi_ps"));
    assertConforms("status", out);
    TEST_ASSERT_GREATER_THAN(0, core.buildHeartbeat(out, sizeof(out), 0, -50, ""));
    TEST_ASSERT_FALSE(hasKey(out, "wifi_ps"));
    TEST_ASSERT_GREATER_THAN(0, core.buildHeartbeat(out, sizeof(out), 0, -50, "unknown"));
    TEST_ASSERT_FALSE(hasKey(out, "wifi_ps"));
    assertConforms("status", out);
    TEST_ASSERT_GREATER_THAN(0, encodeNodeStatus(out, sizeof(out), "n2", 1760000010000ULL, 3, 125.0, -61, Mode::Fog, false, "3f9a1c0e7b2d", "none"));
    TEST_ASSERT_EQUAL_STRING(golden("status_node_ps").c_str(), out);
    assertConforms("status", golden("status_node_ps"));
    TEST_ASSERT_GREATER_THAN(0, encodeStatus(out, sizeof(out), "n2", 1760000010000ULL, 3, 125.0, -61));
    TEST_ASSERT_EQUAL_STRING(golden("status").c_str(), out);
    TEST_ASSERT_FALSE(hasKey(out, "wifi_ps"));
    std::string longNode(64, 'n');
    size_t length = encodeNodeStatus(out, sizeof(out), longNode.c_str(), 1760000010000ULL, 4294967295UL, 9999999999.9, -127, Mode::Cloud, true, "3f9a1c0e7b2d", "max_modem");
    TEST_ASSERT_GREATER_THAN(0, length);
    TEST_ASSERT_LESS_THAN(PAYLOAD_CAPACITY, length);
}

void test_stimulus_sensor_payload_matches_the_golden_file() {
    Reading reading;
    reading.set(Field::Soil, 20.0);
    reading.set(Field::Soil30, 41.0);
    reading.set(Field::SoilTemp, 21.5);
    reading.stimulus = true;
    reading.probePresent = true;
    reading.probeMoisture = 38.25;
    reading.rawPresent = true;
    reading.raw10 = 2511;
    reading.raw30 = 2462;
    char out[PAYLOAD_CAPACITY];
    TEST_ASSERT_GREATER_THAN(0, encodeSensor(out, sizeof(out), "n1", Mode::Fog, 1760000000123ULL, reading, "n1.7.1760000000.1"));
    TEST_ASSERT_EQUAL_STRING(golden("sensor_field_stimulus").c_str(), out);
    assertConforms("sensor", golden("sensor_field_stimulus"));
    assertConforms("status", golden("status_node"));
}

void test_link_loss_is_reported_in_every_mode() {
    const Mode modes[] = {Mode::Edge, Mode::Fog, Mode::Cloud};
    for (size_t i = 0; i < 3; ++i) {
        FakeHost host;
        NodeCore core(host, identity(Role::Field, modes[i]), defaultNodeConfig());
        core.begin();
        host.nowUs = 30 * SECOND_US;
        core.onLinkChanged(true);
        TEST_ASSERT_EQUAL(0, host.count(MessageKind::Status));
        core.onLinkChanged(false);
        TEST_ASSERT_EQUAL(1, host.count(MessageKind::Status));
        std::string event = host.last(MessageKind::Status);
        TEST_ASSERT_EQUAL_STRING("link_lost", textField(event, "event").c_str());
        TEST_ASSERT_EQUAL_STRING("hub", textField(event, "target").c_str());
        TEST_ASSERT_EQUAL_STRING("n1", textField(event, "node").c_str());
        TEST_ASSERT_DOUBLE_WITHIN(0.0005, (EPOCH_BASE_MS + 30000) / 1000.0, numberField(event, "ts"));
    }
    FakeHost unset;
    unset.clockSet = false;
    NodeCore core(unset, identity(Role::Climate, Mode::Fog), defaultNodeConfig());
    core.begin();
    core.onLinkChanged(false);
    TEST_ASSERT_EQUAL(0, unset.count(MessageKind::Status));
    TEST_ASSERT_EQUAL(1, static_cast<int>(core.withheldMessages()));
}

int main(int, char**) {
    UNITY_BEGIN();
    RUN_TEST(test_shared_rule_vectors_give_the_decision_service_results);
    RUN_TEST(test_build_values_parse);
    RUN_TEST(test_topics_use_the_raw_prefix);
    RUN_TEST(test_soil_calibration);
    RUN_TEST(test_rain_uses_digital_output_when_analog_is_at_a_rail);
    RUN_TEST(test_field_reading_has_no_air_values);
    RUN_TEST(test_faulty_soil_probe_omits_soil_and_keeps_the_other_values);
    RUN_TEST(test_failed_read_names_the_field_and_carries_no_value);
    RUN_TEST(test_a_later_value_clears_the_fault_and_a_later_fault_clears_the_value);
    RUN_TEST(test_first_soil_temperature_after_boot_is_not_a_fault);
    RUN_TEST(test_reading_without_soil_runs_no_edge_rule);
    RUN_TEST(test_ds18b20_fault_values_are_rejected_and_the_field_is_omitted);
    RUN_TEST(test_climate_reading_omits_what_it_cannot_measure);
    RUN_TEST(test_climate_reading_without_a_rain_sensor_has_no_rain);
    RUN_TEST(test_flow_conversion);
    RUN_TEST(test_bme280_identity);
    RUN_TEST(test_encoders_match_the_golden_payloads);
    RUN_TEST(test_golden_payloads_conform_to_the_schema_files);
    RUN_TEST(test_timestamp_is_floored_to_milliseconds_with_three_decimals);
    RUN_TEST(test_encoders_refuse_values_outside_the_schema);
    RUN_TEST(test_command_parser_follows_the_schema);
    RUN_TEST(test_msg_id_is_unique_across_reboots_and_valid);
    RUN_TEST(test_ring_buffer_keeps_order_and_wraps);
    RUN_TEST(test_ring_buffer_drops_oldest_when_full);
    RUN_TEST(test_backoff_doubles_up_to_the_maximum_and_resets);
    RUN_TEST(test_pump_is_off_at_boot);
    RUN_TEST(test_mode_table);
    RUN_TEST(test_edge_runs_the_rule_and_ignores_commands_and_link_loss);
    RUN_TEST(test_edge_rule_keeps_irrigating_while_the_clock_is_unset);
    RUN_TEST(test_no_publishing_while_the_clock_is_unset);
    RUN_TEST(test_edge_sends_sparse_values_and_summaries);
    RUN_TEST(test_edge_summary_names_a_field_only_without_a_valid_value_in_the_window);
    RUN_TEST(test_fog_and_cloud_send_raw_data_and_act_only_on_commands);
    RUN_TEST(test_t_actuator_is_the_moment_the_flow_starts);
    RUN_TEST(test_decision_ms_matches_the_virtual_device_definition);
    RUN_TEST(test_commands_repeat_is_dropped_and_close_is_always_confirmed);
    RUN_TEST(test_open_command_while_running_confirms_at_once);
    RUN_TEST(test_fog_and_cloud_close_the_pump_when_the_link_is_lost);
    RUN_TEST(test_link_loss_while_starting_closes_without_a_confirmation_of_open);
    RUN_TEST(test_pump_stops_at_the_maximum_run_time_and_is_locked_out);
    RUN_TEST(test_edge_rule_recovers_after_a_maximum_run_stop);
    RUN_TEST(test_pump_closes_when_no_flow_starts);
    RUN_TEST(test_climate_node_has_no_pump_and_reports_power);
    RUN_TEST(test_power_is_averaged_and_carries_the_tls_flag);
    RUN_TEST(test_heartbeat_conforms_to_the_status_schema);
    RUN_TEST(test_message_ids_of_one_boot_are_unique);
    RUN_TEST(test_runtime_config_is_parsed_and_checked);
    RUN_TEST(test_a_new_cfg_restarts_the_node_and_the_same_cfg_keeps_it);
    RUN_TEST(test_tls_change_is_read_in_both_directions);
    RUN_TEST(test_stored_configuration_falls_back_to_the_build_flags);
    RUN_TEST(test_stimulus_phase_follows_the_epoch);
    RUN_TEST(test_edge_stimulus_gives_six_full_cycles_in_the_f1_window);
    RUN_TEST(test_stimulus_readings_carry_the_real_probe);
    RUN_TEST(test_stimulus_waits_for_the_clock_and_skips_the_climate_node);
    RUN_TEST(test_heartbeat_carries_arch_tls_and_the_config_id);
    RUN_TEST(test_heartbeat_reports_the_wifi_power_save_mode_only_when_given);
    RUN_TEST(test_stimulus_sensor_payload_matches_the_golden_file);
    RUN_TEST(test_link_loss_is_reported_in_every_mode);
    return UNITY_END();
}
