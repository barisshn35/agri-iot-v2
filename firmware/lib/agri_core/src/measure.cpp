#include "measure.h"

#include <math.h>

namespace agri {

namespace {
const FieldSpec SPECS[FIELD_COUNT] = {
    {"soil_moisture", 0, 100},
    {"temp_c", -50, 100},
    {"humidity", 0, 100},
    {"soil_moisture_30", 0, 100},
    {"soil_temp_c", -50, 100},
    {"pressure_hpa", 300, 1200},
    {"lux", 0, 200000},
    {"rain", 0, 100},
};
}

const FieldSpec& fieldSpec(Field field) {
    return SPECS[static_cast<int>(field)];
}

Reading::Reading() : stimulus(false), probePresent(false), probeMoisture(0.0), rawPresent(false), raw10(0), raw30(0) {
    for (int i = 0; i < FIELD_COUNT; ++i) {
        values[i] = 0.0;
        present[i] = false;
        faults[i] = false;
    }
}

void Reading::copyStimulus(const Reading& other) {
    stimulus = other.stimulus;
    probePresent = other.probePresent;
    probeMoisture = other.probeMoisture;
    rawPresent = other.rawPresent;
    raw10 = other.raw10;
    raw30 = other.raw30;
}

void Reading::set(Field field, double value) {
    int index = static_cast<int>(field);
    if (isnan(value) || isinf(value)) {
        markFault(field);
        return;
    }
    values[index] = value;
    present[index] = true;
    faults[index] = false;
}

void Reading::markFault(Field field) {
    int index = static_cast<int>(field);
    values[index] = 0.0;
    present[index] = false;
    faults[index] = true;
}

bool Reading::has(Field field) const {
    return present[static_cast<int>(field)];
}

bool Reading::hasFault(Field field) const {
    return faults[static_cast<int>(field)];
}

double Reading::get(Field field) const {
    return values[static_cast<int>(field)];
}

bool Reading::publishable() const {
    for (int i = 0; i < FIELD_COUNT; ++i) {
        if (present[i]) return true;
    }
    return false;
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

Reading buildFieldReading(const FieldInputs& inputs, const NodeConfig& config) {
    Reading reading;
    reading.rawPresent = true;
    reading.raw10 = inputs.rawSoil10;
    reading.raw30 = inputs.rawSoil30;
    if (rawIsFault(inputs.rawSoil10, config.soil10)) reading.markFault(Field::Soil);
    else reading.set(Field::Soil, percentFromRaw(inputs.rawSoil10, config.soil10));
    if (rawIsFault(inputs.rawSoil30, config.soil30)) reading.markFault(Field::Soil30);
    else reading.set(Field::Soil30, percentFromRaw(inputs.rawSoil30, config.soil30));
    if (ds18b20Valid(inputs.soilTempC)) reading.set(Field::SoilTemp, inputs.soilTempC);
    else if (!inputs.soilTempPending) reading.markFault(Field::SoilTemp);
    return reading;
}

Reading buildClimateReading(const ClimateInputs& inputs, const NodeConfig& config) {
    Reading reading;
    if (inputs.bmeOk) {
        reading.set(Field::Temp, inputs.tempC);
        reading.set(Field::Humidity, inputs.humidity);
        reading.set(Field::Pressure, inputs.pressureHpa);
    } else {
        reading.markFault(Field::Temp);
        reading.markFault(Field::Humidity);
        reading.markFault(Field::Pressure);
    }
    if (inputs.luxOk) reading.set(Field::Lux, inputs.lux);
    else reading.markFault(Field::Lux);
    if (config.rainSensor) reading.set(Field::Rain, rainPercent(inputs.rainRaw, inputs.rainWet, config.rain));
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
        case BmeKind::Bmp280: return "warning: chip id 0x58 is a BMP280, it has no humidity sensor, temperature, humidity and pressure are omitted";
        default: return "error: unknown chip id at the BME280 address, temperature, humidity and pressure are omitted";
    }
}

}
