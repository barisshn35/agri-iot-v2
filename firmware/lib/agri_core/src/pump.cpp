#include "pump.h"

#include <string.h>

namespace agri {

namespace {
void copyId(char* out, const char* text) {
    strncpy(out, text == nullptr ? "" : text, MSG_ID_CAPACITY - 1);
    out[MSG_ID_CAPACITY - 1] = '\0';
}
}

const char* causeSuffix(PumpCause cause) {
    switch (cause) {
        case PumpCause::LinkLost: return "link_lost";
        case PumpCause::MaxRun: return "max_run";
        case PumpCause::NoFlow: return "no_flow";
        default: return "";
    }
}

PumpEvent::PumpEvent() : valid(false), action(Action::Close), atUs(0), cause(PumpCause::Normal), decisionMs(0.0) {
    msgId[0] = '\0';
}

Pump::Pump(const PumpConfig& config)
    : config_(config), state_(State::Off), relayOnUs_(0), lockoutActive_(false), lockoutUntilUs_(0), pendingDecisionMs_(0.0) {
    pendingMsgId_[0] = '\0';
}

bool Pump::open(uint64_t nowUs, const char* msgId, double decisionMs, PumpEvent& event) {
    if (lockedOut(nowUs)) return false;
    if (state_ == State::Running) {
        event.valid = true;
        event.action = Action::Open;
        event.atUs = nowUs;
        event.decisionMs = decisionMs;
        copyId(event.msgId, msgId);
        return true;
    }
    if (state_ == State::Off) relayOnUs_ = nowUs;
    state_ = State::Starting;
    pendingDecisionMs_ = decisionMs;
    copyId(pendingMsgId_, msgId);
    return true;
}

PumpEvent Pump::close(uint64_t nowUs, const char* msgId, double decisionMs) {
    state_ = State::Off;
    PumpEvent event;
    event.valid = true;
    event.action = Action::Close;
    event.atUs = nowUs;
    event.decisionMs = decisionMs;
    copyId(event.msgId, msgId);
    return event;
}

PumpEvent Pump::safetyClose(uint64_t nowUs, PumpCause cause) {
    PumpEvent event;
    if (state_ == State::Off) return event;
    state_ = State::Off;
    event.valid = true;
    event.action = Action::Close;
    event.atUs = nowUs;
    event.cause = cause;
    if (cause == PumpCause::MaxRun) {
        lockoutActive_ = true;
        lockoutUntilUs_ = nowUs + config_.lockoutUs;
    }
    return event;
}

PumpEvent Pump::tick(uint64_t nowUs, uint32_t pulses, uint64_t firstPulseUs) {
    PumpEvent event;
    if (state_ == State::Off) return event;
    if (nowUs - relayOnUs_ >= config_.maxRunUs) return safetyClose(nowUs, PumpCause::MaxRun);
    if (state_ == State::Starting) {
        if (pulses >= config_.flowStartPulses) {
            state_ = State::Running;
            event.valid = true;
            event.action = Action::Open;
            event.atUs = firstPulseUs;
            event.decisionMs = pendingDecisionMs_;
            copyId(event.msgId, pendingMsgId_);
        } else if (nowUs - relayOnUs_ >= config_.flowTimeoutUs) {
            return safetyClose(nowUs, PumpCause::NoFlow);
        }
    }
    return event;
}

}
