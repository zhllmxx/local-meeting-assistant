import AppKit
import AVKit
import SwiftUI

private struct ReviewSession: Decodable, Identifiable {
    let id: String
    let startedAt: String
    let endedAt: String?
    let captureError: String?
    let captureMode: String
    var title: String
    let turnCount: Int
    let queryCount: Int
    var hasNotes: Bool
    let recordingUrl: String?

    var modeLabel: String {
        switch captureMode {
        case "meeting_realtime": "实时会议"
        case "speaker_single": "扬声器单人"
        case "speaker_multi": "本地分人"
        default: id.hasPrefix("manual-") ? "手动问答" : "会议记录"
        }
    }

    var displayTitle: String { title.isEmpty ? modeLabel : title }
    var hasMaterial: Bool { turnCount > 0 || queryCount > 0 || recordingUrl != nil || hasNotes || !title.isEmpty }

    var dateLabel: String {
        let timestamp = String(startedAt.prefix(16)).replacingOccurrences(of: "T", with: " ")
        return timestamp.isEmpty ? id : timestamp
    }

    var endLabel: String? {
        endedAt.map { String($0.dropFirst(11).prefix(5)) }
    }
}

private struct ReviewTurn: Decodable, Identifiable {
    let ordinal: Int
    let time: String
    let startMs: Int?
    let speakerLabel: String
    let text: String
    let audioUrl: String?
    var id: Int { ordinal }

    var timestamp: String {
        guard let startMs, startMs >= 0 else { return time }
        let seconds = startMs / 1000
        return seconds >= 3600
            ? String(format: "%d:%02d:%02d", seconds / 3600, seconds / 60 % 60, seconds % 60)
            : String(format: "%02d:%02d", seconds / 60, seconds % 60)
    }
}

private struct ReviewAnswer: Decodable {
    let status: String
    let answer: String
    let error: String
    let elapsedMs: Int?

    var detail: String {
        switch status {
        case "answered": elapsedMs.map { String(format: "%.1f 秒", Double($0) / 1000) } ?? "已完成"
        case "error": "生成失败"
        case "queued", "answering", "streaming": "档案未收到最终回答"
        default: "无答复"
        }
    }
}

private struct ReviewQuery: Decodable, Identifiable {
    let id: String
    let time: String
    let question: String
    let meetingAnswer: String
    let api: ReviewAnswer
    let agent: ReviewAnswer
}

private struct ReviewNotes: Decodable {
    let title: String
    let notes: String
}

private struct ReviewDetail: Decodable {
    var session: ReviewSession
    let participants: [String]
    let turns: [ReviewTurn]
    let queries: [ReviewQuery]
    let review: ReviewNotes?
}

private struct ReviewList: Decodable {
    let sessions: [ReviewSession]
}

@MainActor
private final class ReviewStore: ObservableObject {
    struct Draft: Encodable, Equatable {
        var title = ""
        var notes = ""
    }

    let baseURL: URL
    @Published private(set) var sessions: [ReviewSession] = []
    @Published private(set) var detail: ReviewDetail?
    @Published private(set) var listError: String?
    @Published private(set) var detailError: String?
    @Published private(set) var saveError: String?
    @Published private(set) var saving = false
    @Published private(set) var loading = false
    @Published var drafts: [String: Draft] = [:]
    private var savedDrafts: [String: Draft] = [:]
    private var pendingDetail: UUID?

    init(baseURL: URL) { self.baseURL = baseURL }

    private func request<Response: Decodable>(_ path: String, body: Draft? = nil) async throws -> Response {
        var request = URLRequest(url: baseURL.appending(path: path))
        request.timeoutInterval = 8
        if let body {
            request.httpMethod = "POST"
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONEncoder().encode(body)
        }
        let (data, response) = try await URLSession.shared.data(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else {
            let message = (try? JSONDecoder().decode([String: String].self, from: data))?["error"]
            throw NSError(domain: "MeetingReview", code: 1, userInfo: [NSLocalizedDescriptionKey: message ?? "工作台暂时不可用。"])
        }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(Response.self, from: data)
    }

    func refresh() async {
        guard !loading else { return }
        loading = true
        listError = nil
        defer { loading = false }
        do {
            let result: ReviewList = try await request("api/review/sessions")
            sessions = result.sessions
        } catch {
            if !Task.isCancelled { listError = "无法读取会话档案，请检查工作台连接。" }
        }
    }

    func load(_ id: String) async {
        let requestID = UUID()
        pendingDetail = requestID
        if detail?.session.id != id { detail = nil }
        detailError = nil
        saveError = nil
        do {
            let result: ReviewDetail = try await request("api/review/session/\(id)")
            guard !Task.isCancelled, pendingDetail == requestID else { return }
            detail = result
            let draft = Draft(title: result.review?.title ?? "", notes: result.review?.notes ?? "")
            if !isDirty(id) { drafts[id] = draft }
            savedDrafts[id] = draft
        } catch {
            if !Task.isCancelled && pendingDetail == requestID { detailError = "无法打开这场会议。" }
        }
    }

    func isDirty(_ id: String) -> Bool { drafts[id, default: Draft()] != savedDrafts[id, default: Draft()] }

    func save(_ id: String) async {
        guard !saving, let draft = drafts[id] else { return }
        saving = true
        saveError = nil
        defer { saving = false }
        do {
            let result: ReviewNotes = try await request("api/review/session/\(id)", body: draft)
            let saved = Draft(title: result.title, notes: result.notes)
            if drafts[id] == draft { drafts[id] = saved }
            savedDrafts[id] = saved
            if let index = sessions.firstIndex(where: { $0.id == id }) {
                sessions[index].title = saved.title
                sessions[index].hasNotes = !saved.notes.isEmpty
            }
            if detail?.session.id == id {
                detail?.session.title = saved.title
                detail?.session.hasNotes = !saved.notes.isEmpty
            }
        } catch {
            if detail?.session.id == id { saveError = error.localizedDescription }
        }
    }
}

private struct ReviewView: View {
    enum Tab: String, CaseIterable, Identifiable {
        case transcript = "转写"
        case answers = "问答"
        case notes = "复盘笔记"
        var id: Self { self }
    }

    @ObservedObject var store: ReviewStore
    @State private var selected: String?
    @State private var tab = Tab.transcript
    @State private var search = ""
    @State private var player: AVPlayer?
    @State private var playingLabel = ""
    @State private var refreshID = 0

    private var sessions: [ReviewSession] {
        let keyword = search.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !keyword.isEmpty else { return store.sessions }
        return store.sessions.filter { "\($0.displayTitle) \($0.dateLabel)".localizedStandardContains(keyword) }
    }

    var body: some View {
        NavigationSplitView {
            List(selection: $selected) {
                ForEach(sessions) { session in
                    VStack(alignment: .leading, spacing: 3) {
                        HStack {
                            Text(session.displayTitle).font(.system(.body, weight: .medium)).lineLimit(1)
                            Spacer()
                            if session.hasNotes {
                                Image(systemName: "note.text").foregroundStyle(.secondary).accessibilityLabel("有复盘笔记")
                            }
                        }
                        Text(session.dateLabel).font(.caption).monospacedDigit().foregroundStyle(.secondary)
                    }
                    .padding(.vertical, 5)
                    .tag(session.id)
                }
            }
            .listStyle(.sidebar)
            .searchable(text: $search, placement: .sidebar, prompt: "搜索会话名称或日期")
            .navigationTitle("会话复盘")
            .navigationSplitViewColumnWidth(min: 210, ideal: 246, max: 300)
            .overlay {
                if store.loading && store.sessions.isEmpty { ProgressView().controlSize(.small) }
            }
        } detail: {
            if let detail = store.detail, detail.session.id == selected {
                detailView(detail)
            } else if let error = store.detailError ?? store.listError {
                ContentUnavailableView(error, systemImage: "exclamationmark.circle")
            } else if selected != nil {
                ProgressView("正在读取会话")
            } else {
                ContentUnavailableView("选择一场会议", systemImage: "clock.arrow.circlepath",
                                       description: Text("打开会话查看转写、问答和复盘笔记。"))
            }
        }
        .navigationSplitViewStyle(.balanced)
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button { refreshID += 1 } label: { Label("刷新档案", systemImage: "arrow.clockwise") }
                    .disabled(store.loading)
            }
            ToolbarItem(placement: .primaryAction) {
                Button { NSWorkspace.shared.open(store.baseURL) } label: {
                    Label("打开工作台", systemImage: "arrow.up.right.square")
                }
            }
        }
        .task(id: refreshID) {
            let prior = selected
            await store.refresh()
            if selected == nil {
                selected = store.sessions.first(where: \.hasMaterial)?.id ?? store.sessions.first?.id
            } else if selected == prior, let selected {
                await store.load(selected)
            }
        }
        .task(id: selected) {
            stopPlayback()
            tab = .transcript
            if let selected { await store.load(selected) }
        }
    }

    private func detailView(_ detail: ReviewDetail) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 8) {
                Text(detail.session.displayTitle).font(.largeTitle.weight(.semibold)).lineLimit(2)
                HStack(spacing: 10) {
                    Text(detail.session.endLabel.map { "\(detail.session.dateLabel)–\($0)" } ?? detail.session.dateLabel).monospacedDigit()
                    Text("\(detail.session.turnCount) 段转写")
                    Text("\(detail.session.queryCount) 组问答")
                }
                .font(.subheadline)
                .foregroundStyle(.secondary)
                if let error = detail.session.captureError, !error.isEmpty {
                    Label(error, systemImage: "exclamationmark.circle").font(.caption).foregroundStyle(.orange)
                }
                if !detail.participants.isEmpty {
                    Label(detail.participants.joined(separator: "、"), systemImage: "person.2")
                        .font(.subheadline).foregroundStyle(.secondary).lineLimit(2)
                }
                HStack {
                    Picker("复盘内容", selection: $tab) {
                        ForEach(Tab.allCases) { choice in Text(choice.rawValue).tag(choice) }
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .fixedSize()
                    Spacer()
                    if let recording = detail.session.recordingUrl {
                        Button { play(recording, label: "会议录音") } label: {
                            Label("播放录音", systemImage: "play.circle")
                        }
                    }
                }
                .padding(.top, 7)
            }
            .padding(.horizontal, 25)
            .padding(.vertical, 17)
            Divider()

            switch tab {
            case .transcript: transcript(detail.turns)
            case .answers: answers(detail.queries)
            case .notes: notes(detail.session.id)
            }

            if let player {
                Divider()
                HStack {
                    Text(playingLabel).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                    Spacer()
                    Button(action: stopPlayback) { Image(systemName: "xmark.circle.fill") }
                        .buttonStyle(.borderless).accessibilityLabel("关闭播放器")
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
                AudioPlayerView(player: player).frame(height: 48)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Color(nsColor: .textBackgroundColor))
    }

    @ViewBuilder
    private func transcript(_ turns: [ReviewTurn]) -> some View {
        if turns.isEmpty {
            ContentUnavailableView("没有转写", systemImage: "text.alignleft")
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(turns) { turn in
                        HStack(alignment: .top, spacing: 14) {
                            Text(turn.timestamp).font(.system(.caption, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .frame(width: 62, alignment: .trailing)
                            VStack(alignment: .leading, spacing: 4) {
                                if !turn.speakerLabel.isEmpty {
                                    Text(turn.speakerLabel).font(.caption.weight(.semibold)).foregroundStyle(Color.teal)
                                }
                                Text(turn.text).font(.body).lineSpacing(3).textSelection(.enabled)
                            }
                            Spacer(minLength: 0)
                            if let audio = turn.audioUrl {
                                Button { play(audio, label: "\(turn.timestamp) \(turn.speakerLabel)") } label: {
                                    Image(systemName: "play.circle")
                                }
                                .buttonStyle(.borderless).help("回听这段发言").accessibilityLabel("回听 \(turn.timestamp)")
                            }
                        }
                        .padding(.vertical, 11)
                        Divider()
                    }
                }
                .padding(.horizontal, 25)
            }
        }
    }

    @ViewBuilder
    private func answers(_ queries: [ReviewQuery]) -> some View {
        if queries.isEmpty {
            ContentUnavailableView("没有问答", systemImage: "bubble.left.and.bubble.right")
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 6) {
                    ForEach(queries) { query in
                        DisclosureGroup {
                            VStack(alignment: .leading, spacing: 14) {
                                if !query.meetingAnswer.isEmpty {
                                    Text(query.meetingAnswer).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                                }
                                reviewAnswer("API 快答", query.api)
                                Divider()
                                reviewAnswer("Pi 查证", query.agent)
                            }
                            .padding(.vertical, 10)
                        } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(query.time).font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                                Text(query.question).font(.body.weight(.medium)).lineLimit(3)
                            }
                        }
                        .padding(.vertical, 8)
                        Divider()
                    }
                }
                .padding(.horizontal, 25)
                .padding(.top, 8)
            }
        }
    }

    private func reviewAnswer(_ title: String, _ answer: ReviewAnswer) -> some View {
        let content = (try? AttributedString(markdown: answer.answer, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)))
            ?? AttributedString(answer.answer)
        return VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(title).font(.subheadline.weight(.semibold))
                Spacer()
                Text(answer.detail).font(.caption).foregroundStyle(.secondary)
            }
            if !answer.answer.isEmpty { Text(content).font(.body).lineSpacing(3).textSelection(.enabled) }
            if !answer.error.isEmpty { Text(answer.error).font(.caption).foregroundStyle(.red).textSelection(.enabled) }
        }
    }

    private func notes(_ id: String) -> some View {
        let title = Binding(get: { store.drafts[id]?.title ?? "" },
                            set: { store.drafts[id, default: .init()].title = $0 })
        let body = Binding(get: { store.drafts[id]?.notes ?? "" },
                           set: { store.drafts[id, default: .init()].notes = $0 })
        return VStack(alignment: .leading, spacing: 10) {
            TextField("会话名称", text: title, prompt: Text("例如：项目例会 · 预算确认"))
                .textFieldStyle(.roundedBorder)
            Text("复盘笔记").font(.headline)
            TextEditor(text: body)
                .font(.body)
                .padding(5)
                .accessibilityLabel("复盘笔记")
                .overlay(RoundedRectangle(cornerRadius: 6).strokeBorder(.quaternary, lineWidth: 1))
            HStack {
                if let error = store.saveError {
                    Text(error).foregroundStyle(.red).font(.caption)
                } else if store.isDirty(id) {
                    Text("有未保存的修改").foregroundStyle(.secondary).font(.caption)
                }
                Spacer()
                Button("保存笔记") { Task { await store.save(id) } }
                    .buttonStyle(.borderedProminent)
                    .keyboardShortcut("s", modifiers: .command)
                    .disabled(!store.isDirty(id) || store.saving)
            }
        }
        .padding(25)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private func play(_ path: String, label: String) {
        guard path.hasPrefix("/api/") else { return }
        stopPlayback()
        let audio = AVPlayer(url: store.baseURL.appending(path: String(path.dropFirst())))
        player = audio
        playingLabel = label
        audio.play()
    }

    private func stopPlayback() {
        player?.pause()
        player = nil
    }
}

private struct AudioPlayerView: NSViewRepresentable {
    let player: AVPlayer

    func makeNSView(context: Context) -> AVPlayerView {
        let view = AVPlayerView()
        view.controlsStyle = .inline
        return view
    }

    func updateNSView(_ view: AVPlayerView, context: Context) { view.player = player }
}

@MainActor
final class MeetingReviewWindow: NSObject, NSWindowDelegate {
    private let store: ReviewStore
    private var window: NSWindow?
    var onClose: (() -> Void)?

    init(baseURL: URL) { store = ReviewStore(baseURL: baseURL) }

    func show() {
        let window: NSWindow
        if let existing = self.window {
            window = existing
        } else {
            window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 940, height: 635),
                              styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                              backing: .buffered, defer: false)
            window.title = "会话复盘"
            window.toolbarStyle = .unified
            window.minSize = NSSize(width: 730, height: 450)
            window.isReleasedWhenClosed = false
            window.delegate = self
            window.contentViewController = NSHostingController(rootView: ReviewView(store: store))
            window.center()
            window.setFrameAutosaveName("MeetingReviewWindow")
            self.window = window
        }
        NSApp.activate()
        window.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) {
        // Recreate the view next time to stop playback and reload the archive. Drafts stay in the store.
        window = nil
        onClose?()
        onClose = nil
    }
}
