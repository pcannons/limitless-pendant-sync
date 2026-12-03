import Foundation
import SwiftProtobuf

public enum RecordingState: String, Equatable, Sendable {
    case off, listening, recording
}

public struct PendantStatus: Equatable, Sendable {
    public var connected = false
    public var recording: RecordingState?
    public var batteryPercent: Int?
    public var charging: Bool?
    public var batteryMilliamps: Int?
    public var batteryCelsius: Int?
    public var quietBeforeStopMs: Int?
    public var lightBrightness: Int?
    public var firmware: String?
    public var pagesOnPendant: Int?
    public var pagesThisConnection = 0
    public var bytesInOpenCapture = 0
    public var lastPageAt: Date?
    public var lastCaptureFinishedAt: Date?
    public var lastError: String?

    public init() {}
}

/// The Pendant sync protocol with no Bluetooth in it: feed it connection
/// events and notifications, and it tells you what to write and which
/// capture files are finished. Mirrors pendant-cli's `sync`, but keeps
/// batch download on for as long as the link is up.
public final class SyncEngine {
    public var write: (Data) -> Void = { _ in }
    public var captureFinished: (URL) -> Void = { _ in }
    public var statusChanged: (PendantStatus) -> Void = { _ in }

    public private(set) var status = PendantStatus() {
        didSet { if status != oldValue { statusChanged(status) } }
    }

    public let captureDirectory: URL
    public let closeCaptureAfterIdle: TimeInterval
    public let restartDownloadAfterIdle: TimeInterval
    public let maxCaptureAge: TimeInterval
    public let refreshStatusEvery: TimeInterval

    private var fragments = FragmentCodec()
    private var commands = CommandBuilder()
    private var capture: CaptureFile?
    private var identifier = ""
    private var payloadSize = FragmentCodec.defaultPayloadSize
    private var lastDownloadRequestAt: Date?
    private var lastStatusRequestAt: Date?

    public init(
        captureDirectory: URL,
        closeCaptureAfterIdle: TimeInterval = 60,
        restartDownloadAfterIdle: TimeInterval = 300,
        maxCaptureAge: TimeInterval = 600,
        refreshStatusEvery: TimeInterval = 300
    ) {
        self.captureDirectory = captureDirectory
        self.closeCaptureAfterIdle = closeCaptureAfterIdle
        self.restartDownloadAfterIdle = restartDownloadAfterIdle
        self.maxCaptureAge = maxCaptureAge
        self.refreshStatusEvery = refreshStatusEvery
    }

    public func didConnect(identifier: String, maxWriteLength: Int, now: Date = Date()) {
        self.identifier = identifier
        payloadSize = max(150, maxWriteLength - 27)
        fragments = FragmentCodec()
        status.connected = true
        status.pagesThisConnection = 0
        status.lastError = nil
        send { try $0.setCurrentTime(now) }
        refreshStatus(now: now)
        requestDownload(now: now)
    }

    public func didDisconnect(now: Date = Date()) {
        status.connected = false
        closeCapture(now: now)
    }

    public func didReceive(notification: Data, now: Date = Date()) {
        do {
            guard let payload = try fragments.receive(notification) else { return }
            try handle(message: payload, now: now)
        } catch {
            status.lastError = "\(error)"
        }
    }

    /// Call periodically and on every wake-up.
    public func tick(now: Date = Date()) {
        if let capture,
           now.timeIntervalSince(capture.lastAppendAt) >= closeCaptureAfterIdle
            || now.timeIntervalSince(capture.createdAt) >= maxCaptureAge {
            closeCapture(now: now)
        }
        guard status.connected else { return }
        if now.timeIntervalSince(lastStatusRequestAt ?? .distantPast) >= refreshStatusEvery {
            refreshStatus(now: now)
        }
        let lastActivity = [status.lastPageAt, lastDownloadRequestAt].compactMap { $0 }.max() ?? .distantPast
        if now.timeIntervalSince(lastActivity) >= restartDownloadAfterIdle {
            requestDownload(now: now)
        }
    }

    /// Turns the Pendant's microphone on or off, as its button does, then reads the state back.
    public func setRecording(_ on: Bool, now: Date = Date()) {
        guard status.connected else { return }
        send { on ? try $0.startRecording() : try $0.stopRecording() }
        refreshStatus(now: now)
    }

    public func setQuietBeforeStop(milliseconds: Int, now: Date = Date()) {
        guard status.connected, milliseconds > 0 else { return }
        send { try $0.setVADThreshold(milliseconds: UInt32(milliseconds)) }
        refreshStatus(now: now)
    }

    public func setLightBrightness(_ brightness: Int, now: Date = Date()) {
        guard status.connected, brightness >= 0 else { return }
        send { try $0.setLEDBrightness(UInt32(brightness)) }
        refreshStatus(now: now)
    }

    public func closeCapture(now: Date = Date()) {
        guard let capture else { return }
        self.capture = nil
        status.bytesInOpenCapture = 0
        do {
            if let url = try capture.finish(bleIdentifier: identifier) {
                status.lastCaptureFinishedAt = now
                captureFinished(url)
            }
        } catch {
            status.lastError = "Could not close capture: \(error)"
        }
    }

    private func handle(message payload: Data, now: Date) throws {
        let msg = try Limitless_Server_PendantAllMsg(serializedBytes: payload)
        switch msg.content {
        case .deviceInfo(let info):
            status.batteryPercent = Int(info.batteryPercent)
            status.firmware = info.firmwareVer
            if info.newestFlashPage >= info.oldestFlashPage, info.newestFlashPage > 0 {
                status.pagesOnPendant = Int(info.newestFlashPage - info.oldestFlashPage + 1)
            } else {
                status.pagesOnPendant = 0
            }
            if info.hasDeviceStatus { apply(info.deviceStatus) }
        case .deviceStatus(let device):
            apply(device)
            try capture?.append(message: payload, now: now)
        case .batteryStatus(let battery):
            apply(battery)
            try capture?.append(message: payload, now: now)
        case .storageBuffer(let page):
            let file = try capture ?? CaptureFile(directory: captureDirectory, now: now)
            capture = file
            try file.append(message: payload, now: now)
            status.bytesInOpenCapture = file.byteCount
            status.pagesThisConnection += 1
            status.lastPageAt = now
            if let left = status.pagesOnPendant, left > 0 { status.pagesOnPendant = left - 1 }
            send { try $0.deleteFlashPages(throughIndex: page.index) }
        case .setCurrentTimeResponse:
            break
        default:
            try capture?.append(message: payload, now: now)
        }
    }

    private func apply(_ device: Limitless_Server_DeviceStatus) {
        if device.hasRecordingStatus {
            switch device.recordingStatus.recordingState {
            case .notRecording: status.recording = .off
            case .recording: status.recording = .recording
            case .listening: status.recording = .listening
            case .UNRECOGNIZED: break
            }
        }
        if device.hasBatteryStatus { apply(device.batteryStatus) }
        if device.hasVadThreshold, device.vadThreshold.vadThresholdMs > 0 {
            status.quietBeforeStopMs = Int(device.vadThreshold.vadThresholdMs)
        }
        if device.hasAllFields_p || device.ledBrightness > 0 {
            status.lightBrightness = Int(device.ledBrightness)
        }
    }

    private func apply(_ battery: Limitless_Shared_BatteryStatus) {
        if battery.soc > 0 { status.batteryPercent = Int(battery.soc) }
        status.charging = battery.state != .discharging
        status.batteryMilliamps = Int(battery.current)
        status.batteryCelsius = Int(battery.temperature)
    }

    private func refreshStatus(now: Date) {
        lastStatusRequestAt = now
        send { try $0.getDeviceInfo() }
        send { try $0.getDeviceStatus() }
    }

    private func requestDownload(now: Date) {
        lastDownloadRequestAt = now
        send { try $0.downloadFlashPages(enabled: true) }
    }

    private func send(_ build: (inout CommandBuilder) throws -> Data) {
        do {
            let command = try build(&commands)
            for fragment in fragments.fragments(for: command, payloadSize: payloadSize) {
                write(fragment)
            }
        } catch {
            status.lastError = "Could not send command: \(error)"
        }
    }
}
