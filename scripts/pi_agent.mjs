import { createInterface } from "node:readline";
import { Agent } from "@earendil-works/pi-agent-core";
import { createModels, createProvider } from "@earendil-works/pi-ai";
import { openAICompletionsApi } from "@earendil-works/pi-ai/api/openai-completions.lazy";

const input = createInterface({ input: process.stdin });
const lines = input[Symbol.asyncIterator]();
const receive = async () => JSON.parse((await lines.next()).value);
const send = (type, fields) => process.stdout.write(`${JSON.stringify({ type, ...fields })}\n`);

function workspaceTool(name, description, properties, required = []) {
  return {
    name, label: name, description,
    parameters: { type: "object", properties, required, additionalProperties: false },
    async execute(_id, args) {
      send("tool", { name, arguments: args });
      const result = await receive();
      return { content: [{ type: "text", text: result.text }], isError: Boolean(result.error) };
    },
  };
}

const string = { type: "string" };
const integer = { type: "integer" };
const tools = [
  workspaceTool("list_files", "List up to 60 allowed files by glob pattern and project scope.",
    { pattern: string, scope: string }),
  workspaceTool("search_files", "Search allowed file contents for up to four space-separated keywords (OR).",
    { query: string, scope: string }, ["query"]),
  workspaceTool("read_file", "Read an allowed relative path with line numbers, at most 200 lines. PDFs include page markers.",
    { path: string, start_line: integer, end_line: integer }, ["path"]),
];

function answerText(message) {
  return message?.role === "assistant"
    ? message.content.filter((part) => part.type === "text").map((part) => part.text).join("") : "";
}

try {
  const { endpoint, apiKey, modelId, systemPrompt, history, prompt } = await receive();
  const model = {
    id: modelId, name: modelId, api: "openai-completions", provider: "doubao",
    baseUrl: endpoint.replace(/\/chat\/completions$/, ""), reasoning: false, input: ["text"],
    cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 128000, maxTokens: 1200,
    compat: { maxTokensField: "max_tokens", supportsDeveloperRole: false, supportsStrictMode: false },
  };
  const usage = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0, cost: { ...model.cost, total: 0 } };
  const messages = history.map(({ role, content }) => role === "assistant" ? {
    role, content: [{ type: "text", text: content }], api: model.api, provider: model.provider,
    model: model.id, usage, stopReason: "stop", timestamp: Date.now(),
  } : { role: "user", content, timestamp: Date.now() });

  const models = createModels();
  models.setProvider(createProvider({
    id: model.provider, name: "Doubao", baseUrl: model.baseUrl, models: [model], api: openAICompletionsApi(),
    auth: { apiKey: { name: "Doubao", resolve: async () => ({ auth: { apiKey } }) } },
  }));

  let requests = 0;
  let toolCalls = 0;
  const agent = new Agent({
    initialState: { systemPrompt, model, messages, tools, thinkingLevel: "off" },
    // One pipe serves tool calls in sequence. The two application query queues run independently.
    toolExecution: "sequential",
    streamFn(model, context, options) {
      if (++requests > 6) throw new Error("Pi 查询已达到模型请求上限（6 次）。");
      return models.streamSimple(model, context, { ...options, temperature: 0.2, maxTokens: 1200 });
    },
    async beforeToolCall() {
      if (++toolCalls > 10) return { block: true, reason: "已达到资料工具调用上限（10 次）。" };
    },
    onPayload: (payload) => ({ ...payload, thinking: { type: "disabled" } }),
  });
  agent.subscribe((event) => {
    if (event.type === "message_update" && event.assistantMessageEvent.type === "text_delta") {
      send("partial", { text: answerText(event.message) });
    }
  });

  await agent.prompt(prompt);
  const final = agent.state.messages.at(-1);
  if (agent.state.errorMessage || final?.stopReason === "error" || final?.stopReason === "aborted") {
    throw new Error(agent.state.errorMessage || final?.errorMessage || "Pi 模型请求未完成。");
  }
  send("result", { text: answerText(final) });
} catch (error) {
  send("error", { message: String(error.message || error) });
} finally {
  input.close();
}
