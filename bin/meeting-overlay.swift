import AppKit
import SwiftUI

private struct Answer: Decodable, Equatable {
    let answer: String
    let status: String
    let progress: String
}

private struct Question: Decodable, Equatable {
    let id: String
    let question: String
    let status: String
    let api: Answer
    let agent: Answer

    var isRunning: Bool { status == "queued" || status == "answering" }
}

private struct Speaker: Decodable, Equatable {
    let speakerId: Int
    let utterance: Int
    let label: String
    let text: String

}

private struct RegisteredPerson: Decodable, Identifiable {
    let name: String
    let speakId: String
    var id: String { speakId }
}

private struct PeopleResponse: Decodable {
    let people: [RegisteredPerson]
}

private struct Snapshot: Decodable, Equatable {
    let sessionId: String?
    let capture: String
    let captureError: String?
    let latest: Question?
    let visible: Question?
    let pinned: Question?
    let pendingSpeaker: Speaker?

    var isRecording: Bool { capture == "recording" || capture == "stopping" }
}

@MainActor
private final class MeetingFeed: ObservableObject {
    @Published private(set) var snapshot: Snapshot?
    @Published private(set) var connected = false
    @Published private(set) var pinnedID: String?
    @Published var collapsed = false
    @Published var lane = Lane.api
    @Published private(set) var nameError: String?
    @Published private(set) var isSaving = false
    @Published private var dismissedUtterance = 0
    @Published private(set) var people: [RegisteredPerson] = []
    @Published private(set) var isLoadingPeople = false

    enum Lane: String, CaseIterable, Identifiable {
        case api = "API 快答"
        case pi = "Pi 查证"
        var id: Self { self }
    }

    let baseURL: URL
    private let client = URLSession(configuration: .ephemeral)
    private var adoptedSession: String?
    private var pinnedQuestion: Question?
    private var pollTask: Task<Void, Never>?

    init(port: Int) {
        baseURL = URL(string: "http://127.0.0.1:\(port)")!
    }

    var isCurrentSession: Bool { adoptedSession != nil && adoptedSession == snapshot?.sessionId }
    var question: Question? { isCurrentSession ? (pinnedID == nil ? snapshot?.visible : pinnedQuestion) : nil }
    var speaker: Speaker? {
        guard isCurrentSession, let speaker = snapshot?.pendingSpeaker, speaker.utterance > dismissedUtterance else { return nil }
        return speaker
    }

    var title: String {
        if !connected { return "正在连接工作台" }
        if snapshot?.capture == "stopping" { return "会议收尾中" }
        if snapshot?.capture == "recording" { return "会议进行中" }
        if isCurrentSession && snapshot?.latest?.isRunning == true { return "回答生成中" }
        return isCurrentSession ? "会议已结束" : "等待会议开始"
    }

    func start() {
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refresh()
                try? await Task.sleep(for: .milliseconds(800))
            }
        }
    }

    func stop() {
        pollTask?.cancel()
        pollTask = nil
        client.invalidateAndCancel()
    }

    private func refresh() async {
        var parts = URLComponents(url: baseURL.appending(path: "api/overlay"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [URLQueryItem(name: "session_id", value: adoptedSession),
                            URLQueryItem(name: "pin", value: pinnedID),
                            URLQueryItem(name: "after", value: String(dismissedUtterance))]
        var request = URLRequest(url: parts.url!)
        request.timeoutInterval = 3
        do {
            let (data, response) = try await client.data(for: request)
            guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
            let decoder = JSONDecoder()
            decoder.keyDecodingStrategy = .convertFromSnakeCase
            let update = try decoder.decode(Snapshot.self, from: data)
            if update.sessionId != adoptedSession {
                adoptedSession = (update.isRecording || update.latest?.isRunning == true) ? update.sessionId : nil
                dismissedUtterance = 0
                pinnedID = nil
                pinnedQuestion = nil
                nameError = nil
            } else if let pinned = update.pinned, pinned.id == pinnedID {
                pinnedQuestion = pinned
            }
            if snapshot != update { snapshot = update }
            if !connected { connected = true }
        } catch {
            if !Task.isCancelled && connected { connected = false }
        }
    }

    func togglePin() {
        if pinnedID != nil {
            pinnedID = nil
            pinnedQuestion = nil
        } else if let question {
            pinnedQuestion = question
            pinnedID = question.id
        }
    }

    func skip(_ speaker: Speaker) {
        dismissedUtterance = max(dismissedUtterance, speaker.utterance)
        nameError = nil
    }

    func loadPeople() async {
        isLoadingPeople = true
        nameError = nil
        defer { isLoadingPeople = false }
        var request = URLRequest(url: baseURL.appending(path: "api/meeting/people"))
        request.timeoutInterval = 5
        do {
            let (data, response) = try await client.data(for: request)
            guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
            let decoder = JSONDecoder()
            decoder.keyDecodingStrategy = .convertFromSnakeCase
            let records = try decoder.decode(PeopleResponse.self, from: data).people
            people = records.filter { !$0.speakId.isEmpty }.sorted {
                $0.name.localizedStandardCompare($1.name) == .orderedAscending
            }
        } catch {
            if !Task.isCancelled { nameError = "暂时无法读取已登记人员，请重试。" }
        }
    }

    func assignSpeaker(_ speakID: String, for speaker: Speaker) async {
        guard let session = adoptedSession, !isSaving else { return }
        isSaving = true
        nameError = nil
        defer { isSaving = false }
        var request = URLRequest(url: baseURL.appending(path: "api/meeting/speaker"))
        request.httpMethod = "POST"
        request.timeoutInterval = 5
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        do {
            request.httpBody = try JSONSerialization.data(withJSONObject: ["session_id": session,
                                                                           "speaker_id": speaker.speakerId, "speak_id": speakID])
            let (data, response) = try await client.data(for: request)
            guard (response as? HTTPURLResponse)?.statusCode == 200 else {
                let details = try? JSONSerialization.jsonObject(with: data) as? [String: String]
                nameError = details?["error"] ?? "保存失败，请重试。"
                return
            }
            if adoptedSession == session { skip(speaker) }
        } catch {
            nameError = "暂时无法连接工作台，请重试。"
        }
    }
}

private final class FloatingPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

private struct OverlayView: View {
    @ObservedObject var feed: MeetingFeed
    let onHide: () -> Void
    let onOpenWorkstation: () -> Void
    let onOpenReview: () -> Void
    let onResize: (CGSize) -> Void
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            header
            if !feed.collapsed {
                content
                if let speaker = feed.speaker {
                    Divider()
                    speakerControls(speaker)
                }
                if let error = feed.nameError {
                    Label(error, systemImage: "exclamationmark.circle")
                        .font(.caption)
                        .foregroundStyle(.red)
                }
            }
        }
        .padding(.horizontal, feed.collapsed ? 11 : 15)
        .padding(.vertical, feed.collapsed ? 6 : 12)
        .frame(width: feed.collapsed ? 244 : 360)
        .fixedSize(horizontal: false, vertical: true)
        .modifier(PanelSurface(collapsed: feed.collapsed, reduceTransparency: reduceTransparency))
        .onGeometryChange(for: CGSize.self, of: { $0.size }, action: onResize)
        .task(id: feed.speaker) {
            if feed.speaker != nil { await feed.loadPeople() }
        }
    }

    private var header: some View {
        HStack(spacing: 7) {
            Label(feed.title, systemImage: "waveform")
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(.primary, feed.snapshot?.isRecording == true ? Color.teal : .secondary)
                .lineLimit(1)
                .layoutPriority(1)
            Spacer(minLength: 2)
            if feed.collapsed, feed.speaker != nil || feed.snapshot?.latest?.isRunning == true {
                Circle()
                    .fill(feed.speaker != nil ? Color.orange : .teal)
                    .frame(width: 6, height: 6)
                    .help(feed.speaker != nil ? "有说话人待标注" : "正在生成回答")
                    .accessibilityLabel(feed.speaker != nil ? "有说话人待标注" : "正在生成回答")
            }
            HStack(spacing: 2) {
                if !feed.collapsed {
                    if feed.question != nil {
                        iconButton(feed.pinnedID == nil ? "pin" : "pin.fill",
                                   label: feed.pinnedID == nil ? "固定当前回答" : "取消固定",
                                   selected: feed.pinnedID != nil, action: feed.togglePin)
                    }
                    iconButton("clock.arrow.circlepath", label: "会话复盘", action: onOpenReview)
                    iconButton("arrow.up.right.square", label: "打开工作台", action: onOpenWorkstation)
                }
                iconButton(feed.collapsed ? "chevron.down" : "chevron.up",
                           label: feed.collapsed ? "展开悬浮窗" : "折叠悬浮窗") { feed.collapsed.toggle() }
                iconButton("xmark", label: "隐藏悬浮窗", action: onHide)
            }
        }
        .frame(height: 25)
    }

    @ViewBuilder
    private var content: some View {
        if let question = feed.question {
            Text(question.question)
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(.secondary)
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)
                .help(question.question)
                .accessibilityHeading(.h2)

            let selected = feed.lane == .api ? question.api : question.agent
            HStack {
                Picker("回答路线", selection: $feed.lane) {
                    ForEach(MeetingFeed.Lane.allCases) { lane in Text(lane.rawValue).tag(lane) }
                }
                .labelsHidden()
                .pickerStyle(.segmented)
                .controlSize(.small)
                .fixedSize()
                Spacer()
                if feed.snapshot?.latest?.id != question.id && feed.snapshot?.latest?.isRunning == true {
                    status("下一轮生成中")
                } else if ["queued", "answering", "streaming"].contains(selected.status) {
                    status(selected.status == "queued" ? "排队中" : "生成中")
                } else if selected.status == "error" {
                    Text("生成失败").font(.caption).foregroundStyle(.red)
                }
            }
            AnswerText(answer: selected).id(question.id + feed.lane.rawValue)
        } else {
            Text(feed.snapshot?.captureError ?? (feed.snapshot?.isRecording == true
                 ? "发言定稿后显示回答。" : "在工作台开始会议后显示回答。"))
                .font(.system(size: 13))
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private func status(_ label: String) -> some View {
        ViewThatFits(in: .horizontal) {
            Label(label, systemImage: "ellipsis").fixedSize()
            Text(label)
        }
        .font(.caption)
        .foregroundStyle(.secondary)
        .lineLimit(1)
    }

    private func speakerControls(_ speaker: Speaker) -> some View {
        HStack(spacing: 8) {
            Label(speaker.label, systemImage: "person.crop.circle.badge.questionmark")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .help(speaker.text)
            Spacer(minLength: 4)
            Menu {
                if feed.isLoadingPeople {
                    Text("正在加载人员…")
                } else if feed.people.isEmpty {
                    Button("打开工作台添加已登记人员", action: onOpenWorkstation)
                    Button("重新加载") { Task { await feed.loadPeople() } }
                } else {
                    ForEach(feed.people) { person in
                        Button(displayName(person)) { Task { await feed.assignSpeaker(person.id, for: speaker) } }
                    }
                }
                Divider()
                Button("稍后标注") { feed.skip(speaker) }
            } label: {
                Text(feed.isSaving ? "正在标注…" : "标注姓名")
            }
            .menuStyle(.borderlessButton)
            .controlSize(.small)
            .fixedSize()
            .disabled(feed.isSaving)
            .accessibilityLabel("标注\(speaker.label)")
        }
    }

    private func displayName(_ person: RegisteredPerson) -> String {
        feed.people.filter { $0.name == person.name }.count > 1
            ? "\(person.name) · \(person.speakId.suffix(6))" : person.name
    }

    private func iconButton(_ icon: String, label: String, selected: Bool = false,
                            action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(selected ? Color.teal : .secondary)
                .frame(width: 24, height: 24)
                .contentShape(Rectangle())
        }
        .buttonStyle(.borderless)
        .help(label)
        .accessibilityLabel(label)
    }
}

private struct AnswerText: View {
    let answer: Answer
    @State private var textHeight: CGFloat = 21

    var body: some View {
        let source = answer.answer.isEmpty ? (answer.progress.isEmpty ? "等待回答" : answer.progress) : answer.answer
        let rendered = (try? AttributedString(markdown: source, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)))
            ?? AttributedString(source)
        ScrollView {
            Text(rendered)
                .font(.system(size: 14.5))
                .lineSpacing(4)
                .foregroundStyle(answer.answer.isEmpty ? .secondary : .primary)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.trailing, 5)
                .onGeometryChange(for: CGFloat.self, of: { ceil($0.size.height) }) { textHeight = $0 }
        }
        .frame(height: min(132, max(20, textHeight)))
        .scrollBounceBehavior(.basedOnSize)
        .defaultScrollAnchor(.top)
    }
}

private struct PanelSurface: ViewModifier {
    let collapsed: Bool
    let reduceTransparency: Bool

    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: collapsed ? 18 : 20)
        if reduceTransparency {
            content.background(Color(nsColor: .windowBackgroundColor), in: shape)
                .overlay(shape.strokeBorder(.primary.opacity(0.14), lineWidth: 1).allowsHitTesting(false))
        } else if #available(macOS 26.0, *) {
            content.glassEffect(.regular, in: shape)
        } else {
            content.background(.regularMaterial, in: shape)
                .overlay(shape.strokeBorder(.primary.opacity(0.14), lineWidth: 1).allowsHitTesting(false))
        }
    }
}

@MainActor
private final class OverlayDelegate: NSObject, NSApplicationDelegate {
    private let feed: MeetingFeed
    private var statusItem: NSStatusItem?
    private var panel: FloatingPanel?
    private lazy var review = MeetingReviewWindow(baseURL: feed.baseURL)

    init(port: Int) { feed = MeetingFeed(port: port) }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let frame = NSRect(x: 0, y: 0, width: 360, height: 92)
        let panel = FloatingPanel(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel],
                                  backing: .buffered, defer: false)
        panel.title = "会议悬浮窗"
        panel.level = .floating
        panel.isFloatingPanel = true
        panel.becomesKeyOnlyIfNeeded = true
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.isMovableByWindowBackground = true
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        let content = OverlayView(feed: feed, onHide: { [weak self] in self?.panel?.orderOut(nil) },
                                  onOpenWorkstation: { [weak self] in self?.openWorkstation() },
                                  onOpenReview: { [weak self] in self?.showReview() },
                                  onResize: { [weak self] in self?.resizePanel(to: $0) })
        let hosting = NSHostingView(rootView: content)
        hosting.sizingOptions = []
        panel.contentView = hosting
        if let screen = NSScreen.main {
            panel.setFrameTopLeftPoint(NSPoint(x: screen.visibleFrame.maxX - frame.width - 18, y: screen.visibleFrame.maxY - 18))
        }
        self.panel = panel
        panel.orderFrontRegardless()

        let status = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        status.button?.image = NSImage(systemSymbolName: "waveform", accessibilityDescription: "会议悬浮窗")
        status.button?.toolTip = "会议悬浮窗"
        let menu = NSMenu()
        menu.addItem(withTitle: "显示／隐藏悬浮窗", action: #selector(toggleVisibility), keyEquivalent: "")
        menu.addItem(withTitle: "会话复盘", action: #selector(showReview), keyEquivalent: "")
        menu.addItem(withTitle: "打开工作台", action: #selector(openWorkstation), keyEquivalent: "")
        menu.addItem(.separator())
        menu.addItem(withTitle: "退出悬浮窗", action: #selector(quit), keyEquivalent: "q")
        menu.items.forEach { $0.target = self }
        status.menu = menu
        statusItem = status
        feed.start()
    }

    func applicationWillTerminate(_ notification: Notification) { feed.stop() }

    private func resizePanel(to size: CGSize) {
        guard let panel else { return }
        let current = panel.frame
        let width = ceil(size.width)
        let height = ceil(size.height)
        guard width > 0, height > 0, width != current.width || height != current.height else { return }
        var frame = NSRect(x: current.maxX - width, y: current.maxY - height, width: width, height: height)
        if let bounds = panel.screen?.visibleFrame {
            frame.origin.x = min(max(frame.minX, bounds.minX), bounds.maxX - width)
            frame.origin.y = min(max(frame.minY, bounds.minY), bounds.maxY - height)
        }
        panel.setFrame(frame, display: true)
    }

    @objc private func toggleVisibility() {
        guard let panel else { return }
        if panel.isVisible { panel.orderOut(nil) } else { panel.orderFrontRegardless() }
    }

    @objc private func openWorkstation() { NSWorkspace.shared.open(feed.baseURL) }

    @objc private func showReview() {
        if panel?.isVisible == true {
            panel?.orderOut(nil)
            review.onClose = { [weak self] in self?.panel?.orderFrontRegardless() }
        }
        review.show()
    }

    @objc private func quit() { NSApp.terminate(nil) }
}

@main
struct MeetingOverlayApplication {
    @MainActor static func main() {
        let arguments = CommandLine.arguments
        let suppliedPort = arguments.firstIndex(of: "--port").flatMap { index in
            arguments.indices.contains(index + 1) ? Int(arguments[index + 1]) : nil
        }
        let port = suppliedPort.flatMap { (1...65535).contains($0) ? $0 : nil } ?? 8766
        let app = NSApplication.shared
        let delegate = OverlayDelegate(port: port)
        app.setActivationPolicy(.accessory)
        app.delegate = delegate
        app.run()
        withExtendedLifetime(delegate) {}
    }
}
