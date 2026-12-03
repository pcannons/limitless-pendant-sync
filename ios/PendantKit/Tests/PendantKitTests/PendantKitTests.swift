import Foundation
import SwiftProtobuf
import Testing
@testable import PendantKit

private func hex(_ data: Data) -> String { data.map { String(format: "%02x", $0) }.joined() }

private func tempDir() -> URL {
    let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

/// Pendant-side encoding: what the device would put on the notify characteristic.
private func notifications(for payload: Data, index: UInt32, size: Int = 180) throws -> [Data] {
    var chunks = stride(from: 0, to: payload.count, by: size).map {
        payload.subdata(in: $0..<min($0 + size, payload.count))
    }
    if chunks.isEmpty { chunks = [Data()] }
    return try chunks.enumerated().map { seq, chunk in
        var f = Limitless_Common_BLEMessageFromPendantToNative()
        f.index = index
        f.bleFragmentSeq = UInt32(seq)
        f.numFragments = UInt32(chunks.count)
        f.payload = chunk
        return try f.serializedData()
    }
}

private func storagePage(index: Int32, bytes: Int = 400) throws -> Data {
    var msg = Limitless_Server_PendantAllMsg()
    msg.storageBuffer.ingestType = .batch
    msg.storageBuffer.index = index
    msg.storageBuffer.flashPage = Data((0..<bytes).map { UInt8(($0 + Int(index)) % 251) })
    return try msg.serializedData()
}

/// Splits a BatchIngestRequest .bin back into its PendantAllMsg records.
private func messages(inBin data: Data) throws -> [Data] {
    var out: [Data] = []
    var pos = data.startIndex
    func varint() -> Int {
        var result = 0, shift = 0
        while true {
            let b = data[pos]; pos += 1
            result |= Int(b & 0x7F) << shift
            if b & 0x80 == 0 { return result }
            shift += 7
        }
    }
    while pos < data.endIndex {
        let tag = varint()
        let len = varint()
        if tag >> 3 == 1 { out.append(data.subdata(in: pos..<pos + len)) }
        pos += len
    }
    return out
}

@Suite struct CommandBytes {
    @Test func matchPendantCLI() throws {
        var c = CommandBuilder()
        #expect(hex(try c.setCurrentTime(Date(timeIntervalSince1970: 1_762_898_400))) == "32070880a6bba7a733f2010408011001")
        #expect(hex(try c.getDeviceInfo()) == "7200f201020802")
        #expect(hex(try c.downloadFlashPages(enabled: true)) == "42020801f2010408031001")
        #expect(hex(try c.deleteFlashPages(throughIndex: 1234)) == "3a0308d209f2010408041001")
    }

    @Test func fragmentWrapperMatchesPendantCLI() throws {
        var codec = FragmentCodec()
        for _ in 0..<6 { _ = codec.fragments(for: Data(), payloadSize: 10) }
        #expect(codec.fragments(for: Data("abc".utf8), payloadSize: 470).map(hex) == ["0807100018012203616263"])
    }
}

@Suite struct Reassembly {
    @Test func reassemblesOutOfOrderFragments() throws {
        let payload = try storagePage(index: 9, bytes: 1000)
        var parts = try notifications(for: payload, index: 3)
        parts.swapAt(0, parts.count - 1)
        var codec = FragmentCodec()
        var result: Data?
        for p in parts { if let full = try codec.receive(p) { result = full } }
        #expect(result == payload)
    }

    @Test func splitsLongCommands() throws {
        var codec = FragmentCodec()
        let big = Data(repeating: 7, count: 1000)
        let frags = codec.fragments(for: big, payloadSize: 300)
        #expect(frags.count == 4)
        let joined = try frags.map { try Limitless_Common_BLEMessageFromNativeToPendant(serializedBytes: $0).payload }
            .reduce(Data(), +)
        #expect(joined == big)
    }
}

@Suite struct Controls {
    private func sentCommands(_ engine: SyncEngine) -> () -> [Limitless_Server_ServerCommandMsg.OneOf_Content] {
        var sent: [Limitless_Server_ServerCommandMsg.OneOf_Content] = []
        engine.write = { frag in
            let wire = try! Limitless_Common_BLEMessageFromNativeToPendant(serializedBytes: frag)
            if let c = try! Limitless_Server_ServerCommandMsg(serializedBytes: wire.payload).content { sent.append(c) }
        }
        return { sent }
    }

    @Test func readsRecordingStateBatteryAndSettings() throws {
        let engine = SyncEngine(captureDirectory: tempDir())
        engine.didConnect(identifier: "TEST", maxWriteLength: 512)
        var msg = Limitless_Server_PendantAllMsg()
        msg.deviceInfo.batteryPercent = 64
        msg.deviceInfo.deviceStatus.recordingStatus.recordingState = .listening
        msg.deviceInfo.deviceStatus.vadThreshold.vadThresholdMs = 4000
        msg.deviceInfo.deviceStatus.ledBrightness = 80
        msg.deviceInfo.deviceStatus.batteryStatus.soc = 65
        msg.deviceInfo.deviceStatus.batteryStatus.state = .charging
        msg.deviceInfo.deviceStatus.batteryStatus.current = 210
        msg.deviceInfo.deviceStatus.batteryStatus.temperature = 29
        for n in try notifications(for: try msg.serializedData(), index: 1) { engine.didReceive(notification: n) }
        #expect(engine.status.recording == .listening)
        #expect(engine.status.batteryPercent == 65)
        #expect(engine.status.charging == true)
        #expect(engine.status.batteryCelsius == 29)
        #expect(engine.status.quietBeforeStopMs == 4000)
        #expect(engine.status.lightBrightness == 80)

        var off = Limitless_Server_PendantAllMsg()
        off.deviceStatus.recordingStatus.recordingState = .notRecording
        for n in try notifications(for: try off.serializedData(), index: 2) { engine.didReceive(notification: n) }
        #expect(engine.status.recording == .off)
    }

    @Test func switchesRecordingAndReadsItBack() throws {
        let engine = SyncEngine(captureDirectory: tempDir())
        engine.didConnect(identifier: "TEST", maxWriteLength: 512)
        let sent = sentCommands(engine)
        engine.setRecording(false)
        engine.setRecording(true)
        engine.setQuietBeforeStop(milliseconds: 8000)
        let kinds = sent().map { "\($0)".prefix { $0 != "(" } }
        #expect(kinds == ["stopRecording", "getDeviceInfo", "getDeviceStatus", "startRecording", "getDeviceInfo", "getDeviceStatus",
                          "setVadThreshold", "getDeviceInfo", "getDeviceStatus"])
    }

    @Test func sendsNothingWhileAway() throws {
        let engine = SyncEngine(captureDirectory: tempDir())
        let sent = sentCommands(engine)
        engine.setRecording(false)
        #expect(sent().isEmpty)
    }
}

@Suite struct Engine {
    @Test func capturesBeforeAckingAndClosesWhenIdle() throws {
        let dir = tempDir()
        let engine = SyncEngine(captureDirectory: dir, closeCaptureAfterIdle: 60)
        var deletes: [UInt32] = []
        var finished: [URL] = []
        engine.write = { frag in
            let wire = try! Limitless_Common_BLEMessageFromNativeToPendant(serializedBytes: frag)
            let cmd = try! Limitless_Server_ServerCommandMsg(serializedBytes: wire.payload)
            if case .deleteFlashPage(let d) = cmd.content {
                let partial = try! FileManager.default.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil)
                let onDisk = try! messages(inBin: Data(contentsOf: partial[0]))
                #expect(onDisk.count == deletes.count + 1, "page must be on disk before its delete is sent")
                deletes.append(d.olderThanOrEqualToIndex)
            }
        }
        engine.captureFinished = { finished.append($0) }

        let t0 = Date(timeIntervalSince1970: 1_762_898_400)
        engine.didConnect(identifier: "TEST-PENDANT", maxWriteLength: 512, now: t0)
        var pages: [Data] = []
        for i in 0..<5 {
            let page = try storagePage(index: Int32(100 + i))
            pages.append(page)
            for n in try notifications(for: page, index: UInt32(i + 1)) {
                engine.didReceive(notification: n, now: t0.addingTimeInterval(Double(i)))
            }
        }
        #expect(deletes == [100, 101, 102, 103, 104])
        #expect(engine.status.pagesThisConnection == 5)

        engine.tick(now: t0.addingTimeInterval(30))
        #expect(finished.isEmpty)
        engine.tick(now: t0.addingTimeInterval(70))
        #expect(finished.count == 1)
        #expect(finished[0].pathExtension == "bin")
        #expect(try messages(inBin: Data(contentsOf: finished[0])) == pages)
    }

    @Test func rotatesLongCaptures() throws {
        let engine = SyncEngine(captureDirectory: tempDir(), closeCaptureAfterIdle: 20, maxCaptureAge: 600)
        var finished: [URL] = []
        engine.captureFinished = { finished.append($0) }
        let t0 = Date(timeIntervalSince1970: 1_762_898_400)
        engine.didConnect(identifier: "X", maxWriteLength: 512, now: t0)
        for i in 0..<70 {
            let now = t0.addingTimeInterval(Double(i) * 10)
            engine.tick(now: now)
            for n in try notifications(for: try storagePage(index: Int32(i)), index: UInt32(i + 1)) {
                engine.didReceive(notification: n, now: now)
            }
        }
        #expect(finished.count == 1)
        #expect(try messages(inBin: Data(contentsOf: finished[0])).count == 60)
    }

    @Test func emptyConnectionWritesNoFile() throws {
        let dir = tempDir()
        let engine = SyncEngine(captureDirectory: dir)
        var finished: [URL] = []
        engine.captureFinished = { finished.append($0) }
        engine.didConnect(identifier: "X", maxWriteLength: 512)
        engine.didDisconnect()
        #expect(finished.isEmpty)
        #expect(try FileManager.default.contentsOfDirectory(atPath: dir.path).isEmpty)
    }

    @Test func restartsDownloadAfterQuietPeriod() throws {
        let engine = SyncEngine(captureDirectory: tempDir(), restartDownloadAfterIdle: 300)
        var downloads = 0
        engine.write = { frag in
            let wire = try! Limitless_Common_BLEMessageFromNativeToPendant(serializedBytes: frag)
            let cmd = try! Limitless_Server_ServerCommandMsg(serializedBytes: wire.payload)
            if case .downloadFlashPages = cmd.content { downloads += 1 }
        }
        let t0 = Date()
        engine.didConnect(identifier: "X", maxWriteLength: 512, now: t0)
        engine.tick(now: t0.addingTimeInterval(100))
        #expect(downloads == 1)
        engine.tick(now: t0.addingTimeInterval(301))
        #expect(downloads == 2)
    }

    @Test func recoversPartialCaptureAfterCrash() throws {
        let dir = tempDir()
        let file = try CaptureFile(directory: dir)
        try file.append(message: try storagePage(index: 1))
        let recovered = CaptureFile.recoverPartials(in: dir)
        #expect(recovered.count == 1)
        #expect(try messages(inBin: Data(contentsOf: recovered[0])).count == 1)
    }

    /// Replays a real capture made by pendant-cli on the Mac through the engine.
    /// Set PENDANT_FIXTURE_BIN to a cap.bin; PENDANT_REPLAY_OUT to keep the result.
    @Test func replaysRealCapture() throws {
        guard let path = ProcessInfo.processInfo.environment["PENDANT_FIXTURE_BIN"] else { return }
        let original = try messages(inBin: Data(contentsOf: URL(fileURLWithPath: path)))
        let dir = tempDir()
        let engine = SyncEngine(captureDirectory: dir)
        var finished: URL?
        engine.captureFinished = { finished = $0 }
        engine.didConnect(identifier: "REPLAY", maxWriteLength: 512)
        for (i, msg) in original.enumerated() {
            for n in try notifications(for: msg, index: UInt32(i + 1)) { engine.didReceive(notification: n) }
        }
        engine.didDisconnect()
        let out = try #require(finished)
        let replayed = try messages(inBin: Data(contentsOf: out))
        let isPage: (Data) -> Bool = {
            guard let m = try? Limitless_Server_PendantAllMsg(serializedBytes: $0) else { return false }
            if case .storageBuffer = m.content { return true }
            return false
        }
        let stored = original.filter(isPage)
        #expect(stored.count > 0)
        #expect(replayed.filter(isPage) == stored)
        if let keep = ProcessInfo.processInfo.environment["PENDANT_REPLAY_OUT"] {
            try? FileManager.default.removeItem(atPath: keep)
            try FileManager.default.copyItem(at: out, to: URL(fileURLWithPath: keep))
        }
    }
}
