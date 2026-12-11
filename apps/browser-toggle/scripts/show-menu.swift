// Opens the running Orbital Browser Toggle's menu for N seconds (default 3), for screenshots:
//   swift scripts/show-menu.swift [seconds]
import Foundation
let seconds = CommandLine.arguments.dropFirst().first ?? "3"
DistributedNotificationCenter.default().postNotificationName(
    Notification.Name("io.orbitalagents.browser-toggle.show-menu"), object: seconds, userInfo: nil, deliverImmediately: true)
RunLoop.current.run(until: Date().addingTimeInterval(0.3))
