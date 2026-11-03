#pragma once

#include <stdint.h>

#include "node_config.h"
#include "payload.h"
#include "types.h"

namespace agri {

enum class PumpCause { Normal, LinkLost, MaxRun, NoFlow };

const char* causeSuffix(PumpCause cause);

struct PumpEvent {
    bool valid;
    Action action;
    uint64_t atUs;
    PumpCause cause;
    double decisionMs;
    char msgId[MSG_ID_CAPACITY];
    PumpEvent();
};

class Pump {
public:
    explicit Pump(const PumpConfig& config);
    bool relayOn() const { return state_ != State::Off; }
    bool running() const { return state_ == State::Running; }
    bool lockedOut(uint64_t nowUs) const { return lockoutActive_ && nowUs < lockoutUntilUs_; }
    bool open(uint64_t nowUs, const char* msgId, double decisionMs, PumpEvent& event);
    PumpEvent close(uint64_t nowUs, const char* msgId, double decisionMs);
    PumpEvent safetyClose(uint64_t nowUs, PumpCause cause);
    PumpEvent tick(uint64_t nowUs, uint32_t pulses, uint64_t firstPulseUs);

private:
    enum class State { Off, Starting, Running };

    PumpConfig config_;
    State state_;
    uint64_t relayOnUs_;
    bool lockoutActive_;
    uint64_t lockoutUntilUs_;
    double pendingDecisionMs_;
    char pendingMsgId_[MSG_ID_CAPACITY];
};

}
