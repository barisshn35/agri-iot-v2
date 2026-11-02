#include "measure.h"

#include <math.h>

namespace agri {

namespace {
const FieldSpec SPECS[FIELD_COUNT] = {
    {"soil_moisture", 0, 100, true},
    {"temp_c", -50, 100, true},
    {"humidity", 0, 100, true},
    {"soil_moisture_30", 0, 100, false},
    {"soil_temp_c", -50, 100, false},
    {"pressure_hpa", 300, 1200, false},
    {"lux", 0, 200000, false},
    {"rain", 0, 100, false},
};
}

const FieldSpec& fieldSpec(Field field) {
    return SPECS[static_cast<int>(field)];
}

Reading::Reading() {
    for (int i = 0; i < FIELD_COUNT; ++i) {
        values[i] = 0.0;
        present[i] = false;
    }
}

void Reading::set(Field field, double value) {
    int index = static_cast<int>(field);
    if (isnan(value) || isinf(value)) return;
    values[index] = value;
    present[index] = true;
}

bool Reading::has(Field field) const {
    return present[static_cast<int>(field)];
}

double Reading::get(Field field) const {
    return values[static_cast<int>(field)];
}

bool Reading::publishable() const {
    for (int i = 0; i < FIELD_COUNT; ++i) {
        if (SPECS[i].required && !present[i]) return false;
    }
    return true;
}

bool rawIsFault(int raw, const SoilCalibration& calibration) {
    return raw <= calibration.faultLow || raw >= calibration.faultHigh;
}

double percentFromRaw(int raw, const SoilCalibration& calibration) {
    double span = static_cast<double>(calibration.wetRaw - calibration.dryRaw);
    if (span == 0.0) return 0.0;
    double percent = (raw - calibration.dryRaw) * 100.0 / span;
    if (percent < 0.0) return 0.0;
    if (percent > 100.0) return 100.0;
    return percent;
}

bool ds18b20Valid(double celsius) {
    if (isnan(celsius)) return false;
    if (celsius == 85.0) return false;
    return celsius >= -50.0 && celsius <= 100.0;
}

double rainPercent(int aoRaw, bool doWet, const SoilCalibration& calibration) {
    if (rawIsFault(aoRaw, calibration)) return doWet ? 100.0 : 0.0;
    return percentFromRaw(aoRaw, calibration);
}

FieldAssembler::FieldAssembler() : haveTemp_(false), lastTemp_(0.0) {}

Reading FieldAssembler::build(const FieldInputs& inputs, const NodeConfig& config) {
    Reading reading;
    if (!rawIsFault(inputs.rawSoil10, config.soil10)) reading.set(Field::Soil, percentFromRaw(inputs.rawSoil10, config.soil10));
    if (!rawIsFault(inputs.rawSoil30, config.soil30)) reading.set(Field::Soil30, percentFromRaw(inputs.rawSoil30, config.soil30));
    if (ds18b20Valid(inputs.soilTempC)) {
        haveTemp_ = true;
        lastTemp_ = inputs.soilTempC;
        reading.set(Field::SoilTemp, inputs.soilTempC);
    }
    if (haveTemp_) reading.set(Field::Temp, lastTemp_);
    reading.set(Field::Humidity, FIELD_HUMIDITY_PLACEHOLDER);
    return reading;
}

Reading buildClimateReading(const ClimateInputs& inputs, const NodeConfig& config) {
    Reading reading;
    reading.set(Field::Soil, CLIMATE_SOIL_PLACEHOLDER);
    if (inputs.bmeOk) {
        reading.set(Field::Temp, inputs.tempC);
        reading.set(Field::Humidity, inputs.humidity);
        reading.set(Field::Pressure, inputs.pressureHpa);
    }
    if (inputs.luxOk) reading.set(Field::Lux, inputs.lux);
    reading.set(Field::Rain, rainPercent(inputs.rainRaw, inputs.rainWet, config.rain));
    return reading;
}

double litresFromPulses(uint32_t pulses, double pulsesPerLitre) {
    return pulsesPerLitre > 0.0 ? pulses / pulsesPerLitre : 0.0;
}

double litresPerMinute(uint32_t pulses, uint64_t elapsedUs, double pulsesPerLitre) {
    if (elapsedUs == 0) return 0.0;
    return litresFromPulses(pulses, pulsesPerLitre) * 60000000.0 / static_cast<double>(elapsedUs);
}

BmeKind classifyBmeChip(uint8_t chipId) {
    if (chipId == BME280_CHIP_ID) return BmeKind::Bme280;
    if (chipId == BMP280_CHIP_ID) return BmeKind::Bmp280;
    return BmeKind::Unknown;
}

const char* bmeKindMessage(BmeKind kind) {
    switch (kind) {
        case BmeKind::Bme280: return "BME280 found";
        case BmeKind::Bmp280: return "warning: chip id 0x58 is a BMP280, it has no humidity sensor, climate readings are withheld";
        default: return "error: unknown chip id at the BME280 address, climate readings are withheld";
    }
}

}
