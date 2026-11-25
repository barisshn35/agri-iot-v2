#pragma once

#include <stddef.h>
#include <stdint.h>

#include "types.h"

namespace agri {

const size_t CONFIG_ID_LENGTH = 12;
const size_t CONFIG_JSON_CAPACITY = 384;
const char CONFIG_TOPIC_PREFIX[] = "field/config";
const uint32_t STIMULUS_PERIOD_MIN_S = 20;
const uint32_t STIMULUS_PERIOD_MAX_S = 3600;

struct StimulusConfig {
    bool on;
    uint64_t epochS;
    uint32_t periodS;
    uint32_t dryS;
    double dryPct;
    double wetPct;
};

struct RuntimeConfig {
    char cfg[CONFIG_ID_LENGTH + 1];
    Mode mode;
    bool tls;
    StimulusConfig stimulus;
};

enum class ConfigAction { Ignore, Keep, Restart };

RuntimeConfig buildDefaultRuntimeConfig(Mode mode, bool tls);
bool parseRuntimeConfig(const char* json, size_t length, RuntimeConfig& config);
RuntimeConfig selectRuntimeConfig(const char* stored, size_t length, Mode buildMode, bool buildTls);
ConfigAction compareRuntimeConfig(const RuntimeConfig& current, const RuntimeConfig& incoming, bool caAvailable);
bool stimulusMoisture(const StimulusConfig& stimulus, uint64_t epochMs, double& moisture);
size_t configTopicFor(char* out, size_t capacity, const char* deviceId);

}
