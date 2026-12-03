import SwiftUI

/// The day's recordings as the Mac page shows them: who spoke, what they said, the TV folded away, tap to listen.
struct JournalView: View {
    @StateObject private var store: JournalStore

    init(receiver: URL) {
        _store = StateObject(wrappedValue: JournalStore(receiver: receiver))
    }
    @StateObject private var player = JournalPlayer()
    @State private var query = ""
    @State private var opened: Set<String> = []
    @State private var focus: String?
    @State private var follow = true
    /// Where the line being heard sits while following: a third of the way down, like lyrics.
    private static let readingSpot = UnitPoint(x: 0.5, y: 0.34)
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        NavigationStack {
            ScrollViewReader { scroller in
            ScrollView {
                VStack(spacing: 22) {
                    if let results = store.results, !query.isEmpty {
                        SearchResults(query: query, results: results, speakers: speakers) { hit in
                            query = ""
                            store.results = nil
                            follow = false
                            if hit.day == store.day {
                                opened.insert(hit.audio)
                                Task {
                                    try? await Task.sleep(for: .milliseconds(150))
                                    scroller.scrollTo(hit.audio, anchor: .top)
                                    try? await Task.sleep(for: .milliseconds(250))
                                    withAnimation { scroller.scrollTo(hit.audio, anchor: .top) }
                                }
                            } else if let day = hit.day {
                                focus = hit.audio
                                Task { await store.open(day) }
                            }
                        }
                    } else {
                        header
                        if case .failed(let message) = store.load { ErrorNote(text: message) }
                        if !store.entries.isEmpty {
                            DayStrip(entries: store.entries, speakers: speakers, events: store.events)
                        }
                        dayList
                    }
                }
                .padding(.horizontal, 20)
                .padding(.bottom, 32)
            }
            .onChange(of: store.entries) {
                guard let target = focus else { return }
                focus = nil
                opened.insert(target)
                Task {
                    try? await Task.sleep(for: .milliseconds(150))
                    withAnimation { scroller.scrollTo(target, anchor: .top) }
                }
            }
            .simultaneousGesture(DragGesture(minimumDistance: 12).onChanged { _ in
                if player.audio != nil, follow { follow = false }
            })
            .onChange(of: player.line) { old, new in
                if old == nil { follow = true }
                guard follow, let new else { return }
                withAnimation(.easeInOut(duration: 0.45)) { scroller.scrollTo(new, anchor: Self.readingSpot) }
            }
            .safeAreaInset(edge: .bottom) {
                if player.queue != nil {
                    VStack(spacing: 10) {
                        if !follow, player.audio != nil {
                            Button {
                                follow = true
                                if let line = player.line {
                                    withAnimation(.easeInOut(duration: 0.45)) { scroller.scrollTo(line, anchor: Self.readingSpot) }
                                }
                            } label: {
                                Label("Follow along", systemImage: "text.line.first.and.arrowtriangle.forward")
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(Palette.ink)
                                    .padding(.horizontal, 16)
                                    .frame(minHeight: 40)
                                    .background(Capsule().fill(Palette.signal))
                            }
                            .buttonStyle(PressStyle())
                            .transition(.opacity.combined(with: .scale(scale: 0.9)))
                        }
                        MiniPlayer(player: player, clock: player.clock) { audio in
                            follow = true
                            withAnimation(.easeInOut(duration: 0.45)) { scroller.scrollTo(player.line ?? audio, anchor: Self.readingSpot) }
                        }
                    }
                    .animation(.easeOut(duration: 0.2), value: follow)
                }
            }
            }
            .scrollIndicators(.hidden)
            .background(Palette.ink.ignoresSafeArea())
            .navigationBarTitleDisplayMode(.inline)
            .toolbarBackground(Palette.ink, for: .navigationBar)
            .searchable(text: $query, placement: .navigationBarDrawer(displayMode: .always), prompt: "Search everything said")
            .refreshable { await store.refresh() }
        }
        .task(id: query) {
            try? await Task.sleep(for: .milliseconds(350))
            await store.search(query)
        }
        .task {
            await store.refresh()
        }
        .onChange(of: player.audio) { _, audio in
            if let audio { opened.insert(audio) }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { Task { await store.refresh() } }
        }
        .foregroundStyle(Palette.text)
        .tint(Palette.signal)
        .preferredColorScheme(.dark)
    }

    private var speakers: Speakers { Speakers(cast: store.cast.cast, me: store.cast.me) }

    private var header: some View {
        HStack(alignment: .center, spacing: 6) {
            stepButton("chevron.left", offset: -1)
            Spacer(minLength: 0)
            Menu {
                ForEach(store.days, id: \.day) { d in
                    Button {
                        Task { await store.open(d.day) }
                    } label: {
                        Text("\(DayText.title(d.day)) · \(d.count)")
                    }
                }
            } label: {
                VStack(spacing: 6) {
                    HStack(spacing: 6) {
                        Text(store.day.map(DayText.title) ?? "Journal")
                            .font(.system(size: 34, weight: .bold))
                            .tracking(-0.8)
                        Image(systemName: "chevron.down")
                            .font(.system(size: 13, weight: .bold))
                            .foregroundStyle(Palette.muted)
                    }
                    Text(store.summary.map { "\($0.count) recordings · \(DayText.duration($0.seconds))" } ?? " ")
                        .font(.system(size: 13, weight: .medium, design: .monospaced))
                        .foregroundStyle(Palette.muted)
                }
                .foregroundStyle(Palette.text)
                .contentTransition(.opacity)
            }
            .menuOrder(.fixed)
            Spacer(minLength: 0)
            stepButton("chevron.right", offset: 1)
        }
        .padding(.top, 4)
        .overlay(alignment: .bottom) {
            if store.load == .loading && store.entries.isEmpty {
                ProgressView().offset(y: 60)
            }
        }
    }

    private func stepButton(_ symbol: String, offset: Int) -> some View {
        Button {
            Task { await store.step(offset) }
        } label: {
            Image(systemName: symbol)
                .font(.system(size: 17, weight: .semibold))
                .frame(width: 44, height: 44)
                .background(Circle().fill(Palette.surface))
                .overlay(Circle().strokeBorder(Palette.stroke, lineWidth: 1))
        }
        .buttonStyle(PressStyle())
        .foregroundStyle(store.canStep(offset) ? Palette.text : Palette.faint)
        .disabled(!store.canStep(offset))
        .accessibilityLabel(offset < 0 ? "Day before" : "Day after")
    }

    private var conversations: [Conversation] { Conversation.split(store.entries) }

    private var dayList: some View {
        let tv = TVFolding(entries: store.entries, opened: opened)
        let all = conversations
        let queues = all.map { queue(for: $0, tv: tv) }
        let offs = store.events.off
        return LazyVStack(spacing: 12) {
            ForEach(Array(all.enumerated()).reversed(), id: \.element.id) { i, conversation in
                let after = i + 1 < all.count ? all[i + 1].first.startSecond : .infinity
                ForEach(offs.filter { (conversation.first.startSecond..<after).contains(DayEvents.secondOfDay($0.start)) }, id: \.start) {
                    OffRow(off: $0)
                }
                if queues[i].entries.isEmpty {
                    TVRunRow(run: conversation.entries.reversed()) { opened.formUnion(conversation.entries.map(\.audio)) }
                } else {
                    ConversationCard(conversation: conversation, tv: tv, opened: opened, speakers: speakers, player: player,
                                     play: { entry, start in
                                         player.play(queues[i], at: entry, from: start,
                                                     later: queues.dropFirst(i + 1).filter { !$0.entries.isEmpty }, using: store)
                                     },
                                     open: { opened.formUnion($0) })
                }
            }
            if let first = all.first {
                ForEach(offs.filter { DayEvents.secondOfDay($0.start) < first.first.startSecond }, id: \.start) { OffRow(off: $0) }
            }
        }
        .environment(\.starSeconds, store.events.starSeconds)
    }

    /// What plays: the conversation's recordings in order. Only recordings that are all TV are left out; speech the
    /// page folds because TV was on nearby still plays, since skipping real talk is worse than hearing a little TV.
    private func queue(for conversation: Conversation, tv: TVFolding) -> JournalPlayer.Queue {
        let shown = conversation.entries.filter { !TVFolding.isTV($0) || opened.contains($0.audio) }
        let day = DayText.title(store.day ?? "")
        let start = DayText.clock(conversation.first.time)
        return JournalPlayer.Queue(entries: shown, label: day == "Today" ? start : "\(day) · \(start)")
    }
}

/// Colours and names as on the Mac: the wearer in lime and called "You" once the Mac knows who that is,
/// the next person in sky blue, unknown voices as "Someone".
struct Speakers {
    let cast: [String]
    let me: String?
    private static let sky = Color(red: 0.49, green: 0.77, blue: 1.0)
    private static let palette: [Color] = [
        Color(red: 1.0, green: 0.70, blue: 0.36), Color(red: 0.84, green: 0.61, blue: 1.0),
        Color(red: 0.37, green: 0.92, blue: 0.83), Color(red: 1.0, green: 0.56, blue: 0.64),
    ]

    static func isVoice(_ name: String) -> Bool { name.range(of: #"^Voice \d+$"#, options: .regularExpression) != nil }
    static func dim(_ name: String) -> Bool { isVoice(name) || name == "Background" || name.isEmpty }

    func isMe(_ name: String) -> Bool { me != nil && name == me }

    func color(_ name: String) -> Color {
        if name == "Background" { return Color.white.opacity(0.34) }
        if Self.dim(name) { return Color.white.opacity(0.56) }
        if isMe(name) || (me == nil && name == cast.first) { return Palette.signal }
        if cast.count > 1, name == cast[1] { return Self.sky }
        return Self.palette[max(0, (cast.firstIndex(of: name) ?? 0) - 2) % Self.palette.count]
    }

    func shown(_ name: String) -> String {
        Self.isVoice(name) ? "Someone" : name == "Background" ? "TV or room" : name
    }
}

/// The Mac page's TV rules: stretches of TV-only recordings fold into one row, TV lines inside a recording into a chip.
struct TVFolding {
    enum Block {
        case entry(JournalEntry)
        case tvRun([JournalEntry])
        var id: String {
            switch self {
            case .entry(let e): e.audio
            case .tvRun(let run): "tv:" + (run.first?.audio ?? "")
            }
        }
    }

    let blocks: [Block]

    init(entries: [JournalEntry], opened: Set<String>) {
        var blocks: [Block] = []
        var i = 0
        while i < entries.count {
            let e = entries[i]
            guard Self.tvLike(e), !opened.contains(e.audio) else {
                blocks.append(.entry(e)); i += 1; continue
            }
            var j = i
            while j < entries.count, Self.tvLike(entries[j]), !opened.contains(entries[j].audio) { j += 1 }
            blocks.append(.tvRun(Array(entries[i..<j])))
            i = j
        }
        self.blocks = blocks
    }

    func tvish(_ e: JournalEntry, _ l: JournalLine) -> Bool { Self.tvish(e, l) }
    func tvLike(_ e: JournalEntry) -> Bool { Self.tvLike(e) }

    static func isTV(_ e: JournalEntry) -> Bool {
        guard let lines = e.lines, !lines.isEmpty else { return false }
        return lines.allSatisfy { $0.name == "Background" }
    }

    private static func tvOn(_ e: JournalEntry) -> Bool {
        (e.lines ?? []).contains { $0.name == "Background" }
    }

    private static func tvish(_ e: JournalEntry, _ l: JournalLine) -> Bool {
        l.name == "Background" || (!l.sure && !l.checked && tvOn(e))
    }

    private static func tvLike(_ e: JournalEntry) -> Bool {
        guard let lines = e.lines, !lines.isEmpty else { return false }
        return lines.allSatisfy { tvish(e, $0) }
    }
}

/// One conversation as one card: its span and who spoke, then its recordings oldest first, so it reads and plays downward.
private struct ConversationCard: View {
    let conversation: Conversation
    let tv: TVFolding
    let opened: Set<String>
    let speakers: Speakers
    @ObservedObject var player: JournalPlayer
    let play: (JournalEntry?, Double?) -> Void
    let open: ([String]) -> Void

    private var isCurrent: Bool { conversation.entries.contains { $0.audio == player.audio } }

    private enum Piece { case entry(JournalEntry), tv([JournalEntry]) }

    private var pieces: [Piece] {
        var out: [Piece] = []
        for e in conversation.entries {
            if tv.tvLike(e), !opened.contains(e.audio) {
                if case .tv(let run)? = out.last { out[out.count - 1] = .tv(run + [e]) } else { out.append(.tv([e])) }
            } else {
                out.append(.entry(e))
            }
        }
        return out
    }

    private var people: String {
        var seen: [String] = []
        for l in conversation.entries.flatMap({ $0.lines ?? [] }) where !Speakers.dim(l.name) && !seen.contains(l.name) {
            seen.append(l.name)
        }
        return seen.prefix(3).joined(separator: ", ")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(alignment: .center, spacing: 12) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(span)
                        .font(.system(size: 15, weight: .semibold, design: .monospaced))
                    Text([DayText.short(Int(conversation.length.rounded())), people].filter { !$0.isEmpty }.joined(separator: " · "))
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(Palette.muted)
                        .lineLimit(1)
                }
                Spacer()
                PlayButton(state: isCurrent ? (player.loading ? .loading : player.playing ? .playing : .paused) : .paused) {
                    isCurrent ? player.toggle() : play(nil, nil)
                }
            }
            ForEach(Array(pieces.enumerated()), id: \.offset) { k, piece in
                switch piece {
                case .entry(let e):
                    RecordingSection(entry: e, tv: tv, opened: opened.contains(e.audio), showTime: k > 0 || conversation.entries.count > 1,
                                     speakers: speakers, player: player, play: play) { open([e.audio]) }
                        .id(e.audio)
                case .tv(let run):
                    let first = run.first!.time, last = run.last!.time
                    TVChip(text: "\(run.count) recording\(run.count == 1 ? "" : "s") · \(DayText.clock(first))\(first == last ? "" : "–" + DayText.clock(last))") {
                        open(run.map(\.audio))
                    }
                }
            }
        }
        .padding(18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 22, style: .continuous).fill(Palette.surface))
        .overlay(
            RoundedRectangle(cornerRadius: 22, style: .continuous)
                .strokeBorder(isCurrent ? Palette.signal.opacity(0.45) : Palette.stroke, lineWidth: 1)
        )
        .animation(.easeOut(duration: 0.25), value: isCurrent)
    }

    private var span: String {
        let start = conversation.first.startSecond, end = start + conversation.length
        let a = DayText.clock(seconds: start), b = DayText.clock(seconds: end)
        return conversation.length < 60 || a == b ? a : "\(a) – \(b)"
    }
}

private struct RecordingSection: View {
    let entry: JournalEntry
    let tv: TVFolding
    let opened: Bool
    let showTime: Bool
    let speakers: Speakers
    @ObservedObject var player: JournalPlayer
    let play: (JournalEntry?, Double?) -> Void
    let open: () -> Void

    @Environment(\.starSeconds) private var stars

    private var isCurrent: Bool { player.audio == entry.audio }

    private func starred(_ line: JournalLine) -> Bool {
        let start = entry.startSecond + line.start - 1, end = entry.startSecond + line.end + 2
        return stars.contains { $0 >= start && $0 <= end }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if showTime {
                HStack(spacing: 10) {
                    Text(DayText.clock(entry.time))
                        .font(.system(size: 11, weight: .semibold, design: .monospaced))
                        .foregroundStyle(isCurrent ? Palette.signal : Palette.muted)
                    Rectangle().fill(Palette.stroke).frame(height: 1)
                }
            }
            if let lines = entry.lines, !lines.isEmpty {
                ForEach(Array(parts(lines).enumerated()), id: \.offset) { _, part in
                    switch part {
                    case .turn(let turn): turnView(turn)
                    case .tv(let count): TVChip(text: "\(count) line\(count == 1 ? "" : "s")", action: open)
                    }
                }
            } else {
                Text(entry.text)
                    .font(.system(size: 16))
                    .foregroundStyle(Palette.text.opacity(0.88))
                    .fixedSize(horizontal: false, vertical: true)
                    .contentShape(Rectangle())
                    .onTapGesture { play(entry, 0) }
            }
        }
    }
    private enum Part { case turn(Turn), tv(Int) }

    private func parts(_ lines: [JournalLine]) -> [Part] {
        var turns: [Turn] = []
        for line in lines {
            if let last = turns.last, speakers.shown(last.name) == speakers.shown(line.name) { turns[turns.count - 1].lines.append(line) } else { turns.append(Turn(name: line.name, lines: [line])) }
        }
        guard !opened, lines.contains(where: { tv.tvish(entry, $0) }) else { return turns.map(Part.turn) }
        var out: [Part] = []
        for turn in turns {
            let hidden = turn.lines.allSatisfy { tv.tvish(entry, $0) }
            if hidden, case .tv(let n)? = out.last { out[out.count - 1] = .tv(n + turn.lines.count) }
            else { out.append(hidden ? .tv(turn.lines.count) : .turn(turn)) }
        }
        return out
    }

    private func turnView(_ turn: Turn) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(speakers.shown(turn.name))
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(speakers.color(turn.name))
            ForEach(Array(turn.lines.enumerated()), id: \.offset) { _, line in
                let id = "\(entry.audio)#\(line.i)"
                let speaking = player.line == id
                Group {
                    if speaking, let words = player.words(entry.audio, line) {
                        KaraokeText(words: words, clock: player.clock)
                    } else {
                        Text(line.text).foregroundStyle(lineColor(turn.name, speaking: speaking))
                    }
                }
                    .font(.system(size: 16))
                    .id(id)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.leading, 10)
                    .overlay(alignment: .leading) {
                        Capsule().fill(speaking ? Palette.signal : .clear).frame(width: 2)
                    }
                    .overlay(alignment: .topTrailing) {
                        if starred(line) {
                            Image(systemName: "star.fill")
                                .font(.system(size: 11, weight: .bold))
                                .foregroundStyle(Palette.signal)
                                .offset(x: 14, y: 4)
                                .accessibilityLabel("Starred")
                        }
                    }
                    .padding(.leading, -10)
                    .contentShape(Rectangle())
                    .onTapGesture { play(entry, line.start) }
                    .animation(.easeOut(duration: 0.15), value: speaking)
            }
        }
    }

    /// Words already heard in white, the one being said in lime, the rest still to come dimmed.
    nonisolated static func karaoke(_ words: [SpokenWord], at t: Double) -> AttributedString {
        let now = words.lastIndex { $0.start <= t + 0.05 } ?? -1
        var out = AttributedString()
        for (k, w) in words.enumerated() {
            var piece = AttributedString(k == 0 ? w.text : " " + w.text)
            piece.foregroundColor = k == now ? Palette.signal : k < now ? Palette.text : Palette.text.opacity(0.42)
            out += piece
        }
        return out
    }

    private func lineColor(_ name: String, speaking: Bool) -> Color {
        if speaking { return Palette.text }
        return Speakers.dim(name) ? Palette.muted : Palette.text.opacity(isCurrent ? 0.7 : 0.9)
    }
}

/// The line being heard, word by word; the only line that watches the playhead.
private struct KaraokeText: View {
    let words: [SpokenWord]
    @ObservedObject var clock: PlayClock

    var body: some View {
        Text(RecordingSection.karaoke(words, at: clock.time))
    }
}

private struct PlayButton: View {
    enum State { case paused, playing, loading }
    let state: State
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            ZStack {
                Circle().fill(state == .paused ? Color.white.opacity(0.06) : Palette.signal)
                if state == .loading {
                    ProgressView().tint(Palette.ink).controlSize(.small)
                } else {
                    Image(systemName: state == .playing ? "pause.fill" : "play.fill")
                        .font(.system(size: 13, weight: .bold))
                        .foregroundStyle(state == .paused ? Palette.signal : Palette.ink)
                        .offset(x: state == .paused ? 1 : 0)
                }
            }
            .frame(width: 36, height: 36)
        }
        .buttonStyle(PressStyle())
        .accessibilityLabel(state == .playing ? "Pause" : "Play")
    }
}

private struct TVChip: View {
    let text: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Text("TV")
                    .font(.system(size: 10, weight: .bold, design: .monospaced))
                    .tracking(0.8)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(Palette.faint, lineWidth: 1))
                Text(text)
                    .font(.system(size: 12, weight: .medium, design: .monospaced))
            }
            .foregroundStyle(Palette.muted)
        }
        .buttonStyle(.plain)
    }
}

private struct TVRunRow: View {
    let run: [JournalEntry]
    let open: () -> Void

    var body: some View {
        let first = run.last?.time ?? "", last = run.first?.time ?? ""
        let span = first == last ? DayText.clock(first) : "\(DayText.clock(first))–\(DayText.clock(last))"
        HStack {
            TVChip(text: "\(run.count) recording\(run.count == 1 ? "" : "s") · \(span)", action: open)
            Spacer()
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 6)
    }
}

/// The day in 15-minute ticks, each the colour of whoever talked most in it, like the strip on the Mac page.
private struct DayStrip: View {
    let entries: [JournalEntry]
    let speakers: Speakers
    var events = DayEvents()

    private static let starRoom: CGFloat = 14
    private static let motionRoom: CGFloat = 9

    var body: some View {
        VStack(spacing: 8) {
            Canvas { context, size in
                let slots = self.slots
                let gap: CGFloat = 1.5
                let width = (size.width - gap * 95) / 96
                let barsTop = Self.starRoom
                let barsBottom = size.height - Self.motionRoom
                let barsHeight = barsBottom - barsTop
                let x = { (date: Date) in size.width * CGFloat(DayEvents.secondOfDay(date) / 86_400) }
                for off in events.off {
                    let start = x(off.start)
                    let end = off.end.map(x) ?? (Calendar.current.isDateInToday(off.start) ? x(Date()) : size.width)
                    let band = CGRect(x: start, y: barsTop, width: max(2, end - start), height: barsHeight)
                    context.fill(Path(roundedRect: band, cornerRadius: 3), with: .color(Palette.alert.opacity(0.14)))
                    context.fill(Path(CGRect(x: band.minX, y: barsBottom - 2, width: band.width, height: 2)), with: .color(Palette.alert.opacity(0.7)))
                }
                for (i, slot) in slots.enumerated() {
                    let total = slot.values.reduce(0, +)
                    let height: CGFloat = total == 0 ? 6 : 10 + CGFloat(min(1, (total / 600).squareRoot())) * (barsHeight - 10)
                    let top = slot.max { $0.value < $1.value }?.key
                    let color: Color = total == 0 ? Color.white.opacity(0.08)
                        : top == "" ? Color.white.opacity(0.22) : speakers.color(top ?? "")
                    let rect = CGRect(x: CGFloat(i) * (width + gap), y: barsBottom - height, width: width, height: height)
                    context.fill(Path(roundedRect: rect, cornerRadius: width / 2), with: .color(color))
                }
                for (i, moving) in motionSlots.enumerated() where moving > 0.08 {
                    let rect = CGRect(x: CGFloat(i) * (width + gap), y: size.height - 3, width: width + gap, height: 3)
                    context.fill(Path(rect), with: .color(Color.white.opacity(0.18 + 0.6 * min(1, moving * 2))))
                }
                let star = context.resolve(Image(systemName: "star.fill"))
                for date in events.stars {
                    context.draw(star, in: CGRect(x: x(date) - 5, y: 0, width: 10, height: 10))
                }
            }
            .foregroundStyle(Palette.signal)
            .frame(height: 54 + Self.starRoom + Self.motionRoom)
            HStack {
                ForEach(["12 am", "6 am", "noon", "6 pm", "12 am"].indices, id: \.self) { i in
                    if i > 0 { Spacer() }
                    Text(["12 am", "6 am", "noon", "6 pm", "12 am"][i])
                }
            }
            .font(.system(size: 10, weight: .medium, design: .monospaced))
            .foregroundStyle(Palette.muted)
            if !speakers.cast.isEmpty {
                HStack(spacing: 16) {
                    ForEach(speakers.cast.prefix(2), id: \.self) { name in
                        legend(speakers.color(name), speakers.isMe(name) ? "You" : name)
                    }
                    legend(Color.white.opacity(0.56), "Someone")
                    Spacer()
                    if !events.motion.isEmpty {
                        HStack(spacing: 6) {
                            Capsule().fill(Color.white.opacity(0.6)).frame(width: 12, height: 3)
                            Text("Moving")
                        }
                    }
                }
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(Palette.muted)
                .padding(.top, 2)
            }
        }
        .padding(16)
        .background(RoundedRectangle(cornerRadius: 22, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous).strokeBorder(Palette.stroke, lineWidth: 1))
        .accessibilityElement()
        .accessibilityLabel(accessibilitySummary)
    }

    private func legend(_ color: Color, _ name: String) -> some View {
        HStack(spacing: 6) {
            Circle().fill(color).frame(width: 7, height: 7)
            Text(name).lineLimit(1)
        }
    }

    private var accessibilitySummary: String {
        var parts = ["The day in 15-minute ticks, coloured by who was talking"]
        if !events.stars.isEmpty { parts.append("\(events.stars.count) starred moment\(events.stars.count == 1 ? "" : "s")") }
        if !events.off.isEmpty { parts.append("recording was off \(events.off.count) time\(events.off.count == 1 ? "" : "s")") }
        return parts.joined(separator: ", ")
    }

    /// The share of each 15 minutes the Pendant was moving, from its once-a-minute motion readings.
    private var motionSlots: [Double] {
        var sum = Array(repeating: 0.0, count: 96), count = Array(repeating: 0.0, count: 96)
        for m in events.motion {
            let i = min(95, Int(DayEvents.secondOfDay(m.at) / 900))
            sum[i] += m.moving
            count[i] += 1
        }
        return zip(sum, count).map { $1 > 0 ? $0 / $1 : 0 }
    }

    private var slots: [[String: Double]] {
        var slots = Array(repeating: [String: Double](), count: 96)
        for e in entries {
            let i = min(95, e.minutes / 15)
            if let lines = e.lines, !lines.isEmpty {
                for l in lines { slots[i][l.name, default: 0] += l.end - l.start }
            } else {
                slots[i]["", default: 0] += Double(e.seconds)
            }
        }
        return slots
    }
}

/// When the Pendant's microphone was switched off, between the conversations around it.
private struct OffRow: View {
    let off: DayEvents.Off

    var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "mic.slash.fill")
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(Palette.alert)
            Text("Recording off")
                .font(.system(size: 15, weight: .semibold))
            Spacer(minLength: 8)
            Text(span)
                .font(.system(size: 12, weight: .medium, design: .monospaced))
                .foregroundStyle(Palette.muted)
                .lineLimit(1)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 13)
        .background(RoundedRectangle(cornerRadius: 18, style: .continuous).fill(Palette.alert.opacity(0.07)))
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous)
            .strokeBorder(Palette.alert.opacity(0.35), style: StrokeStyle(lineWidth: 1, dash: [4, 4])))
        .accessibilityElement(children: .combine)
    }

    private var span: String {
        let clock = { (d: Date) in d.formatted(date: .omitted, time: .shortened).lowercased() }
        guard let end = off.end else { return "since \(clock(off.start))" }
        return "\(clock(off.start)) – \(clock(end))"
    }
}

private struct StarSecondsKey: EnvironmentKey {
    static let defaultValue: [Double] = []
}

extension EnvironmentValues {
    var starSeconds: [Double] {
        get { self[StarSecondsKey.self] }
        set { self[StarSecondsKey.self] = newValue }
    }
}

private struct SearchResults: View {
    let query: String
    let results: [JournalEntry]
    let speakers: Speakers
    let open: (JournalEntry) -> Void
    @Environment(\.dismissSearch) private var dismissSearch

    var body: some View {
        LazyVStack(alignment: .leading, spacing: 12) {
            Text(results.isEmpty ? "Nothing said matches “\(query)”" : "\(results.count)\(results.count == 200 ? "+" : "") recording\(results.count == 1 ? "" : "s")")
                .font(.system(size: 13, weight: .medium, design: .monospaced))
                .foregroundStyle(Palette.muted)
                .padding(.top, 12)
            ForEach(results) { hit in
                Button {
                    dismissSearch()
                    open(hit)
                } label: {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("\(hit.day.map(DayText.title) ?? "") · \(DayText.clock(hit.time))")
                            .font(.system(size: 13, weight: .semibold, design: .monospaced))
                            .foregroundStyle(Palette.muted)
                        Text(highlighted(hit.text))
                            .font(.system(size: 16))
                            .multilineTextAlignment(.leading)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(18)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(RoundedRectangle(cornerRadius: 22, style: .continuous).fill(Palette.surface))
                    .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous).strokeBorder(Palette.stroke, lineWidth: 1))
                }
                .buttonStyle(PressStyle())
            }
        }
    }

    private static let speakerMark = try! Regex(#"\*\*(.+?):\*\*"#)

    private func plain(_ text: String) -> (String, [String]) {
        var names: [String] = []
        let out = text.replacing(Self.speakerMark) { match in
            let raw = String(match.output[1].substring ?? "")
            names.append(raw)
            return speakers.shown(raw) + ":"
        }
        return (out, names)
    }

    private func snippet(_ text: String) -> String {
        guard let hit = text.range(of: query, options: .caseInsensitive) else { return String(text.prefix(220)) }
        var from = text.index(hit.lowerBound, offsetBy: -90, limitedBy: text.startIndex) ?? text.startIndex
        if let lineStart = text[..<hit.lowerBound].lastIndex(of: "\n"), lineStart >= from {
            from = text.index(after: lineStart)
        } else if from > text.startIndex, let space = text[from..<hit.lowerBound].firstIndex(of: " ") {
            from = text.index(after: space)
        }
        let to = text.index(hit.upperBound, offsetBy: 130, limitedBy: text.endIndex) ?? text.endIndex
        return (from > text.startIndex ? "…" : "") + text[from..<to] + (to < text.endIndex ? "…" : "")
    }

    private func highlighted(_ raw: String) -> AttributedString {
        let (text, names) = plain(raw)
        var out = AttributedString(snippet(text))
        out.foregroundColor = Palette.text.opacity(0.82)
        for name in Set(names) {
            let label = speakers.shown(name) + ":"
            var from = out.startIndex..<out.endIndex
            while let range = out[from].range(of: label) {
                out[range].foregroundColor = speakers.color(name)
                out[range].font = .system(size: 13, weight: .semibold)
                from = range.upperBound..<out.endIndex
            }
        }
        var search = out.startIndex..<out.endIndex
        while let range = out[search].range(of: query, options: .caseInsensitive) {
            out[range].foregroundColor = Palette.signal
            out[range].font = .system(size: 16, weight: .semibold)
            search = range.upperBound..<out.endIndex
        }
        return out
    }
}

/// The conversation playing, end to end. At its end it offers the next one instead of starting it.
private struct MiniPlayer: View {
    @ObservedObject var player: JournalPlayer
    let clock: PlayClock
    let reveal: (String) -> Void

    var body: some View {
        HStack(spacing: 14) {
            PlayButton(state: player.loading ? .loading : player.playing ? .playing : .paused, action: player.toggle)
                .disabled(player.finished && player.upNext == nil)
            Button {
                if let audio = player.audio { reveal(audio) }
            } label: {
                VStack(alignment: .leading, spacing: 7) {
                    HStack {
                        Text(title)
                            .font(.system(size: 14, weight: .semibold))
                            .lineLimit(1)
                            .truncationMode(.tail)
                        Spacer(minLength: 6)
                        if !player.finished {
                            PlayPosition(player: player, clock: clock, style: .time)
                        }
                    }
                    if player.finished {
                        Text(player.upNext.map { "Next: \($0.label)" } ?? "No more today")
                            .font(.system(size: 12, weight: .medium, design: .monospaced))
                            .foregroundStyle(Palette.muted)
                    } else {
                        PlayPosition(player: player, clock: clock, style: .bar)
                    }
                }
                .foregroundStyle(Palette.text)
            }
            .buttonStyle(.plain)
            Menu {
                Picker("Speed", selection: $player.speed) {
                    ForEach(JournalPlayer.speeds, id: \.self) { Text(DayText.speed($0)).tag($0) }
                }
                Toggle("Skip pauses", isOn: $player.skipPauses)
            } label: {
                Text(DayText.speed(player.speed))
                    .font(.system(size: 12, weight: .bold, design: .monospaced))
                    .foregroundStyle(player.speed == 1 ? Palette.muted : Palette.signal)
                    .padding(.horizontal, 8)
                    .frame(minWidth: 44, minHeight: 32)
                    .overlay(Capsule().strokeBorder(player.speed == 1 ? Palette.faint : Palette.signal.opacity(0.6), lineWidth: 1))
            }
            .menuOrder(.fixed)
            .accessibilityLabel("Playback speed \(DayText.speed(player.speed)), skip pauses \(player.skipPauses ? "on" : "off")")
            Button(action: player.stop) {
                Image(systemName: "xmark")
                    .font(.system(size: 13, weight: .bold))
                    .foregroundStyle(Palette.muted)
                    .frame(width: 32, height: 32)
            }
            .accessibilityLabel("Stop")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 24, style: .continuous).strokeBorder(Palette.stroke, lineWidth: 1))
        .padding(.horizontal, 14)
        .padding(.bottom, 6)
        .transition(.move(edge: .bottom).combined(with: .opacity))
    }

    private var title: String {
        guard let queue = player.queue else { return "" }
        return player.finished ? "End of conversation" : queue.label
    }
}

/// Only this redraws with the clock, so the speed menu beside it stays still while open.
private struct PlayPosition: View {
    enum Style { case time, bar }
    let player: JournalPlayer
    @ObservedObject var clock: PlayClock
    let style: Style

    var body: some View {
        switch style {
        case .time:
            Text("\(DayText.position(player.elapsed)) / \(DayText.position(player.total))")
                .font(.system(size: 12, weight: .medium, design: .monospaced))
                .foregroundStyle(Palette.muted)
                .lineLimit(1)
                .fixedSize()
        case .bar:
            ProgressView(value: min(player.elapsed, max(player.total, 0.01)), total: max(player.total, 0.01))
                .tint(Palette.signal)
        }
    }
}

enum DayText {
    private static let iso: DateFormatter = {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.dateFormat = "yyyy-MM-dd"
        return f
    }()

    static func title(_ day: String) -> String {
        guard let date = iso.date(from: day) else { return day }
        if Calendar.current.isDateInToday(date) { return "Today" }
        if Calendar.current.isDateInYesterday(date) { return "Yesterday" }
        return date.formatted(.dateTime.weekday(.abbreviated).month(.abbreviated).day())
    }

    static func clock(_ hm: String) -> String {
        let parts = hm.split(separator: ":").compactMap { Int($0) }
        guard parts.count == 2 else { return hm }
        return "\(parts[0] % 12 == 0 ? 12 : parts[0] % 12):\(String(format: "%02d", parts[1])) \(parts[0] < 12 ? "am" : "pm")"
    }

    static func clock(seconds: Double) -> String {
        let s = Int(seconds)
        return clock(String(format: "%02d:%02d", s / 3600 % 24, s % 3600 / 60))
    }

    static func short(_ seconds: Int) -> String {
        seconds >= 60 ? "\(Int((Double(seconds) / 60).rounded())) min" : "\(seconds) s"
    }

    static func duration(_ seconds: Int) -> String {
        let h = seconds / 3600, m = (seconds % 3600) / 60
        return h > 0 ? "\(h) h \(m) min" : "\(m) min"
    }

    static func speed(_ rate: Double) -> String {
        (rate.truncatingRemainder(dividingBy: 1) == 0 ? String(format: "%.0f", rate) : String(format: "%g", rate)) + "×"
    }

    static func position(_ t: Double) -> String {
        let s = Int(t.rounded(.down))
        return "\(s / 60):\(String(format: "%02d", s % 60))"
    }
}
