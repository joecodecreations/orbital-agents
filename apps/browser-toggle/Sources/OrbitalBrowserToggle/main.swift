// Orbital Browser Toggle: a menu bar switch for the Orbital Agents Browser Controller.
//
// One click on "Pause Browser Automations" stops agents and scheduled feeds from driving Chrome on
// this Mac; "Resume" lets them carry on where they were (the bridge refuses commands while paused,
// BrowserClient waits and retries, the scheduler holds browser jobs). The menu also lists every other
// joined machine, so a pause left on somewhere else can be cleared from here ("unstick").
//
// This Mac's switch is read and flipped straight on its bridge (http://127.0.0.1:<port>/pause...).
// Other machines go through the `orbital` CLI (`orbital browser paused --json`, `orbital browser
// --node X pause|resume`), which knows the hub, the tokens and the relay.

import AppKit
import Foundation

// MARK: - Model

struct PauseInfo: Decodable, Equatable {
    var paused: Bool
    var since: String?
    var until: String?
    var by: String?
    var reason: String?
    var changed_by: String?
}

struct FleetNode: Decodable {
    var name: String
    var machine: String?
    var kind: String
    var hub_status: String?
    var reachable: Bool
    var paused: Bool
    var pause: PauseInfo?
    var supported: Bool?
    var error: String?
}

struct Fleet: Decodable {
    var machine: String?
    var nodes: [FleetNode]
    var hub_error: String?
}

enum LocalState: Equatable {
    case unknown
    case running(PauseInfo)
    case paused(PauseInfo)
    case bridgeDown
    case tooOld
}

// MARK: - Settings read from the install

struct Install {
    let home: URL
    let port: Int
    let machine: String
    let cli: String?

    static func load() -> Install {
        let env = ProcessInfo.processInfo.environment
        let homePath = env["ORBITAL_HOME"].flatMap { $0.isEmpty ? nil : $0 }
            ?? (NSHomeDirectory() as NSString).appendingPathComponent(".orbital-agents")
        let home = URL(fileURLWithPath: (homePath as NSString).expandingTildeInPath)
        var port = 7703
        var machine = Host.current().localizedName ?? "this Mac"
        if let data = try? Data(contentsOf: home.appendingPathComponent("config.resolved.json")),
           let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let browser = json["browser"] as? [String: Any], let p = browser["bridge_port"] as? Int { port = p }
            if let m = json["machine_name"] as? String, !m.isEmpty { machine = m }
        }
        return Install(home: home, port: port, machine: machine, cli: findCLI(env: env))
    }

    static func findCLI(env: [String: String]) -> String? {
        var candidates: [String] = []
        if let c = env["ORBITAL_CLI"], !c.isEmpty { candidates.append(c) }
        if let c = Bundle.main.object(forInfoDictionaryKey: "OrbitalCLI") as? String, !c.isEmpty, !c.hasPrefix("__") {
            candidates.append(c)
        }
        candidates.append((NSHomeDirectory() as NSString).appendingPathComponent(".local/bin/orbital"))
        candidates.append((NSHomeDirectory() as NSString).appendingPathComponent("projects/orbital-agents/.venv/bin/orbital"))
        candidates += ["/opt/homebrew/bin/orbital", "/usr/local/bin/orbital"]
        let fm = FileManager.default
        return candidates.first { fm.isExecutableFile(atPath: ($0 as NSString).expandingTildeInPath) }
            .map { ($0 as NSString).expandingTildeInPath }
    }
}

// MARK: - Talking to the bridge and the CLI

final class Bridge {
    let base: URL
    let session: URLSession

    init(port: Int) {
        base = URL(string: "http://127.0.0.1:\(port)")!
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 4
        cfg.timeoutIntervalForResource = 6
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        session = URLSession(configuration: cfg)
    }

    func status(_ done: @escaping (LocalState) -> Void) {
        var req = URLRequest(url: base.appendingPathComponent("pause_status"))
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        session.dataTask(with: req) { data, response, error in
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            if error != nil || data == nil { return done(.bridgeDown) }
            if code == 404 { return done(.tooOld) }
            guard code == 200, let info = try? JSONDecoder().decode(PauseInfo.self, from: data!) else {
                return done(.bridgeDown)
            }
            done(info.paused ? .paused(info) : .running(info))
        }.resume()
    }

    func set(paused: Bool, minutes: Double?, by: String, _ done: @escaping (String?) -> Void) {
        var req = URLRequest(url: base.appendingPathComponent(paused ? "pause" : "resume"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body: [String: Any] = ["by": by]
        if let minutes { body["minutes"] = minutes }
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        session.dataTask(with: req) { data, response, error in
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            if let error { return done("The browser bridge did not answer: \(error.localizedDescription)") }
            if code != 200 {
                let text = data.flatMap { String(data: $0, encoding: .utf8) } ?? ""
                return done("The browser bridge answered HTTP \(code). \(text.prefix(200))")
            }
            done(nil)
        }.resume()
    }
}

final class CLI {
    let path: String?
    let home: URL
    private let queue = DispatchQueue(label: "orbital.browser-toggle.cli", attributes: .concurrent)

    init(path: String?, home: URL) {
        self.path = path
        self.home = home
    }

    /// Runs `orbital <args>` off the main thread; calls back on the main thread with (exit code, stdout, stderr).
    func run(_ args: [String], timeout: TimeInterval = 40, _ done: @escaping (Int32, String, String) -> Void) {
        guard let path else {
            DispatchQueue.main.async { done(127, "", "The orbital command was not found (~/.local/bin/orbital).") }
            return
        }
        queue.async { [home] in
            let p = Process()
            p.executableURL = URL(fileURLWithPath: path)
            p.arguments = args
            var env = ProcessInfo.processInfo.environment
            env["ORBITAL_HOME"] = env["ORBITAL_HOME"] ?? home.path
            env["PYTHONUNBUFFERED"] = "1"
            p.environment = env
            let out = Pipe(), err = Pipe()
            p.standardOutput = out
            p.standardError = err
            var outData = Data(), errData = Data()
            let group = DispatchGroup()
            group.enter()
            DispatchQueue.global().async { outData = out.fileHandleForReading.readDataToEndOfFile(); group.leave() }
            group.enter()
            DispatchQueue.global().async { errData = err.fileHandleForReading.readDataToEndOfFile(); group.leave() }
            do {
                try p.run()
            } catch {
                DispatchQueue.main.async { done(126, "", "Could not run \(path): \(error.localizedDescription)") }
                return
            }
            let killer = DispatchWorkItem { if p.isRunning { p.terminate() } }
            DispatchQueue.global().asyncAfter(deadline: .now() + timeout, execute: killer)
            p.waitUntilExit()
            killer.cancel()
            group.wait()
            let o = String(data: outData, encoding: .utf8) ?? ""
            let e = String(data: errData, encoding: .utf8) ?? ""
            DispatchQueue.main.async { done(p.terminationStatus, o, e) }
        }
    }
}

// MARK: - Formatting

enum Fmt {
    static let isoParser: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    static func date(_ stamp: String?) -> Date? {
        guard let stamp else { return nil }
        return isoParser.date(from: stamp)
    }

    static func clock(_ stamp: String?) -> String? {
        guard let d = date(stamp) else { return nil }
        let f = DateFormatter()
        f.dateStyle = Calendar.current.isDateInToday(d) ? .none : .short
        f.timeStyle = .short
        return f.string(from: d)
    }

    static func ago(_ stamp: String?) -> String? {
        guard let d = date(stamp) else { return nil }
        let s = max(0, Int(Date().timeIntervalSince(d)))
        if s < 60 { return "just now" }
        if s < 3600 { return "\(s / 60) min" }
        if s < 86400 { return "\(s / 3600) h \(s % 3600 / 60) min" }
        return "\(s / 86400) d"
    }

    /// "Paused 12 min by tray on gaming-pc · resumes 3:40 PM"
    static func pauseLine(_ info: PauseInfo?) -> String {
        guard let info, info.paused else { return "Running" }
        var parts = ["Paused"]
        if let a = ago(info.since) { parts[0] += a == "just now" ? " just now" : " \(a)" }
        if let by = info.by, !by.isEmpty { parts.append("by \(by)") }
        var line = parts.joined(separator: " ")
        if let t = clock(info.until) { line += " · resumes \(t)" }
        return line
    }
}

// MARK: - The menu bar item

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let install = Install.load()
    lazy var bridge = Bridge(port: install.port)
    lazy var cli = CLI(path: install.cli, home: install.home)
    var statusItem: NSStatusItem!
    let menu = NSMenu()
    var local: LocalState = .unknown
    var fleet: Fleet?
    var fleetAt: Date?
    var fleetLoading = false
    var fleetError: String?
    var busy: Set<String> = []
    var pollTimer: Timer?
    var fleetTimer: Timer?

    var by: String { "menu bar on \(install.machine)" }

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.imagePosition = .imageLeading
        menu.delegate = self
        menu.autoenablesItems = false
        statusItem.menu = menu
        render()
        pollLocal()
        refreshFleet()
        // `orbital-browser-toggle --show-menu` (scripts/show-menu.swift) opens the menu for a few seconds:
        // screenshots and checks without anyone clicking.
        DistributedNotificationCenter.default().addObserver(
            forName: Notification.Name("io.orbitalagents.browser-toggle.show-menu"), object: nil, queue: .main
        ) { [weak self] note in
            self?.showMenu(closeAfter: Double(note.object as? String ?? "") ?? 3)
        }
        pollTimer = Timer.scheduledTimer(withTimeInterval: 3, repeats: true) { [weak self] _ in self?.pollLocal() }
        fleetTimer = Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { [weak self] _ in self?.refreshFleet() }
    }

    func showMenu(closeAfter seconds: Double) {
        let close = Timer(timeInterval: max(0.5, min(seconds, 30)), repeats: false) { [weak self] _ in
            self?.menu.cancelTracking()
        }
        RunLoop.main.add(close, forMode: .common)      // fires while the menu is tracking
        statusItem.button?.performClick(nil)
    }

    // MARK: state

    func pollLocal() {
        bridge.status { [weak self] state in
            DispatchQueue.main.async {
                guard let self else { return }
                if state != self.local {
                    self.local = state
                    self.render()
                    self.rebuildIfOpen()
                }
            }
        }
    }

    func refreshFleet(force: Bool = false) {
        if fleetLoading { return }
        if !force, let at = fleetAt, Date().timeIntervalSince(at) < 5 { return }
        fleetLoading = true
        rebuildIfOpen()
        cli.run(["browser", "paused", "--json"], timeout: 30) { [weak self] code, out, err in
            guard let self else { return }
            self.fleetLoading = false
            self.fleetAt = Date()
            if code == 0, let data = out.data(using: .utf8), let f = try? JSONDecoder().decode(Fleet.self, from: data) {
                self.fleet = f
                self.fleetError = f.hub_error
            } else {
                self.fleetError = err.trimmingCharacters(in: .whitespacesAndNewlines).split(separator: "\n").last.map(String.init)
                    ?? "could not list the other machines"
            }
            self.render()
            self.rebuildIfOpen()
        }
    }

    var others: [FleetNode] { (fleet?.nodes ?? []).filter { $0.kind != "local" } }
    var othersPaused: [FleetNode] { others.filter { $0.paused } }

    // MARK: icon

    func render() {
        guard let button = statusItem.button else { return }
        let symbol: String
        var tint: NSColor? = nil
        var title = ""
        var tip: String
        switch local {
        case .paused(let info):
            symbol = "pause.circle.fill"
            tint = .systemOrange
            title = " Paused"
            tip = "Browser automations on this Mac are paused. " + Fmt.pauseLine(info)
        case .bridgeDown:
            symbol = "network.slash"
            tip = "The Orbital browser bridge on this Mac is not running."
        case .tooOld:
            symbol = "exclamationmark.triangle"
            tip = "This Mac's Orbital Agents is too old for pause: update it."
        case .running, .unknown:
            symbol = othersPaused.isEmpty ? "globe" : "pause.circle"
            tip = "Browser automations on this Mac are running."
            if !othersPaused.isEmpty {
                tip += " Paused elsewhere: " + othersPaused.map { $0.name }.joined(separator: ", ") + "."
            }
        }
        var image = NSImage(systemSymbolName: symbol, accessibilityDescription: "Orbital browser controller")
        if let tint, let img = image {
            // Two layers: white pause bars on a coloured disc, readable at menu bar size.
            let cfg = NSImage.SymbolConfiguration(paletteColors: [.white, tint])
            image = img.withSymbolConfiguration(cfg)
            image?.isTemplate = false
        } else {
            image?.isTemplate = true
        }
        button.image = image
        button.title = title
        button.toolTip = tip
        if title.isEmpty {
            button.attributedTitle = NSAttributedString(string: "")
        } else {
            button.attributedTitle = NSAttributedString(string: title, attributes: [
                .foregroundColor: NSColor.systemOrange,
                .font: NSFont.menuBarFont(ofSize: 0),
            ])
        }
    }

    // MARK: menu

    func menuNeedsUpdate(_ menu: NSMenu) {
        build()
        pollLocal()
        refreshFleet()
    }

    var menuOpen = false
    func menuWillOpen(_ menu: NSMenu) { menuOpen = true }
    func menuDidClose(_ menu: NSMenu) { menuOpen = false }
    func rebuildIfOpen() { if menuOpen { build() } }

    func header(_ text: String) -> NSMenuItem {
        if #available(macOS 14.0, *) {
            return NSMenuItem.sectionHeader(title: text)
        }
        let item = NSMenuItem(title: text, action: nil, keyEquivalent: "")
        item.isEnabled = false
        return item
    }

    func info(_ text: String, symbol: String? = nil, color: NSColor? = nil, colors: [NSColor]? = nil) -> NSMenuItem {
        let item = NSMenuItem(title: text, action: nil, keyEquivalent: "")
        item.isEnabled = false
        if let symbol {
            var img = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
            if let palette = colors ?? color.map({ [$0] }), let i = img {
                img = i.withSymbolConfiguration(NSImage.SymbolConfiguration(paletteColors: palette))
            }
            item.image = img
        }
        return item
    }

    func action(_ title: String, key: String = "", _ selector: Selector, _ represented: Any? = nil,
                enabled: Bool = true) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: selector, keyEquivalent: key)
        item.target = self
        item.representedObject = represented
        item.isEnabled = enabled
        return item
    }

    func durationMenu(node: String) -> NSMenu {
        let sub = NSMenu()
        for (label, minutes) in [("15 minutes", 15.0), ("30 minutes", 30.0), ("1 hour", 60.0), ("2 hours", 120.0),
                                 ("Until tomorrow (12 hours)", 720.0)] {
            sub.addItem(action(label, #selector(pauseFor(_:)), ["node": node, "minutes": minutes]))
        }
        return sub
    }

    func build() {
        menu.removeAllItems()
        let localBusy = busy.contains("local")

        menu.addItem(header("Browser Automations · This Mac (\(install.machine))"))
        switch local {
        case .paused(let pause):
            menu.addItem(info(Fmt.pauseLine(pause), symbol: "pause.circle.fill", colors: [.white, .systemOrange]))
            if let reason = pause.reason, !reason.isEmpty { menu.addItem(info("“\(reason)”")) }
            menu.addItem(action(localBusy ? "Resuming…" : "Resume Browser Automations", key: "r",
                                #selector(resumeLocal), enabled: !localBusy))
        case .running:
            menu.addItem(info("Running · agents and feeds can drive Chrome", symbol: "circle.fill", color: .systemGreen))
            menu.addItem(action(localBusy ? "Pausing…" : "Pause Browser Automations", key: "p",
                                #selector(pauseLocal), enabled: !localBusy))
            let timed = NSMenuItem(title: "Pause For", action: nil, keyEquivalent: "")
            timed.submenu = durationMenu(node: "local")
            timed.isEnabled = !localBusy
            menu.addItem(timed)
        case .bridgeDown:
            menu.addItem(info("The browser bridge is not running here", symbol: "network.slash", color: .systemRed))
            menu.addItem(info("Start it: orbital services restart browser-bridge"))
        case .tooOld:
            menu.addItem(info("This Mac's Orbital Agents is too old for pause", symbol: "exclamationmark.triangle", color: .systemYellow))
        case .unknown:
            menu.addItem(info("Checking…"))
        }

        menu.addItem(.separator())
        menu.addItem(header("Other Machines"))
        if others.isEmpty {
            if fleetLoading {
                menu.addItem(info("Checking the other machines…"))
            } else if let e = fleetError, fleet == nil {
                menu.addItem(info(String(e.prefix(90)), symbol: "exclamationmark.triangle", color: .systemYellow))
            } else {
                menu.addItem(info("No other machines with a browser"))
            }
        }
        for node in others {
            let item = NSMenuItem(title: node.name, action: nil, keyEquivalent: "")
            let sub = NSMenu()
            let nodeBusy = busy.contains(node.name)
            let state: String
            let symbol: String
            let color: NSColor
            if !node.reachable {
                state = node.error == "offline" ? "Offline" : "Not answering"
                symbol = "circle"
                color = .secondaryLabelColor
            } else if node.supported == false {
                state = "Needs update"
                symbol = "exclamationmark.triangle"
                color = .systemYellow
            } else if node.paused {
                state = Fmt.pauseLine(node.pause)
                symbol = "pause.circle.fill"
                color = .systemOrange
            } else {
                state = "Running"
                symbol = "circle.fill"
                color = .systemGreen
            }
            item.title = "\(node.name) — \(state)"
            item.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)?
                .withSymbolConfiguration(NSImage.SymbolConfiguration(
                    paletteColors: symbol == "pause.circle.fill" ? [.white, color] : [color]))
            if node.reachable && node.supported != false {
                if node.paused {
                    sub.addItem(action(nodeBusy ? "Resuming…" : "Resume \(node.name)", #selector(resumeNode(_:)), node.name,
                                       enabled: !nodeBusy))
                    if let reason = node.pause?.reason, !reason.isEmpty { sub.addItem(info("“\(reason)”")) }
                } else {
                    sub.addItem(action(nodeBusy ? "Pausing…" : "Pause \(node.name)", #selector(pauseNode(_:)), node.name,
                                       enabled: !nodeBusy))
                    let timed = NSMenuItem(title: "Pause For", action: nil, keyEquivalent: "")
                    timed.submenu = durationMenu(node: node.name)
                    sub.addItem(timed)
                }
                item.submenu = sub
            } else {
                item.isEnabled = false
            }
            menu.addItem(item)
        }

        menu.addItem(.separator())
        let allBusy = busy.contains("*")
        menu.addItem(action(allBusy ? "Working…" : "Pause All Machines", #selector(pauseAll), enabled: !allBusy))
        menu.addItem(action(allBusy ? "Working…" : "Resume All Machines (unstick)", #selector(resumeAll), enabled: !allBusy))
        menu.addItem(.separator())
        let checked = fleetAt.map { "Refresh (checked \(Fmt.ago(Fmt.isoParser.string(from: $0)) ?? "") ago)" } ?? "Refresh"
        menu.addItem(action(fleetLoading ? "Refreshing…" : checked.replacingOccurrences(of: "just now ago", with: "just now"),
                            #selector(refresh), enabled: !fleetLoading))
        menu.addItem(action("Quit Orbital Browser Toggle", key: "q", #selector(quit)))
    }

    // MARK: actions

    func done(_ key: String, _ error: String?) {
        busy.remove(key)
        if let error { alert(error) }
        pollLocal()
        refreshFleet(force: true)
        rebuildIfOpen()
    }

    func alert(_ text: String) {
        let a = NSAlert()
        a.messageText = "Orbital Browser Toggle"
        a.informativeText = text
        a.alertStyle = .warning
        NSApp.activate(ignoringOtherApps: true)
        a.runModal()
    }

    func setLocal(paused: Bool, minutes: Double?) {
        busy.insert("local")
        rebuildIfOpen()
        bridge.set(paused: paused, minutes: minutes, by: by) { [weak self] err in
            DispatchQueue.main.async { self?.done("local", err) }
        }
    }

    func setNode(_ node: String, paused: Bool, minutes: Double?) {
        busy.insert(node)
        rebuildIfOpen()
        var args = ["browser", "--node", node, paused ? "pause" : "resume", "--by", by]
        if let minutes { args += ["--for", "\(Int(minutes))m"] }
        cli.run(args) { [weak self] code, _, err in
            self?.done(node, code == 0 ? nil : "Could not \(paused ? "pause" : "resume") \(node): \(err.trimmingCharacters(in: .whitespacesAndNewlines))")
        }
    }

    @objc func pauseLocal() { setLocal(paused: true, minutes: nil) }
    @objc func resumeLocal() { setLocal(paused: false, minutes: nil) }
    @objc func pauseNode(_ sender: NSMenuItem) { if let n = sender.representedObject as? String { setNode(n, paused: true, minutes: nil) } }
    @objc func resumeNode(_ sender: NSMenuItem) { if let n = sender.representedObject as? String { setNode(n, paused: false, minutes: nil) } }

    @objc func pauseFor(_ sender: NSMenuItem) {
        guard let d = sender.representedObject as? [String: Any], let node = d["node"] as? String,
              let minutes = d["minutes"] as? Double else { return }
        if node == "local" { setLocal(paused: true, minutes: minutes) } else { setNode(node, paused: true, minutes: minutes) }
    }

    func setAll(paused: Bool) {
        busy.insert("*")
        rebuildIfOpen()
        cli.run(["browser", paused ? "pause" : "resume", "--all", "--by", by], timeout: 60) { [weak self] code, out, err in
            let failed = out.split(separator: "\n").filter { $0.contains("FAILED") }.joined(separator: "\n")
            var message: String? = nil
            if code != 0 {
                message = failed.isEmpty ? err.trimmingCharacters(in: .whitespacesAndNewlines) : failed
            }
            self?.done("*", message)
        }
    }

    @objc func pauseAll() { setAll(paused: true) }
    @objc func resumeAll() { setAll(paused: false) }
    @objc func refresh() { pollLocal(); refreshFleet(force: true) }
    @objc func quit() { NSApp.terminate(nil) }
}

// Only one copy per user session.
let me = Bundle.main.bundleIdentifier ?? "io.orbitalagents.browser-toggle"
if NSRunningApplication.runningApplications(withBundleIdentifier: me).filter({ $0.processIdentifier != getpid() }).count > 0 {
    exit(0)
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
