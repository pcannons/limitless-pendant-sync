// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "Pendant",
    platforms: [.macOS("14.2")],
    targets: [.executableTarget(name: "Pendant", path: "Sources/Pendant")]
)
