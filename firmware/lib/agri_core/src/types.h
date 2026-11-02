#pragma once

#include <stddef.h>
#include <stdint.h>

namespace agri {

enum class Role { Field, Climate, Invalid };
enum class Mode { Edge, Fog, Cloud, Invalid };
enum class Action { Open, Close };
enum class MessageKind : uint8_t { Sensor, Actuator, Power, Status };

Role parseRole(const char* text);
Mode parseMode(const char* text);
bool parseTls(const char* text, bool& tls);

const char* modeName(Mode mode);
const char* actionName(Action action);
const char* deviceIdOf(Role role);
const char* topicSegment(MessageKind kind);

bool runsLocalRule(Mode mode);
bool acceptsCommands(Mode mode);
bool closesPumpOnLinkLoss(Mode mode);
bool sendsRawReadings(Mode mode);

size_t topicFor(char* out, size_t capacity, MessageKind kind, const char* key);
size_t commandTopicFor(char* out, size_t capacity, const char* deviceId);

}
