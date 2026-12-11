// swift-tools-version:6.0
import PackageDescription

// Orbital Browser Toggle: a menu bar switch that pauses and resumes the Orbital Agents Browser
// Controller on this Mac and on every other joined machine.
let package = Package(
    name: "OrbitalBrowserToggle",
    platforms: [.macOS(.v13)],
    products: [
        .executable(name: "OrbitalBrowserToggle", targets: ["OrbitalBrowserToggle"]),
    ],
    targets: [
        .executableTarget(name: "OrbitalBrowserToggle"),
    ],
    swiftLanguageModes: [.v5]
)
