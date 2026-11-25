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
};

const FieldSpec& fieldSpec(Field field);

struct Reading {
    double values[FIELD_COUNT];
    bool present[FIELD_COUNT];
    bool faults[FIELD_COUNT];
    bool stimulus;
    bool probePresent;
    double probeMoisture;
    bool rawPresent;
    int raw10;
    int raw30;
    Reading();
    void copyStimulus(const Reading& other);
    void set(Field field, double value);
    void markFault(Field field);
    bool has(Field field) const;
    bool hasFault(Field field) const;
    double get(Field field) const;
    bool publishable() const;
};

bool rawIsFault(int raw, const SoilCalibration& calibration);
double percentFromRaw(int raw, const SoilCalibration& calibration);
bool ds18b20Valid(double celsius);
double rainPercent(int aoRaw, bool doWet, const SoilCalibration& calibration);

struct FieldInputs {
    int rawSoil10;
    int rawSoil30;
    double soilTempC;
    bool soilTempPending = false;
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

Reading buildFieldReading(const FieldInputs& inputs, const NodeConfig& config);
Reading buildClimateReading(const ClimateInputs& inputs, const NodeConfig& config);

double litresFromPulses(uint32_t pulses, double pulsesPerLitre);
double litresPerMinute(uint32_t pulses, uint64_t elapsedUs, double pulsesPerLitre);

enum class BmeKind { Bme280, Bmp280, Unknown };
const uint8_t BME280_CHIP_ID = 0x60;
const uint8_t BMP280_CHIP_ID = 0x58;
BmeKind classifyBmeChip(uint8_t chipId);
const char* bmeKindMessage(BmeKind kind);

}
