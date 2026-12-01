#include "node_core.h"

#include <string.h>

namespace agri {

NodeCore::NodeCore(NodeHost& host, const Identity& identity, const NodeConfig& config)
    : host_(host),
      identity_(identity),
      config_(config),
      deviceId_(deviceIdOf(identity.role)),
      rule_(defaultRuleConfig()),
      pump_(config.pump),
      reporter_(config.edge.summaryPeriodUs),
      stimulus_(),
      relayOn_(false),
      seq_(0),
      withheld_(0),
      seenNext_(0),
      recentNext_(0),
      powerCurrentSum_(0.0),
      powerVoltageSum_(0.0),
      powerSamples_(0) {
    memset(seen_, 0, sizeof(seen_));
    memset(recentIds_, 0, sizeof(recentIds_));
    memset(recentTs_, 0, sizeof(recentTs_));
}

void NodeCore::begin() {
    relayOn_ = false;
    if (identity_.role == Role::Field) host_.setRelay(false);
}

void NodeCore::syncRelay() {
    bool wanted = pump_.relayOn();
    if (wanted != relayOn_) {
        relayOn_ = wanted;
        host_.setRelay(wanted);
    }
}

bool NodeCore::nextMsgId(char* out, uint64_t epochMs, const char* suffix) {
    ++seq_;
    return formatMsgId(out, MSG_ID_CAPACITY, deviceId_, identity_.boot, epochMs, seq_, suffix) > 0;
}

uint64_t NodeCore::epochAt(uint64_t epochNowMs, uint64_t atUs) const {
    uint64_t nowUs = host_.monotonicUs();
    uint64_t backMs = nowUs > atUs ? (nowUs - atUs) / 1000ULL : 0;
    return epochNowMs > backMs ? epochNowMs - backMs : epochNowMs;
}

void NodeCore::applyEvent(const PumpEvent& event) {
    syncRelay();
    if (!event.valid) return;
    if (event.cause != PumpCause::Normal && runsLocalRule(identity_.mode)) {
        rule_.restore(false, event.atUs / 1000000.0);
    }
    uint64_t epochNow = host_.epochMs();
    if (epochNow == 0) {
        ++withheld_;
        return;
    }
    uint64_t ts = epochAt(epochNow, event.atUs);
    char msgId[MSG_ID_CAPACITY];
    if (event.msgId[0] != '\0') {
        strcpy(msgId, event.msgId);
    } else if (!nextMsgId(msgId, ts, causeSuffix(event.cause))) {
        ++withheld_;
        return;
    }
    char json[PAYLOAD_CAPACITY];
    size_t length = encodeActuator(json, sizeof(json), deviceId_, identity_.mode, ts, event.action, event.decisionMs, msgId);
    if (length == 0) {
        ++withheld_;
        return;
    }
    host_.emit(MessageKind::Actuator, json, length);
}

bool NodeCore::emitReading(const Reading& reading, uint64_t sampledUs, char* msgId) {
    msgId[0] = '\0';
    uint64_t epochNow = host_.epochMs();
    if (epochNow == 0 || !reading.publishable()) {
        ++withheld_;
        return false;
    }
    uint64_t ts = epochAt(epochNow, sampledUs);
    if (!nextMsgId(msgId, ts, "")) {
        ++withheld_;
        return false;
    }
    char json[PAYLOAD_CAPACITY];
    size_t length = encodeSensor(json, sizeof(json), deviceId_, identity_.mode, ts, reading, msgId);
    if (length == 0) {
        msgId[0] = '\0';
        ++withheld_;
        return false;
    }
    host_.emit(MessageKind::Sensor, json, length);
    rememberReading(msgId, ts);
    return true;
}

void NodeCore::rememberReading(const char* msgId, uint64_t epochMs) {
    strncpy(recentIds_[recentNext_], msgId, MSG_ID_CAPACITY - 1);
    recentTs_[recentNext_] = epochMs;
    recentNext_ = (recentNext_ + 1) % RECENT_READINGS;
}

void NodeCore::setStimulus(const StimulusConfig& stimulus) {
    stimulus_ = stimulus;
}

bool NodeCore::stimulusActive() const {
    double moisture = 0.0;
    return identity_.role == Role::Field && stimulusMoisture(stimulus_, host_.epochMs(), moisture);
}

Reading NodeCore::withStimulus(const Reading& reading) {
    double moisture = 0.0;
    if (identity_.role != Role::Field || !stimulusMoisture(stimulus_, host_.epochMs(), moisture)) return reading;
    Reading value = reading;
    value.stimulus = true;
    value.probePresent = reading.has(Field::Soil);
    value.probeMoisture = reading.has(Field::Soil) ? reading.get(Field::Soil) : 0.0;
    value.set(Field::Soil, moisture);
    return value;
}

void NodeCore::onReading(const Reading& measured, uint64_t sampledUs) {
    Reading reading = withStimulus(measured);
    if (sendsRawReadings(identity_.mode)) {
        char msgId[MSG_ID_CAPACITY];
        emitReading(reading, sampledUs, msgId);
        return;
    }
    if (identity_.role == Role::Field && reading.has(Field::Soil)) {
        runRule(reading, sampledUs);
        return;
    }
    Report report = reporter_.feed(reading, sampledUs, false);
    if (report.send) {
        char msgId[MSG_ID_CAPACITY];
        emitReading(report.value, sampledUs, msgId);
    }
}

void NodeCore::runRule(const Reading& reading, uint64_t sampledUs) {
    RuleResult result = RuleResult::None;
    uint64_t now = host_.monotonicUs();
    if (!pump_.lockedOut(now)) {
        result = rule_.evaluate(reading.get(Field::Soil), sampledUs / 1000000.0);
    }
    double decisionMs = (host_.monotonicUs() - sampledUs) / 1000.0;
    Report report = reporter_.feed(reading, sampledUs, result != RuleResult::None);
    if (report.send) report.value.copyStimulus(reading);
    char msgId[MSG_ID_CAPACITY];
    msgId[0] = '\0';
    if (report.send) emitReading(report.value, sampledUs, msgId);
    if (result == RuleResult::Open) {
        PumpEvent event;
        pump_.open(now, msgId, decisionMs, event);
        applyEvent(event);
    } else if (result == RuleResult::Close) {
        applyEvent(pump_.close(now, msgId, decisionMs));
    }
}

bool NodeCore::commandSeen(const char* msgId) {
    for (int i = 0; i < SEEN_COMMANDS; ++i) {
        if (strcmp(seen_[i], msgId) == 0) return true;
    }
    strcpy(seen_[seenNext_], msgId);
    seenNext_ = (seenNext_ + 1) % SEEN_COMMANDS;
    return false;
}

double NodeCore::commandDecisionMs(const Command& command) const {
    for (int i = 0; i < RECENT_READINGS; ++i) {
        if (recentTs_[i] != 0 && strcmp(recentIds_[i], command.msgId) == 0) {
            double decisionMs = (command.ts - recentTs_[i] / 1000.0) * 1000.0;
            return decisionMs > 0.0 ? decisionMs : 0.0;
        }
    }
    return 0.0;
}

void NodeCore::onCommand(const char* json, size_t length) {
    if (!acceptsCommands(identity_.mode) || identity_.role != Role::Field) return;
    Command command;
    if (!parseCommand(json, length, command)) return;
    if (commandSeen(command.msgId)) return;
    uint64_t now = host_.monotonicUs();
    double decisionMs = commandDecisionMs(command);
    if (command.action == Action::Open) {
        PumpEvent event;
        pump_.open(now, command.msgId, decisionMs, event);
        applyEvent(event);
    } else {
        applyEvent(pump_.close(now, command.msgId, decisionMs));
    }
}

void NodeCore::onLinkChanged(bool up) {
    if (!up) {
        uint64_t epochNow = host_.epochMs();
        char json[PAYLOAD_CAPACITY];
        size_t length = epochNow == 0 ? 0 : encodeLinkLost(json, sizeof(json), deviceId_, epochNow);
        if (length > 0) {
            host_.emit(MessageKind::Status, json, length);
        } else {
            ++withheld_;
        }
    }
    if (!up && closesPumpOnLinkLoss(identity_.mode) && identity_.role == Role::Field) {
        applyEvent(pump_.safetyClose(host_.monotonicUs(), PumpCause::LinkLost));
    }
}

void NodeCore::onPowerSample(double currentMa, double voltageV) {
    powerCurrentSum_ += currentMa;
    powerVoltageSum_ += voltageV;
    if (++powerSamples_ < POWER_PUBLISH_SAMPLES) return;
    double current = powerCurrentSum_ / powerSamples_;
    double voltage = powerVoltageSum_ / powerSamples_;
    powerCurrentSum_ = 0.0;
    powerVoltageSum_ = 0.0;
    powerSamples_ = 0;
    uint64_t epochNow = host_.epochMs();
    char msgId[MSG_ID_CAPACITY];
    if (epochNow == 0 || !nextMsgId(msgId, epochNow, "p")) {
        ++withheld_;
        return;
    }
    double power = current * voltage;
    char json[PAYLOAD_CAPACITY];
    size_t length = encodePower(json, sizeof(json), deviceId_, identity_.mode, epochNow, identity_.tls, current, voltage, power > 0.0 ? power : 0.0, msgId);
    if (length == 0) {
        ++withheld_;
        return;
    }
    host_.emit(MessageKind::Power, json, length);
}

void NodeCore::tick(uint32_t pulses, uint64_t firstPulseUs) {
    if (identity_.role != Role::Field) return;
    applyEvent(pump_.tick(host_.monotonicUs(), pulses, firstPulseUs));
}

size_t NodeCore::buildHeartbeat(char* out, size_t capacity, size_t bufferLen, int wifiRssi, const char* wifiPs) {
    uint64_t epochNow = host_.epochMs();
    if (epochNow == 0) return 0;
    return encodeNodeStatus(out, capacity, deviceId_, epochNow, bufferLen, host_.monotonicUs() / 1000000.0, wifiRssi, identity_.mode, identity_.tls, identity_.cfg, wifiPs);
}

}
