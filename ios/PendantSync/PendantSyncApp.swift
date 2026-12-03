import BackgroundTasks
import SwiftUI
import UIKit

final class AppDelegate: NSObject, UIApplicationDelegate {
    @MainActor static weak var store: CaptureStore?

    func application(_ application: UIApplication, handleEventsForBackgroundURLSession identifier: String,
                     completionHandler: @escaping () -> Void) {
        MainActor.assumeIsolated { Self.store?.backgroundEventsDone = completionHandler }
    }
}

@main
struct PendantSyncApp: App {
    static let refreshTaskID = Bundle.main.bundleIdentifier! + ".refresh"

    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var store: CaptureStore
    @StateObject private var link: PendantLink
    @Environment(\.scenePhase) private var scenePhase
    @AppStorage(ReceiverSettings.key) private var receiverAddress = ""
    @AppStorage("tab") private var tab = "journal"

    init() {
        let store = CaptureStore()
        let link = PendantLink(store: store)
        AppDelegate.store = store
        _store = StateObject(wrappedValue: store)
        _link = StateObject(wrappedValue: link)
        BGTaskScheduler.shared.register(forTaskWithIdentifier: Self.refreshTaskID, using: nil) { task in
            Self.scheduleRefresh()
            Task { @MainActor in
                link.wake()
                try? await Task.sleep(for: .seconds(20))
                link.wake()
                task.setTaskCompleted(success: true)
            }
        }
    }

    var body: some Scene {
        WindowGroup {
            Group {
                if let receiver = ReceiverSettings.url(for: receiverAddress) {
                    TabView(selection: $tab) {
                        JournalView(receiver: receiver)
                            .id(receiver)
                            .tabItem { Label("Journal", systemImage: "text.quote") }
                            .tag("journal")
                        SyncView(link: link, store: store)
                            .tabItem { Label("Pendant", systemImage: "waveform") }
                            .tag("pendant")
                        ReceiverSettings()
                            .tabItem { Label("Mac", systemImage: "desktopcomputer") }
                            .tag("mac")
                    }
                } else {
                    ReceiverSettings()
                }
            }
            .onChange(of: receiverAddress) { _, _ in
                if link.knownPendant == nil { tab = "pendant" }
                link.startBluetooth()
                link.wake()
            }
            .tint(Palette.signal)
            .preferredColorScheme(.dark)
        }
        .onChange(of: scenePhase) { _, phase in
            link.wake()
            if phase == .background { Self.scheduleRefresh() }
        }
    }

    static func scheduleRefresh() {
        let request = BGAppRefreshTaskRequest(identifier: refreshTaskID)
        request.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(request)
    }
}
