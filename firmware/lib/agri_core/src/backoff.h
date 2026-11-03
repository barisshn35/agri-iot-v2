#pragma once

#include <stdint.h>

namespace agri {

class Backoff {
public:
    Backoff(uint32_t baseMs, uint32_t maxMs) : baseMs_(baseMs), maxMs_(maxMs), delayMs_(baseMs), nextAtMs_(0), armed_(false) {}

    bool ready(uint64_t nowMs) const { return !armed_ || nowMs >= nextAtMs_; }

    void attempted(uint64_t nowMs) {
        nextAtMs_ = nowMs + delayMs_;
        armed_ = true;
        delayMs_ = delayMs_ >= maxMs_ / 2 ? maxMs_ : delayMs_ * 2;
    }

    void succeeded() {
        delayMs_ = baseMs_;
        armed_ = false;
    }

    uint32_t currentDelayMs() const { return delayMs_; }

private:
    uint32_t baseMs_;
    uint32_t maxMs_;
    uint32_t delayMs_;
    uint64_t nextAtMs_;
    bool armed_;
};

}
