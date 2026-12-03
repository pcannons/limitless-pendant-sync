import Foundation
import SwiftProtobuf

/// Builds the `ServerCommandMsg`s the app sends: the sync, the recording switch and the Pendant's settings.
public struct CommandBuilder: Sendable {
    private var nextRequestID: Int64 = 1

    public init() {}

    public mutating func getDeviceInfo() throws -> Data {
        try build(oneway: false) { $0.getDeviceInfo = .init() }
    }

    public mutating func getDeviceStatus() throws -> Data {
        try build(oneway: false) { $0.getDeviceStatus = .init() }
    }

    public mutating func setCurrentTime(_ date: Date = Date()) throws -> Data {
        try build { $0.setCurrentTime.unixTimestampMs = UInt64(date.timeIntervalSince1970 * 1000) }
    }

    public mutating func downloadFlashPages(enabled: Bool) throws -> Data {
        try build {
            $0.downloadFlashPages.batchModeEnabled = enabled
            $0.downloadFlashPages.realTimeModeEnabled = false
        }
    }

    public mutating func deleteFlashPages(throughIndex index: Int32) throws -> Data {
        try build { $0.deleteFlashPage.olderThanOrEqualToIndex = UInt32(bitPattern: index) }
    }

    public mutating func startRecording() throws -> Data {
        try build { $0.startRecording = .init() }
    }

    public mutating func stopRecording() throws -> Data {
        try build { $0.stopRecording = .init() }
    }

    public mutating func setVADThreshold(milliseconds: UInt32) throws -> Data {
        try build { $0.setVadThreshold.vadThresholdMs = milliseconds }
    }

    public mutating func setLEDBrightness(_ brightness: UInt32) throws -> Data {
        try build { $0.setLedBrightness.brightness = brightness }
    }

    private mutating func build(
        oneway: Bool = true,
        _ fill: (inout Limitless_Server_ServerCommandMsg) -> Void
    ) throws -> Data {
        var msg = Limitless_Server_ServerCommandMsg()
        msg.requestData.requestID = nextRequestID
        msg.requestData.doNotAck = oneway
        nextRequestID += 1
        fill(&msg)
        return try msg.serializedData()
    }
}
