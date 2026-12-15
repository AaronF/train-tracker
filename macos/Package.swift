// swift-tools-version: 6.0
import PackageDescription

// Only for `swift test`: the board logic has no Apple-framework ties, so its
// tests run without Xcode. The app itself is built from TrainTracker.xcodeproj,
// which compiles the same Board folder straight into the app.
let package = Package(
	name: "Board",
	platforms: [.macOS(.v14)],
	targets: [
		.target(name: "Board", path: "Board"),
		.testTarget(name: "BoardTests", dependencies: ["Board"], path: "BoardTests"),
	]
)
