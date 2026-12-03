import PendantKit
import SwiftUI

struct SyncSnapshot {
    var phase: PendantLink.Phase
    var status: PendantStatus
    var hasPendant: Bool
    var waitingOnPhone: Int
    var delivered: Int
    var deliveredBytes: Int
    var lastDeliveredAt: Date?
    var macReachable: Bool?
    var error: String?
    var events: [String] = []
    var settings = PendantSettings()
    var today: DayEvents?

    var downloading: Bool { phase == .syncing && status.bytesInOpenCapture > 0 }
    var pendantPresent: Bool { phase == .syncing || phase == .connecting }
    var recordingOff: Bool { status.connected && status.recording == .off }
}

struct PendantSettings {
    var lightLevel: LightLevel = .full
    var lightAdjustable = false
    var dimAtNight = false
}

struct PendantControls {
    var setRecording: (Bool) -> Void = { _ in }
    var setQuietBeforeStop: (Int) -> Void = { _ in }
    var setLightLevel: (LightLevel) -> Void = { _ in }
    var setDimAtNight: (Bool) -> Void = { _ in }
}

struct SyncView: View {
    @ObservedObject var link: PendantLink
    @ObservedObject var store: CaptureStore
    @State private var today: DayEvents?

    var body: some View {
        SyncScreen(
            snapshot: SyncSnapshot(
                phase: link.phase,
                status: link.status,
                hasPendant: link.knownPendant != nil,
                waitingOnPhone: store.waitingOnPhone,
                delivered: store.delivered,
                deliveredBytes: store.deliveredBytes,
                lastDeliveredAt: store.lastDeliveredAt,
                macReachable: store.macReachable,
                error: link.status.lastError ?? store.lastError,
                events: link.events,
                settings: PendantSettings(lightLevel: link.lightLevel, lightAdjustable: link.fullBrightness != nil,
                                          dimAtNight: link.dimAtNight),
                today: today
            ),
            syncNow: link.syncNow,
            forget: link.forgetPendant,
            controls: PendantControls(
                setRecording: link.setRecording,
                setQuietBeforeStop: link.setQuietBeforeStop(seconds:),
                setLightLevel: link.setLightLevel,
                setDimAtNight: { link.dimAtNight = $0 }
            )
        )
        .task {
            while !Task.isCancelled {
                if let fresh = await DayEvents.fetch(day: DayEvents.dayString()) { today = fresh }
                try? await Task.sleep(for: .seconds(300))
            }
        }
    }
}

enum Palette {
    static let ink = Color.black
    static let surface = Color.white.opacity(0.055)
    static let stroke = Color.white.opacity(0.09)
    static let text = Color.white
    static let muted = Color.white.opacity(0.52)
    static let faint = Color.white.opacity(0.16)
    static let signal = Color(red: 0.83, green: 1.0, blue: 0.32)
    static let alert = Color(red: 1.0, green: 0.43, blue: 0.37)
}

struct SyncScreen: View {
    let snapshot: SyncSnapshot
    var syncNow: () -> Void = {}
    var forget: () -> Void = {}
    var controls = PendantControls()

    @State private var confirmForget = false
    @State private var appeared = false

    var body: some View {
        ScrollView {
            VStack(spacing: 28) {
                hero.reveal(appeared, order: 0)
                if snapshot.hasPendant {
                    RecordingCard(snapshot: snapshot, set: controls.setRecording).reveal(appeared, order: 1)
                }
                FlowStrip(snapshot: snapshot).reveal(appeared, order: 1)
                if let error = snapshot.error {
                    ErrorNote(text: error)
                }
                BatteryCard(status: snapshot.status, today: snapshot.today).reveal(appeared, order: 2)
                tiles.reveal(appeared, order: 2)
                if snapshot.hasPendant {
                    SettingsCard(snapshot: snapshot, controls: controls).reveal(appeared, order: 3)
                }
                actions.reveal(appeared, order: 3)
                if !snapshot.events.isEmpty {
                    EventLog(lines: snapshot.events)
                }
            }
            .padding(.horizontal, 20)
            .padding(.bottom, 48)
        }
        .scrollIndicators(.hidden)
        .background(background)
        .overlay(alignment: .top) { StatusBarFade() }
        .foregroundStyle(Palette.text)
        .tint(Palette.signal)
        .preferredColorScheme(.dark)
        .onAppear { withAnimation(.easeOut(duration: 0.6)) { appeared = true } }
        .confirmationDialog("Forget this Pendant?", isPresented: $confirmForget, titleVisibility: .visible) {
            Button("Forget Pendant", role: .destructive, action: forget)
        } message: {
            Text("The app stops connecting to it. Captures already on this iPhone still go to your Mac.")
        }
    }

    private var background: some View {
        ZStack {
            Palette.ink
            RadialGradient(
                colors: [Palette.signal.opacity(snapshot.pendantPresent ? 0.13 : 0.0), .clear],
                center: UnitPoint(x: 0.5, y: 0.2),
                startRadius: 0,
                endRadius: 360
            )
            .animation(.easeOut(duration: 0.6), value: snapshot.pendantPresent)
        }
        .ignoresSafeArea()
    }

    private var hero: some View {
        VStack(spacing: 26) {
            ZStack {
                TickRing(fraction: snapshot.status.batteryPercent.map { Double($0) / 100 }, lit: heroLit)
                    .frame(width: 236, height: 236)
                VStack(spacing: 18) {
                    Waveform(active: snapshot.downloading, lit: heroLit)
                        .frame(height: 64)
                    Text(snapshot.status.batteryPercent.map { "\($0)%" } ?? "––")
                        .font(.system(size: 13, weight: .semibold, design: .monospaced))
                        .foregroundStyle(Palette.muted)
                        .padding(.top, 2)
                }
                .offset(y: 12)
            }
            .padding(.top, 18)
            .accessibilityElement()
            .accessibilityLabel(snapshot.status.batteryPercent.map { "Pendant battery \($0) percent" } ?? "Pendant")

            VStack(spacing: 8) {
                Text(stateTitle)
                    .font(.system(size: 34, weight: .bold))
                    .tracking(-0.8)
                    .multilineTextAlignment(.center)
                    .contentTransition(.opacity)
                Text(stateSentence)
                    .font(.subheadline)
                    .foregroundStyle(Palette.muted)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: 310)
            }
            .animation(.easeOut(duration: 0.3), value: snapshot.phase)
        }
        .frame(maxWidth: .infinity)
    }

    private var heroLit: Bool { snapshot.pendantPresent && !snapshot.recordingOff }

    private var tiles: some View {
        LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 10) {
            Tile(label: "Last sent", value: snapshot.lastDeliveredAt.map { $0.formatted(.relative(presentation: .named)) } ?? "Nothing yet")
            Tile(label: "Sent in total", value: snapshot.delivered == 0 ? "Nothing yet" : bytes(snapshot.deliveredBytes))
        }
    }

    private var actions: some View {
        let blocked = snapshot.phase == .bluetoothOff || snapshot.phase == .unauthorized
        return VStack(spacing: 18) {
            Button(action: syncNow) {
                Label("Sync now", systemImage: "arrow.triangle.2.circlepath")
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(Palette.ink)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 17)
                    .background(Capsule().fill(Palette.signal))
            }
            .buttonStyle(PressStyle())
            .disabled(blocked)
            .opacity(blocked ? 0.3 : 1)

            if snapshot.hasPendant {
                Button("Forget this Pendant") { confirmForget = true }
                    .font(.footnote.weight(.medium))
                    .foregroundStyle(Palette.muted)
            }
        }
        .padding(.top, 4)
    }

    private var stateTitle: String {
        if snapshot.recordingOff { return "Recording off" }
        return switch snapshot.phase {
        case .syncing: snapshot.downloading ? "Downloading" : "Connected"
        case .connecting: "Connecting"
        case .waitingForPendant: "Pendant away"
        case .searching: "Looking for your Pendant"
        case .bluetoothOff: "Bluetooth is off"
        case .unauthorized: "Bluetooth not allowed"
        }
    }

    private var stateSentence: String {
        if snapshot.recordingOff { return "The Pendant isn't recording anything. Turn it on below, or hold its button." }
        return switch snapshot.phase {
        case .syncing where snapshot.downloading:
            "Saving what it just heard. Each page is freed on the Pendant once it is safe on this iPhone."
        case .syncing:
            "New recordings arrive a few seconds after the Pendant makes them, even with the app in the background."
        case .connecting:
            "Setting up the link. The first time, iOS asks you to pair."
        case .waitingForPendant:
            "It reconnects by itself when the Pendant is back nearby, even with the app in the background."
        case .searching:
            "Keep the Pendant close. A blue light means it is ready to pair."
        case .bluetoothOff:
            "Turn Bluetooth on in Control Center to keep syncing."
        case .unauthorized:
            "Allow Bluetooth for Pendant in Settings → Privacy & Security → Bluetooth."
        }
    }
}

/// Pendant → iPhone → Mac, with the links lit while audio moves along them.
private struct FlowStrip: View {
    let snapshot: SyncSnapshot

    var body: some View {
        VStack(spacing: 18) {
            nodes
            if snapshot.status.connected, let left = snapshot.status.pagesOnPendant {
                SyncProgress(left: left, synced: snapshot.status.pagesThisConnection, lastPageAt: snapshot.status.lastPageAt)
            }
        }
        .padding(.vertical, 20)
        .padding(.horizontal, 12)
        .background(RoundedRectangle(cornerRadius: 26, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: 26, style: .continuous).strokeBorder(Palette.stroke, lineWidth: 1))
    }

    private var nodes: some View {
        HStack(alignment: .top, spacing: 0) {
            FlowNode(symbol: "waveform", title: "Pendant", value: pendantValue, detail: pendantDetail, lit: snapshot.pendantPresent)
            FlowLink(flowing: snapshot.downloading, lit: snapshot.pendantPresent)
            FlowNode(symbol: "iphone", title: "iPhone", value: phoneValue,
                     detail: snapshot.downloading ? "Receiving" : "Holding",
                     lit: snapshot.downloading || snapshot.waitingOnPhone > 0)
            FlowLink(flowing: snapshot.waitingOnPhone > 0 && snapshot.macReachable != false,
                     lit: snapshot.macReachable != false && snapshot.delivered > 0)
            FlowNode(symbol: "laptopcomputer", title: "Mac", value: "\(snapshot.delivered) sent",
                     detail: snapshot.macReachable == false ? "Unreachable" : "To journal",
                     lit: snapshot.delivered > 0 && snapshot.macReachable != false)
        }
    }

    private var pendantDetail: String {
        switch snapshot.phase {
        case .syncing: "In reach"
        case .connecting: "Connecting"
        case .searching: "Not found"
        case .waitingForPendant: "Away"
        case .bluetoothOff, .unauthorized: "No Bluetooth"
        }
    }

    private var pendantValue: String {
        guard snapshot.status.connected else { return "—" }
        guard let pages = snapshot.status.pagesOnPendant else { return "…" }
        return pages == 0 ? "All off" : "\(pages) pages"
    }

    private var phoneValue: String {
        if snapshot.status.bytesInOpenCapture > 0 { return bytes(snapshot.status.bytesInOpenCapture) }
        return "\(snapshot.waitingOnPhone) waiting"
    }
}

/// How much of what was on the Pendant at connect has come off it: pages left, and the share synced.
private struct SyncProgress: View {
    let left: Int
    let synced: Int
    let lastPageAt: Date?

    private var total: Int { left + synced }
    private var fraction: Double { total == 0 ? 1 : Double(synced) / Double(total) }

    var body: some View {
        VStack(spacing: 10) {
            Rectangle().fill(Palette.stroke).frame(height: 1)
            HStack(spacing: 8) {
                if left > 0 {
                    Text("\(left) of \(total) left")
                        .foregroundStyle(Palette.text.opacity(0.85))
                    Spacer(minLength: 8)
                    Text(fraction, format: .percent.precision(.fractionLength(0)))
                        .foregroundStyle(Palette.signal)
                } else {
                    Label("All synced", systemImage: "checkmark")
                        .foregroundStyle(Palette.signal)
                    Spacer(minLength: 8)
                    if let lastPageAt {
                        Text("Last page \(lastPage(lastPageAt))")
                            .foregroundStyle(Palette.muted)
                    }
                }
            }
            .font(.system(size: 13, weight: .medium, design: .monospaced))
            .contentTransition(.numericText())
            .lineLimit(1)
            .minimumScaleFactor(0.8)
            if left > 0 {
                ProgressView(value: fraction)
                    .tint(Palette.signal)
                    .shadow(color: Palette.signal.opacity(0.4), radius: 6)
            }
        }
        .padding(.horizontal, 8)
        .animation(.easeOut(duration: 0.3), value: left)
        .accessibilityElement(children: .combine)
    }

    private func lastPage(_ date: Date) -> String {
        Calendar.current.isDateInToday(date)
            ? date.formatted(date: .omitted, time: .shortened)
            : date.formatted(.dateTime.month(.abbreviated).day().hour().minute())
    }
}

private struct FlowNode: View {
    let symbol: String
    let title: String
    let value: String
    let detail: String
    let lit: Bool

    var body: some View {
        VStack(spacing: 10) {
            ZStack {
                Circle().fill(lit ? Palette.signal.opacity(0.14) : Color.white.opacity(0.04))
                Circle().strokeBorder(lit ? Palette.signal.opacity(0.7) : Palette.stroke, lineWidth: 1.2)
                Image(systemName: symbol)
                    .font(.system(size: 20, weight: .medium))
                    .foregroundStyle(lit ? Palette.signal : Palette.muted)
            }
            .frame(width: 54, height: 54)
            .shadow(color: lit ? Palette.signal.opacity(0.35) : .clear, radius: 12)

            VStack(spacing: 3) {
                Text(title)
                    .font(.system(size: 15, weight: .semibold))
                Text(value)
                    .font(.system(size: 13, weight: .medium, design: .monospaced))
                    .foregroundStyle(lit ? Palette.signal : Palette.text.opacity(0.8))
                    .contentTransition(.numericText())
                Text(detail)
                    .font(.caption2)
                    .foregroundStyle(Palette.muted)
            }
            .lineLimit(1)
            .minimumScaleFactor(0.8)
        }
        .frame(width: 88)
        .animation(.easeOut(duration: 0.4), value: lit)
        .accessibilityElement(children: .combine)
    }
}

private struct FlowLink: View {
    let flowing: Bool
    let lit: Bool
    @State private var phase: CGFloat = 0

    var body: some View {
        GeometryReader { geo in
            Path { p in
                p.move(to: CGPoint(x: 0, y: geo.size.height / 2))
                p.addLine(to: CGPoint(x: geo.size.width, y: geo.size.height / 2))
            }
            .stroke(
                flowing || lit ? Palette.signal.opacity(flowing ? 1 : 0.45) : Palette.faint,
                style: StrokeStyle(lineWidth: 2, lineCap: .round, dash: flowing ? [3, 7] : [], dashPhase: phase)
            )
        }
        .frame(height: 54)
        .padding(.horizontal, 2)
        .task(id: flowing) {
            phase = 0
            guard flowing else { return }
            withAnimation(.linear(duration: 0.8).repeatForever(autoreverses: false)) { phase = -20 }
        }
    }
}

/// Battery as a watch bezel: one tick per 1/72 of a charge, filled clockwise from the top.
private struct TickRing: View {
    let fraction: Double?
    let lit: Bool

    var body: some View {
        Canvas { context, size in draw(in: &context, size: size) }
            .shadow(color: lit ? Palette.signal.opacity(0.35) : .clear, radius: 10)
    }

    private func draw(in context: inout GraphicsContext, size: CGSize) {
        let count = 72
        let center = CGPoint(x: size.width / 2, y: size.height / 2)
        let outer: CGFloat = min(size.width, size.height) / 2 - 2
        let filled = Int(((fraction ?? 0) * Double(count)).rounded())
        let on: Color = lit ? Palette.signal : Color.white.opacity(0.55)
        for i in 0..<count {
            let angle: Double = Double(i) / Double(count) * 2 * .pi - .pi / 2
            let long = i % 6 == 0
            let inner: CGFloat = outer - (long ? 16 : 10)
            let dx = CGFloat(cos(angle)), dy = CGFloat(sin(angle))
            var tick = Path()
            tick.move(to: CGPoint(x: center.x + dx * inner, y: center.y + dy * inner))
            tick.addLine(to: CGPoint(x: center.x + dx * outer, y: center.y + dy * outer))
            let style = StrokeStyle(lineWidth: long ? 3 : 2.2, lineCap: .round)
            context.stroke(tick, with: .color(i < filled ? on : Palette.faint), style: style)
        }
    }
}

/// Five bars that move only while audio is coming off the Pendant.
private struct Waveform: View {
    let active: Bool
    let lit: Bool
    private let shape: [CGFloat] = [0.34, 0.62, 1.0, 0.7, 0.42]

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 30, paused: !active)) { timeline in
            let t = timeline.date.timeIntervalSinceReferenceDate
            HStack(spacing: 8) {
                ForEach(shape.indices, id: \.self) { i in
                    Capsule()
                        .fill(lit ? Palette.signal : Color.white.opacity(0.28))
                        .frame(width: 8, height: barHeight(i, at: t))
                }
            }
            .frame(height: 64)
        }
        .shadow(color: lit ? Palette.signal.opacity(0.5) : .clear, radius: 14)
    }

    private func barHeight(_ i: Int, at t: TimeInterval) -> CGFloat {
        let phase: Double = t * 3.2 + Double(i) * 1.1
        let wobble: Double = active ? 0.45 + 0.55 * abs(sin(phase)) : 1
        return max(8, 64 * shape[i] * CGFloat(wobble))
    }
}

/// Keeps scrolled content from running under the clock and Dynamic Island.
private struct StatusBarFade: View {
    var body: some View {
        GeometryReader { geo in
            LinearGradient(colors: [Palette.ink, Palette.ink, Palette.ink.opacity(0)], startPoint: .top, endPoint: .bottom)
                .frame(height: geo.safeAreaInsets.top + 28)
                .offset(y: -geo.safeAreaInsets.top)
        }
        .allowsHitTesting(false)
    }
}

private struct Tile: View {
    let label: String
    let value: String

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(label)
                .font(.caption.weight(.medium))
                .foregroundStyle(Palette.muted)
            Text(value)
                .font(.system(size: 19, weight: .semibold))
                .tracking(-0.3)
                .monospacedDigit()
                .lineLimit(1)
                .minimumScaleFactor(0.7)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(16)
        .background(RoundedRectangle(cornerRadius: 20, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: 20, style: .continuous).strokeBorder(Palette.stroke, lineWidth: 1))
        .accessibilityElement(children: .combine)
    }
}

struct ErrorNote: View {
    let text: String

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.system(size: 15))
                .foregroundStyle(Palette.alert)
                .padding(.top, 1)
            Text(text)
                .font(.subheadline)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 20, style: .continuous).fill(Palette.alert.opacity(0.12)))
        .overlay(RoundedRectangle(cornerRadius: 20, style: .continuous).strokeBorder(Palette.alert.opacity(0.3), lineWidth: 1))
    }
}

private struct EventLog: View {
    let lines: [String]
    @State private var open = false

    var body: some View {
        DisclosureGroup(isExpanded: $open) {
            VStack(alignment: .leading, spacing: 5) {
                ForEach(lines, id: \.self) { line in
                    Text(line)
                        .font(.system(.caption2, design: .monospaced))
                        .foregroundStyle(Palette.muted)
                        .textSelection(.enabled)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.top, 10)
        } label: {
            Text("Bluetooth log")
                .font(.footnote.weight(.medium))
                .foregroundStyle(Palette.muted)
        }
        .tint(Palette.muted)
    }
}

struct PressStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed ? 0.97 : 1)
            .brightness(configuration.isPressed ? -0.08 : 0)
            .animation(.spring(duration: 0.2), value: configuration.isPressed)
    }
}

private extension View {
    /// Plays once on open: each section rises into place a beat after the one before.
    func reveal(_ shown: Bool, order: Int) -> some View {
        opacity(shown ? 1 : 0)
            .offset(y: shown ? 0 : 12)
            .animation(.easeOut(duration: 0.5).delay(Double(order) * 0.07), value: shown)
    }
}

private func bytes(_ count: Int) -> String {
    ByteCountFormatter.string(fromByteCount: Int64(count), countStyle: .file)
}
