import AVFoundation
import Foundation
import MediaPlayer
import UIKit

struct JournalDay: Decodable, Hashable {
    let day: String
    let count: Int
    let seconds: Int
}

struct JournalLine: Decodable, Hashable {
    let name: String
    let text: String
    let start: Double
    let end: Double
    var sure: Bool = false
    var checked: Bool = false
    var i: Int = 0

    private enum CodingKeys: String, CodingKey { case name, text, start, end, sure, checked, i }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = try c.decode(String.self, forKey: .name)
        text = try c.decode(String.self, forKey: .text)
        start = try c.decode(Double.self, forKey: .start)
        end = try c.decode(Double.self, forKey: .end)
        sure = try c.decodeIfPresent(Bool.self, forKey: .sure) ?? false
        checked = try c.decodeIfPresent(Bool.self, forKey: .checked) ?? false
        i = try c.decodeIfPresent(Int.self, forKey: .i) ?? 0
    }
}

/// One word as heard: the line's own token (punctuation kept) and when it was said, in seconds into the recording.
struct SpokenWord: Decodable, Hashable {
    let text: String
    let start: Double
    let end: Double

    init(from decoder: Decoder) throws {
        var c = try decoder.unkeyedContainer()
        text = try c.decode(String.self)
        start = try c.decode(Double.self)
        end = try c.decode(Double.self)
    }
}

/// The Mac's word times for one line; used only while the line still reads `text`.
struct WordLine: Decodable {
    let i: Int
    let text: String
    let words: [SpokenWord]
}

struct JournalEntry: Decodable, Hashable, Identifiable {
    let time: String
    let seconds: Int
    let text: String
    let audio: String
    var day: String?
    var lines: [JournalLine]?

    var id: String { audio }
    var minutes: Int {
        let parts = time.split(separator: ":").compactMap { Int($0) }
        return parts.count == 2 ? parts[0] * 60 + parts[1] : 0
    }
}

struct Turn: Hashable {
    let name: String
    var lines: [JournalLine]
    var start: Double { lines.first?.start ?? 0 }
}

struct Cast: Decodable {
    var cast: [String] = []
    var me: String?
}

/// Reads the journal from the Mac's receiver, which passes the Mac page's read-only APIs through Tailscale.
@MainActor
final class JournalStore: ObservableObject {
    enum Load: Equatable { case idle, loading, failed(String) }

    @Published var days: [JournalDay] = []
    @Published var day: String?
    @Published var entries: [JournalEntry] = []
    @Published var cast = Cast()
    @Published var load = Load.idle
    @Published var results: [JournalEntry]?
    @Published var searching = false
    @Published var events = DayEvents()

    private let base: URL

    init(receiver: URL) {
        base = receiver.appendingPathComponent("journal")
    }
    private let session = URLSession(configuration: .ephemeral)

    func refresh() async {
        load = .loading
        do {
            async let fetchedDays: [JournalDay] = get("days")
            async let fetchedCast: Cast = get("voices")
            days = try await fetchedDays
            cast = (try? await fetchedCast) ?? cast
            let target = day.flatMap { d in days.contains { $0.day == d } ? d : nil } ?? days.first?.day
            if let target { try await show(target) } else { entries = [] }
            load = .idle
        } catch {
            load = .failed(Self.explain(error))
        }
    }

    func open(_ target: String) async {
        load = .loading
        do {
            try await show(target)
            load = .idle
        } catch {
            load = .failed(Self.explain(error))
        }
    }

    func step(_ offset: Int) async {
        guard let day, let i = days.firstIndex(where: { $0.day == day }) else { return }
        let j = i - offset
        guard days.indices.contains(j) else { return }
        await open(days[j].day)
    }

    func canStep(_ offset: Int) -> Bool {
        guard let day, let i = days.firstIndex(where: { $0.day == day }) else { return false }
        return days.indices.contains(i - offset)
    }

    func search(_ query: String) async {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else { results = nil; return }
        searching = true
        defer { searching = false }
        var parts = URLComponents(url: base.appendingPathComponent("search"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [URLQueryItem(name: "q", value: q)]
        results = (try? await get(parts.url!)) ?? []
    }

    func words(_ audio: String) async -> [WordLine] {
        var parts = URLComponents(url: base.appendingPathComponent("words"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [URLQueryItem(name: "audio", value: audio)]
        return (try? await get(parts.url!)) ?? []
    }

    /// Quiet stretches with no transcript in a recording, as [start, end] seconds; empty when the Mac can't say.
    func pauses(_ audio: String) async -> [[Double]] {
        var parts = URLComponents(url: base.appendingPathComponent("pauses"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [URLQueryItem(name: "audio", value: audio)]
        return (try? await get(parts.url!)) ?? []
    }

    func audioData(_ audio: String) async throws -> Data {
        var parts = URLComponents(url: base.appendingPathComponent("audio"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [URLQueryItem(name: "audio", value: audio)]
        let (data, response) = try await session.data(from: parts.url!)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
        return data
    }

    var summary: JournalDay? { days.first { $0.day == day } }

    private func show(_ target: String) async throws {
        async let extras = DayEvents.fetch(day: target)
        let fetched: [JournalEntry] = try await get("day/\(target)")
        entries = fetched.reversed()
        day = target
        events = await extras ?? DayEvents()
    }

    private func get<T: Decodable>(_ path: String) async throws -> T {
        try await get(base.appendingPathComponent(path))
    }

    private func get<T: Decodable>(_ url: URL) async throws -> T {
        var request = URLRequest(url: url)
        request.timeoutInterval = 20
        let (data, response) = try await session.data(for: request)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200 else { throw URLError(code == 403 ? .userAuthenticationRequired : .badServerResponse) }
        return try JSONDecoder().decode(T.self, from: data)
    }

    private static func explain(_ error: Error) -> String {
        switch (error as? URLError)?.code {
        case .userAuthenticationRequired?: "Your Mac refused this phone. Sign in to Tailscale with your own account."
        case .badServerResponse?: "Your Mac answered, but its journal page isn't running."
        default: "Can't reach your Mac. Check that Tailscale is on here and the Mac is awake."
        }
    }
}

/// Recordings less than ten minutes apart are one conversation; that is what plays through without stopping.
struct Conversation: Identifiable, Hashable {
    static let breakAfter: Double = 10 * 60

    var entries: [JournalEntry]
    var id: String { entries.first?.audio ?? "" }
    var first: JournalEntry { entries[0] }
    var last: JournalEntry { entries[entries.count - 1] }
    var length: Double { last.startSecond + last.length - first.startSecond }

    static func split(_ newestFirst: [JournalEntry]) -> [Conversation] {
        var out: [Conversation] = []
        for e in newestFirst.sorted(by: { $0.startSecond < $1.startSecond }) {
            if let prev = out.last?.last, e.startSecond - (prev.startSecond + prev.length) < breakAfter {
                out[out.count - 1].entries.append(e)
            } else {
                out.append(Conversation(entries: [e]))
            }
        }
        return out
    }
}

extension JournalEntry {
    /// Seconds after midnight the recording began, from its file name (…/HHMMSS.opus or …/HHMMSS-call.opus).
    var startSecond: Double {
        guard let m = audio.firstMatch(of: /(?:^|\/)(\d\d)(\d\d)(\d\d)(?:-[^\/]+)?\.opus$/) else { return Double(minutes * 60) }
        return Double(Int(m.1)! * 3600 + Int(m.2)! * 60 + Int(m.3)!)
    }

    /// The journal's own length runs long; the last transcribed word is closer to the audio's.
    var length: Double { lines?.map(\.end).max() ?? Double(seconds) }
}

@MainActor
final class PlayClock: ObservableObject {
    @Published var time: Double = 0
}

/// Plays a conversation through, one recording after the next, and stops at its end with the next one ready.
@MainActor
final class JournalPlayer: NSObject, ObservableObject, AVAudioPlayerDelegate {
    struct Queue: Equatable {
        var entries: [JournalEntry]
        var label: String
    }

    @Published private(set) var queue: Queue?
    @Published private(set) var index = 0
    @Published private(set) var playing = false
    @Published private(set) var loading = false
    /// The playhead, kept apart so that only views showing time redraw 20 times a second.
    let clock = PlayClock()
    var time: Double { clock.time }
    @Published private(set) var upNext: Queue?
    /// The line being heard, as "<audio>#<line index>"; the page follows it.
    @Published private(set) var line: String?
    @Published var speed = UserDefaults.standard.object(forKey: "playbackSpeed") as? Double ?? 1 {
        didSet {
            UserDefaults.standard.set(speed, forKey: "playbackSpeed")
            player?.rate = Float(speed)
            publishNowPlaying()
        }
    }
    @Published var skipPauses = UserDefaults.standard.object(forKey: "skipPauses") as? Bool ?? true {
        didSet { UserDefaults.standard.set(skipPauses, forKey: "skipPauses") }
    }
    static let speeds: [Double] = [1, 1.25, 1.5, 1.75, 2]

    var audio: String? { finished ? nil : queue?.entries[safe: index]?.audio }
    var finished: Bool { queue != nil && index >= (queue?.entries.count ?? 0) }

    var elapsed: Double {
        guard let queue else { return 0 }
        return queue.entries.prefix(index).map(length).reduce(0, +) + (finished ? 0 : time)
    }

    var total: Double { queue?.entries.map(length).reduce(0, +) ?? 0 }

    private var player: AVAudioPlayer?
    private var cache: [String: Data] = [:]
    private var known: [String: Double] = [:]
    private var quiet: [String: [[Double]]] = [:]
    private var spoken: [String: [Int: WordLine]] = [:]

    /// Word times for a line, if the Mac has aligned it and the line still reads the same.
    func words(_ audio: String, _ line: JournalLine) -> [SpokenWord]? {
        guard let w = spoken[audio]?[line.i], w.text == line.text, !w.words.isEmpty else { return nil }
        return w.words
    }
    private var ticker: Timer?
    private var store: JournalStore?
    private var following: [Queue] = []
    private var generation = 0

    override init() {
        super.init()
        let center = MPRemoteCommandCenter.shared()
        // iOS does not promise which thread delivers Lock Screen and headphone commands.
        func onMain(_ command: MPRemoteCommand, _ action: @escaping @MainActor (JournalPlayer) -> Void) {
            command.addTarget { [weak self] _ in
                Task { @MainActor [weak self] in self.map(action) }
                return .success
            }
        }
        onMain(center.playCommand) { $0.resume() }
        onMain(center.pauseCommand) { $0.pause() }
        onMain(center.togglePlayPauseCommand) { $0.toggle() }
        onMain(center.nextTrackCommand) { $0.skip(1) }
        onMain(center.previousTrackCommand) { $0.skip(-1) }
    }

    /// Starts `queue` at `entry` (or its start), `from` seconds into it. `later` are the conversations after it, in order.
    func play(_ queue: Queue, at entry: JournalEntry? = nil, from start: Double? = nil, later: [Queue], using store: JournalStore) {
        if let entry, entry.audio == audio, let player {
            player.currentTime = max(0, (start ?? 0) - 0.2)
            resume()
            return
        }
        self.store = store
        self.queue = queue
        following = later
        upNext = later.first
        load(queue.entries.firstIndex { $0.audio == entry?.audio } ?? 0, from: start)
    }

    func playNext() {
        guard let next = upNext, let store else { return }
        play(next, later: Array(following.dropFirst()), using: store)
    }

    func toggle() {
        if finished { playNext() } else if playing { pause() } else { resume() }
    }

    func pause() {
        player?.pause()
        playing = false
        ticker?.invalidate()
        publishNowPlaying()
    }

    func resume() {
        guard let player else { return }
        try? AVAudioSession.sharedInstance().setActive(true)
        player.play()
        playing = true
        ticker?.invalidate()
        ticker = Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.tick() }
        }
        publishNowPlaying()
    }

    /// Follows the playhead and, with Skip pauses on, jumps over the quiet stretches the Mac found.
    private func tick() {
        guard let player else { return }
        var now = player.currentTime
        if skipPauses, let audio, let gap = quiet[audio]?.first(where: { now >= $0[0] && now < $0[1] - 0.05 }) {
            player.currentTime = gap[1]
            now = gap[1]
        }
        clock.time = now
        let current = queue?.entries[safe: index].flatMap { entry in
            (entry.lines ?? []).filter { now >= $0.start - 0.2 && now < $0.end + 0.2 }.max { $0.start < $1.start }
                .map { "\(entry.audio)#\($0.i)" }
        }
        if current != nil, current != line { line = current }
    }

    func skip(_ step: Int) {
        guard let queue, !finished else { return }
        if step < 0, time > 3 { player?.currentTime = 0; clock.time = 0; return }
        let next = index + step
        guard next >= 0 else { player?.currentTime = 0; return }
        next < queue.entries.count ? load(next, from: nil) : end()
    }

    func stop() {
        generation += 1
        pause()
        player = nil
        queue = nil
        upNext = nil
        line = nil
        index = 0
        clock.time = 0
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    private func length(_ e: JournalEntry) -> Double { known[e.audio] ?? e.length }

    private func load(_ i: Int, from start: Double?) {
        guard let queue else { return }
        generation += 1
        let mine = generation
        player?.stop()
        ticker?.invalidate()
        index = i
        clock.time = 0
        loading = true
        let entry = queue.entries[i]
        prefetch(queue.entries.dropFirst(i + 1).prefix(2))
        Task {
            guard let data = await fetch(entry), generation == mine else {
                if generation == mine { loading = false; skip(1) }
                return
            }
            do {
                try AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio)
                let next = try AVAudioPlayer(data: data)
                next.enableRate = true
                next.rate = Float(speed)
                next.delegate = self
                next.currentTime = max(0, (start ?? 0) - 0.2)
                known[entry.audio] = next.duration
                player = next
                loading = false
                resume()
            } catch {
                loading = false
                skip(1)
            }
        }
    }

    private func end() {
        player = nil
        playing = false
        ticker?.invalidate()
        index = queue?.entries.count ?? 0
        clock.time = 0
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    private func fetch(_ entry: JournalEntry) async -> Data? {
        if let hit = cache[entry.audio] { return hit }
        guard let store else { return nil }
        if quiet[entry.audio] == nil {
            let audio = entry.audio
            Task { quiet[audio] = await store.pauses(audio) }
            Task { spoken[audio] = Dictionary(await store.words(audio).map { ($0.i, $0) }, uniquingKeysWith: { a, _ in a }) }
        }
        guard let data = try? await store.audioData(entry.audio) else { return nil }
        cache[entry.audio] = data
        if cache.count > 40 { cache.removeValue(forKey: cache.keys.first { $0 != entry.audio }!) }
        return data
    }

    private func prefetch(_ entries: some Sequence<JournalEntry>) {
        for e in entries where cache[e.audio] == nil {
            Task { _ = await fetch(e) }
        }
    }

    private static let artwork: MPMediaItemArtwork? = UIImage(named: "NowPlaying").map { image in
        MPMediaItemArtwork(boundsSize: image.size) { _ in image }
    }

    private func publishNowPlaying() {
        guard let queue, !finished else { return }
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: queue.label,
            MPMediaItemPropertyArtist: "Pendant",
            MPMediaItemPropertyPlaybackDuration: total,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: elapsed,
            MPNowPlayingInfoPropertyPlaybackRate: playing ? speed : 0.0,
            MPNowPlayingInfoPropertyDefaultPlaybackRate: speed,
        ]
        info[MPMediaItemPropertyArtwork] = Self.artwork
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
    }

    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        MainActor.assumeIsolated { skip(1) }
    }
}

extension Array {
    subscript(safe i: Int) -> Element? { indices.contains(i) ? self[i] : nil }
}

/// What the Pendant noted besides audio on one day: stars, battery, motion, and when recording was off.
struct DayEvents: Decodable, Equatable {
    struct Battery: Equatable {
        let at: Date
        let percent: Int
        let milliamps: Int
        let celsius: Int
        let charging: Bool
    }

    struct Motion: Equatable {
        let at: Date
        let moving: Double
    }

    struct Off: Equatable {
        let start: Date
        let end: Date?
    }

    var stars: [Date] = []
    var battery: [Battery] = []
    var motion: [Motion] = []
    var off: [Off] = []

    init() {}

    private enum Keys: String, CodingKey { case stars, battery, motion, off }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: Keys.self)
        func date(_ ms: Double) -> Date { Date(timeIntervalSince1970: ms / 1000) }
        stars = (try c.decodeIfPresent([Double].self, forKey: .stars) ?? []).map(date)
        if c.contains(.battery) {
            var rows = try c.nestedUnkeyedContainer(forKey: .battery)
            while !rows.isAtEnd {
                var row = try rows.nestedUnkeyedContainer()
                battery.append(Battery(at: date(try row.decode(Double.self)), percent: try row.decode(Int.self),
                                       milliamps: try row.decode(Int.self), celsius: try row.decode(Int.self),
                                       charging: try row.decode(Bool.self)))
            }
        }
        motion = (try c.decodeIfPresent([[Double]].self, forKey: .motion) ?? []).compactMap {
            $0.count == 2 ? Motion(at: date($0[0]), moving: $0[1]) : nil
        }
        off = (try c.decodeIfPresent([[Double?]].self, forKey: .off) ?? []).compactMap {
            guard let start = $0.first ?? nil else { return nil }
            let end = ($0.count > 1 ? $0[1] : nil).map(date)
            if let end, end.timeIntervalSince(date(start)) < 60 { return nil }
            return Off(start: date(start), end: end)
        }
    }

    private static let session = URLSession(configuration: .ephemeral)

    static func dayString(_ date: Date = Date()) -> String {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.dateFormat = "yyyy-MM-dd"
        return f.string(from: date)
    }

    @MainActor static func fetch(day: String) async -> DayEvents? {
        guard let receiver = ReceiverSettings.savedURL else { return nil }
        let url = receiver.appendingPathComponent("journal/events/\(day)")
        guard let (data, response) = try? await session.data(from: url),
              (response as? HTTPURLResponse)?.statusCode == 200 else { return nil }
        return try? JSONDecoder().decode(DayEvents.self, from: data)
    }

    /// Seconds after local midnight, the clock the journal's lines use.
    var starSeconds: [Double] { stars.map(Self.secondOfDay) }

    static func secondOfDay(_ date: Date) -> Double {
        date.timeIntervalSince(Calendar.current.startOfDay(for: date))
    }

    /// Percent per hour lost over the last three hours off the charger, if it's been falling.
    func drainPerHour(now: Date = Date()) -> Double? {
        let recent = battery.filter { !$0.charging && now.timeIntervalSince($0.at) < 3 * 3600 }
        guard let first = recent.first, let last = recent.last, last.at.timeIntervalSince(first.at) > 3600 else { return nil }
        let drop = Double(first.percent - last.percent) / (last.at.timeIntervalSince(first.at) / 3600)
        return drop > 0.3 ? drop : nil
    }
}
