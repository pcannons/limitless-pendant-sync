import AppKit
import ServiceManagement
import WebKit

private let uiPort = ProcessInfo.processInfo.environment["PENDANT_UI_PORT"] ?? "8766"
let home = URL(string: "http://localhost:\(uiPort)/")!
let apiBase = URL(string: "http://127.0.0.1:\(uiPort)/")!
/// Where `macos/build.sh` was run. A program built without it has none unless the environment names one.
let repoDir = (ProcessInfo.processInfo.environment["PENDANT_REPO_DIR"]
    ?? Bundle.main.object(forInfoDictionaryKey: "PendantRepoDir") as? String)
    .flatMap { $0.isEmpty ? nil : URL(fileURLWithPath: $0) }

/// Only the journal itself stays in the app's window; any other address, another local port included, opens in the browser.
func isJournal(_ url: URL) -> Bool {
    [home, apiBase].contains { $0.scheme == url.scheme?.lowercased() && $0.host == url.host && $0.port == url.port }
}

final class PageView: NSObject, WKNavigationDelegate, WKUIDelegate {
    let web: WKWebView
    var onUnreachable: (() -> Void)?
    private(set) var showsJournal = false
    private var destination: URL
    private var waiting: JournalServer.State?

    init(url: URL, handler: WKScriptMessageHandler?) {
        destination = url
        let config = WKWebViewConfiguration()
        if let handler { config.userContentController.add(handler, name: "pendant") }
        web = WKWebView(frame: .zero, configuration: config)
        super.init()
        web.navigationDelegate = self
        web.uiDelegate = self
        web.setValue(false, forKey: "drawsBackground")
        web.underPageBackgroundColor = .black
    }

    func open(_ url: URL) {
        destination = url
        if showsJournal { web.load(URLRequest(url: url)) }
    }

    /// The journal once its server answers, the waiting screen until then. A journal already on screen stays while the server restarts.
    func show(_ state: JournalServer.State) {
        if state == .ready {
            guard !showsJournal else { return }
            showsJournal = true
            waiting = nil
            web.load(URLRequest(url: destination))
        } else if !showsJournal, waiting != state {
            waiting = state
            web.loadHTMLString(waitingPage(state), baseURL: home)
        }
    }

    func webView(_ webView: WKWebView,
                 decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = navigationAction.request.url,
           let scheme = url.scheme?.lowercased(),
           (scheme == "http" || scheme == "https"),
           !isJournal(url) {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView,
                 createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction,
                 windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url,
           let scheme = url.scheme?.lowercased(),
           (scheme == "http" || scheme == "https") {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        guard (error as NSError).code != NSURLErrorCancelled else { return }
        showsJournal = false
        waiting = nil
        onUnreachable?()
    }
}

/// The page fills the window under the hidden title bar and swallows clicks there, so this strip stands in for the title bar.
final class TitlebarDragView: NSView {
    override var mouseDownCanMoveWindow: Bool { false }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }

    override func mouseDown(with event: NSEvent) {
        guard let window else { return }
        guard event.clickCount == 2 else { return window.performDrag(with: event) }
        switch UserDefaults.standard.string(forKey: "AppleActionOnDoubleClick") {
        case "Minimize": window.performMiniaturize(nil)
        case "None": break
        default: window.performZoom(nil)
        }
    }

    static func cover(_ page: NSView, in window: NSWindow) {
        let content = NSView()
        let strip = TitlebarDragView()
        page.autoresizingMask = [.width, .height]
        strip.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(page)
        content.addSubview(strip)
        window.contentView = content
        window.initialFirstResponder = page
        guard let belowTitlebar = window.contentLayoutGuide as? NSLayoutGuide else { return }
        NSLayoutConstraint.activate([
            strip.topAnchor.constraint(equalTo: content.topAnchor),
            strip.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            strip.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            strip.bottomAnchor.constraint(equalTo: belowTitlebar.topAnchor),
        ])
    }
}

final class App: NSObject, NSApplicationDelegate, WKScriptMessageHandler, NSMenuDelegate, NSPopoverDelegate {
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    let popover = NSPopover()
    /// With two displays macOS moves the icon's button from one menu bar to the other as focus changes. A popover attached to the button jumps along and blinks between the displays, so it hangs from this window, which stays where the icon was clicked.
    private let popoverAnchor: NSWindow = {
        let window = NSWindow(contentRect: .zero, styleMask: .borderless, backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = false
        window.ignoresMouseEvents = true
        window.level = .statusBar
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle, .transient]
        window.contentView = NSView()
        return window
    }()
    var page: PageView!
    var window: NSWindow?
    var windowPage: PageView?
    var countTimer: Timer?
    var launchedAtLogin = false
    private var closeStarted: TimeInterval = 0
    let mac = MacRecorder(serverBase: apiBase)
    let server = JournalServer(base: apiBase, repo: repoDir)

    func applicationWillFinishLaunching(_ note: Notification) {
        let event = NSAppleEventManager.shared().currentAppleEvent
        launchedAtLogin = event?.eventID == AEEventID(kAEOpenApplication)
            && event?.paramDescriptor(forKeyword: AEKeyword(keyAEPropData))?.enumCodeValue == OSType(keyAELaunchedAsLogInItem)
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        openWindow(url: home)
        return false
    }

    func applicationWillTerminate(_ note: Notification) {
        mac.shutdown()
        server.stop()
    }

    func applicationDidFinishLaunching(_ note: Notification) {
        NSApp.setActivationPolicy(.accessory)
        NSApp.appearance = NSAppearance(named: .darkAqua)
        NSApp.mainMenu = mainMenu()

        server.onChange = { [weak self] in self?.showServerState() }
        server.start()
        page = makePage(home)
        let host = NSViewController()
        host.view = page.web
        host.preferredContentSize = NSSize(width: 440, height: 720)
        popover.contentViewController = host
        popover.behavior = .transient
        popover.appearance = NSAppearance(named: .darkAqua)
        popover.delegate = self

        if let button = item.button {
            button.imagePosition = .imageLeading
            button.target = self
            button.action = #selector(clicked)
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }
        mac.onChange = { [weak self] in
            DispatchQueue.main.async { self?.showRecordingState() }
        }
        showRecordingState()

        if let i = CommandLine.arguments.firstIndex(of: "--record-test"), i + 1 < CommandLine.arguments.count,
           let seconds = Double(CommandLine.arguments[i + 1]) {
            mac.test(seconds: seconds) { NSApp.terminate(nil) }
        } else {
            mac.run()
        }
        refreshCount()
        countTimer = Timer.scheduledTimer(withTimeInterval: 120, repeats: true) { [weak self] _ in self?.refreshCount() }
        let testing = CommandLine.arguments.contains("--open") || CommandLine.arguments.contains("--window")
        if CommandLine.arguments.contains("--window") || (!launchedAtLogin && !testing) {
            openWindow(url: home)
        }
        if CommandLine.arguments.contains("--open") {
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self.togglePopover() }
        }
    }

    @objc func clicked() {
        let event = NSApp.currentEvent
        if event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true {
            showMenu()
        } else {
            togglePopover()
        }
    }

    func togglePopover() {
        if popover.isShown { popover.performClose(nil); return }
        // The press that closes the popover from outside is followed by this click when it was on the icon.
        if ProcessInfo.processInfo.systemUptime - closeStarted < 0.3 { return }
        guard let frame = iconFrame(), let anchor = popoverAnchor.contentView else { return }
        popoverAnchor.setFrame(frame, display: false)
        popoverAnchor.orderFrontRegardless()
        NSApp.activate(ignoringOtherApps: true)
        popover.show(relativeTo: anchor.bounds, of: anchor, preferredEdge: .minY)
        popover.contentViewController?.view.window?.makeKey()
        if page.showsJournal {
            page.web.evaluateJavaScript("loadStatus(); loadMeta().then(() => view === 'day' && showDay(day, true))")
        }
        refreshCount()
    }

    /// Where the icon is on the display that was clicked; the button may already sit in the other display's menu bar.
    private func iconFrame() -> NSRect? {
        guard let frame = item.button?.window?.frame else { return nil }
        let mouse = NSEvent.mouseLocation
        guard NSApp.currentEvent?.type == .leftMouseUp, !frame.insetBy(dx: -8, dy: -8).contains(mouse),
              let screen = NSScreen.screens.first(where: { $0.frame.contains(mouse) }) else { return frame }
        return NSRect(x: mouse.x - frame.width / 2, y: screen.frame.maxY - frame.height, width: frame.width, height: frame.height)
    }

    func popoverWillClose(_ notification: Notification) {
        closeStarted = ProcessInfo.processInfo.systemUptime
    }

    func popoverDidClose(_ notification: Notification) {
        popoverAnchor.orderOut(nil)
    }

    private func recordingSummary() -> String {
        let playing = mac.recording.filter { $0 != "mic-test" }.map(appName)
        if let call = mac.callApp {
            return "Recording call in \(appName(call)) (with mic)"
        }
        if !playing.isEmpty {
            return "Recording sound from " + playing.joined(separator: ", ")
        }
        return mac.enabled ? "Mac recording: On (idle)" : "Mac recording: Off"
    }

    func showMenu() {
        let menu = NSMenu()
        let statusItem = menu.addItem(withTitle: recordingSummary(), action: nil, keyEquivalent: "")
        statusItem.isEnabled = false
        let record = menu.addItem(withTitle: "Record Mac audio", action: #selector(toggleMac), keyEquivalent: "")
        record.target = self
        record.state = mac.enabled ? .on : .off
        if let error = mac.lastError {
            menu.addItem(withTitle: error, action: nil, keyEquivalent: "").isEnabled = false
        }
        menu.addItem(.separator())
        menu.addItem(withTitle: "Open in a window", action: #selector(openWindowAction), keyEquivalent: "o").target = self
        menu.addItem(withTitle: "Open in browser", action: #selector(openBrowser), keyEquivalent: "").target = self
        menu.addItem(.separator())
        let login = menu.addItem(withTitle: "Open at login", action: #selector(toggleLogin), keyEquivalent: "")
        login.target = self
        login.state = SMAppService.mainApp.status == .enabled ? .on : .off
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit Pendant", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.menu = menu
        item.button?.performClick(nil)
        item.menu = nil
    }

    @objc func toggleMac() {
        mac.enabled.toggle()
        if mac.enabled { mac.askForAccess() }
    }

    func showRecordingState() {
        guard let button = item.button else { return }
        let playing = mac.recording.filter { $0 != "mic-test" }.map(appName)
        if let call = mac.callApp {
            let config = NSImage.SymbolConfiguration(paletteColors: [.systemRed])
            button.image = NSImage(systemSymbolName: "record.circle.fill", accessibilityDescription: "Recording call")?
                .withSymbolConfiguration(config)
            button.toolTip = "Pendant: Recording call in \(appName(call)) (with mic)"
        } else if !playing.isEmpty {
            let config = NSImage.SymbolConfiguration(paletteColors: [.systemOrange])
            button.image = NSImage(systemSymbolName: "record.circle.fill", accessibilityDescription: "Recording Mac audio")?
                .withSymbolConfiguration(config)
            button.toolTip = "Pendant: Recording sound from \(playing.joined(separator: ", "))"
        } else if mac.enabled {
            let config = NSImage.SymbolConfiguration(paletteColors: [.systemGreen])
            button.image = NSImage(systemSymbolName: "waveform", accessibilityDescription: "Pendant, Mac recording on")?
                .withSymbolConfiguration(config)
            button.toolTip = "Pendant: Mac recording is on (idle)"
        } else {
            let image = NSImage(systemSymbolName: "waveform", accessibilityDescription: "Pendant, Mac recording off")
            image?.isTemplate = true
            button.image = image
            button.toolTip = "Pendant: Mac recording is off"
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { [weak self] in
            self?.page?.web.evaluateJavaScript("typeof loadStatus === 'function' && loadStatus()")
            self?.windowPage?.web.evaluateJavaScript("typeof loadStatus === 'function' && loadStatus()")
        }
    }

    private func makePage(_ url: URL) -> PageView {
        let view = PageView(url: url, handler: self)
        view.onUnreachable = { [weak self] in
            self?.server.lost()
            self?.showServerState()
        }
        view.show(server.state)
        return view
    }

    private func showServerState() {
        page?.show(server.state)
        windowPage?.show(server.state)
        if server.state == .ready { refreshCount() }
    }

    @objc func openWindowAction() { openWindow(url: home) }

    @objc func openBrowser() { NSWorkspace.shared.open(home) }

    @objc func toggleLogin() {
        do {
            if SMAppService.mainApp.status == .enabled { try SMAppService.mainApp.unregister() }
            else { try SMAppService.mainApp.register() }
        } catch {
            let alert = NSAlert(error: error)
            alert.runModal()
        }
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard let body = message.body as? [String: Any] else { return }
        if body["toggleMac"] != nil {
            toggleMac()
            return
        }
        if let playing = body["playback"] as? Bool {
            mac.setSelfPlayback(playing)
            return
        }
        popover.performClose(nil)
        if let audio = body["wave"] as? String {
            var parts = URLComponents(url: home, resolvingAgainstBaseURL: false)!
            parts.fragment = "wave=" + (audio.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? audio)
            openWindow(url: parts.url!)
        } else if body["window"] != nil {
            openWindow(url: home)
        }
    }

    func openWindow(url: URL) {
        popover.performClose(nil)
        NSApp.setActivationPolicy(.regular)
        if let window, let windowPage {
            if url.fragment != nil { windowPage.open(url) }
            NSApp.activate(ignoringOtherApps: true)
            window.makeKeyAndOrderFront(nil)
            return
        }
        let view = makePage(url)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1240, height: 860),
                              styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                              backing: .buffered, defer: false)
        window.title = "Pendant"
        window.titleVisibility = .hidden
        window.titlebarAppearsTransparent = true
        window.backgroundColor = .black
        window.minSize = NSSize(width: 420, height: 500)
        TitlebarDragView.cover(view.web, in: window)
        window.isReleasedWhenClosed = false
        window.center()
        window.setFrameAutosaveName("PendantMain")
        NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: window, queue: .main) { [weak self] _ in
            self?.window = nil
            self?.windowPage = nil
            NSApp.setActivationPolicy(.accessory)
        }
        self.window = window
        windowPage = view
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
    }

    func refreshCount() {
        URLSession.shared.dataTask(with: apiBase.appendingPathComponent("api/tidy")) { [weak self] data, _, _ in
            var n = 0
            if let data, let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                n = ((json["learn"] as? [Any])?.isEmpty == false ? 1 : 0) + ((json["questions"] as? [Any])?.count ?? 0)
            }
            DispatchQueue.main.async {
                self?.item.button?.title = n > 0 ? "\(n)" : ""
                self?.item.button?.font = .monospacedDigitSystemFont(ofSize: 12, weight: .semibold)
            }
        }.resume()
    }

    func mainMenu() -> NSMenu {
        let main = NSMenu()
        func add(_ title: String, _ items: [NSMenuItem]) {
            let holder = NSMenuItem()
            let menu = NSMenu(title: title)
            items.forEach(menu.addItem)
            holder.submenu = menu
            main.addItem(holder)
        }
        func item(_ title: String, _ action: Selector, _ key: String, _ target: AnyObject? = nil) -> NSMenuItem {
            let i = NSMenuItem(title: title, action: action, keyEquivalent: key)
            i.target = target
            return i
        }
        add("Pendant", [
            item("About Pendant", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""),
            .separator(),
            item("Hide Pendant", #selector(NSApplication.hide(_:)), "h"),
            .separator(),
            item("Quit Pendant", #selector(NSApplication.terminate(_:)), "q"),
        ])
        add("File", [
            item("New Window", #selector(openWindowAction), "n", self),
            item("Open in Browser", #selector(openBrowser), "", self),
            .separator(),
            item("Close", #selector(NSWindow.performClose(_:)), "w"),
        ])
        add("Edit", [
            item("Undo", Selector(("undo:")), "z"),
            item("Redo", Selector(("redo:")), "Z"),
            .separator(),
            item("Cut", #selector(NSText.cut(_:)), "x"),
            item("Copy", #selector(NSText.copy(_:)), "c"),
            item("Paste", #selector(NSText.paste(_:)), "v"),
            item("Select All", #selector(NSText.selectAll(_:)), "a"),
        ])
        add("View", [
            item("Reload", #selector(WKWebView.reload(_:)), "r"),
            item("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f"),
        ])
        add("Window", [
            item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            item("Zoom", #selector(NSWindow.performZoom(_:)), ""),
        ])
        return main
    }
}

let app = NSApplication.shared
let delegate = App()
app.delegate = delegate

// pkill and logout send SIGTERM, which by default ends the app without applicationWillTerminate and strands a recording in progress.
signal(SIGTERM, SIG_IGN)
let quitSignal = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
quitSignal.setEventHandler { NSApp.terminate(nil) }
quitSignal.resume()

app.run()
