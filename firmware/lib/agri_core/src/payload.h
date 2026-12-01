#pragma once

#include <stddef.h>
#include <stdint.h>

#include "measure.h"
#include "types.h"

namespace agri {

const size_t MSG_ID_CAPACITY = 129;
const size_t PAYLOAD_CAPACITY = 512;
const char DEVICE_REASON[] = "threshold";
const char SOURCE_ESP32[] = "esp32";

struct Command {
    Action action;
    double ts;
    char msgId[MSG_ID_CAPACITY];
};

bool isValidMsgId(const char* text);
bool parseCommand(const char* json, size_t length, Command& command);

size_t formatMsgId(char* out, size_t capacity, const char* deviceId, uint32_t boot, uint64_t epochMs, uint32_t seq, const char* suffix);

size_t encodeSensor(char* out, size_t capacity, const char* deviceId, Mode mode, uint64_t epochMs, const Reading& reading, const char* msgId);
size_t encodeActuator(char* out, size_t capacity, const char* deviceId, Mode mode, uint64_t epochMs, Action action, double decisionMs, const char* msgId);
size_t encodePower(char* out, size_t capacity, const char* deviceId, Mode mode, uint64_t epochMs, bool tls, double currentMa, double voltageV, double powerMw, const char* msgId);
size_t encodeStatus(char* out, size_t capacity, const char* node, uint64_t epochMs, size_t bufferLen, double uptimeS, int wifiRssi);
size_t encodeLinkLost(char* out, size_t capacity, const char* node, uint64_t epochMs);
size_t encodeNodeStatus(char* out, size_t capacity, const char* node, uint64_t epochMs, size_t bufferLen, double uptimeS, int wifiRssi, Mode mode, bool tls, const char* cfg, const char* wifiPs = nullptr);

}
