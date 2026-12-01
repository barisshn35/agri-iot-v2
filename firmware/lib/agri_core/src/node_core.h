#pragma once

#include <stddef.h>
#include <stdint.h>

#include "edge_reporter.h"
#include "measure.h"
#include "node_config.h"
#include "payload.h"
#include "pump.h"
#include "rule.h"
#include "runtime_config.h"
#include "types.h"

namespace agri {

class NodeHost {
public:
    virtual ~NodeHost() {}
    virtual uint64_t monotonicUs() = 0;
    virtual uint64_t epochMs() = 0;
    virtual void setRelay(bool on) = 0;
    virtual void emit(MessageKind kind, const char* json, size_t length) = 0;
};

struct Identity {
    Role role;
    Mode mode;
    bool tls;
    uint32_t boot;
    char cfg[CONFIG_ID_LENGTH + 1];
    Identity() : role(Role::Invalid), mode(Mode::Invalid), tls(false), boot(0) { cfg[0] = '\0'; }
};

const int SEEN_COMMANDS = 16;
const int RECENT_READINGS = 8;

class NodeCore {
public:
    NodeCore(NodeHost& host, const Identity& identity, const NodeConfig& config);
    void begin();
    void onReading(const Reading& reading, uint64_t sampledUs);
    void setStimulus(const StimulusConfig& stimulus);
    bool stimulusActive() const;
    void onCommand(const char* json, size_t length);
    void onLinkChanged(bool up);
    void onPowerSample(double currentMa, double voltageV);
    void tick(uint32_t pulses, uint64_t firstPulseUs);
    size_t buildHeartbeat(char* out, size_t capacity, size_t bufferLen, int wifiRssi, const char* wifiPs = nullptr);
    const char* deviceId() const { return deviceId_; }
    bool relayOn() const { return relayOn_; }
    uint32_t withheldMessages() const { return withheld_; }

private:
    void syncRelay();
    void applyEvent(const PumpEvent& event);
    bool nextMsgId(char* out, uint64_t epochMs, const char* suffix);
    uint64_t epochAt(uint64_t epochNowMs, uint64_t atUs) const;
    bool emitReading(const Reading& reading, uint64_t sampledUs, char* msgId);
    void runRule(const Reading& reading, uint64_t sampledUs);
    bool commandSeen(const char* msgId);
    double commandDecisionMs(const Command& command) const;
    void rememberReading(const char* msgId, uint64_t epochMs);
    Reading withStimulus(const Reading& reading);

    NodeHost& host_;
    Identity identity_;
    NodeConfig config_;
    const char* deviceId_;
    IrrigationRule rule_;
    Pump pump_;
    EdgeReporter reporter_;
    StimulusConfig stimulus_;
    bool relayOn_;
    uint32_t seq_;
    uint32_t withheld_;
    char seen_[SEEN_COMMANDS][MSG_ID_CAPACITY];
    int seenNext_;
    char recentIds_[RECENT_READINGS][MSG_ID_CAPACITY];
    uint64_t recentTs_[RECENT_READINGS];
    int recentNext_;
    double powerCurrentSum_;
    double powerVoltageSum_;
    uint32_t powerSamples_;
};

}
