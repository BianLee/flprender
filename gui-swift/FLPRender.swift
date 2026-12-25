import AppKit
import SwiftUI

func installedFLApps() -> [String] {
    let fm = FileManager.default
    let apps = (try? fm.contentsOfDirectory(atPath: "/Applications")) ?? []
    let fl = apps.filter { $0.hasPrefix("FL Studio") && $0.hasSuffix(".app") }
    func versionNumber(_ name: String) -> Int {
        let stem = name.replacingOccurrences(of: ".app", with: "")
            .replacingOccurrences(of: "FL Studio", with: "")
            .trimmingCharacters(in: .whitespaces)
        return Int(stem) ?? 0
    }
    return fl.sorted { versionNumber($0) > versionNumber($1) }
        .map { $0.replacingOccurrences(of: ".app", with: "") }
}

func findCLI() -> String {
    let bundleDir = (Bundle.main.bundlePath as NSString).deletingLastPathComponent
    let local = bundleDir + "/flprender.py"
    if FileManager.default.fileExists(atPath: local) { return local }
    let parent = (bundleDir as NSString).deletingLastPathComponent + "/flprender.py"
    if FileManager.default.fileExists(atPath: parent) { return parent }
    return NSHomeDirectory() + "/Desktop/flprender/flprender.py"
}

final class RenderController: ObservableObject {
    static let shared = RenderController()

    @Published var src: String
    @Published var dest: String = NSHomeDirectory() + "/Desktop/rendered_tracks"
    @Published var mode = "headless"
    @Published var format = "mp3"
    @Published var flApp: String
    @Published var force = false
    @Published var retrySkipped = false
    @Published var log = ""
    @Published var status = "ready"
    @Published var running = false
    @Published var summaryDone = false

    let flApps = installedFLApps()
    private var process: Process?
    private var stdinPipe: Pipe?
    private var serveProcess: Process?
    private var serveDest = ""

    init() {
        let defaultSrc = NSHomeDirectory() + "/Desktop/FL Studio Projects"
        src = FileManager.default.fileExists(atPath: defaultSrc) ? defaultSrc : ""
        flApp = installedFLApps().first ?? ""
        ensurePlayer()
    }

    func ensurePlayer() {
        guard !dest.isEmpty else { return }
        if serveDest == dest, let p = serveProcess, p.isRunning { return }
        serveProcess?.terminate()
        try? FileManager.default.createDirectory(atPath: dest,
                                                 withIntermediateDirectories: true)
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        p.arguments = ["python3", findCLI(), "--serve", "--dest", dest,
                       "--port", "8765"]
        p.standardOutput = FileHandle.nullDevice
        p.standardError = FileHandle.nullDevice
        try? p.run()
        serveProcess = p
        serveDest = dest
    }

    func shutdown() {
        if let p = process, p.isRunning { p.terminate() }
        if let p = serveProcess, p.isRunning { p.terminate() }
    }

    func start() {
        if let p = process, p.isRunning { p.terminate() }
        guard !src.isEmpty, FileManager.default.fileExists(atPath: src) else {
            status = "pick a valid FLP projects folder first"
            return
        }
        guard !dest.isEmpty else {
            status = "pick an output folder first"
            return
        }
        ensurePlayer()
        var args = ["python3", "-u", findCLI(), src,
                    "--dest", dest, "--format", format, "--mode", mode]
        if !flApp.isEmpty { args += ["--fl-app", flApp] }
        if force { args.append("--force") }
        if retrySkipped { args.append("--retry-skipped") }

        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        p.arguments = args
        let out = Pipe()
        let inp = Pipe()
        p.standardOutput = out
        p.standardError = out
        p.standardInput = inp
        stdinPipe = inp

        out.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let text = String(data: data, encoding: .utf8) else { return }
            DispatchQueue.main.async {
                self?.append(text)
            }
        }
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async {
                out.fileHandleForReading.readabilityHandler = nil
                // starting a new batch ends the old one; its exit must not
                // mark the new one as stopped
                guard self?.process === proc else { return }
                self?.running = false
                self?.status = proc.terminationStatus == 0
                    ? "finished" : "stopped (exit \(proc.terminationStatus))"
            }
        }

        log = ""
        summaryDone = false
        do {
            try p.run()
        } catch {
            status = "failed to launch: \(error.localizedDescription)"
            return
        }
        process = p
        running = true
        status = "rendering…  (player: http://localhost:8765/)"
    }

    private func append(_ text: String) {
        log += text
        if log.count > 400_000 { log = String(log.suffix(300_000)) }
        for line in text.split(separator: "\n") where line.hasPrefix("rendered ") {
            summaryDone = true
            status = "done — player still running at http://localhost:8765/ (Stop ends it)"
        }
    }

    func stop() {
        if let p = process, p.isRunning {
            p.terminate()
            let kill = Process()
            kill.executableURL = URL(fileURLWithPath: "/usr/bin/pkill")
            kill.arguments = ["-x", "OsxFL"]
            try? kill.run()
            append("\n--- stopped ---\n")
        }
    }

    func skip() {
        if let p = process, p.isRunning {
            stdinPipe?.fileHandleForWriting.write("\n".data(using: .utf8)!)
        }
    }
}

struct FolderRow: View {
    let label: String
    @Binding var path: String
    let prompt: String

    var body: some View {
        HStack {
            Text(label).frame(width: 130, alignment: .trailing)
            TextField("", text: $path).textFieldStyle(.roundedBorder)
            Button("Choose…") {
                let panel = NSOpenPanel()
                panel.canChooseDirectories = true
                panel.canChooseFiles = false
                panel.prompt = "Choose"
                panel.message = prompt
                if !path.isEmpty {
                    panel.directoryURL = URL(fileURLWithPath: path)
                }
                if panel.runModal() == .OK, let url = panel.url {
                    path = url.path
                }
            }
        }
    }
}

struct ContentView: View {
    @ObservedObject var c = RenderController.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            FolderRow(label: "FLP projects folder:", path: $c.src,
                      prompt: "Folder with your .flp projects")
            FolderRow(label: "Output folder:", path: $c.dest,
                      prompt: "Where rendered files should go")

            Picker("", selection: $c.mode) {
                Text("Fast (headless) — FL stays hidden, fully automatic, draft quality")
                    .tag("headless")
                Text("Full quality (automatic) — FL opens each project and is exported for you; mp3/wav only")
                    .tag("auto")
                Text("Full quality (assisted) — FL opens each project; you do File → Export with HQ on")
                    .tag("gui")
            }
            .pickerStyle(.radioGroup)
            .labelsHidden()

            HStack(spacing: 14) {
                Picker("Format:", selection: $c.format) {
                    ForEach(["mp3", "wav", "flac", "ogg"], id: \.self) { Text($0) }
                }
                .frame(width: 130)
                Picker("FL version:", selection: $c.flApp) {
                    ForEach(c.flApps, id: \.self) { Text($0) }
                }
                .frame(width: 220)
                Toggle("Re-render everything", isOn: $c.force)
                Toggle("Retry previously skipped", isOn: $c.retrySkipped)
            }

            HStack(spacing: 10) {
                Button("Start Rendering") { c.start() }
                    .keyboardShortcut(.defaultAction)
                    .disabled(c.running && !c.summaryDone)
                Button("Stop") { c.stop() }
                    .disabled(!c.running)
                Button("Skip Current") { c.skip() }
                    .disabled(!c.running || c.mode != "gui")
                Button("Open Player") {
                    NSWorkspace.shared.open(URL(string: "http://localhost:8765/")!)
                }
            }

            ScrollViewReader { proxy in
                ScrollView {
                    Text(c.log.isEmpty ? " " : c.log)
                        .font(.system(size: 11, design: .monospaced))
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .textSelection(.enabled)
                        .id("logEnd")
                        .padding(6)
                }
                .background(Color(nsColor: .textBackgroundColor))
                .overlay(RoundedRectangle(cornerRadius: 4)
                    .stroke(Color(nsColor: .separatorColor)))
                .onChange(of: c.log) { _ in
                    proxy.scrollTo("logEnd", anchor: .bottom)
                }
            }
            .frame(minHeight: 220)

            Text(c.status)
                .font(.callout)
                .foregroundColor(.secondary)
        }
        .padding(14)
        .frame(minWidth: 640, minHeight: 480)
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationWillTerminate(_ notification: Notification) {
        RenderController.shared.shutdown()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }
}

@main
struct FLPRenderApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var appDelegate

    var body: some Scene {
        WindowGroup("FLP Render") {
            ContentView()
        }
        .windowResizability(.contentSize)
    }
}
