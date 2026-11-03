from __future__ import annotations

import asyncio
import json
import struct
import threading

from paho.mqtt.client import topic_matches_sub


def _encode_length(value: int) -> bytes:
    output = bytearray()
    while True:
        digit, value = value % 128, value // 128
        output.append(digit | 0x80 if value else digit)
        if not value:
            return bytes(output)


def _publish_packet(topic: str, payload: bytes) -> bytes:
    name = topic.encode()
    body = struct.pack("!H", len(name)) + name + payload
    return b"\x30" + _encode_length(len(body)) + body


class MiniBroker:
    def __init__(self) -> None:
        self.subscribers: dict[asyncio.StreamWriter, list[str]] = {}
        self.messages: list[tuple[str, bytes]] = []
        self.port = 0
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._server = None

    def start(self) -> "MiniBroker":
        self._thread.start()
        asyncio.run_coroutine_threadsafe(self._listen(), self._loop).result(10)
        return self

    def stop(self) -> None:
        asyncio.run_coroutine_threadsafe(self._close(), self._loop).result(10)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)

    def payloads(self, topic_filter: str) -> list:
        return [json.loads(payload) for topic, payload in list(self.messages) if topic_matches_sub(topic_filter, topic)]

    async def _listen(self) -> None:
        self._server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def _close(self) -> None:
        self._server.close()
        for writer in list(self.subscribers):
            writer.close()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.subscribers[writer] = []
        try:
            while True:
                header = await reader.readexactly(1)
                length, multiplier = 0, 1
                while True:
                    digit = (await reader.readexactly(1))[0]
                    length += (digit & 0x7F) * multiplier
                    multiplier *= 128
                    if not digit & 0x80:
                        break
                body = await reader.readexactly(length) if length else b""
                packet = header[0] >> 4
                if packet == 1:
                    writer.write(b"\x20\x02\x00\x00")
                elif packet == 3:
                    self._on_publish(header[0], body, writer)
                elif packet == 8:
                    self._on_subscribe(body, writer)
                elif packet == 12:
                    writer.write(b"\xd0\x00")
                elif packet == 14:
                    break
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.subscribers.pop(writer, None)
            writer.close()

    def _on_publish(self, first_byte: int, body: bytes, writer: asyncio.StreamWriter) -> None:
        qos = (first_byte >> 1) & 3
        name_length = struct.unpack("!H", body[:2])[0]
        topic = body[2 : 2 + name_length].decode()
        position = 2 + name_length
        if qos:
            writer.write(b"\x40\x02" + body[position : position + 2])
            position += 2
        payload = body[position:]
        self.messages.append((topic, payload))
        packet = _publish_packet(topic, payload)
        for subscriber, filters in list(self.subscribers.items()):
            if any(topic_matches_sub(f, topic) for f in filters):
                subscriber.write(packet)

    def _on_subscribe(self, body: bytes, writer: asyncio.StreamWriter) -> None:
        packet_id, position, granted = body[:2], 2, bytearray()
        while position < len(body):
            length = struct.unpack("!H", body[position : position + 2])[0]
            self.subscribers[writer].append(body[position + 2 : position + 2 + length].decode())
            granted.append(0)
            position += 3 + length
        writer.write(b"\x90" + _encode_length(2 + len(granted)) + packet_id + bytes(granted))
