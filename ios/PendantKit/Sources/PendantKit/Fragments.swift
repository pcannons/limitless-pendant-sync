import Foundation
import SwiftProtobuf

/// Splits outgoing commands into BLE-sized fragments and reassembles incoming ones.
/// Wire shape is `BLEMessageFromNativeToPendant` / `BLEMessageFromPendantToNative`
/// (common.proto), the same as pendant-cli's `ble.py`.
public struct FragmentCodec: Sendable {
    public static let defaultPayloadSize = 470

    private var nextIndex: UInt32 = 1
    private var partial: [UInt32: (expected: UInt32, parts: [UInt32: Data])] = [:]

    public init() {}

    public mutating func fragments(for command: Data, payloadSize: Int) -> [Data] {
        let size = max(1, payloadSize)
        let index = nextIndex
        nextIndex &+= 1
        var chunks = stride(from: 0, to: command.count, by: size).map {
            command.subdata(in: $0..<min($0 + size, command.count))
        }
        if chunks.isEmpty { chunks = [Data()] }
        return chunks.enumerated().map { seq, chunk in
            Self.encodeOutgoing(index: index, seq: UInt32(seq), count: UInt32(chunks.count), payload: chunk)
        }
    }

    /// `BLEMessageFromNativeToPendant`, written by hand so a zero `ble_fragment_seq`
    /// is still on the wire, byte for byte what pendant-cli sends to the device.
    static func encodeOutgoing(index: UInt32, seq: UInt32, count: UInt32, payload: Data) -> Data {
        var out = Data([0x08]) + Varint.encode(UInt64(index))
        out += Data([0x10]) + Varint.encode(UInt64(seq))
        out += Data([0x18]) + Varint.encode(UInt64(count))
        out += Data([0x22]) + Varint.encode(UInt64(payload.count)) + payload
        return out
    }

    /// Feeds one GATT notification. Returns the full `PendantAllMsg` bytes once
    /// every fragment of a message has arrived.
    public mutating func receive(_ notification: Data) throws -> Data? {
        let frag = try Limitless_Common_BLEMessageFromPendantToNative(serializedBytes: notification)
        var entry = partial[frag.index] ?? (expected: 0, parts: [:])
        if entry.expected == 0 { entry.expected = frag.numFragments }
        entry.parts[frag.bleFragmentSeq] = frag.payload
        guard entry.expected > 0, entry.parts.count >= Int(entry.expected) else {
            partial[frag.index] = entry
            return nil
        }
        partial[frag.index] = nil
        var full = Data()
        for seq in 0..<entry.expected {
            guard let part = entry.parts[seq] else { return nil }
            full.append(part)
        }
        return full
    }
}
