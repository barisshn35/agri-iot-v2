#include "rule.h"

#include "node_config.h"

namespace agri {

RuleConfig defaultRuleConfig() {
    RuleConfig config;
    config.openBelow = RULE_OPEN_BELOW;
    config.closeAbove = RULE_CLOSE_ABOVE;
    config.minOpenS = RULE_MIN_OPEN_S;
    config.minClosedS = RULE_MIN_CLOSED_S;
    return config;
}

IrrigationRule::IrrigationRule(const RuleConfig& config) : config_(config), open_(false), changed_(false), changedAt_(0.0) {}

RuleResult IrrigationRule::evaluate(double soilMoisture, double readingTime) {
    double held = readingTime - changedAt_;
    RuleResult result = RuleResult::None;
    if (!open_ && soilMoisture < config_.openBelow) {
        if (!changed_ || held >= config_.minClosedS) result = RuleResult::Open;
    } else if (open_ && soilMoisture > config_.closeAbove) {
        if (!changed_ || held >= config_.minOpenS) result = RuleResult::Close;
    }
    if (result != RuleResult::None) {
        open_ = result == RuleResult::Open;
        changed_ = true;
        changedAt_ = readingTime;
    }
    return result;
}

void IrrigationRule::restore(bool isOpen, double changedAt) {
    open_ = isOpen;
    changed_ = true;
    changedAt_ = changedAt;
}

}
