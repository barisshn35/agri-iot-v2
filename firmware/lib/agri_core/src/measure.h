#pragma once

#include <stdint.h>

#include "node_config.h"

namespace agri {

enum class Field : uint8_t { Soil, Temp, Humidity, Soil30, SoilTemp, Pressure, Lux, Rain };
const int FIELD_COUNT = 8;

struct FieldSpec {
    const char* name;
    double minimum;
    double maximum;
    bool required;
};

const FieldSpec& fieldSpec(Field field);

struct Reading {
    double values[FIELD_COUNT];
    bool present[FIELD_COUNT];
    Reading();
    void set(Field field, double value);
    bool has(Field field) const;
    double get(Field field) const;
    bool publishable() const;
};

const double FIELD_HUMIDITY_PLACEHOLDER = 0.0;
const double CLIMATE_SOIL_PLACEHOLDER = 100.0;

bool rawIsFault(int raw, const SoilCalibration& calibration);
double percentFromRaw(int raw, const SoilCalibration& calibration);
bool ds18b20Valid(double celsius);
double rainPercent(int aoRaw, bool doWet, const SoilCalibration& calibration);

struct FieldInputs {
    int rawSoil10;
    int rawSoil30;
    double soilTempC;
};

struct ClimateInputs {
    bool bmeOk;
    double tempC;
    double humidity;
    double pressureHpa;
    bool luxOk;
    double lux;
    int rainRaw;
    bool rainWet;
};

class FieldAssembler {
public:
    FieldAssembler();
    Reading build(const FieldInputs& inputs, const NodeConfig& config);

private:
    bool haveTemp_;
    double lastTemp_;
};

Reading buildClimateReading(const ClimateInputs& inputs, const NodeConfig& config);

double litresFromPulses(uint32_t pulses, double pulsesPerLitre);
double litresPerMinute(uint32_t pulses, uint64_t elapsedUs, double pulsesPerLitre);

enum class BmeKind { Bme280, Bmp280, Unknown };
const uint8_t BME280_CHIP_ID = 0x60;
const uint8_t BMP280_CHIP_ID = 0x58;
BmeKind classifyBmeChip(uint8_t chipId);
const char* bmeKindMessage(BmeKind kind);

}
