import PendantKit
import SwiftUI

/// The Pendant's microphone switch, the same one its button flips.
struct RecordingCard: View {
    let snapshot: SyncSnapshot
    let set: (Bool) -> Void

    private var state: RecordingState? { snapshot.status.connected ? snapshot.status.recording : nil }
    private var on: Bool { state != .off }

    var body: some View {
        HStack(spacing: 14) {
            ZStack {
                Circle().fill(on && state != nil ? Palette.signal.opacity(0.14) : Color.white.opacity(0.05))
                Image(systemName: on ? "mic.fill" : "mic.slash.fill")
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(on && state != nil ? Palette.signal : Palette.muted)
            }
            .frame(width: 44, height: 44)
            VStack(alignment: .leading, spacing: 3) {
                Text("Recording")
                    .font(.system(size: 17, weight: .semibold))
                HStack(spacing: 6) {
                    if state == .recording {
                        Circle().fill(Palette.signal).frame(width: 6, height: 6)
                    }
                    Text(detail)
                        .font(.subheadline)
                        .foregroundStyle(Palette.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 8)
            Toggle("Recording", isOn: Binding(get: { on }, set: set))
                .labelsHidden()
                .tint(Palette.signal)
                .disabled(state == nil)
        }
        .padding(16)
        .background(RoundedRectangle(cornerRadius: 22, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous)
            .strokeBorder(state == .off ? Palette.alert.opacity(0.35) : Palette.stroke, lineWidth: 1))
        .animation(.easeOut(duration: 0.25), value: state)
        .accessibilityElement(children: .combine)
    }

    private var detail: String {
        switch state {
        case .recording: "On · hearing speech now"
        case .listening: "On · waiting for speech"
        case .off: "Off · nothing is being recorded"
        case nil: snapshot.status.connected ? "Reading the Pendant…" : "Connect to switch it here. The button works any time."
        }
    }
}

/// Charge, what it's doing, and today's line from the Mac's record of the Pendant's own battery readings.
struct BatteryCard: View {
    let status: PendantStatus
    let today: DayEvents?

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Battery")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(Palette.muted)
                    Text(status.batteryPercent.map { "\($0)%" } ?? "Not read yet")
                        .font(.system(size: 30, weight: .semibold, design: .monospaced))
                        .tracking(-0.6)
                }
                Spacer(minLength: 8)
                VStack(alignment: .trailing, spacing: 4) {
                    Text(primary)
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(status.charging == true ? Palette.signal : Palette.text)
                    if let secondary {
                        Text(secondary)
                            .font(.system(size: 12, weight: .medium, design: .monospaced))
                            .foregroundStyle(Palette.muted)
                    }
                }
            }
            if let points = today?.battery, points.count > 2 {
                BatteryLine(points: points)
                    .frame(height: 54)
                HStack {
                    Text("12 am")
                    Spacer()
                    Text("Now")
                }
                .font(.system(size: 11, weight: .medium, design: .monospaced))
                .foregroundStyle(Palette.muted)
            }
        }
        .padding(16)
        .background(RoundedRectangle(cornerRadius: 22, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous).strokeBorder(Palette.stroke, lineWidth: 1))
        .accessibilityElement(children: .combine)
    }

    private var primary: String {
        if status.charging == true { return "Charging" }
        if let rate = today?.drainPerHour(), let percent = status.batteryPercent ?? today?.battery.last?.percent {
            let hours = Double(percent) / rate
            return hours >= 1 ? "About \(Int(hours.rounded())) h left" : "Under an hour left"
        }
        return status.connected ? "On battery" : "—"
    }

    private var secondary: String? {
        let parts = [
            status.batteryMilliamps.map { $0 < 0 ? "\(-$0) mA out" : "\($0) mA in" },
            status.batteryCelsius.map { "\($0) °C" },
        ].compactMap { $0 }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }
}

private struct BatteryLine: View {
    let points: [DayEvents.Battery]

    var body: some View {
        GeometryReader { geo in
            let start = Calendar.current.startOfDay(for: points[0].at)
            let span = max(3600, (points.last?.at ?? start).timeIntervalSince(start))
            let place = { (p: DayEvents.Battery) in
                CGPoint(x: geo.size.width * p.at.timeIntervalSince(start) / span,
                        y: geo.size.height * (1 - CGFloat(p.percent) / 100))
            }
            let line = Path { path in
                for (i, p) in points.enumerated() {
                    i == 0 ? path.move(to: place(p)) : path.addLine(to: place(p))
                }
            }
            ZStack {
                ForEach([0.25, 0.5, 0.75], id: \.self) { f in
                    Path { $0.move(to: CGPoint(x: 0, y: geo.size.height * f)); $0.addLine(to: CGPoint(x: geo.size.width, y: geo.size.height * f)) }
                        .stroke(Palette.stroke, lineWidth: 1)
                }
                Path { path in
                    path.addPath(line)
                    path.addLine(to: CGPoint(x: place(points.last!).x, y: geo.size.height))
                    path.addLine(to: CGPoint(x: place(points[0]).x, y: geo.size.height))
                    path.closeSubpath()
                }
                .fill(LinearGradient(colors: [Palette.signal.opacity(0.22), .clear], startPoint: .top, endPoint: .bottom))
                line.stroke(Palette.signal, style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
            }
        }
        .accessibilityHidden(true)
    }
}

/// What the Pendant lets an app change that you can notice: when a recording ends, and its light.
struct SettingsCard: View {
    let snapshot: SyncSnapshot
    let controls: PendantControls

    private static let quietChoices = [2, 3, 5, 8, 12, 20, 30]
    private var connected: Bool { snapshot.status.connected }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Pendant settings")
                .font(.caption.weight(.medium))
                .foregroundStyle(Palette.muted)
                .padding(.bottom, 6)
            row("Ends a recording after") {
                Menu {
                    Picker("Quiet", selection: Binding(get: { quietSeconds ?? 0 }, set: controls.setQuietBeforeStop)) {
                        ForEach(choices, id: \.self) { Text("\($0) s of quiet").tag($0) }
                    }
                } label: {
                    value(quietSeconds.map { "\($0) s quiet" } ?? "—")
                }
                .disabled(!connected || quietSeconds == nil)
            }
            divider
            row("Light") {
                Picker("Light", selection: Binding(get: { snapshot.settings.lightLevel }, set: controls.setLightLevel)) {
                    ForEach(LightLevel.allCases) { Text($0.title).tag($0) }
                }
                .pickerStyle(.segmented)
                .frame(width: 168)
                .disabled(!snapshot.settings.lightAdjustable)
            }
            divider
            row("Dim at night", note: "10 pm to 7 am") {
                Toggle("Dim at night", isOn: Binding(get: { snapshot.settings.dimAtNight }, set: controls.setDimAtNight))
                    .labelsHidden()
                    .tint(Palette.signal)
                    .disabled(!snapshot.settings.lightAdjustable)
            }
            divider
            row("Firmware") {
                value(snapshot.status.firmware.flatMap { $0.split(separator: " ").first.map(String.init) } ?? "—", muted: true)
            }
            if !connected {
                Text("Changes go to the Pendant while it's connected.")
                    .font(.footnote)
                    .foregroundStyle(Palette.muted)
                    .padding(.top, 10)
            }
        }
        .padding(16)
        .background(RoundedRectangle(cornerRadius: 22, style: .continuous).fill(Palette.surface))
        .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous).strokeBorder(Palette.stroke, lineWidth: 1))
    }

    private var quietSeconds: Int? { snapshot.status.quietBeforeStopMs.map { Int((Double($0) / 1000).rounded()) } }

    private var choices: [Int] { Array(Set(Self.quietChoices + [quietSeconds].compactMap { $0 })).sorted() }

    private var divider: some View { Rectangle().fill(Palette.stroke).frame(height: 1) }

    private func row<Trailing: View>(_ title: String, note: String? = nil, @ViewBuilder trailing: () -> Trailing) -> some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: 16))
                if let note {
                    Text(note).font(.caption).foregroundStyle(Palette.muted)
                }
            }
            Spacer(minLength: 8)
            trailing()
        }
        .frame(minHeight: 50)
        .opacity(connected || title == "Firmware" ? 1 : 0.5)
    }

    private func value(_ text: String, muted: Bool = false) -> some View {
        Text(text)
            .font(.system(size: 15, weight: .medium, design: .monospaced))
            .foregroundStyle(muted ? Palette.muted : Palette.signal)
            .lineLimit(1)
    }
}
