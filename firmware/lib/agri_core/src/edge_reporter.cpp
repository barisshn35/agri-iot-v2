#include "edge_reporter.h"

#include <math.h>

namespace agri {

double sparseDelta(Field field) {
    switch (field) {
        case Field::Soil: return 2.0;
        case Field::Soil30: return 2.0;
        case Field::Temp: return 1.0;
        case Field::SoilTemp: return 1.0;
        case Field::Humidity: return 5.0;
        case Field::Pressure: return 2.0;
        case Field::Lux: return 1000.0;
        default: return 10.0;
    }
}

EdgeReporter::EdgeReporter(uint64_t summaryPeriodUs)
    : summaryPeriodUs_(summaryPeriodUs), windowStartUs_(0), started_(false), published_(false) {
    resetWindow(0);
}

void EdgeReporter::resetWindow(uint64_t nowUs) {
    windowStartUs_ = nowUs;
    for (int i = 0; i < FIELD_COUNT; ++i) {
        sums_[i] = 0.0;
        counts_[i] = 0;
        faults_[i] = false;
    }
}

void EdgeReporter::remember(const Reading& reading) {
    lastPublished_ = reading;
    published_ = true;
}

bool EdgeReporter::changedEnough(const Reading& reading) const {
    if (!published_) return true;
    for (int i = 0; i < FIELD_COUNT; ++i) {
        Field field = static_cast<Field>(i);
        if (!reading.has(field) || !lastPublished_.has(field)) continue;
        if (fabs(reading.get(field) - lastPublished_.get(field)) >= sparseDelta(field)) return true;
    }
    return false;
}

Reading EdgeReporter::windowMean() const {
    Reading mean;
    for (int i = 0; i < FIELD_COUNT; ++i) {
        if (counts_[i] > 0) mean.set(static_cast<Field>(i), sums_[i] / counts_[i]);
        else if (faults_[i]) mean.markFault(static_cast<Field>(i));
    }
    return mean;
}

Report EdgeReporter::feed(const Reading& reading, uint64_t nowUs, bool force) {
    Report report;
    if (!started_) {
        started_ = true;
        windowStartUs_ = nowUs;
    }
    for (int i = 0; i < FIELD_COUNT; ++i) {
        if (reading.present[i]) {
            sums_[i] += reading.values[i];
            ++counts_[i];
        }
        if (reading.faults[i]) faults_[i] = true;
    }
    if (force || changedEnough(reading)) {
        report.send = true;
        report.value = reading;
        remember(reading);
    } else if (nowUs - windowStartUs_ >= summaryPeriodUs_) {
        report.send = true;
        report.value = windowMean();
        remember(reading);
        resetWindow(nowUs);
    }
    return report;
}

}
