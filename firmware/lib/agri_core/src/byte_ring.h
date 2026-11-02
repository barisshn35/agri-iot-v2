#pragma once

#include <stddef.h>
#include <stdint.h>

#include "types.h"

namespace agri {

class ByteRing {
public:
    ByteRing(uint8_t* storage, size_t capacity);
    bool push(MessageKind kind, const char* payload, size_t length);
    size_t peek(MessageKind& kind, char* out, size_t capacity) const;
    void pop();
    size_t count() const { return count_; }
    size_t usedBytes() const { return used_; }
    uint32_t dropped() const { return dropped_; }
    bool empty() const { return count_ == 0; }

private:
    uint8_t at(size_t offset) const;
    void put(size_t offset, uint8_t value);
    size_t headLength() const;

    uint8_t* storage_;
    size_t capacity_;
    size_t head_;
    size_t used_;
    size_t count_;
    uint32_t dropped_;
};

}
