import SwiftUI

struct ReceiverSettings: View {
    static let key = "receiverAddress"
    @AppStorage(Self.key) private var address = ""
    @State private var draft = ""
    @State private var checking = false
    @State private var message = ""

    static func url(for value: String) -> URL? {
        let raw = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard var parts = URLComponents(string: raw),
              parts.scheme?.lowercased() == "https",
              let host = parts.host?.lowercased(), host.hasSuffix(".ts.net"),
              parts.user == nil, parts.password == nil,
              parts.path.isEmpty || parts.path == "/",
              parts.query == nil, parts.fragment == nil else { return nil }
        parts.path = ""
        return parts.url
    }

    static var savedURL: URL? { url(for: UserDefaults.standard.string(forKey: key) ?? "") }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("https://mac.example.ts.net:8767", text: $draft)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                        .disabled(checking)
                    Button(checking ? "Connecting…" : "Connect to Mac") {
                        Task { await connect() }
                    }.disabled(checking || Self.url(for: draft) == nil)
                } header: {
                    Text("Mac receiver")
                } footer: {
                    Text("Paste the HTTPS address printed by Tailscale Serve on your Mac. Keep Tailscale connected on both devices.")
                }
                if !message.isEmpty { Text(message) }
            }
            .navigationTitle("Connect your Mac")
            .onAppear { draft = address }
        }
    }

    @MainActor private func connect() async {
        guard let url = Self.url(for: draft) else { return }
        checking = true
        defer { checking = false }
        var request = URLRequest(url: url.appendingPathComponent("journal/days"))
        request.timeoutInterval = 12
        request.cachePolicy = .reloadIgnoringLocalCacheData
        do {
            let (data, response) = try await URLSession.shared.data(for: request)
            if (response as? HTTPURLResponse)?.statusCode == 403 {
                message = "The receiver refused this login. Use the Tailscale account configured on the Mac."
                return
            }
            guard (response as? HTTPURLResponse)?.statusCode == 200,
                  response.url?.host == url.host,
                  (try? JSONDecoder().decode([JournalDay].self, from: data)) != nil else {
                message = "The Mac answered, but its journal is unavailable. Check the receiver and try again."
                return
            }
            address = url.absoluteString
            message = "Connected to your Mac."
        } catch {
            message = "Couldn’t connect. Check the address, Tailscale, and the receiver on your Mac."
        }
    }
}
