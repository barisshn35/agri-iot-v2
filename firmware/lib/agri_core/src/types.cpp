#include "types.h"

#include <stdio.h>
#include <string.h>

#include "node_config.h"

namespace agri {

Role parseRole(const char* text) {
    if (strcmp(text, "field") == 0) return Role::Field;
    if (strcmp(text, "climate") == 0) return Role::Climate;
    return Role::Invalid;
}

Mode parseMode(const char* text) {
    if (strcmp(text, "edge") == 0) return Mode::Edge;
    if (strcmp(text, "fog") == 0) return Mode::Fog;
    if (strcmp(text, "cloud") == 0) return Mode::Cloud;
    return Mode::Invalid;
}

bool parseTls(const char* text, bool& tls) {
    if (strcmp(text, "on") == 0) {
        tls = true;
        return true;
    }
    if (strcmp(text, "off") == 0) {
        tls = false;
        return true;
    }
    return false;
}

const char* modeName(Mode mode) {
    switch (mode) {
        case Mode::Edge: return "edge";
        case Mode::Fog: return "fog";
        case Mode::Cloud: return "cloud";
        default: return "";
    }
}

const char* actionName(Action action) {
    return action == Action::Open ? "open" : "close";
}

const char* deviceIdOf(Role role) {
    return role == Role::Field ? "n1" : "n2";
}

const char* topicSegment(MessageKind kind) {
    switch (kind) {
        case MessageKind::Sensor: return "sensors";
        case MessageKind::Actuator: return "actuator";
        case MessageKind::Power: return "power";
        default: return "status";
    }
}

bool runsLocalRule(Mode mode) {
    return mode == Mode::Edge;
}

bool acceptsCommands(Mode mode) {
    return mode == Mode::Fog || mode == Mode::Cloud;
}

bool closesPumpOnLinkLoss(Mode mode) {
    return mode == Mode::Fog || mode == Mode::Cloud;
}

bool sendsRawReadings(Mode mode) {
    return mode == Mode::Fog || mode == Mode::Cloud;
}

size_t topicFor(char* out, size_t capacity, MessageKind kind, const char* key) {
    int written = snprintf(out, capacity, "%s/%s/%s", RAW_PREFIX, topicSegment(kind), key);
    return written > 0 && static_cast<size_t>(written) < capacity ? static_cast<size_t>(written) : 0;
}

size_t commandTopicFor(char* out, size_t capacity, const char* deviceId) {
    int written = snprintf(out, capacity, "%s/cmd/%s", RAW_PREFIX, deviceId);
    return written > 0 && static_cast<size_t>(written) < capacity ? static_cast<size_t>(written) : 0;
}

}
