#include "runtime_config.h"

#include <ArduinoJson.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

namespace agri {

namespace {

const uint64_t EPOCH_S_MIN = 1000000000ULL;
const uint64_t EPOCH_S_MAX = 4294967295ULL;

bool onlyKeys(JsonObject object, const char* const* keys, int count) {
    for (JsonPair pair : object) {
        bool known = false;
        for (int i = 0; i < count; ++i) {
            if (strcmp(pair.key().c_str(), keys[i]) == 0) known = true;
        }
        if (!known) return false;
    }
    return true;
}

bool validConfigId(const char* text) {
    if (text == nullptr || strlen(text) != CONFIG_ID_LENGTH) return false;
    for (size_t i = 0; i < CONFIG_ID_LENGTH; ++i) {
        char c = text[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
    }
    return true;
}

bool number(JsonVariant value) {
    return !value.is<bool>() && value.is<double>();
}

bool percent(JsonVariant value, double& out) {
    if (!number(value)) return false;
    out = value.as<double>();
    return !isnan(out) && out >= 0.0 && out <= 100.0;
}

bool parseStimulus(JsonVariant value, StimulusConfig& stimulus) {
    if (!value.is<JsonObject>()) return false;
    JsonObject object = value.as<JsonObject>();
    static const char* const KEYS[] = {"on", "epoch", "period_s", "dry_s", "dry_pct", "wet_pct"};
    if (!onlyKeys(object, KEYS, 6)) return false;
    if (!object["on"].is<bool>()) return false;
    stimulus = StimulusConfig();
    stimulus.on = object["on"].as<bool>();
    if (!stimulus.on) return object.size() == 1;
    if (object.size() != 6) return false;
    if (!object["epoch"].is<uint32_t>() || !object["period_s"].is<uint32_t>() || !object["dry_s"].is<uint32_t>()) return false;
    stimulus.epochS = object["epoch"].as<uint32_t>();
    stimulus.periodS = object["period_s"].as<uint32_t>();
    stimulus.dryS = object["dry_s"].as<uint32_t>();
    if (stimulus.epochS < EPOCH_S_MIN || stimulus.epochS > EPOCH_S_MAX) return false;
    if (stimulus.periodS < STIMULUS_PERIOD_MIN_S || stimulus.periodS > STIMULUS_PERIOD_MAX_S) return false;
    if (stimulus.dryS == 0 || stimulus.dryS >= stimulus.periodS) return false;
    if (!percent(object["dry_pct"], stimulus.dryPct) || !percent(object["wet_pct"], stimulus.wetPct)) return false;
    return stimulus.dryPct < stimulus.wetPct;
}

}

RuntimeConfig buildDefaultRuntimeConfig(Mode mode, bool tls) {
    RuntimeConfig config;
    config.cfg[0] = '\0';
    config.mode = mode;
    config.tls = tls;
    config.stimulus = StimulusConfig();
    config.stimulus.on = false;
    return config;
}

bool parseRuntimeConfig(const char* json, size_t length, RuntimeConfig& config) {
    if (json == nullptr || length == 0 || length >= CONFIG_JSON_CAPACITY) return false;
    JsonDocument document;
    if (deserializeJson(document, json, length) != DeserializationError::Ok) return false;
    if (!document.is<JsonObject>()) return false;
    JsonObject object = document.as<JsonObject>();
    static const char* const KEYS[] = {"cfg", "arch", "tls", "stimulus"};
    if (!onlyKeys(object, KEYS, 4) || object.size() != 4) return false;
    if (!object["cfg"].is<const char*>() || !object["arch"].is<const char*>() || !object["tls"].is<bool>()) return false;
    const char* cfg = object["cfg"].as<const char*>();
    if (!validConfigId(cfg)) return false;
    Mode mode = parseMode(object["arch"].as<const char*>());
    if (mode == Mode::Invalid) return false;
    RuntimeConfig parsed;
    if (!parseStimulus(object["stimulus"], parsed.stimulus)) return false;
    memcpy(parsed.cfg, cfg, CONFIG_ID_LENGTH);
    parsed.cfg[CONFIG_ID_LENGTH] = '\0';
    parsed.mode = mode;
    parsed.tls = object["tls"].as<bool>();
    config = parsed;
    return true;
}

RuntimeConfig selectRuntimeConfig(const char* stored, size_t length, Mode buildMode, bool buildTls) {
    RuntimeConfig config;
    if (parseRuntimeConfig(stored, length, config)) return config;
    return buildDefaultRuntimeConfig(buildMode, buildTls);
}

ConfigAction compareRuntimeConfig(const RuntimeConfig& current, const RuntimeConfig& incoming, bool caAvailable) {
    if (incoming.tls && !caAvailable) return ConfigAction::Ignore;
    if (strcmp(current.cfg, incoming.cfg) == 0) return ConfigAction::Keep;
    return ConfigAction::Restart;
}

bool stimulusMoisture(const StimulusConfig& stimulus, uint64_t epochMs, double& moisture) {
    if (!stimulus.on || epochMs == 0 || stimulus.periodS == 0) return false;
    double seconds = epochMs / 1000.0 - static_cast<double>(stimulus.epochS);
    double phase = fmod(seconds, static_cast<double>(stimulus.periodS));
    if (phase < 0.0) phase += stimulus.periodS;
    moisture = phase < stimulus.dryS ? stimulus.dryPct : stimulus.wetPct;
    return true;
}

size_t configTopicFor(char* out, size_t capacity, const char* deviceId) {
    int written = snprintf(out, capacity, "%s/%s", CONFIG_TOPIC_PREFIX, deviceId);
    if (written < 0 || static_cast<size_t>(written) >= capacity) return 0;
    return static_cast<size_t>(written);
}

}
