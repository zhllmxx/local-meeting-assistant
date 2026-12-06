import React, { useCallback, useEffect, useRef, useState } from "react";
import { createPortal, createRoot } from "react-dom";
import {
  AutoComplete,
  Button,
  Card,
  Col,
  ConfigProvider,
  Empty,
  Input,
  Modal,
  Popconfirm,
  Row,
  Segmented,
  Space,
  Tag,
  Tooltip,
  Typography,
  message,
} from "antd";
import {
  CheckOutlined,
  DeleteOutlined,
  EditOutlined,
  SendOutlined,
} from "@ant-design/icons";
import "antd/dist/reset.css";

const { Text, Paragraph } = Typography;
const { TextArea } = Input;
const REALTIME_MEETING = "meeting_realtime";

async function request(url, body) {
  const response = await fetch(url, body
    ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
    : {});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function setDot(id, ready) {
  const dot = document.getElementById(id);
  dot?.classList.toggle("ready", Boolean(ready));
  dot?.classList.toggle("error", !ready);
}

function attributedTranscript(item) {
  return item.speaker_label ? `${item.speaker_label}：${item.text}` : item.text;
}

function TranscriptRow({ item, onInsert, insertTarget, automatic, onName }) {
  const addTranscript = () => onInsert(attributedTranscript(item), insertTarget);
  return (
    <article className="transcript-entry" id={`transcript-${item.transcript_index}`} tabIndex={-1}>
      <div className="transcript-meta">
        <time>{item.time}</time>
        {item.speaker_label && (onName ? (
          <Button size="small" type="link" className="speaker-name-button" onClick={() => onName(item)}>
            {item.speaker_label}
          </Button>
        ) : <Tag color={item.speaker_id === null && !item.speaker_name ? "default" : "cyan"}>{item.speaker_label}</Tag>)}
      </div>
      <div className="transcript-body">
        {automatic ? <div className="transcript-text-button">{item.text}</div> : <button
          className="transcript-text-button"
          type="button"
          aria-label={`将转写加入 ${insertTarget === "query" ? "Query" : "Answer"}：${item.text}`}
          onClick={addTranscript}
          title={`点击加入 ${insertTarget === "query" ? "Query" : "Answer"}`}
        >
          {item.text}
        </button>}
        {item.audio_url && <audio className="transcript-audio" controls preload="none" src={item.audio_url} aria-label={`播放 ${item.time} 的原始录音`} />}
      </div>
    </article>
  );
}

function MeetingSetup({ people, busy, onConfirm, onCancel }) {
  const [rows, setRows] = useState([]);
  const options = people.map((person) => ({ value: person.name, label: person.speak_id ? `${person.name} · 已登记` : person.name }));
  const update = (id, values) => setRows((previous) => previous.map((row) => row.id === id ? { ...row, ...values } : row));
  const filled = rows.filter((row) => row.name.trim() || row.speak_id.trim());
  return (
    <Modal open title="开始实时会议" okText="确认并开始录制" cancelText="取消" confirmLoading={busy}
      onCancel={onCancel} onOk={() => onConfirm(filled.map(({ name, speak_id, provider_label }) => ({ name, speak_id, provider_label })))}
      okButtonProps={{ disabled: filled.some((row) => !row.name.trim()) }} maskClosable={false}>
      <p className="meeting-dialog-note">选已有人员或输入姓名。名单可以留空，会议中再标注说话人。</p>
      <div className="meeting-roster">
        {rows.map((row, index) => (
          <div className="meeting-roster-row" key={row.id}>
            <AutoComplete value={row.name} options={options} placeholder="搜索或输入姓名" aria-label={`参会人 ${index + 1}`}
              filterOption={(text, option) => option.value.toLowerCase().includes(text.toLowerCase())}
              onChange={(name) => update(row.id, { name, speak_id: "", provider_label: "" })}
              onSelect={(name) => {
                const person = people.find((item) => item.name === name);
                update(row.id, { name, speak_id: person.speak_id, provider_label: person.provider_label || "" });
              }} />
            <Input value={row.speak_id} aria-label={`声纹 ID ${index + 1}`} placeholder="SpeakId（可选）"
              onChange={(event) => update(row.id, { speak_id: event.target.value })} />
            <Button type="text" icon={<DeleteOutlined />} aria-label={`移除参会人 ${index + 1}`}
              onClick={() => setRows((previous) => previous.filter((item) => item.id !== row.id))} />
            {row.speak_id && <Input className="meeting-provider-label" value={row.provider_label}
              aria-label={`火山登记名 ${index + 1}`} placeholder="火山登记名（与姓名相同时可留空）"
              onChange={(event) => update(row.id, { provider_label: event.target.value })} />}
          </div>
        ))}
      </div>
      <Button onClick={() => setRows((previous) => [...previous, { id: crypto.randomUUID(), name: "", speak_id: "", provider_label: "" }])}>
        添加参会人
      </Button>
    </Modal>
  );
}

function NameMeetingSpeaker({ item, participants, voiceprintCandidate, onSave, onSkip, busy }) {
  const [name, setName] = useState(item.speaker_name || "");
  const [speakId, setSpeakId] = useState("");
  const save = () => { if (name.trim() && !busy) onSave(name.trim(), speakId.trim()); };
  return (
    <Modal open title={`标注${item.speaker_label || "说话人"}`} okText={speakId.trim() ? "保存并更新识别" : "保存姓名"} cancelText="稍后标注" onOk={save} onCancel={onSkip}
      confirmLoading={busy} okButtonProps={{ disabled: !name.trim() }} maskClosable={false}>
      <blockquote className="speaker-review-quote">{item.text}</blockquote>
      {item.audio_url && <audio className="transcript-audio" controls preload="none" src={item.audio_url} aria-label="回听这段发言" />}
      <AutoComplete autoFocus className="speaker-review-name" options={participants.map((value) => ({ value }))} value={name}
        placeholder="选择参会人或输入新姓名" aria-label="说话人姓名" onChange={setName}
        filterOption={(text, option) => option.value.toLowerCase().includes(text.toLowerCase())} />
      {voiceprintCandidate && <div className="voiceprint-candidate">
        <Text strong>声纹样本 · 已收集 {voiceprintCandidate.duration_seconds} 秒</Text>
        {voiceprintCandidate.ready
          ? <a href={voiceprintCandidate.audio_url} download="voiceprint-sample.wav">下载 5–30 秒 WAV 样本进行注册</a>
          : <Text type="secondary">至少需要 5 秒清晰语音。会议继续后会自动累计，最多保存 30 秒。</Text>}
      </div>}
      <Input className="speaker-review-speak-id" value={speakId} onChange={(event) => setSpeakId(event.target.value)}
        placeholder="声纹注册后粘贴 SpeakId（可选）" aria-label="新注册的 SpeakId" />
      <p className="meeting-dialog-note">粘贴新 SpeakId 并保存后，会加入当前会议的声纹候选并重连 ASR。本轮问答仍使用原始说话人标签。</p>
    </Modal>
  );
}

function TranscriptDropField({ label, value, onChange, placeholder }) {
  return (
    <div className="drop-field-wrap">
      <div className="field-label"><Text strong>{label}</Text><Text type="secondary">可点击转写加入</Text></div>
      <TextArea
        className="transcript-drop-field"
        autoSize={{ minRows: 3, maxRows: 8 }}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
      />
    </div>
  );
}

function AnswerResult({ label, result, kind }) {
  const status = { queued: "排队中", answering: "生成中", streaming: "流式输出", answered: "已完成", error: "失败", not_requested: "未运行" }[result.status] || "等待中";
  const active = ["queued", "answering", "streaming"].includes(result.status);
  return (
    <section className={`answer-lane answer-lane-${kind}`} aria-label={label}>
      <div className="answer-lane-heading">
        <Text strong>{label}</Text>
        <Tag color={result.status === "error" ? "red" : result.status === "answered" ? "green" : active ? "blue" : "default"}>{status}</Tag>
      </div>
      {active && <div className="answer-progress">{result.progress || "等待返回…"}</div>}
      <Paragraph className="qa-answer">{result.answer || (result.status === "not_requested" ? "这条历史记录未运行 Agent。" : active ? "" : "暂无内容")}</Paragraph>
      {result.error && <div className="answer-error">{result.error}</div>}
      {kind === "agent" && result.tools?.length > 0 && <div className="tool-trace">{result.tools.slice(-2).map((step, index) => <div key={index}>{step.detail}</div>)}</div>}
      {(result.first_token_ms != null || result.elapsed_ms != null) && <div className="answer-timing">
        {result.first_token_ms != null && `首字 ${(result.first_token_ms / 1000).toFixed(1)}s`}
        {result.elapsed_ms != null && ` · 总计 ${(result.elapsed_ms / 1000).toFixed(1)}s`}
      </div>}
    </section>
  );
}

function QueryHistoryItem({ item, onSave, singleSpeaker }) {
  const api = item.api || { status: item.status, answer: item.answer, error: item.error };
  const agent = item.agent || { status: "not_requested", answer: "" };
  const [editing, setEditing] = useState(false);
  const [question, setQuestion] = useState(item.question || item.query || "");
  const [meetingAnswer, setMeetingAnswer] = useState(item.meeting_answer || "");
  const [answer, setAnswer] = useState(api.answer || "");
  const [agentAnswer, setAgentAnswer] = useState(agent.answer || "");
  const [saving, setSaving] = useState(false);
  const pending = [api, agent].some((result) => ["queued", "answering", "streaming"].includes(result.status));

  useEffect(() => {
    if (!editing) {
      setQuestion(item.question || item.query || "");
      setMeetingAnswer(item.meeting_answer || "");
      setAnswer(api.answer || "");
      setAgentAnswer(agent.answer || "");
    }
  }, [item.id, item.question, item.query, item.meeting_answer, api.answer, agent.answer, editing]);

  const save = async () => {
    setSaving(true);
    try {
      await onSave(item.id, question, meetingAnswer, answer, agent.status === "not_requested" ? undefined : agentAnswer);
      setEditing(false);
    } catch (error) {
      message.error(error.message || String(error));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card size="small" className="qa-card">
      <div className="qa-card-heading">
        <Space size={8}><Text type="secondary">{item.time}</Text><Text type="secondary">{pending ? "双路并行处理中" : "回答已完成"}</Text></Space>
        <Tooltip title={pending ? "回答完成后可编辑" : "编辑这组问答"}>
          <Button size="small" type="text" icon={<EditOutlined />} aria-label="编辑问答" disabled={pending} onClick={() => setEditing(!editing)} />
        </Tooltip>
      </div>
      {editing ? (
        <Space direction="vertical" size={10} className="full-width">
          <div><div className="field-label"><Text strong>{singleSpeaker ? "对方的问题" : "Query"}</Text></div><TextArea autoSize={{ minRows: 2, maxRows: 6 }} value={question} onChange={(event) => setQuestion(event.target.value)} /></div>
          {(!singleSpeaker || meetingAnswer) && <div><div className="field-label"><Text strong>会议 Answer 原话</Text></div><TextArea autoSize={{ minRows: 2, maxRows: 6 }} value={meetingAnswer} onChange={(event) => setMeetingAnswer(event.target.value)} /></div>}
          <div><div className="field-label"><Text strong>API 答案</Text></div><TextArea autoSize={{ minRows: 3, maxRows: 9 }} value={answer} onChange={(event) => setAnswer(event.target.value)} /></div>
          {agent.status !== "not_requested" && <div><div className="field-label"><Text strong>Agent 答案</Text></div><TextArea autoSize={{ minRows: 3, maxRows: 9 }} value={agentAnswer} onChange={(event) => setAgentAnswer(event.target.value)} /></div>}
          <Space><Button type="primary" size="small" icon={<CheckOutlined />} loading={saving} onClick={save}>保存修改</Button><Button size="small" onClick={() => setEditing(false)}>取消</Button></Space>
        </Space>
      ) : (
        <div className="qa-card-content">
          <div className="qa-block"><Text className="qa-label">{singleSpeaker ? "对方的问题" : "Query"}</Text><Paragraph className="qa-question">{item.question || item.query}</Paragraph></div>
          {item.meeting_answer && <div className="qa-block"><Text className="qa-label">会议 Answer 原话</Text><Paragraph className="qa-meeting-answer">{item.meeting_answer}</Paragraph></div>}
          <div className="answer-columns"><AnswerResult label="API 答案" result={api} kind="api" /><AnswerResult label="Pi 资料查证" result={agent} kind="agent" /></div>
        </div>
      )}
    </Card>
  );
}

function CaptureMonitor({ onQueryUpdate, realtimeMeeting }) {
  const [live, setLive] = useState({
    connected: false,
    capture: "stopped",
    device_name: "",
    rms: 0,
    dbfs: -90,
    segment_seconds: 0,
    segment_state: "idle",
    asr_status: "idle",
    asr_kind: "",
    asr_text: "",
    asr_index: 0,
  });
  const samples = useRef(Array(100).fill(0));
  const canvas = useRef(null);

  useEffect(() => {
    const source = new EventSource("/api/events");
    const eventNames = [
      "snapshot", "meter", "speech_started", "segment_discarded", "asr_queued", "qa_updated",
      "asr_started", "asr_partial", "asr_preview_done", "asr_done", "asr_error",
      "asr_idle", "capture_started", "capture_stopping", "capture_stream_ended", "capture_stopped",
      "realtime_connected", "realtime_reconnecting",
    ];
    const onEvent = (event) => {
      try {
        const next = JSON.parse(event.data);
        if (event.type === "qa_updated") { onQueryUpdate(next); return; }
        if (event.type === "snapshot") {
          samples.current = Array(100).fill(levelFromDbfs(next.dbfs));
        } else if (event.type === "meter") {
          samples.current.push(levelFromDbfs(next.dbfs));
          if (samples.current.length > 100) samples.current.shift();
        }
        setLive((previous) => ({ ...previous, ...next, connected: true }));
      } catch (error) {
        console.error("Invalid capture telemetry event", error);
      }
    };
    for (const name of eventNames) source.addEventListener(name, onEvent);
    source.onerror = () => setLive((previous) => ({ ...previous, connected: false }));
    return () => source.close();
  }, [onQueryUpdate]);

  useEffect(() => {
    const element = canvas.current;
    const context = element?.getContext("2d");
    if (!element || !context) return undefined;
    let timer = 0;
    const draw = () => {
      const rect = element.getBoundingClientRect();
      const ratio = Math.max(1, window.devicePixelRatio || 1);
      const width = Math.max(1, Math.round(rect.width * ratio));
      const height = Math.max(1, Math.round(rect.height * ratio));
      if (element.width !== width || element.height !== height) {
        element.width = width;
        element.height = height;
      }
      context.clearRect(0, 0, width, height);
      context.fillStyle = "#f7faf9";
      context.fillRect(0, 0, width, height);
      context.strokeStyle = "#dfe8e5";
      context.lineWidth = ratio;
      context.beginPath();
      context.moveTo(0, height / 2);
      context.lineTo(width, height / 2);
      context.stroke();

      const values = samples.current;
      const center = height / 2;
      const maxHeight = height * 0.42;
      const upper = values.map((value, index) => [
        index * width / Math.max(1, values.length - 1),
        center - Math.max(1.5 * ratio, value * maxHeight),
      ]);
      const lower = values.map((value, index) => [
        index * width / Math.max(1, values.length - 1),
        center + Math.max(1.5 * ratio, value * maxHeight),
      ]).reverse();
      context.beginPath();
      for (let index = 0; index < upper.length; index += 1) {
        const [x, y] = upper[index];
        if (index === 0) context.moveTo(x, y);
        else context.lineTo(x, y);
      }
      for (const [x, y] of lower) context.lineTo(x, y);
      context.closePath();
      context.fillStyle = live.capture === "recording" ? "rgba(23, 107, 103, 0.24)" : "rgba(111, 128, 138, 0.14)";
      context.fill();
      context.strokeStyle = live.capture === "recording" ? "#176b67" : "#829098";
      context.lineWidth = 1.5 * ratio;
      context.beginPath();
      upper.forEach(([x, y], index) => index === 0 ? context.moveTo(x, y) : context.lineTo(x, y));
      context.stroke();
    };
    draw();
    timer = window.setInterval(draw, 80);
    return () => window.clearInterval(timer);
  }, [live.capture]);

  const captureLabel = live.capture !== "recording" ? "未采集"
    : live.segment_state === "collecting" ? "正在采集语音片段"
      : live.segment_state === "asr" ? "音频已送入 ASR"
        : live.segment_state === "queued" || live.segment_state === "preview_queued" ? "音频已进入 ASR 队列"
          : "持续采集中";
  const asrLabels = {
    connecting: "正在连接火山实时识别",
    reconnecting: "正在重连火山实时识别",
    idle: "等待音频片段",
    queued: "已进入豆包 ASR 队列",
    processing: "音频已送入豆包，正在识别",
    streaming: "豆包正在流式返回文本",
    preview_ready: "实时预览已更新，最终文本待分段结束",
    complete: "最终识别完成",
    error: live.asr_error || "ASR 处理失败",
  };
  const dbfs = Number.isFinite(Number(live.dbfs)) ? Number(live.dbfs).toFixed(1) : "-90.0";

  return (
    <section className="capture-monitor" aria-label="实时音频与 ASR 状态">
      <div className="monitor-head">
        <div className="monitor-title">
          <strong>实时音频</strong>
          <span>{live.device_name || "等待采集设备"}</span>
        </div>
        <div className="monitor-metrics">
          <span className={`monitor-dot ${live.capture === "recording" ? "live" : ""}`} />
          <span>{captureLabel}</span>
          <span className="monitor-reading">RMS {live.rms || 0} · {dbfs} dBFS</span>
        </div>
      </div>
      <canvas ref={canvas} className="monitor-wave" aria-label="最近十秒音频电平波形" />
      <div className="monitor-detail">
        {!realtimeMeeting && <span className="segment-reading">当前分段 {Number(live.segment_seconds || 0).toFixed(1)} 秒</span>}
        <div className="asr-live">
          <div className="asr-live-heading">
            <strong>豆包 ASR</strong>
            <span>{asrLabels[live.asr_status] || "等待音频片段"}</span>
            {live.asr_kind === "preview" && <Tag color="cyan">滚动预览</Tag>}
          </div>
          <div className={`asr-live-text ${live.asr_status === "streaming" ? "streaming" : ""}`}>
            {live.asr_text || "等待音频送入 ASR"}
          </div>
        </div>
        <span className={`event-connection ${live.connected ? "connected" : ""}`} title={live.connected ? "实时状态连接正常" : "正在连接实时状态"} />
      </div>
    </section>
  );
}

function levelFromDbfs(dbfs) {
  const value = Number(dbfs);
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, (value + 72) / 48));
}

function PortraitPanel({ portrait = {}, singleSpeaker, hasTranscript, onAnalyze, onClear }) {
  const [submitting, setSubmitting] = useState(false);
  const busy = submitting || ["queued", "analyzing"].includes(portrait.status);
  const result = portrait.result;
  const evidence = new Map((result?.evidence || []).map((item) => [item.evidenceId, item]));
  const labels = { queued: "等待更新", analyzing: "分析中", ready: "已更新", error: "更新失败" };
  const analyze = async () => {
    setSubmitting(true);
    try { await onAnalyze(); }
    finally { setSubmitting(false); }
  };
  const locate = (item) => {
    const row = document.getElementById(`transcript-${item.transcript_index}`);
    row?.scrollIntoView({ behavior: "smooth", block: "center" });
    row?.focus({ preventScroll: true });
  };
  return <>
    <div className="panel-heading portrait-heading">
      <div><h2>画像分析</h2><Tag color={portrait.status === "error" ? "red" : busy ? "blue" : "default"}>{labels[portrait.status] || "等待转写"}</Tag></div>
      <Space size={2}>
        <Button size="small" type="text" loading={busy} disabled={!portrait.available || !singleSpeaker || !hasTranscript}
          onClick={analyze}>{result ? "重新分析" : "分析当前会话"}</Button>
        {result && <Popconfirm title="清空本次画像？" description="后续分析只使用新收到的转写。" okText="清空" cancelText="取消" onConfirm={onClear}>
          <Button size="small" type="text" icon={<DeleteOutlined />} aria-label="清空画像" />
        </Popconfirm>}
      </Space>
    </div>
    <div className="portrait-body" aria-live="polite">
      <div className="portrait-scope">本次会话观察 · 自动更新 · 推测待验证</div>
      {!portrait.available ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="尚未连接画像分析服务。" />
        : !singleSpeaker ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="切换到扬声器单人模式，分析同一位说话人。" />
        : !result ? <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={busy ? "正在整理对方的发言与原话依据…" : "收到对方转写后，自动分析关注点、沟通方式和应对建议。"} />
        : <>
          <Paragraph className="portrait-summary">{result.summary}</Paragraph>
          {[["focus-", "关注点"], ["style-", "沟通方式"], ["suggestion-", "应对建议"]].map(([prefix, title]) => {
            const claims = result.claims.filter((claim) => claim.claimId.startsWith(prefix));
            return <section className="portrait-section" key={prefix}>
              <h3>{title}</h3>
              {claims.length ? claims.map((claim) => <div className="portrait-claim" key={claim.claimId}>
                <p>{claim.statement}</p>
                {claim.caveats.length > 0 && <div className="portrait-caveat">{claim.caveats.join("；")}</div>}
                <div className="portrait-citations">{claim.evidenceIds.map((id) => {
                  const item = evidence.get(id);
                  return item ? <button type="button" className="portrait-citation" key={id} onClick={() => locate(item)}
                    title={item.excerpt}>{item.time || "原话"} · {item.excerpt.slice(0, 30)}{item.excerpt.length > 30 ? "…" : ""}</button> : null;
                })}</div>
              </div>) : <Text type="secondary">暂未获得足够依据</Text>}
            </section>;
          })}
          <details className="portrait-unknowns"><summary>信息缺口与适用范围</summary>
            {result.knownUnknowns.map((item) => <p key={item.unknownId}>{item.question} <span>{item.impact}</span></p>)}
            {result.qualitativeWarnings.map((text, index) => <p key={index}>{text}</p>)}
          </details>
          <div className="portrait-footer">更新于 {portrait.updated_at ? new Date(portrait.updated_at).toLocaleTimeString("zh-CN", { hour12: false }) : "—"}
            {` · 最近 ${portrait.analyzed_count} / ${portrait.total_count} 段`}
            {portrait.elapsed_ms != null && ` · ${(portrait.elapsed_ms / 1000).toFixed(1)}s`}</div>
        </>}
      {portrait.error && <div className="answer-error" role="alert">{portrait.error}</div>}
    </div>
  </>;
}

function MeetingApp() {
  const [state, setState] = useState({
    capture: "stopped", transcript: [], answers: [], queries: [], session_id: null,
    services: { huoshan_llm: false, doubao_asr: false },
  });
  const [question, setQuestion] = useState("");
  const [meetingAnswer, setMeetingAnswer] = useState("");
  const [insertTarget, setInsertTarget] = useState("query");
  const [sending, setSending] = useState(false);
  const [mode, setMode] = useState(REALTIME_MEETING);
  const [devices, setDevices] = useState([]);
  const [captureBusy, setCaptureBusy] = useState(false);
  const [setupOpen, setSetupOpen] = useState(false);
  const [people, setPeople] = useState([]);
  const [reviewSession, setReviewSession] = useState(null);
  const [manualNameTarget, setManualNameTarget] = useState(null);
  const [skippedUtterances, setSkippedUtterances] = useState(() => new Set());
  const [naming, setNaming] = useState(false);
  const modeInitialized = useRef(false);
  const singleSpeaker = mode === "speaker_single";
  const multiSpeaker = mode === "speaker_multi";
  const realtimeMeeting = mode === REALTIME_MEETING;
  const captureActive = state.capture === "recording" || state.capture === "stopping";
  const [messageApi, contextHolder] = message.useMessage();

  const onQueryUpdate = useCallback(({ session_id, query }) => {
    setState((previous) => {
      if (previous.session_id !== session_id || !previous.queries.some((item) => item.id === query.id && item.generation === query.generation)) return previous;
      const queries = previous.queries.map((item) => item.id === query.id && item.generation === query.generation ? query : item);
      return { ...previous, queries, answers: queries };
    });
  }, []);

  const showError = useCallback((error) => {
    const banner = document.getElementById("error-banner");
    if (banner) {
      banner.textContent = error.message || String(error);
      banner.classList.remove("hidden");
    }
    messageApi.error(error.message || String(error));
  }, [messageApi]);

  const refreshState = useCallback(async () => {
    const next = await request("/api/state");
    setState(next);
    const transcriptCount = document.getElementById("transcript-count");
    if (transcriptCount) transcriptCount.textContent = `${next.transcript.length} 段`;
    setDot("llm-dot", next.services.huoshan_llm);
    setDot("asr-dot", next.services.doubao_asr);
    const recording = next.capture === "recording";
    const stopping = next.capture === "stopping";
    if (recording || stopping || (!modeInitialized.current && next.capture_mode === REALTIME_MEETING)) {
      setMode(next.capture_mode || "general");
    }
    if ((recording || stopping) && next.capture_mode === REALTIME_MEETING) setReviewSession(next.session_id);
    modeInitialized.current = true;
    document.getElementById("audio-dot")?.classList.toggle("ready", recording);
    document.getElementById("audio-dot")?.classList.toggle("error", !recording);
    document.getElementById("capture-indicator")?.classList.toggle("live", recording);
    const title = document.getElementById("capture-title");
    if (title) title.textContent = recording ? "正在采集" : stopping ? "正在收尾转写" : "未开始采集";
    const subtitle = document.getElementById("capture-subtitle");
    if (subtitle) subtitle.textContent = next.session_id
      ? `本地会话 ${next.session_id}${next.live?.device_name ? ` · ${next.live.device_name}` : ""}`
      : "选择采集设备后手动开始";
    const system = document.getElementById("system-device");
    if (system) {
      system.disabled = recording || stopping;
    }
    document.getElementById("start-button")?.classList.toggle("hidden", recording || stopping);
    document.getElementById("stop-button")?.classList.toggle("hidden", !recording);
    const stop = document.getElementById("stop-button");
    if (stop) stop.disabled = stopping;
    if (next.capture_error) showError(new Error(next.capture_error));
  }, [showError]);

  const refreshDevices = useCallback(async () => {
    const result = await request("/api/devices");
    setDevices(result.devices);
  }, []);

  useEffect(() => {
    const available = singleSpeaker ? devices.filter((device) => device.id === "screen" || device.id === "global") : devices;
    const system = document.getElementById("system-device");
    if (system) {
      const previousId = system.value;
      system.replaceChildren(...available.map((device) => new Option(device.name, device.id)));
      const preferred = available.find((device) => captureActive && device.id === state.live?.device_id)
        || available.find((device) => device.id === previousId)
        || available.find((device) => !singleSpeaker && !multiSpeaker && !realtimeMeeting && device.name === "MacBook Pro麦克风")
        || available.find((device) => device.id === "screen")
        || available.find((device) => device.id === "global");
      if (preferred) system.value = preferred.id;
      system.disabled = captureActive || captureBusy;
    }
  }, [devices, singleSpeaker, multiSpeaker, realtimeMeeting, captureActive, captureBusy, state.live?.device_id]);

  useEffect(() => {
    document.getElementById("transcript-insert-controls")?.classList.toggle("hidden", singleSpeaker);
    document.getElementById("transcript-heading").textContent = singleSpeaker ? "对方的实时转写" : (multiSpeaker || realtimeMeeting) ? "多人实时转写" : "实时转写素材";
    document.getElementById("transcript-helper").textContent = singleSpeaker
      ? "对方停止说话 800ms 后自动提交，每段原声可点击播放。"
      : realtimeMeeting ? "火山定稿后自动提交双路问答。点击姓名或说话人标签可以更正。"
      : multiSpeaker ? "说话人编号在本场会议内使用。点击转写可连同编号加入 Query 或 Answer。"
        : "先选 Query 或 Answer，再点击任意转写片段即可加入。";
    document.getElementById("assistant-heading").textContent = singleSpeaker ? "实时回答" : "问答编排";
    document.getElementById("assistant-subtitle").textContent = singleSpeaker ? "结合简历、面经与历史对话"
      : realtimeMeeting ? "API 快答与 Pi 资料查证并行" : multiSpeaker ? "从多人转写中选取问题和上下文" : "自动问答，也可人工组合后发送";
    document.getElementById("start-button").textContent = realtimeMeeting ? "开始会议" : "开始采集";
  }, [singleSpeaker, multiSpeaker, realtimeMeeting]);

  useEffect(() => {
    refreshState().catch(showError);
    refreshDevices().catch(showError);
    const timer = window.setInterval(() => refreshState().catch(showError), 1200);
    return () => window.clearInterval(timer);
  }, [refreshState, refreshDevices, showError]);

  const startCapture = useCallback(async (participants = []) => {
    const button = document.getElementById("start-button");
    button.disabled = true;
    setCaptureBusy(true);
    try {
      const session = await request("/api/capture/start", { system_device: document.getElementById("system-device")?.value,
        include_mic: false, mode, participants });
      setSetupOpen(false);
      setManualNameTarget(null);
      setReviewSession(mode === REALTIME_MEETING ? session.session_id : null);
      setSkippedUtterances(new Set());
      document.getElementById("error-banner")?.classList.add("hidden");
      await refreshState();
    } catch (error) { showError(error); }
    finally { button.disabled = false; setCaptureBusy(false); }
  }, [mode, refreshState, showError]);

  useEffect(() => {
    const refreshButton = document.getElementById("refresh-devices");
    const refresh = () => refreshDevices().catch(showError);
    const startButton = document.getElementById("start-button");
    const start = () => {
      if (realtimeMeeting) {
        setSetupOpen(true);
        request("/api/meeting/people").then((result) => setPeople(result.people)).catch(showError);
      } else {
        startCapture();
      }
    };
    const stopButton = document.getElementById("stop-button");
    const stop = async () => {
      stopButton.disabled = true;
      try { await request("/api/capture/stop", {}); await refreshState(); }
      catch (error) { showError(error); }
      finally { stopButton.disabled = false; }
    };
    refreshButton?.addEventListener("click", refresh);
    startButton?.addEventListener("click", start);
    stopButton?.addEventListener("click", stop);
    return () => {
      refreshButton?.removeEventListener("click", refresh);
      startButton?.removeEventListener("click", start);
      stopButton?.removeEventListener("click", stop);
    };
  }, [refreshState, refreshDevices, showError, realtimeMeeting, startCapture]);

  const insertTranscript = (text, destination) => {
    if (destination === "query") setQuestion((value) => value ? `${value}\n${text}` : text);
    else setMeetingAnswer((value) => value ? `${value}\n${text}` : text);
    messageApi.success(`已放入 ${destination === "query" ? "Query" : "Answer"}`);
  };

  const saveQuery = async (id, editedQuestion, editedMeetingAnswer, answer, agentAnswer) => {
    await request("/api/queries/update", {
      id, question: editedQuestion, meeting_answer: editedMeetingAnswer, answer, agent_answer: agentAnswer,
    });
    await refreshState();
    messageApi.success("问答已保存");
  };

  const submitQuery = async (event) => {
    event.preventDefault();
    if (!question.trim()) {
      messageApi.warning("先把 Query 片段放到问题框里。");
      return;
    }
    setSending(true);
    try {
      await request("/api/ask", { question: question.trim(), meeting_answer: meetingAnswer.trim() });
      setQuestion("");
      setMeetingAnswer("");
      await refreshState();
      messageApi.success("已提交，问答按顺序生成");
    } catch (error) { showError(error); }
    finally { setSending(false); }
  };

  const clearQueries = async () => {
    try {
      const result = await request("/api/queries/clear", {});
      setQuestion("");
      setMeetingAnswer("");
      await refreshState();
      messageApi.success(`已清空 ${result.cleared} 组问答`);
    } catch (error) { showError(error); }
  };

  const analyzePortrait = async () => {
    try { await request("/api/portrait/analyze", {}); await refreshState(); }
    catch (error) { showError(error); }
  };

  const clearPortrait = async () => {
    try { await request("/api/portrait/clear", {}); await refreshState(); }
    catch (error) { showError(error); }
  };

  const copyTranscript = async () => {
    const text = [...state.transcript].reverse().map((item) => `${item.time} ${attributedTranscript(item)}`).join("\n");
    try {
      await navigator.clipboard.writeText(text);
      messageApi.success("已复制转写");
    } catch (error) { showError(error); }
  };

  useEffect(() => {
    const button = document.getElementById("copy-transcript");
    button?.addEventListener("click", copyTranscript);
    return () => button?.removeEventListener("click", copyTranscript);
  }, [copyTranscript]);

  const transcript = (state.transcript || []).map((item, index) => ({ ...item, transcript_index: index })).reverse().map((item) => ({
    ...item,
    audio_url: item.audio_url || (!Object.hasOwn(item, "speaker_id") && state.session_id && item.utterance
      ? `/api/audio/${encodeURIComponent(state.session_id)}/${item.utterance}`
      : ""),
  }));
  const queries = [...(state.queries || state.answers || [])].reverse();
  const meetingSession = state.capture_mode === REALTIME_MEETING;
  const reviewItem = meetingSession && !setupOpen && (manualNameTarget || (reviewSession === state.session_id && state.transcript.find((item) => (
    item.speaker_id && !item.speaker_name && !skippedUtterances.has(`${state.session_id}:${item.utterance}`)
  ))));
  const skipReview = () => {
    setSkippedUtterances((previous) => new Set([...previous, `${state.session_id}:${reviewItem.utterance}`]));
    setManualNameTarget(null);
  };
  const saveSpeakerName = async (name, speakId = "") => {
    setNaming(true);
    try {
      await request("/api/meeting/speaker", {
        session_id: state.session_id, speaker_id: reviewItem.speaker_id, name, speak_id: speakId,
      });
      await refreshState();
      skipReview();
    } catch (error) { showError(error); }
    finally { setNaming(false); }
  };

  return (
    <ConfigProvider theme={{ token: { colorPrimary: "#176b67", borderRadius: 5, fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif" } }}>
      {contextHolder}
      {setupOpen && <MeetingSetup people={people} busy={captureBusy} onConfirm={startCapture}
        onCancel={() => { if (!captureBusy) setSetupOpen(false); }} />}
      {reviewItem && <NameMeetingSpeaker key={`${state.session_id}:${reviewItem.utterance}`} item={reviewItem}
        participants={state.participants || []}
        voiceprintCandidate={state.voiceprint_candidates?.[String(reviewItem.speaker_id)]}
        busy={naming} onSave={saveSpeakerName} onSkip={skipReview} />}
      {createPortal(<PortraitPanel portrait={state.portrait} singleSpeaker={state.session_id ? state.capture_mode === "speaker_single" : singleSpeaker}
        hasTranscript={state.transcript.length > 0} onAnalyze={analyzePortrait} onClear={clearPortrait} />,
        document.getElementById("portrait-root"))}
      {createPortal(
        <div className="capture-mode-bar">
          <Segmented aria-label="工作台模式" value={mode} onChange={setMode} disabled={captureActive || captureBusy}
            options={[{ label: "实时会议", value: REALTIME_MEETING }, { label: "扬声器单人", value: "speaker_single" },
              { label: "本地分人", value: "speaker_multi" }, { label: "通用采集", value: "general" }]} />
          <span className="mode-description">{singleSpeaker ? "对方一人发言 · 800ms 静音自动提问 · 每问一答"
            : realtimeMeeting ? (captureActive && state.participants?.length ? `参会人 · ${state.participants.join("、")}` : "会前选人 · 实时转写和双路问答")
              : multiSpeaker ? "本地标注匿名说话人 · 手动选取问答片段" : "选择音频输入 · 自动问答 · 支持手动编排"}</span>
        </div>, document.getElementById("capture-mode-root"),
      )}
      {createPortal(<CaptureMonitor onQueryUpdate={onQueryUpdate} realtimeMeeting={realtimeMeeting} />, document.getElementById("telemetry-root"))}
      {createPortal(
        <div className="transcript-react-list">
          {transcript.length
            ? transcript.map((item) => (
                <TranscriptRow key={item.transcript_index} item={item} onInsert={insertTranscript} insertTarget={insertTarget}
                  automatic={singleSpeaker} onName={meetingSession && item.speaker_id ? setManualNameTarget : undefined} />
              ))
            : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="开始采集后，转写片段会显示在这里。" />}
        </div>,
        document.getElementById("transcript-list"),
      )}
      {createPortal(
        <Segmented
          size="small"
          value={insertTarget}
          onChange={setInsertTarget}
          options={[{ label: "Query", value: "query" }, { label: "Answer", value: "answer" }]}
        />,
        document.getElementById("insert-target-root"),
      )}
      <section className={`composer${singleSpeaker ? " composer-automatic" : ""}`}>
        <div className="compose-heading">
          <div>
            <Text strong>{singleSpeaker ? "已开启自动问答" : multiSpeaker ? "手动提交问答" : "自动问答"}</Text>
            <Text type="secondary">{singleSpeaker ? "豆包 2.1 Pro · Thinking 已关闭"
              : realtimeMeeting ? "每次火山定稿后生成 API 和 Pi 两路答案"
                : multiSpeaker ? "按说话人选取转写" : "每段采集语音在 800ms 静音后自动生成"}</Text>
          </div>
          <Popconfirm title="清空全部问答历史？" description="同时重置本次画像；转写素材保留，旧内容不再进入后续回答和画像。" okText="清空" cancelText="取消" onConfirm={clearQueries}>
            <Button danger type="text" icon={<DeleteOutlined />}>清空问答</Button>
          </Popconfirm>
        </div>
        {singleSpeaker ? <div className="automatic-note">每题同时生成 API 答案和 Agent 答案，独立排队、流式展示；新问题不会中断已有回答。</div> : <form onSubmit={submitQuery}>
          <Row gutter={[12, 10]}>
            <Col xs={24} xl={12}>
              <TranscriptDropField label="Query / 问题" value={question} onChange={setQuestion} placeholder="点击左侧转写片段加入，或直接输入。" />
            </Col>
            <Col xs={24} xl={12}>
              <TranscriptDropField label="Answer / 会议原话" value={meetingAnswer} onChange={setMeetingAnswer} placeholder="切换到 Answer 后，点击左侧转写片段加入。" />
            </Col>
            <Col span={24}>
              <div className="submit-row">
                <Text type="secondary">每题双路并行生成；两条路线各自排队，不互相等待。</Text>
                <Button type="primary" htmlType="submit" icon={<SendOutlined />} loading={sending}>生成回答</Button>
              </div>
            </Col>
          </Row>
        </form>}
      </section>
      <div className="history-heading">
        <Text strong>问答历史</Text>
        <Tag>{queries.length} 组</Tag>
      </div>
      <div className="history-list" aria-live="polite">
        {queries.length
          ? queries.map((item) => <QueryHistoryItem key={`${item.generation}-${item.id}`} item={item} onSave={saveQuery} singleSpeaker={singleSpeaker} />)
          : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={singleSpeaker ? "开始采集后，对方说话就会自动生成问答。" : "还没有提交问答。"} />}
      </div>
    </ConfigProvider>
  );
}

const root = createRoot(document.getElementById("editor-root"));
root.render(<MeetingApp />);
