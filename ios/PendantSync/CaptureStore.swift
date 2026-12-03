import CryptoKit
import Foundation
import PendantKit
import UIKit

/// Keeps captures on the phone until the Mac has them.
///
/// Captures are written to Application Support, excluded from iCloud and Finder backups. A finished capture is sent
/// to the Mac's receiver over Tailscale at once, with an ordinary URLSession, while the app is awake: Bluetooth wakes
/// it for every page, and a background task keeps it awake until the send ends. iOS defers background-session
/// transfers started from the background, so that session is only the fallback
/// for a send that fails or runs out of time. A file is deleted only after the Mac answers 201, which it sends once the
/// file is on disk and its SHA-256 matches; the Mac's ledger makes a capture that arrives both ways harmless.
@MainActor
final class CaptureStore: NSObject, ObservableObject {
    static let sessionID = Bundle.main.bundleIdentifier! + ".upload"
    private static let retryAfter: TimeInterval = 20

    @Published private(set) var waitingOnPhone = 0
    @Published private(set) var delivered = UserDefaults.standard.integer(forKey: "macDelivered")
    @Published private(set) var deliveredBytes = UserDefaults.standard.integer(forKey: "macDeliveredBytes")
    @Published private(set) var lastDeliveredAt = UserDefaults.standard.object(forKey: "macLastDeliveredAt") as? Date
    @Published private(set) var macReachable: Bool?
    @Published private(set) var lastError: String?

    let captureDirectory: URL
    var backgroundEventsDone: (() -> Void)?

    private var session: URLSession!
    private let direct: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 15
        config.timeoutIntervalForResource = 25
        return URLSession(configuration: config)
    }()
    private let statusSession = URLSession(configuration: .ephemeral)
    private var sending: [String: URLSessionTask] = [:]
    private var queued: Set<String> = []
    private var lastAttempt: [String: Date] = [:]
    private var uploadTime: UIBackgroundTaskIdentifier = .invalid
    private var lastStatusSent = Date.distantPast
    private var lastRecordingOff: Bool?

    override init() {
        let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        var directory = support.appendingPathComponent("Captures", isDirectory: true)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        var keepOutOfBackups = URLResourceValues()
        keepOutOfBackups.isExcludedFromBackup = true
        try? directory.setResourceValues(keepOutOfBackups)
        captureDirectory = directory
        _ = CaptureFile.recoverPartials(in: captureDirectory)
        super.init()
        let config = URLSessionConfiguration.background(withIdentifier: Self.sessionID)
        config.sessionSendsLaunchEvents = true
        config.isDiscretionary = false
        config.timeoutIntervalForRequest = 60
        session = URLSession(configuration: config, delegate: self, delegateQueue: .main)
        session.getAllTasks { tasks in
            let names = tasks.compactMap(\.taskDescription)
            Task { @MainActor in
                self.queued.formUnion(names)
                self.deliverPending()
            }
        }
    }

    func note(error: String) { lastError = error }

    /// Sends every capture that isn't on its way already. Runs whenever a capture closes and on every wake-up, so a
    /// capture left in the background session is also tried directly.
    func deliverPending() {
        let files = pendingFiles()
        waitingOnPhone = files.count
        let now = Date()
        for file in files {
            let name = file.lastPathComponent
            guard sending[name] == nil else { continue }
            if let last = lastAttempt[name], now.timeIntervalSince(last) < Self.retryAfter { continue }
            guard let request = request(for: file, via: "direct") else { continue }
            lastAttempt[name] = now
            holdUploadTime()
            let task = direct.uploadTask(with: request, fromFile: file) { [weak self] _, response, error in
                let status = (response as? HTTPURLResponse)?.statusCode
                let failure = error?.localizedDescription
                let cancelled = (error as? URLError)?.code == .cancelled
                Task { @MainActor in self?.sent(name, status: status, failure: failure, cancelled: cancelled) }
            }
            sending[name] = task
            task.resume()
        }
    }

    private func request(for file: URL, via path: String) -> URLRequest? {
        guard let macURL = ReceiverSettings.savedURL, let data = try? Data(contentsOf: file) else { return nil }
        var request = URLRequest(url: macURL.appendingPathComponent("captures/\(file.lastPathComponent)"))
        request.httpMethod = "PUT"
        request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        request.setValue(SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined(), forHTTPHeaderField: "X-Sha256")
        request.setValue(path, forHTTPHeaderField: "X-Upload-Path")
        if let closed = (try? file.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate {
            request.setValue(ISO8601DateFormatter().string(from: closed), forHTTPHeaderField: "X-Closed-At")
        }
        return request
    }

    private func sent(_ name: String, status: Int?, failure: String?, cancelled: Bool) {
        sending[name] = nil
        if failure == nil, status == 201 {
            markDelivered(name)
            if queued.remove(name) != nil {
                session.getAllTasks { tasks in tasks.filter { $0.taskDescription == name }.forEach { $0.cancel() } }
            }
        } else {
            if !cancelled { noteFailure(name, status: status, failure: failure) }
            queueInBackground(name)
        }
        if sending.isEmpty { releaseUploadTime() }
    }

    /// The fallback: iOS sends these when it chooses, even if the app is suspended or killed meanwhile.
    private func queueInBackground(_ name: String) {
        let file = captureDirectory.appendingPathComponent(name)
        guard !queued.contains(name), let request = request(for: file, via: "background") else { return }
        let task = session.uploadTask(with: request, fromFile: file)
        task.taskDescription = name
        queued.insert(name)
        task.resume()
    }

    private func holdUploadTime() {
        guard uploadTime == .invalid else { return }
        uploadTime = UIApplication.shared.beginBackgroundTask(withName: "pendant-upload") { [weak self] in
            MainActor.assumeIsolated { self?.outOfTime() }
        }
    }

    /// iOS is about to suspend the app: hand what is still sending to the background session.
    private func outOfTime() {
        for (name, task) in sending {
            queueInBackground(name)
            task.cancel()
        }
        releaseUploadTime()
    }

    private func releaseUploadTime() {
        guard uploadTime != .invalid else { return }
        UIApplication.shared.endBackgroundTask(uploadTime)
        uploadTime = .invalid
    }

    private func markDelivered(_ name: String) {
        let file = captureDirectory.appendingPathComponent(name)
        lastAttempt[name] = nil
        macReachable = true
        lastError = nil
        guard FileManager.default.fileExists(atPath: file.path) else { return }
        let size = (try? file.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
        try? FileManager.default.removeItem(at: file)
        delivered += 1
        deliveredBytes += size
        lastDeliveredAt = Date()
        let d = UserDefaults.standard
        d.set(delivered, forKey: "macDelivered")
        d.set(deliveredBytes, forKey: "macDeliveredBytes")
        d.set(lastDeliveredAt, forKey: "macLastDeliveredAt")
        NSLog("PSYNC Sent %@ to the Mac", name)
        waitingOnPhone = pendingFiles().count
    }

    private func noteFailure(_ name: String, status: Int?, failure: String?) {
        if let failure {
            macReachable = false
            NSLog("PSYNC Upload of %@ failed: %@", name, failure)
        } else {
            macReachable = true
            lastError = "The Mac refused a capture (HTTP \(status ?? 0)). It stays on this iPhone and will be retried."
            NSLog("PSYNC Upload of %@ got HTTP %d", name, status ?? 0)
        }
    }

    /// Battery and last-page info for the Mac's status page. Best effort.
    func publishStatus(_ status: PendantStatus) {
        guard let macURL = ReceiverSettings.savedURL else { return }
        let now = Date()
        let switchFlipped = status.recording.map { $0 == .off } != lastRecordingOff
        guard now.timeIntervalSince(lastStatusSent) > 30 || !status.connected || switchFlipped else { return }
        lastStatusSent = now
        if let state = status.recording { lastRecordingOff = state == .off }
        let iso = ISO8601DateFormatter()
        var json: [String: Any] = [
            "updated": iso.string(from: now),
            "connected": status.connected,
            "pages_this_connection": status.pagesThisConnection,
            "waiting_on_phone": waitingOnPhone,
        ]
        json["battery"] = status.batteryPercent
        json["firmware"] = status.firmware
        json["pages_on_pendant"] = status.pagesOnPendant
        json["last_page_at"] = status.lastPageAt.map(iso.string)
        json["last_error"] = status.lastError ?? lastError
        json["recording"] = status.recording.map { $0 == .off ? "off" : "on" }
        json["recording_detail"] = status.recording?.rawValue
        json["charging"] = status.charging
        json["battery_ma"] = status.batteryMilliamps
        json["battery_celsius"] = status.batteryCelsius
        json["quiet_before_stop_ms"] = status.quietBeforeStopMs
        json["light_brightness"] = status.lightBrightness
        guard let body = try? JSONSerialization.data(withJSONObject: json, options: [.sortedKeys]) else { return }
        var request = URLRequest(url: macURL.appendingPathComponent("status"))
        request.httpMethod = "PUT"
        request.httpBody = body
        statusSession.dataTask(with: request).resume()
    }

    private func pendingFiles() -> [URL] {
        ((try? FileManager.default.contentsOfDirectory(at: captureDirectory, includingPropertiesForKeys: nil)) ?? [])
            .filter { $0.pathExtension == "bin" }
            .sorted { $0.lastPathComponent < $1.lastPathComponent }
    }

    private func queuedFinished(_ name: String, status: Int?, error: Error?) {
        queued.remove(name)
        if error == nil, status == 201 {
            markDelivered(name)
        } else if (error as? URLError)?.code != .cancelled {
            noteFailure(name, status: status, failure: error?.localizedDescription)
        }
        waitingOnPhone = pendingFiles().count
    }
}

extension CaptureStore: URLSessionTaskDelegate {
    nonisolated func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        let name = task.taskDescription ?? ""
        let status = (task.response as? HTTPURLResponse)?.statusCode
        MainActor.assumeIsolated { queuedFinished(name, status: status, error: error) }
    }

    nonisolated func urlSessionDidFinishEvents(forBackgroundURLSession session: URLSession) {
        MainActor.assumeIsolated {
            backgroundEventsDone?()
            backgroundEventsDone = nil
        }
    }
}
