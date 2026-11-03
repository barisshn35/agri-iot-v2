#pragma once

namespace agri {

enum class RuleResult { None, Open, Close };

struct RuleConfig {
    double openBelow;
    double closeAbove;
    double minOpenS;
    double minClosedS;
};

RuleConfig defaultRuleConfig();

class IrrigationRule {
public:
    explicit IrrigationRule(const RuleConfig& config);
    RuleResult evaluate(double soilMoisture, double readingTime);
    void restore(bool isOpen, double changedAt);
    bool isOpen() const { return open_; }

private:
    RuleConfig config_;
    bool open_;
    bool changed_;
    double changedAt_;
};

}
