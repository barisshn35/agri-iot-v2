#pragma once

#include <stdint.h>

#include "measure.h"

namespace agri {

struct Report {
    bool send;
    Reading value;
    Report() : send(false) {}
};

double sparseDelta(Field field);

class EdgeReporter {
public:
    explicit EdgeReporter(uint64_t summaryPeriodUs);
    Report feed(const Reading& reading, uint64_t nowUs, bool force);

private:
    void remember(const Reading& reading);
    bool changedEnough(const Reading& reading) const;
    Reading windowMean() const;
    void resetWindow(uint64_t nowUs);

    uint64_t summaryPeriodUs_;
    uint64_t windowStartUs_;
    bool started_;
    bool published_;
    Reading lastPublished_;
    double sums_[FIELD_COUNT];
    uint32_t counts_[FIELD_COUNT];
    bool faults_[FIELD_COUNT];
};

}
