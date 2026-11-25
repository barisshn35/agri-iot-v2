#pragma once

#include <stdint.h>

namespace agri {

const int PIN_SOIL_10CM = 34;
const int PIN_SOIL_30CM = 35;
const int PIN_DS18B20 = 4;
const int PIN_FLOW = 27;
const int PIN_RELAY = 26;
const int PIN_I2C_SDA = 21;
const int PIN_I2C_SCL = 22;
const int PIN_RAIN_AO = 34;
const int PIN_RAIN_DO = 25;

const uint8_t I2C_INA219 = 0x40;
const uint8_t I2C_BH1750 = 0x23;
const uint8_t I2C_BME280_LOW = 0x76;
const uint8_t I2C_BME280_HIGH = 0x77;

const char RAW_PREFIX[] = "raw/agri";
const char WIFI_SSID[] = "agri-field";
const char HUB_HOST[] = "192.168.50.1";
const char HUB_TLS_NAME[] = "hub.agri-field";
const uint16_t MQTT_PORT_PLAIN = 1883;
const uint16_t MQTT_PORT_TLS = 8883;

const double RULE_OPEN_BELOW = 30.0;
const double RULE_CLOSE_ABOVE = 45.0;
const double RULE_MIN_OPEN_S = 60.0;
const double RULE_MIN_CLOSED_S = 60.0;

const uint32_t HEARTBEAT_INTERVAL_MS = 10000;
const uint32_t FIELD_READING_INTERVAL_MS = 5000;
const uint32_t CLIMATE_READING_INTERVAL_MS = 10000;
const uint32_t POWER_SAMPLE_INTERVAL_MS = 1000;
const uint32_t POWER_PUBLISH_SAMPLES = 5;
const uint32_t WATCHDOG_TIMEOUT_S = 30;
const uint32_t NTP_SYNC_INTERVAL_MS = 60000;
const uint16_t MQTT_KEEPALIVE_S = 10;
const uint32_t MQTT_TIMEOUT_MS = 2000;
const uint32_t RECONNECT_BASE_MS = 1000;
const uint32_t RECONNECT_MAX_MS = 60000;
const uint32_t BUFFER_BYTES = 48 * 1024;
const uint32_t DRAIN_PER_LOOP = 4;

struct PumpConfig {
    uint64_t maxRunUs;
    uint64_t lockoutUs;
    uint64_t flowTimeoutUs;
    uint32_t flowStartPulses;
};

struct SoilCalibration {
    int dryRaw;
    int wetRaw;
    int faultLow;
    int faultHigh;
};

struct EdgeConfig {
    uint64_t summaryPeriodUs;
};

struct NodeConfig {
    PumpConfig pump;
    EdgeConfig edge;
    SoilCalibration soil10;
    SoilCalibration soil30;
    SoilCalibration rain;
    bool rainSensor;
    double pulsesPerLitre;
};

inline NodeConfig defaultNodeConfig() {
    NodeConfig config;
    config.pump.maxRunUs = 600000000ULL;
    config.pump.lockoutUs = 600000000ULL;
    config.pump.flowTimeoutUs = 10000000ULL;
    config.pump.flowStartPulses = 2;
    config.edge.summaryPeriodUs = 60000000ULL;
    config.soil10.dryRaw = 3200;
    config.soil10.wetRaw = 1400;
    config.soil10.faultLow = 10;
    config.soil10.faultHigh = 4085;
    config.soil30 = config.soil10;
    config.rain.dryRaw = 4000;
    config.rain.wetRaw = 1000;
    config.rain.faultLow = 0;
    config.rain.faultHigh = 4095;
    config.rainSensor = false;
    config.pulsesPerLitre = 5880.0;
    return config;
}

}
