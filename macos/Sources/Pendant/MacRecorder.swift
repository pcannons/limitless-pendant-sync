import Accelerate
import AppKit
import AVFoundation
import AudioToolbox
import CoreAudio
import Foundation

struct AudioError: Error, CustomStringConvertible {
    let description: String
}

private func check(_ status: OSStatus, _ what: String) throws {
    if status != noErr { throw AudioError(description: "\(what) failed (\(status))") }
}

private func address(_ selector: AudioObjectPropertySelector,
                     _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}

private func scalar<T>(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector, _ initial: T) -> T {
    var addr = address(selector)
    var value = initial
    var size = UInt32(MemoryLayout<T>.size)
    _ = withUnsafeMutablePointer(to: &value) { AudioObjectGetPropertyData(object, &addr, 0, nil, &size, $0) }
    return value
}

private func string(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector) -> String? {
    var addr = address(selector)
    var value: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    guard AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &value) == noErr else { return nil }
    return value?.takeRetainedValue() as String?
}

private func objects(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector,
                     _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> [AudioObjectID] {
    var addr = address(selector, scope)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(object, &addr, 0, nil, &size) == noErr, size > 0 else { return [] }
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(object, &addr, 0, nil, &size, &ids) == noErr else { return [] }
    return ids
}

private func hasInput(_ device: AudioObjectID) -> Bool {
    !objects(device, kAudioDevicePropertyStreams, kAudioObjectPropertyScopeInput).isEmpty
}

private func defaultsList(_ key: String) -> [String] { UserDefaults.standard.stringArray(forKey: key) ?? [] }

/// Apps that use the mic for something other than a call (for example, local dictation tools).
/// Add bundle IDs with `defaults write org.example.limitless-pendant-sync.mac notCalls -array-add <bundle-id>`.
var notCalls: Set<String> { Set(defaultsList("notCalls")) }

/// Apps whose sound is never recorded, such as music players.
/// Add bundle IDs with `defaults write org.example.limitless-pendant-sync.mac notRecorded -array-add <bundle-id>`.
var notRecorded: Set<String> { Set(["com.spotify.client", "com.apple.Music"] + defaultsList("notRecorded")) }

/// The app a process plays or listens for: Chrome's audio runs in com.google.Chrome.helper,
/// Safari's in WebKit's GPU process, FaceTime's in avconferenced.
func appOf(_ bundle: String) -> String {
    if let helper = bundle.range(of: ".helper") { return String(bundle[..<helper.lowerBound]) }
    if bundle.hasPrefix("com.apple.WebKit") { return "com.apple.Safari" }
    if bundle == "com.apple.avconferenced" { return "com.apple.FaceTime" }
    return bundle
}

func appName(_ bundle: String) -> String {
    if let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundle) {
        return FileManager.default.displayName(atPath: url.path).replacingOccurrences(of: ".app", with: "")
    }
    // A system service has no app to take a name from: com.apple.quicklook.QuickLookUIService reads as "Quick Look".
    var name = bundle.split(separator: ".").last.map(String.init) ?? bundle
    if let suffix = ["UIService", "Service", "Helper", "Agent"].first(where: { name.count > $0.count && name.hasSuffix($0) }) {
        name.removeLast(suffix.count)
    }
    return name.replacingOccurrences(of: "([a-z0-9])([A-Z])", with: "$1 $2", options: .regularExpression)
}

struct AudioProcess {
    let id: AudioObjectID
    let pid: pid_t
    let bundle: String
    let app: String
    let output: Bool
    let input: Bool

    /// The input device it records from: with the lid closed the default input is
    /// often the built-in mic, which then only delivers silence.
    var inputDevice: AudioDeviceID? { objects(id, kAudioProcessPropertyDevices).first(where: hasInput) }
}

/// Command-line tools like `say` have no bundle ID; they go by their name.
func processName(_ pid: pid_t) -> String {
    var name = [CChar](repeating: 0, count: 256)
    proc_name(pid, &name, UInt32(name.count))
    let text = String(cString: name)
    return text.isEmpty ? "pid.\(pid)" : text
}

func audioProcesses() -> [AudioProcess] {
    let me = getpid()
    return objects(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyProcessObjectList).compactMap { id in
        let pid = scalar(id, kAudioProcessPropertyPID, pid_t(0))
        guard pid != me else { return nil }
        let bundle = string(id, kAudioProcessPropertyBundleID).flatMap { $0.isEmpty ? nil : $0 } ?? processName(pid)
        return AudioProcess(id: id, pid: pid, bundle: bundle, app: appOf(bundle),
                            output: scalar(id, kAudioProcessPropertyIsRunningOutput, UInt32(0)) != 0,
                            input: scalar(id, kAudioProcessPropertyIsRunningInput, UInt32(0)) != 0)
    }
}

private func peak(_ buffer: AVAudioPCMBuffer) -> Float {
    var top: Float = 0
    for b in UnsafeMutableAudioBufferListPointer(buffer.mutableAudioBufferList) {
        guard let data = b.mData?.assumingMemoryBound(to: Float.self) else { continue }
        var m: Float = 0
        vDSP_maxmgv(data, 1, &m, vDSP_Length(Int(b.mDataByteSize) / MemoryLayout<Float>.size))
        top = max(top, m)
    }
    return top
}

/// One app's sound, or everything the Mac plays when processes is empty, through a Core Audio process tap.
final class AudioTap {
    private var tapID = AudioObjectID(kAudioObjectUnknown)
    private var aggregateID = AudioObjectID(kAudioObjectUnknown)
    private var procID: AudioDeviceIOProcID?
    private let queue = DispatchQueue(label: "pendant.tap", qos: .userInitiated)

    func start(processes: [AudioObjectID], onBuffer: @escaping (AVAudioPCMBuffer) -> Void) throws {
        let description = processes.isEmpty
            ? CATapDescription(stereoGlobalTapButExcludeProcesses: [])
            : CATapDescription(stereoMixdownOfProcesses: processes)
        description.uuid = UUID()
        description.name = "Pendant"
        description.isPrivate = true
        description.muteBehavior = .unmuted
        try check(AudioHardwareCreateProcessTap(description, &tapID), "Creating an audio tap")

        var format = AudioStreamBasicDescription()
        var addr = address(kAudioTapPropertyFormat)
        var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        try check(AudioObjectGetPropertyData(tapID, &addr, 0, nil, &size, &format), "Reading the tap format")
        guard let avFormat = AVAudioFormat(streamDescription: &format) else {
            throw AudioError(description: "The tap's audio format is not supported")
        }
        let output = scalar(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultSystemOutputDevice, AudioObjectID(0))
        guard let outputUID = string(output, kAudioDevicePropertyDeviceUID) else { throw AudioError(description: "No output device") }
        let aggregate: [String: Any] = [
            kAudioAggregateDeviceNameKey: "Pendant",
            kAudioAggregateDeviceUIDKey: UUID().uuidString,
            kAudioAggregateDeviceMainSubDeviceKey: outputUID,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outputUID]],
            kAudioAggregateDeviceTapListKey: [[kAudioSubTapDriftCompensationKey: true,
                                                kAudioSubTapUIDKey: description.uuid.uuidString]],
        ]
        try check(AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &aggregateID), "Creating the tap device")
        try check(AudioDeviceCreateIOProcIDWithBlock(&procID, aggregateID, queue) { _, input, _, _, _ in
            if let buffer = AVAudioPCMBuffer(pcmFormat: avFormat, bufferListNoCopy: input, deallocator: nil) {
                onBuffer(buffer)
            }
        }, "Listening to the tap")
        try check(AudioDeviceStart(aggregateID, procID), "Starting the tap")
    }

    func stop() {
        if aggregateID != kAudioObjectUnknown {
            AudioDeviceStop(aggregateID, procID)
            if let procID { AudioDeviceDestroyIOProcID(aggregateID, procID) }
            AudioHardwareDestroyAggregateDevice(aggregateID)
        }
        if tapID != kAudioObjectUnknown { AudioHardwareDestroyProcessTap(tapID) }
        queue.sync {}
        procID = nil
        aggregateID = AudioObjectID(kAudioObjectUnknown)
        tapID = AudioObjectID(kAudioObjectUnknown)
    }
}

final class MicrophoneRecorder {
    private let engine = AVAudioEngine()

    func start(device: AudioDeviceID?, onBuffer: @escaping (AVAudioPCMBuffer) -> Void) throws {
        let input = engine.inputNode
        if var device, let unit = input.audioUnit {
            try check(AudioUnitSetProperty(unit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0,
                                           &device, UInt32(MemoryLayout<AudioDeviceID>.size)), "Choosing the microphone")
        }
        let format = input.outputFormat(forBus: 0)
        guard format.sampleRate > 0 else { throw AudioError(description: "No microphone") }
        input.installTap(onBus: 0, bufferSize: 4096, format: format) { buffer, _ in onBuffer(buffer) }
        engine.prepare()
        try engine.start()
    }

    func stop() {
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
    }
}

/// One stretch of sound from one app: a track per playing process ("mac-<id>"), and "mic" during a call.
final class Segment {
    let app: String
    let folder: URL
    let started = Date()
    var lastSound = Date()
    var callApps = Set<String>()
    private var files: [String: AVAudioFile] = [:]
    private var first: [String: Double] = [:]

    init(app: String, suffix: String, macDir: URL) {
        self.app = app
        let stamp = DateFormatter()
        stamp.locale = Locale(identifier: "en_US_POSIX")
        stamp.calendar = Calendar(identifier: .gregorian)
        stamp.dateFormat = "yyyyMMdd-HHmmss"
        let name = app.map { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "_" || $0 == "-") ? $0 : "_" }
        folder = macDir.appendingPathComponent("\(stamp.string(from: started))-\(String(name)).\(suffix)")
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    }

    var hasMic: Bool { first["mic"] != nil }

    func write(_ track: String, _ buffer: AVAudioPCMBuffer) {
        if files[track] == nil {
            let f = buffer.format
            let aac: [String: Any] = [AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: f.sampleRate,
                                      AVNumberOfChannelsKey: f.channelCount,
                                      AVEncoderBitRateKey: f.channelCount > 1 ? 128_000 : 64_000]
            guard let file = (try? AVAudioFile(forWriting: folder.appendingPathComponent("\(track).m4a"), settings: aac,
                                               commonFormat: f.commonFormat, interleaved: f.isInterleaved))
                ?? (try? AVAudioFile(forWriting: folder.appendingPathComponent("\(track).caf"), settings: f.settings,
                                     commonFormat: f.commonFormat, interleaved: f.isInterleaved)) else { return }
            files[track] = file
            first[track] = Date().timeIntervalSince1970
        }
        try? files[track]?.write(from: buffer)
    }

    /// Closes the files; returns false when there was too little sound to keep.
    func finish(shortest: TimeInterval) -> Bool {
        files = [:]
        guard hasMic || lastSound.timeIntervalSince(started) >= shortest else {
            try? FileManager.default.removeItem(at: folder)
            return false
        }
        let info: [String: Any] = ["app": app, "name": appName(app), "started": started.timeIntervalSince1970,
                                   "ended": Date().timeIntervalSince1970, "first": first, "call_apps": callApps.sorted()]
        if let data = try? JSONSerialization.data(withJSONObject: info, options: [.prettyPrinted, .sortedKeys]) {
            try? data.write(to: folder.appendingPathComponent("segment.json"))
        }
        return true
    }
}

private struct RecorderSnapshot: Equatable {
    let enabled: Bool
    let recording: [String]
    let callApp: String?
    let error: String?
}

/// Records what the Mac plays (opt-in, off by default), one file per app, from when an app starts
/// making sound until it has been quiet for a while. While another app has the microphone open
/// (a call), the mic is recorded too, into that app's recording.
final class MacRecorder {
    static let enabledKey = "recordMac"
    static let quiet: TimeInterval = 10
    static let longest: TimeInterval = 30 * 60
    static let shortest: TimeInterval = 3
    static let callEnd: TimeInterval = 15
    static let loud: Float = 0.003

    let serverBase: URL
    var onChange: (() -> Void)?
    private(set) var lastError: String?
    var suffix = "recording"
    var transcribes = true

    private let lock = NSLock()
    private var macDir: URL
    private var configResolvedFromServer = false
    private var taps: [AudioObjectID: AudioTap] = [:]
    private var segments: [String: Segment] = [:]
    private var mic: MicrophoneRecorder?
    private var micApp: String?
    private var lastCall = Date.distantPast
    private var timer: Timer?
    private var lastSnapshot: RecorderSnapshot?
    private var lastStatusPush = Date.distantPast
    private var lastConfigTry = Date.distantPast
    private var selfPlaybackUntil = Date.distantPast

    init(serverBase: URL) {
        self.serverBase = serverBase
        self.macDir = Self.defaultMacDir()
    }

    private static func defaultMacDir() -> URL {
        if let repoDir { return repoDir.appendingPathComponent("mac/data/mac") }
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support")
        return appSupport.appendingPathComponent("Pendant/mac")
    }

    /// Opt-in: off by default until the user explicitly turns on Mac audio recording.
    var enabled: Bool {
        get { UserDefaults.standard.object(forKey: Self.enabledKey) as? Bool ?? false }
        set {
            UserDefaults.standard.set(newValue, forKey: Self.enabledKey)
            if !newValue {
                lastError = nil
                stopAll()
            }
            notifyIfChanged(force: true)
        }
    }

    var recording: [String] { lock.withLock { segments.keys.sorted() } }
    var callApp: String? { micApp }

    /// Called by the embedded journal WebView while playing back a recording, so Pendant's own
    /// WebKit GPU audio process is not mistaken for Safari and recorded.
    func setSelfPlayback(_ playing: Bool) {
        lock.withLock {
            selfPlaybackUntil = Date().addingTimeInterval(playing ? 6 : 0.75)
        }
    }

    private var isSelfPlaying: Bool {
        lock.withLock { Date() < selfPlaybackUntil }
    }

    func run() {
        syncConfigFromServer()
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in self?.tick() }
        notifyIfChanged(force: true)
        tick()
    }

    func shutdown() {
        timer?.invalidate()
        timer = nil
        stopAll()
        pushStatus(running: false, wait: true)
    }

    func askForAccess() {
        AVCaptureDevice.requestAccess(for: .audio) { _ in }
        DispatchQueue.global(qos: .userInitiated).async {
            let probe = AudioTap()
            let failure = (try? probe.start(processes: []) { _ in }) == nil
            probe.stop()
            DispatchQueue.main.async { [weak self] in
                self?.lastError = failure ? "Grant Audio Capture access in System Settings" : nil
                self?.notifyIfChanged(force: true)
            }
        }
    }

    /// For checking on this Mac: records the mic and every app for a while, without transcribing.
    func test(seconds: TimeInterval, then: @escaping () -> Void) {
        suffix = "test"
        transcribes = false
        startMic(app: "mic-test", device: nil)
        run()
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds) { [self] in
            stopAll()
            then()
        }
    }

    private func syncConfigFromServer() {
        lastConfigTry = Date()
        let url = serverBase.appendingPathComponent("api/mac/config")
        URLSession.shared.dataTask(with: url) { [weak self] data, _, _ in
            guard let self, let data,
                  let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let dir = json["mac_dir"] as? String, !dir.isEmpty else { return }
            self.lock.withLock {
                self.macDir = URL(fileURLWithPath: dir)
                self.configResolvedFromServer = true
            }
        }.resume()
    }

    private func tick() {
        let now = Date()
        if !configResolvedFromServer && now.timeIntervalSince(lastConfigTry) >= 15 {
            syncConfigFromServer()
        }
        if now.timeIntervalSince(lastStatusPush) >= 30 {
            pushStatus(running: true, wait: false)
        }
        guard enabled else { return }

        let processes = audioProcesses()
        let alive = Set(processes.map(\.id))
        for (id, tap) in taps where !alive.contains(id) {
            tap.stop()
            taps[id] = nil
        }
        let safariRunning = !NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.Safari").isEmpty
        for p in processes where p.output && taps[p.id] == nil && !notRecorded.contains(p.app) {
            if p.bundle.hasPrefix("com.apple.WebKit") && isSelfPlaying && !safariRunning { continue }
            let tap = AudioTap()
            do {
                try tap.start(processes: [p.id]) { [weak self] buffer in
                    self?.heard(app: p.app, track: "mac-\(p.id)", bundle: p.bundle, buffer)
                }
                taps[p.id] = tap
                lastError = nil
            } catch {
                tap.stop()
                lastError = "\(appName(p.app)): \(error)"
            }
        }

        let callers = processes.filter { $0.input && !notCalls.contains($0.bundle) && !notCalls.contains($0.app) }
        if let caller = callers.first {
            lastCall = Date()
            if mic == nil { startMic(app: caller.app, device: caller.inputDevice) }
            lock.withLock { segments[caller.app]?.callApps.formUnion(callers.map(\.app)) }
        } else if mic != nil, micApp != "mic-test", Date().timeIntervalSince(lastCall) > Self.callEnd {
            mic?.stop()
            mic = nil
            micApp = nil
        }

        let done: [Segment] = lock.withLock {
            let closing = segments.values.filter { s in
                let inCall = mic != nil && s.app == micApp
                return (!inCall && now.timeIntervalSince(s.lastSound) > Self.quiet) || now.timeIntervalSince(s.started) > Self.longest
            }
            closing.forEach { segments[$0.app] = nil }
            return closing
        }
        finish(done)
        notifyIfChanged(force: false)
    }

    private func notifyIfChanged(force: Bool) {
        let snap = RecorderSnapshot(enabled: enabled, recording: recording, callApp: callApp, error: lastError)
        guard force || snap != lastSnapshot else { return }
        lastSnapshot = snap
        pushStatus(running: true, wait: false)
        onChange?()
    }

    private func pushStatus(running: Bool, wait: Bool) {
        lastStatusPush = Date()
        let activeApps = running ? recording.filter { $0 != "mic-test" }.map(appName) : []
        var payload: [String: Any] = [
            "running": running,
            "enabled": enabled,
            "recording": activeApps,
            "updated": ISO8601DateFormatter().string(from: Date()),
        ]
        if running, let call = callApp { payload["call_app"] = appName(call) }
        if running, let err = lastError { payload["error"] = err }
        guard let body = try? JSONSerialization.data(withJSONObject: payload) else { return }

        var req = URLRequest(url: serverBase.appendingPathComponent("api/mac/status"))
        req.httpMethod = "PUT"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        req.timeoutInterval = 2

        if wait {
            let sem = DispatchSemaphore(value: 0)
            URLSession.shared.dataTask(with: req) { _, _, _ in sem.signal() }.resume()
            _ = sem.wait(timeout: .now() + 0.4)
        } else {
            URLSession.shared.dataTask(with: req).resume()
        }
    }

    private func startMic(app: String, device: AudioDeviceID?) {
        let recorder = MicrophoneRecorder()
        do {
            try recorder.start(device: device) { [weak self] buffer in self?.heard(app: app, track: "mic", bundle: app, buffer) }
            mic = recorder
            micApp = app
        } catch {
            lastError = "Microphone: \(error)"
        }
    }

    private func heard(app: String, track: String, bundle: String, _ buffer: AVAudioPCMBuffer) {
        let level = peak(buffer)
        lock.withLock {
            if bundle.hasPrefix("com.apple.WebKit"), Date() < selfPlaybackUntil { return }
            var segment = segments[app]
            if segment == nil {
                guard level > Self.loud || track == "mic" else { return }
                segment = Segment(app: app, suffix: suffix, macDir: macDir)
                segments[app] = segment
            }
            segment?.write(track, buffer)
            if level > Self.loud { segment?.lastSound = Date() }
        }
    }

    private func stopAll() {
        mic?.stop()
        mic = nil
        micApp = nil
        taps.values.forEach { $0.stop() }
        taps = [:]
        let all: [Segment] = lock.withLock {
            let all = Array(segments.values)
            segments = [:]
            return all
        }
        finish(all)
    }

    private func finish(_ done: [Segment]) {
        var kept = false
        for segment in done where segment.finish(shortest: Self.shortest) {
            kept = true
            if suffix == "recording" {
                try? FileManager.default.moveItem(at: segment.folder, to: segment.folder.deletingPathExtension())
            }
        }
        if kept && transcribes { triggerTranscribe() }
    }

    private func triggerTranscribe() {
        var req = URLRequest(url: serverBase.appendingPathComponent("api/mac/transcribe"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = Data("{}".utf8)
        URLSession.shared.dataTask(with: req).resume()
    }
}
