#include "byte_ring.h"

namespace agri {

namespace {
const size_t HEADER = 3;
}

ByteRing::ByteRing(uint8_t* storage, size_t capacity)
    : storage_(storage), capacity_(capacity), head_(0), used_(0), count_(0), dropped_(0) {}

uint8_t ByteRing::at(size_t offset) const {
    return storage_[(head_ + offset) % capacity_];
}

void ByteRing::put(size_t offset, uint8_t value) {
    storage_[(head_ + offset) % capacity_] = value;
}

size_t ByteRing::headLength() const {
    return (static_cast<size_t>(at(0)) << 8) | at(1);
}

bool ByteRing::push(MessageKind kind, const char* payload, size_t length) {
    size_t needed = length + HEADER;
    if (length == 0 || length > 0xFFFF || needed > capacity_) {
        ++dropped_;
        return false;
    }
    while (capacity_ - used_ < needed) {
        pop();
        ++dropped_;
    }
    size_t tail = used_;
    put(tail, static_cast<uint8_t>(length >> 8));
    put(tail + 1, static_cast<uint8_t>(length & 0xFF));
    put(tail + 2, static_cast<uint8_t>(kind));
    for (size_t i = 0; i < length; ++i) put(tail + HEADER + i, static_cast<uint8_t>(payload[i]));
    used_ += needed;
    ++count_;
    return true;
}

size_t ByteRing::peek(MessageKind& kind, char* out, size_t capacity) const {
    if (count_ == 0) return 0;
    size_t length = headLength();
    if (length + 1 > capacity) return 0;
    kind = static_cast<MessageKind>(at(2));
    for (size_t i = 0; i < length; ++i) out[i] = static_cast<char>(at(HEADER + i));
    out[length] = '\0';
    return length;
}

void ByteRing::pop() {
    if (count_ == 0) return;
    size_t needed = headLength() + HEADER;
    head_ = (head_ + needed) % capacity_;
    used_ -= needed;
    --count_;
}

}
