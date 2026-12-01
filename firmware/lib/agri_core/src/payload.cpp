#include "payload.h"

#include <ArduinoJson.h>
#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

namespace agri {

namespace {

const uint64_t EPOCH_MS_MIN = 1000000000000ULL;
const uint64_t EPOCH_MS_MAX = 4294967295000ULL;
const double TS_MIN = 1000000000.0;
const double TS_MAX = 10000000000.0;

class Writer {
public:
    Writer(char* out, size_t capacity) : out_(out), capacity_(capacity), position_(0), ok_(capacity > 0) {}

    void add(const char* format, ...) {
        if (!ok_) return;
        va_list arguments;
        va_start(arguments, format);
        int written = vsnprintf(out_ + position_, capacity_ - position_, format, arguments);
        va_end(arguments);
        if (written < 0 || static_cast<size_t>(written) >= capacity_ - position_) {
            ok_ = false;
            return;
        }
        position_ += static_cast<size_t>(written);
    }

    void timestamp(uint64_t epochMs) {
        add("%lu.%03u", static_cast<unsigned long>(epochMs / 1000ULL), static_cast<unsigned>(epochMs % 1000ULL));
    }

    size_t finish() const { return ok_ ? position_ : 0; }

private:
    char* out_;
    size_t capacity_;
    size_t position_;
    bool ok_;
};

bool timestampInRange(uint64_t epochMs) {
    return epochMs >= EPOCH_MS_MIN && epochMs <= EPOCH_MS_MAX;
}

bool inRange(double value, double minimum, double maximum) {
    return !isnan(value) && !isinf(value) && value >= minimum && value <= maximum;
}

bool alphanumeric(char c) {
    return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9');
}

bool fieldInRange(const Reading& reading, Field field) {
    const FieldSpec& spec = fieldSpec(field);
    return inRange(reading.get(field), spec.minimum, spec.maximum);
}

}

bool isValidMsgId(const char* text) {
    if (text == nullptr || !alphanumeric(text[0])) return false;
    size_t length = 0;
    for (; text[length] != '\0'; ++length) {
        char c = text[length];
        bool allowed = alphanumeric(c) || c == '_' || c == '.' || c == ':' || c == '-';
        if (!allowed || length >= MSG_ID_CAPACITY - 1) return false;
    }
    return true;
}

bool parseCommand(const char* json, size_t length, Command& command) {
    JsonDocument document;
    if (deserializeJson(document, json, length) != DeserializationError::Ok) return false;
    if (!document.is<JsonObject>()) return false;
    JsonObject object = document.as<JsonObject>();
    int known = 0;
    for (JsonPair pair : object) {
        const char* key = pair.key().c_str();
        if (strcmp(key, "action") != 0 && strcmp(key, "ts") != 0 && strcmp(key, "msg_id") != 0) return false;
        ++known;
    }
    if (known != 3) return false;
    if (!object["action"].is<const char*>() || !object["msg_id"].is<const char*>()) return false;
    if (object["ts"].is<bool>() || !object["ts"].is<double>()) return false;
    const char* action = object["action"].as<const char*>();
    if (strcmp(action, "open") == 0) {
        command.action = Action::Open;
    } else if (strcmp(action, "close") == 0) {
        command.action = Action::Close;
    } else {
        return false;
    }
    double ts = object["ts"].as<double>();
    if (!inRange(ts, TS_MIN, TS_MAX)) return false;
    const char* msgId = object["msg_id"].as<const char*>();
    if (!isValidMsgId(msgId)) return false;
    command.ts = ts;
    strncpy(command.msgId, msgId, MSG_ID_CAPACITY - 1);
    command.msgId[MSG_ID_CAPACITY - 1] = '\0';
    return true;
}

size_t formatMsgId(char* out, size_t capacity, const char* deviceId, uint32_t boot, uint64_t epochMs, uint32_t seq, const char* suffix) {
    Writer writer(out, capacity);
    writer.add("%s.%lu.%lu.%lu", deviceId, static_cast<unsigned long>(boot), static_cast<unsigned long>(epochMs / 1000ULL), static_cast<unsigned long>(seq));
    if (suffix != nullptr && suffix[0] != '\0') writer.add(".%s", suffix);
    return writer.finish();
}

size_t encodeSensor(char* out, size_t capacity, const char* deviceId, Mode mode, uint64_t epochMs, const Reading& reading, const char* msgId) {
    if (!timestampInRange(epochMs) || !isValidMsgId(msgId) || !reading.publishable()) return 0;
    Writer writer(out, capacity);
    writer.add("{\"device_id\":\"%s\",\"arch\":\"%s\",\"ts\":", deviceId, modeName(mode));
    writer.timestamp(epochMs);
    int written = 0;
    bool failed[FIELD_COUNT];
    int failedCount = 0;
    for (int i = 0; i < FIELD_COUNT; ++i) {
        Field field = static_cast<Field>(i);
        bool valid = reading.has(field) && fieldInRange(reading, field);
        failed[i] = !valid && (reading.has(field) || reading.hasFault(field));
        if (failed[i]) ++failedCount;
        if (valid) {
            writer.add(",\"%s\":%.2f", fieldSpec(field).name, reading.get(field));
            ++written;
        }
    }
    if (written == 0) return 0;
    if (failedCount > 0) {
        writer.add(",\"sensor_faults\":[");
        const char* separator = "";
        for (int i = 0; i < FIELD_COUNT; ++i) {
            if (!failed[i]) continue;
            writer.add("%s\"%s\"", separator, fieldSpec(static_cast<Field>(i)).name);
            separator = ",";
        }
        writer.add("]");
    }
    if (reading.stimulus) {
        writer.add(",\"stimulus\":true");
        if (reading.probePresent && inRange(reading.probeMoisture, 0.0, 100.0)) writer.add(",\"probe_moisture\":%.2f", reading.probeMoisture);
        if (reading.rawPresent && reading.raw10 >= 0 && reading.raw10 <= 4095) writer.add(",\"probe_raw\":%d", reading.raw10);
        if (reading.rawPresent && reading.raw30 >= 0 && reading.raw30 <= 4095) writer.add(",\"probe_raw_30\":%d", reading.raw30);
    }
    writer.add(",\"source\":\"%s\",\"msg_id\":\"%s\"}", SOURCE_ESP32, msgId);
    return writer.finish();
}

size_t encodeActuator(char* out, size_t capacity, const char* deviceId, Mode mode, uint64_t epochMs, Action action, double decisionMs, const char* msgId) {
    if (!timestampInRange(epochMs) || !isValidMsgId(msgId) || !inRange(decisionMs, 0.0, 86400000.0)) return 0;
    Writer writer(out, capacity);
    writer.add("{\"device_id\":\"%s\",\"arch\":\"%s\",\"ts\":", deviceId, modeName(mode));
    writer.timestamp(epochMs);
    writer.add(",\"action\":\"%s\",\"reason\":\"%s\",\"decision_ms\":%.3f,\"msg_id\":\"%s\"}", actionName(action), DEVICE_REASON, decisionMs, msgId);
    return writer.finish();
}

size_t encodePower(char* out, size_t capacity, const char* deviceId, Mode mode, uint64_t epochMs, bool tls, double currentMa, double voltageV, double powerMw, const char* msgId) {
    if (!timestampInRange(epochMs) || !isValidMsgId(msgId)) return 0;
    if (!inRange(currentMa, -5000.0, 5000.0) || !inRange(voltageV, 0.0, 60.0) || !inRange(powerMw, 0.0, 100000.0)) return 0;
    Writer writer(out, capacity);
    writer.add("{\"device_id\":\"%s\",\"ts\":", deviceId);
    writer.timestamp(epochMs);
    writer.add(",\"arch\":\"%s\",\"tls\":%s,\"current_ma\":%.2f,\"voltage_v\":%.3f,\"power_mw\":%.2f,\"msg_id\":\"%s\"}", modeName(mode), tls ? "true" : "false", currentMa, voltageV, powerMw, msgId);
    return writer.finish();
}

namespace {

bool isWifiPsName(const char* wifiPs) {
    if (wifiPs == nullptr) return false;
    return strcmp(wifiPs, "none") == 0 || strcmp(wifiPs, "min_modem") == 0 || strcmp(wifiPs, "max_modem") == 0;
}

size_t encodeStatusFields(char* out, size_t capacity, const char* node, uint64_t epochMs, size_t bufferLen, double uptimeS, int wifiRssi, Mode mode, bool tls, const char* cfg, const char* wifiPs, bool identity) {
    if (!timestampInRange(epochMs) || !inRange(uptimeS, 0.0, TS_MAX)) return 0;
    int rssi = wifiRssi < -127 ? -127 : (wifiRssi > 20 ? 20 : wifiRssi);
    Writer writer(out, capacity);
    writer.add("{\"node\":\"%s\",\"ts\":", node);
    writer.timestamp(epochMs);
    writer.add(",\"wan_state\":\"up\",\"queue_len\":%lu,\"uptime_s\":%.1f,\"buffer_len\":%lu,\"wifi_rssi\":%d", static_cast<unsigned long>(bufferLen), uptimeS, static_cast<unsigned long>(bufferLen), rssi);
    if (identity) {
        writer.add(",\"arch\":\"%s\",\"tls\":%s", modeName(mode), tls ? "true" : "false");
        if (cfg != nullptr && cfg[0] != '\0') writer.add(",\"cfg\":\"%s\"", cfg);
        if (isWifiPsName(wifiPs)) writer.add(",\"wifi_ps\":\"%s\"", wifiPs);
    }
    writer.add("}");
    return writer.finish();
}

}

size_t encodeStatus(char* out, size_t capacity, const char* node, uint64_t epochMs, size_t bufferLen, double uptimeS, int wifiRssi) {
    return encodeStatusFields(out, capacity, node, epochMs, bufferLen, uptimeS, wifiRssi, Mode::Invalid, false, nullptr, nullptr, false);
}

size_t encodeLinkLost(char* out, size_t capacity, const char* node, uint64_t epochMs) {
    if (!timestampInRange(epochMs)) return 0;
    Writer writer(out, capacity);
    writer.add("{\"node\":\"%s\",\"ts\":", node);
    writer.timestamp(epochMs);
    writer.add(",\"wan_state\":\"up\",\"queue_len\":0,\"event\":\"link_lost\",\"target\":\"hub\"}");
    return writer.finish();
}

size_t encodeNodeStatus(char* out, size_t capacity, const char* node, uint64_t epochMs, size_t bufferLen, double uptimeS, int wifiRssi, Mode mode, bool tls, const char* cfg, const char* wifiPs) {
    if (mode == Mode::Invalid) return 0;
    return encodeStatusFields(out, capacity, node, epochMs, bufferLen, uptimeS, wifiRssi, mode, tls, cfg, wifiPs, true);
}

}
