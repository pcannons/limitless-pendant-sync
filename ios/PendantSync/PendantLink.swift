import CoreBluetooth
import Foundation
import OSLog
import PendantKit
import UIKit

enum LightLevel: String, CaseIterable, Identifiable {
    case dim, half, full
    var id: String { rawValue }
    var title: String {
        switch self {
        case .dim: "Dim"
        case .half: "Half"
        case .full: "Full"
        }
    }

    func brightness(full: Int) -> Int {
        switch self {
        case .dim: max(1, full / 5)
        case .half: max(1, full / 2)
        case .full: full
        }
    }
}

/// Owns the Bluetooth connection to the Pendant and keeps it alive in the
/// background: a pending connect never times out, state restoration relaunches
/// the app, and every notification gives the engine a chance to run.
@MainActor
final class PendantLink: NSObject, ObservableObject {
    static let service = CBUUID(string: "632de001-604c-446b-a80f-7963e950f3fb")
    static let writeChar = CBUUID(string: "632de002-604c-446b-a80f-7963e950f3fb")
    static let notifyChar = CBUUID(string: "632de003-604c-446b-a80f-7963e950f3fb")
    private static let restoreID = "pendant-sync-central"
    private static let savedPeripheralKey = "pendantPeripheralID"
    private static let captureIdleClose: TimeInterval = 10
    /// A long recording goes to the Mac in 2-minute pieces, so its first words aren't held back for 10 minutes.
    private static let captureMaxAge: TimeInterval = 120

    enum Phase: Equatable {
        case bluetoothOff
        case unauthorized
        case searching
        case waitingForPendant
        case connecting
        case syncing
    }

    @Published private(set) var phase: Phase = .searching
    @Published private(set) var status = PendantStatus()
    @Published private(set) var events: [String] = []
    @Published var dimAtNight = UserDefaults.standard.bool(forKey: "dimAtNight") {
        didSet { UserDefaults.standard.set(dimAtNight, forKey: "dimAtNight"); applyLight() }
    }
    @Published private(set) var lightLevel = LightLevel(rawValue: UserDefaults.standard.string(forKey: "lightLevel") ?? "") ?? .full
    @Published private(set) var knownPendant: UUID? = UserDefaults.standard.string(forKey: savedPeripheralKey).flatMap(UUID.init)

    let store: CaptureStore
    private let engine: SyncEngine
    private var central: CBCentralManager!
    private var peripheral: CBPeripheral?
    private var writeCharacteristic: CBCharacteristic?
    private var closeTimer: Timer?
    private var heartbeat: Timer?
    private var backgroundTask: UIBackgroundTaskIdentifier = .invalid
    private var lastLightSent: (target: Int, at: Date)?

    init(store: CaptureStore) {
        self.store = store
        engine = SyncEngine(
            captureDirectory: store.captureDirectory,
            closeCaptureAfterIdle: Self.captureIdleClose,
            restartDownloadAfterIdle: 300,
            maxCaptureAge: Self.captureMaxAge
        )
        super.init()
        engine.write = { [weak self] data in self?.send(data) }
        engine.statusChanged = { [weak self] status in
            guard let self else { return }
            let switched = status.recording != self.status.recording && self.status.recording != nil
            self.status = status
            self.store.publishStatus(status)
            if switched, let state = status.recording { self.note("Recording: \(state.rawValue)") }
            self.rememberFullBrightness(status.lightBrightness)
            self.applyLight()
        }
        engine.captureFinished = { [weak self] _ in
            self?.store.deliverPending()
            self?.endBackgroundTask()
        }
        if ReceiverSettings.savedURL != nil { startBluetooth() }
    }

    func startBluetooth() {
        guard central == nil else { return }
        central = CBCentralManager(
            delegate: self,
            queue: nil,
            options: [CBCentralManagerOptionRestoreIdentifierKey: Self.restoreID]
        )
        heartbeat = Timer.scheduledTimer(withTimeInterval: 10, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.wake() }
        }
    }

    /// Any wake-up (foreground, background refresh, notification) runs this.
    func wake() {
        engine.tick()
        applyLight()
        store.deliverPending()
        if central?.state == .poweredOn, peripheral?.state != .connected { connectOrScan() }
    }

    func syncNow() {
        engine.closeCapture()
        store.deliverPending()
        if let peripheral, peripheral.state == .connected, writeCharacteristic != nil {
            engine.didConnect(
                identifier: peripheral.identifier.uuidString,
                maxWriteLength: peripheral.maximumWriteValueLength(for: .withResponse)
            )
        } else {
            connectOrScan()
        }
    }

    func setRecording(_ on: Bool) {
        note(on ? "Turning recording on" : "Turning recording off")
        engine.setRecording(on)
    }

    func setQuietBeforeStop(seconds: Int) {
        note("Quiet before a recording ends: \(seconds) s")
        engine.setQuietBeforeStop(milliseconds: seconds * 1000)
    }

    func setLightLevel(_ level: LightLevel) {
        lightLevel = level
        UserDefaults.standard.set(level.rawValue, forKey: "lightLevel")
        applyLight()
    }

    /// The brightness the Pendant came with, the top of the scale the app offers.
    var fullBrightness: Int? {
        let saved = UserDefaults.standard.integer(forKey: "fullBrightness")
        return saved > 0 ? saved : nil
    }

    private func rememberFullBrightness(_ brightness: Int?) {
        guard fullBrightness == nil, let brightness, brightness > 0 else { return }
        UserDefaults.standard.set(brightness, forKey: "fullBrightness")
    }

    private func applyLight(now: Date = Date()) {
        guard status.connected, let full = fullBrightness, let current = status.lightBrightness else { return }
        let hour = Calendar.current.component(.hour, from: now)
        let night = dimAtNight && (hour >= 22 || hour < 7)
        let target = (night ? LightLevel.dim : lightLevel).brightness(full: full)
        guard target != current else { return }
        if let last = lastLightSent, last.target == target, now.timeIntervalSince(last.at) < 120 { return }
        lastLightSent = (target, now)
        note("Light brightness \(current) → \(target)")
        engine.setLightBrightness(target)
    }

    func forgetPendant() {
        if let peripheral { central.cancelPeripheralConnection(peripheral) }
        peripheral = nil
        writeCharacteristic = nil
        UserDefaults.standard.removeObject(forKey: Self.savedPeripheralKey)
        knownPendant = nil
        connectOrScan()
    }

    private static let log = Logger(subsystem: Bundle.main.bundleIdentifier!, category: "ble")

    func note(_ event: String) {
        Self.log.notice("PSYNC \(event, privacy: .public)")
        let time = Date().formatted(date: .omitted, time: .standard)
        events = Array(([("\(time)  \(event)")] + events).prefix(12))
    }

    private func connectOrScan() {
        if let id = knownPendant, let known = central.retrievePeripherals(withIdentifiers: [id]).first {
            note("Reconnecting to saved Pendant")
            attach(known)
            return
        }
        if let connected = central.retrieveConnectedPeripherals(withServices: [Self.service]).first {
            note("Pendant already connected to iOS")
            attach(connected)
            return
        }
        phase = .searching
        if !central.isScanning {
            note("Scanning for Pendant")
            central.scanForPeripherals(withServices: [Self.service])
        }
    }

    private func attach(_ p: CBPeripheral) {
        peripheral = p
        p.delegate = self
        if knownPendant != p.identifier {
            knownPendant = p.identifier
            UserDefaults.standard.set(p.identifier.uuidString, forKey: Self.savedPeripheralKey)
        }
        switch p.state {
        case .connected:
            phase = .connecting
            p.discoverServices([Self.service])
        case .connecting:
            phase = .waitingForPendant
        default:
            phase = .waitingForPendant
            central.connect(p)
        }
    }

    private func send(_ data: Data) {
        guard let peripheral, let writeCharacteristic, peripheral.state == .connected else { return }
        peripheral.writeValue(data, for: writeCharacteristic, type: .withResponse)
    }

    private func pageArrived() {
        beginBackgroundTask()
        closeTimer?.invalidate()
        closeTimer = Timer.scheduledTimer(withTimeInterval: Self.captureIdleClose + 1, repeats: false) { [weak self] _ in
            Task { @MainActor in
                self?.engine.tick()
                self?.endBackgroundTask()
            }
        }
    }

    private func beginBackgroundTask() {
        guard backgroundTask == .invalid else { return }
        backgroundTask = UIApplication.shared.beginBackgroundTask(withName: "pendant-capture") { [weak self] in
            Task { @MainActor in
                self?.engine.closeCapture()
                self?.endBackgroundTask()
            }
        }
    }

    private func endBackgroundTask() {
        guard backgroundTask != .invalid else { return }
        UIApplication.shared.endBackgroundTask(backgroundTask)
        backgroundTask = .invalid
    }
}

extension PendantLink: CBCentralManagerDelegate {
    nonisolated func centralManager(_ central: CBCentralManager, willRestoreState dict: [String: Any]) {
        let restored = (dict[CBCentralManagerRestoredStatePeripheralsKey] as? [CBPeripheral])?.first
        MainActor.assumeIsolated {
            if let restored { self.peripheral = restored; restored.delegate = self }
        }
    }

    nonisolated func centralManagerDidUpdateState(_ central: CBCentralManager) {
        MainActor.assumeIsolated {
            note("Bluetooth state \(central.state.rawValue)")
            switch central.state {
            case .poweredOn:
                if let peripheral { attach(peripheral) } else { connectOrScan() }
            case .unauthorized:
                phase = .unauthorized
            default:
                phase = .bluetoothOff
                engine.didDisconnect()
            }
        }
    }

    nonisolated func centralManager(_ central: CBCentralManager, didDiscover p: CBPeripheral,
                                    advertisementData: [String: Any], rssi RSSI: NSNumber) {
        MainActor.assumeIsolated {
            note("Found \(p.name ?? "device") RSSI \(RSSI)")
            central.stopScan()
            attach(p)
        }
    }

    nonisolated func centralManager(_ central: CBCentralManager, didConnect p: CBPeripheral) {
        MainActor.assumeIsolated {
            note("Connected")
            phase = .connecting
            p.discoverServices([Self.service])
        }
    }

    nonisolated func centralManager(_ central: CBCentralManager, didFailToConnect p: CBPeripheral, error: Error?) {
        MainActor.assumeIsolated {
            note("Connect failed: \(error?.localizedDescription ?? "unknown")")
            phase = .waitingForPendant
            central.connect(p)
        }
    }

    nonisolated func centralManager(_ central: CBCentralManager, didDisconnectPeripheral p: CBPeripheral, error: Error?) {
        MainActor.assumeIsolated {
            note("Disconnected: \(error?.localizedDescription ?? "no error")")
            writeCharacteristic = nil
            engine.didDisconnect()
            phase = .waitingForPendant
            if knownPendant == p.identifier { central.connect(p) }
        }
    }
}

extension PendantLink: CBPeripheralDelegate {
    nonisolated func peripheral(_ p: CBPeripheral, didDiscoverServices error: Error?) {
        MainActor.assumeIsolated {
            note("Services: \(error?.localizedDescription ?? "\(p.services?.count ?? 0) found")")
            guard let service = p.services?.first(where: { $0.uuid == Self.service }) else { return }
            p.discoverCharacteristics([Self.writeChar, Self.notifyChar], for: service)
        }
    }

    nonisolated func peripheral(_ p: CBPeripheral, didDiscoverCharacteristicsFor service: CBService, error: Error?) {
        MainActor.assumeIsolated {
            note("Characteristics: \(error?.localizedDescription ?? "\(service.characteristics?.count ?? 0) found")")
            for c in service.characteristics ?? [] {
                if c.uuid == Self.writeChar { writeCharacteristic = c }
                if c.uuid == Self.notifyChar { p.setNotifyValue(true, for: c) }
            }
        }
    }

    nonisolated func peripheral(_ p: CBPeripheral, didUpdateNotificationStateFor c: CBCharacteristic, error: Error?) {
        MainActor.assumeIsolated {
            note("Notify on: \(c.isNotifying) \(error?.localizedDescription ?? "")")
            if let error { store.note(error: "Pairing or notify failed: \(error.localizedDescription)") }
            guard c.uuid == Self.notifyChar, c.isNotifying else { return }
            phase = .syncing
            engine.didConnect(
                identifier: p.identifier.uuidString,
                maxWriteLength: p.maximumWriteValueLength(for: .withResponse)
            )
        }
    }

    nonisolated func peripheral(_ p: CBPeripheral, didUpdateValueFor c: CBCharacteristic, error: Error?) {
        let value = c.value
        MainActor.assumeIsolated {
            guard c.uuid == Self.notifyChar, let value else { return }
            engine.tick()
            let pagesBefore = engine.status.pagesThisConnection
            engine.didReceive(notification: value)
            if engine.status.pagesThisConnection != pagesBefore {
                pageArrived()
                if engine.status.pagesThisConnection % 25 == 1 { note("Pages this connection: \(engine.status.pagesThisConnection)") }
            }
        }
    }

    nonisolated func peripheral(_ p: CBPeripheral, didWriteValueFor c: CBCharacteristic, error: Error?) {
        guard let error else { return }
        let message = (error as NSError).code == CBATTError.insufficientAuthentication.rawValue
            || (error as NSError).code == CBATTError.insufficientEncryption.rawValue
            ? "The Pendant may be paired with another device. Save its recordings before resetting it to pair again."
            : error.localizedDescription
        MainActor.assumeIsolated {
            note("Write failed: \(error.localizedDescription)")
            store.note(error: message)
        }
    }
}
