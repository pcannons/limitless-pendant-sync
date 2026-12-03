import Foundation

/// Keeps the journal's local server reachable. A server that already answers is used as it is; when nothing is
/// listening, and no launch agent is set up to start it, the app runs `mac/start.sh` itself and stops it on quit.
final class JournalServer {
    enum State: Equatable {
        case starting
        case stuck(String)
        case ready
    }

    private(set) var state = State.starting {
        didSet {
            guard state != oldValue else { return }
            NSLog("Journal server: %@", String(describing: state))
            keepPace(state == .starting)
            onChange?()
        }
    }
    var onChange: (() -> Void)?

    private let status: URL
    private let script: URL?
    private let log: URL?
    private let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 2
        return URLSession(configuration: config)
    }()
    private var timer: Timer?
    private var probing = false
    private var lastAnswer = Date.distantPast
    private var silentSince = Date()
    private var process: Process?
    private var logStart: UInt64 = 0
    private var failures = 0
    private var retryAt = Date.distantPast
    private var pace: NSObjectProtocol?

    init(base: URL, repo: URL?) {
        status = base.appendingPathComponent("api/status")
        script = repo?.appendingPathComponent("mac/start.sh").standardizedFileURL
        log = repo?.appendingPathComponent("mac/logs/server.log")
    }

    func start() {
        keepPace(true)
        timer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in self?.check() }
        check()
    }

    /// A page could not load the journal, so the next check runs now instead of in a few seconds.
    func lost() {
        guard state == .ready else { return }
        silentSince = Date()
        state = .starting
        check()
    }

    func stop() {
        timer?.invalidate()
        guard let run = process, run.isRunning else { return }
        process = nil
        run.terminate()
        let deadline = Date().addingTimeInterval(3)
        while run.isRunning, Date() < deadline { usleep(50_000) }
    }

    /// App Nap may hold back the timers of an app with no window on screen, which would stretch the wait.
    private func keepPace(_ on: Bool) {
        if on, pace == nil {
            pace = ProcessInfo.processInfo.beginActivity(options: .userInitiatedAllowingIdleSystemSleep, reason: "Opening the journal")
        } else if !on, let held = pace {
            ProcessInfo.processInfo.endActivity(held)
            pace = nil
        }
    }

    private func check() {
        guard !probing, state != .ready || Date().timeIntervalSince(lastAnswer) >= 5 else { return }
        probing = true
        session.dataTask(with: status) { [weak self] _, response, error in
            let answered = (response as? HTTPURLResponse)?.statusCode == 200
            // A refused connection is reported as such only once; the tries right after it come back as a lost connection.
            let portTaken = response != nil || (error as? URLError)?.code == .timedOut
            DispatchQueue.main.async {
                guard let self else { return }
                self.probing = false
                if answered {
                    self.lastAnswer = Date()
                    self.failures = 0
                    self.state = .ready
                } else {
                    if self.state == .ready {
                        self.silentSince = Date()
                        self.state = .starting
                    }
                    self.wait(nothingListens: !portTaken)
                }
            }
        }.resume()
    }

    private func wait(nothingListens: Bool) {
        let overdue = Date().timeIntervalSince(silentSince) > 90
        if process != nil {
            if overdue { state = .stuck("The journal is taking unusually long to start. The end of mac/logs/server.log may say why.") }
            return
        }
        guard nothingListens else {
            if overdue { state = .stuck("Something is using this journal’s address on your Mac, and it is not answering as the journal.") }
            return
        }
        guard let script, let log else { return }
        guard FileManager.default.fileExists(atPath: script.path) else {
            state = .stuck("The Pendant folder is no longer where this app was built. Run ./macos/build.sh again from its new place.")
            return
        }
        if startedByLaunchAgent(script) {
            if overdue { state = .stuck("A launch agent on this Mac starts the journal, and it has not answered yet. That agent’s log says why.") }
        } else if Date() >= retryAt {
            launch(script, log: log)
        }
    }

    private func startedByLaunchAgent(_ script: URL) -> Bool {
        let agents = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/LaunchAgents")
        let files = (try? FileManager.default.contentsOfDirectory(at: agents, includingPropertiesForKeys: nil)) ?? []
        return files.contains { file in
            guard let data = try? Data(contentsOf: file),
                  let agent = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
                  agent["Disabled"] as? Bool != true else { return false }
            let command = ([agent["Program"] as? String].compactMap { $0 } + (agent["ProgramArguments"] as? [String] ?? []))
                .joined(separator: " ")
            let inFolder = (agent["WorkingDirectory"] as? String).map { URL(fileURLWithPath: $0).standardizedFileURL.path }
                == script.deletingLastPathComponent().path
            return command.contains(script.path) || (inFolder && command.contains(script.lastPathComponent))
        }
    }

    private func launch(_ script: URL, log: URL) {
        try? FileManager.default.createDirectory(at: log.deletingLastPathComponent(), withIntermediateDirectories: true)
        let descriptor = open(log.path, O_WRONLY | O_APPEND | O_CREAT, 0o600)
        guard descriptor >= 0 else {
            state = .stuck("Pendant cannot write its log in \(log.deletingLastPathComponent().path).")
            return
        }
        let output = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
        logStart = (try? output.seekToEnd()) ?? 0

        let run = Process()
        run.executableURL = URL(fileURLWithPath: "/bin/bash")
        run.arguments = [script.path]
        var environment = ProcessInfo.processInfo.environment
        environment["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + (environment["PATH"] ?? "/usr/bin:/bin")
        run.environment = environment
        run.standardInput = FileHandle.nullDevice
        run.standardOutput = output
        run.standardError = output
        run.terminationHandler = { [weak self] ended in
            DispatchQueue.main.async { self?.ended(ended) }
        }
        do {
            try run.run()
            process = run
        } catch {
            state = .stuck("Pendant could not start the journal: \(error.localizedDescription)")
        }
    }

    private func ended(_ run: Process) {
        guard run === process else { return }
        process = nil
        if state == .ready { return }
        failures += 1
        retryAt = Date().addingTimeInterval(5)
        // The first tries after login often fail only because Tailscale is not up yet.
        if failures >= 3 { state = .stuck(lastWords()) }
    }

    private func lastWords() -> String {
        let unexplained = "The journal stopped while starting. The end of mac/logs/server.log says why."
        guard let log, let file = try? FileHandle(forReadingFrom: log) else { return unexplained }
        defer { try? file.close() }
        try? file.seek(toOffset: logStart)
        let said = String(decoding: (try? file.readToEnd()) ?? Data(), as: UTF8.self)
        guard let last = said.split(whereSeparator: \.isNewline).last.map(String.init),
              last.range(of: #"^\w[\w.]*(Error|Exception)\b"#, options: .regularExpression) == nil else { return unexplained }
        return last
    }
}
