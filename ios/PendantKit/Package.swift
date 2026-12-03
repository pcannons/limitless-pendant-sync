// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "PendantKit",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [.library(name: "PendantKit", targets: ["PendantKit"])],
    dependencies: [
        .package(url: "https://github.com/apple/swift-protobuf.git", from: "1.39.0"),
    ],
    targets: [
        .target(
            name: "PendantKit",
            dependencies: [.product(name: "SwiftProtobuf", package: "swift-protobuf")]
        ),
        .testTarget(name: "PendantKitTests", dependencies: ["PendantKit"]),
    ]
)
