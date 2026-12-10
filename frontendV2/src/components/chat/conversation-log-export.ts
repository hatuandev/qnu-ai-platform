import type { AnswerResult, AnswerSource } from "@/api/answer-reviews";
import type {
  Conversation,
  ConversationTurn,
  DirectReply,
} from "@/api/conversations";
import { TURN_ERROR_TEXT } from "@/components/assistants/turn-result";

type ExportInput = {
  assistant: {
    id: string;
    name: string;
  };
  conversation: Conversation;
  turns: ConversationTurn[];
  modelLabel?: string;
};

const SENSITIVE_TRACE_KEY_RE =
  /secret|api_?key|password|authorization|cookie|bearer|system_prompt|raw_prompt|prompt_text|messages|base64/i;

const BULKY_TRACE_KEYS = new Set([
  "ranking",
  "dense_ranked_ids",
  "lexical_ranked_ids",
  "lexical_phrases_ranked_ids",
  "lexical_entity_ranked_ids",
  "fusion_ranked_ids",
  "facets",
  "score_kinds",
  "manifest_sha256",
  "configuration_hash",
  "inference_configuration_hash",
  "evidence_sha256",
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isDirectReply(
  result: AnswerResult | DirectReply | null,
): result is DirectReply {
  return result !== null && result.status === "direct_reply";
}

function sanitizeTraceValue(value: unknown, depth = 0): unknown {
  if (depth > 4) return "[truncated]";
  if (value === null || value === undefined) return value;
  if (typeof value === "string") {
    return value.length > 600 ? `${value.slice(0, 600)}...` : value;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return value;
  }
  if (Array.isArray(value)) {
    const sliced = value
      .slice(0, 20)
      .map((item) => sanitizeTraceValue(item, depth + 1));
    if (value.length > 20) {
      sliced.push(`...(+${value.length - 20} items)`);
    }
    return sliced;
  }
  if (isRecord(value)) {
    const clean: Record<string, unknown> = {};
    for (const [key, entry] of Object.entries(value)) {
      if (SENSITIVE_TRACE_KEY_RE.test(key) || BULKY_TRACE_KEYS.has(key)) {
        continue;
      }
      clean[key] = sanitizeTraceValue(entry, depth + 1);
    }
    return clean;
  }
  return String(value);
}

function escapeTableCell(value: string): string {
  return value.replace(/\|/g, "\\|").replace(/\r?\n/g, " ").trim();
}

function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${date.toLocaleString("vi-VN", { hour12: false })} (${iso})`;
}

function computeDurationMs(
  createdAt: string,
  finishedAt: string | null,
): number | null {
  if (!finishedAt) return null;
  const start = Date.parse(createdAt);
  const end = Date.parse(finishedAt);
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) return null;
  return end - start;
}

function formatDuration(ms: number | null): string {
  if (ms === null) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
}

function sumStageMs(
  stageMs: Record<string, number> | undefined,
): number | null {
  if (!stageMs) return null;
  if (typeof stageMs.total === "number") return stageMs.total;
  const values = Object.values(stageMs).filter(
    (v) => typeof v === "number" && Number.isFinite(v),
  );
  if (values.length === 0) return null;
  return values.reduce((acc, v) => acc + v, 0);
}

function readCitationField(
  source: AnswerSource,
  keys: string[],
): string | null {
  const bags: Record<string, unknown>[] = [];
  if (isRecord(source.citations)) bags.push(source.citations);
  if (isRecord(source.structure)) bags.push(source.structure);
  for (const bag of bags) {
    for (const key of keys) {
      const val = bag[key];
      if (typeof val === "string" && val.trim()) return val.trim();
      if (typeof val === "number" && Number.isFinite(val)) return String(val);
    }
  }
  return null;
}

function formatSourceLine(source: AnswerSource, index: number): string {
  const title =
    readCitationField(source, [
      "document_title",
      "source_title",
      "title",
      "file_name",
    ]) ?? source.document_id;
  const page = readCitationField(source, ["page", "page_number", "pages"]);
  const section = readCitationField(source, [
    "section",
    "heading",
    "heading_path",
    "article",
  ]);
  const year = readCitationField(source, ["year", "data_year", "issue_year"]);
  const score = Number.isFinite(source.score) ? source.score.toFixed(4) : "—";
  const excerpt = source.text.replace(/\s+/g, " ").trim().slice(0, 220);
  const metaParts = [
    `evidence_id=\`${source.evidence_id}\``,
    `kind=\`${source.kind}\``,
    `score=\`${score}\``,
    page ? `page=\`${page}\`` : null,
    year ? `year=\`${year}\`` : null,
    section ? `section="${section.slice(0, 80)}"` : null,
    `doc=\`${source.document_id}\``,
    `chunk=\`${source.chunk_id}\``,
  ].filter((part): part is string => part !== null);

  return [
    `- **[${index + 1}] ${title}** (${metaParts.join(" · ")})`,
    excerpt
      ? `  > ${excerpt}${source.text.trim().length > 220 ? "..." : ""}`
      : null,
  ]
    .filter((line): line is string => line !== null)
    .join("\n");
}

function formatTurnSummaryRow(turn: ConversationTurn): string {
  const result = turn.result;
  let routeOrOutcome: string = turn.status;
  let model = "—";
  let latency = formatDuration(
    computeDurationMs(turn.created_at, turn.finished_at),
  );
  let tokens = "—";
  let sourcesCount = "0";

  if (isDirectReply(result)) {
    routeOrOutcome = `direct_reply:${result.route}`;
  } else if (result) {
    routeOrOutcome = result.reason
      ? `${result.status} (${result.reason})`
      : result.status;
    model = result.trace.model_name ?? result.trace.provider_id ?? "—";
    const traceMs = sumStageMs(result.trace.stage_ms);
    if (traceMs !== null) {
      latency = formatDuration(traceMs);
    }
    if (typeof result.trace.total_tokens === "number") {
      tokens = String(result.trace.total_tokens);
    }
    sourcesCount = String(result.sources.length);
  }

  const notes: string[] = [];
  if (turn.error_code) notes.push(`err:${turn.error_code}`);
  if (turn.feedback?.rating) {
    notes.push(
      turn.feedback.reason
        ? `${turn.feedback.rating}: ${turn.feedback.reason}`
        : turn.feedback.rating,
    );
  }

  return `| ${turn.turn_no} | ${escapeTableCell(turn.status)} | ${escapeTableCell(routeOrOutcome)} | ${escapeTableCell(model)} | ${escapeTableCell(latency)} | ${escapeTableCell(tokens)} | ${sourcesCount} | ${escapeTableCell(notes.join("; ") || "—")} |`;
}

function formatTurnSection(turn: ConversationTurn): string {
  const lines: string[] = [];
  const durationMs = computeDurationMs(turn.created_at, turn.finished_at);
  lines.push(`## Lượt ${turn.turn_no} — \`${turn.status}\``);
  lines.push("");
  lines.push(`- **Turn ID:** \`${turn.id}\``);
  lines.push(`- **Bắt đầu:** ${formatTimestamp(turn.created_at)}`);
  lines.push(
    `- **Kết thúc:** ${formatTimestamp(turn.finished_at)} (thời lượng: ${formatDuration(durationMs)})`,
  );

  if (turn.error_code) {
    const errorLabel = TURN_ERROR_TEXT[turn.error_code] ?? turn.error_code;
    lines.push(`- **Mã lỗi:** \`${turn.error_code}\` — ${errorLabel}`);
  }
  if (turn.source_status && turn.source_status !== "ready") {
    lines.push(
      `- **Trạng thái nguồn:** \`${turn.source_status}\`${turn.source_status_reason ? ` (${turn.source_status_reason})` : ""}`,
    );
  }
  if (turn.history_turn_ids.length > 0) {
    lines.push(
      `- **Lượt lịch sử tham chiếu:** ${turn.history_turn_ids.map((id) => `\`${id}\``).join(", ")}`,
    );
  }
  if (turn.feedback?.rating) {
    lines.push(
      `- **Phản hồi người dùng:** \`${turn.feedback.rating}\`${turn.feedback.reason ? ` — "${turn.feedback.reason}"` : ""}`,
    );
  }

  lines.push("");
  lines.push("### Câu hỏi người dùng");
  lines.push("");
  lines.push(turn.question.trim() || "_(Trống)_");

  if (
    turn.resolved_question &&
    turn.resolved_question.trim().toLowerCase() !==
      turn.question.trim().toLowerCase()
  ) {
    lines.push("");
    lines.push("### Câu hỏi sau làm rõ ngữ cảnh (resolved_question)");
    lines.push("");
    lines.push(turn.resolved_question.trim());
  }

  if (Object.keys(turn.metadata_filter).length > 0) {
    lines.push("");
    lines.push("### Bộ lọc phạm vi (metadata_filter)");
    lines.push("");
    lines.push("```json");
    lines.push(
      JSON.stringify(sanitizeTraceValue(turn.metadata_filter), null, 2),
    );
    lines.push("```");
  }

  if (turn.rewrite_trace && Object.keys(turn.rewrite_trace).length > 0) {
    lines.push("");
    lines.push("### Rewrite trace");
    lines.push("");
    lines.push("```json");
    lines.push(JSON.stringify(sanitizeTraceValue(turn.rewrite_trace), null, 2));
    lines.push("```");
  }

  const result = turn.result;
  lines.push("");
  lines.push("### Câu trả lời của trợ lý");
  lines.push("");

  if (!result) {
    lines.push("_(Chưa có kết quả phản hồi.)_");
    return lines.join("\n");
  }

  if (isDirectReply(result)) {
    lines.push(
      `- **Loại phản hồi:** \`direct_reply\` (route: \`${result.route}\`)`,
    );
    lines.push("");
    lines.push(result.answer.trim() || "_(Trống)_");
    return lines.join("\n");
  }

  lines.push(
    `- **Trạng thái RAG:** \`${result.status}\`${result.reason ? ` · lý do: \`${result.reason}\`` : ""}`,
  );
  if (result.message) {
    lines.push(`- **Thông điệp hệ thống:** ${result.message}`);
  }
  lines.push("");
  lines.push(result.answer?.trim() || "_(Không có nội dung trả lời.)_");

  lines.push("");
  lines.push("### Telemetry & Trace RAG");
  lines.push("");
  const trace = result.trace;
  lines.push(
    `- **Mô hình / Provider:** \`${trace.model_name ?? "—"}\` / \`${trace.provider_id ?? "—"}\``,
  );
  lines.push(
    `- **Prompt / Index:** \`${trace.prompt_version}\` · \`index_run_id=${result.index_run_id}\` · \`gen=${result.generation}\``,
  );
  lines.push(
    `- **Tokens (prompt / completion / total):** \`${trace.prompt_tokens ?? "—"}\` / \`${trace.completion_tokens ?? "—"}\` / \`${trace.total_tokens ?? "—"}\``,
  );

  const stageEntries = Object.entries(trace.stage_ms ?? {});
  if (stageEntries.length > 0) {
    const stageSummary = stageEntries
      .map(([stage, ms]) => `\`${stage}=${Math.round(ms)}ms\``)
      .join(", ");
    lines.push(`- **Độ trễ các chặng (stage_ms):** ${stageSummary}`);
  }

  if (trace.verification && Object.keys(trace.verification).length > 0) {
    lines.push("");
    lines.push("**Verification:**");
    lines.push("```json");
    lines.push(JSON.stringify(sanitizeTraceValue(trace.verification), null, 2));
    lines.push("```");
  }

  if (result.coverage && Object.keys(result.coverage).length > 0) {
    lines.push("");
    lines.push("**Coverage:**");
    lines.push("```json");
    lines.push(JSON.stringify(sanitizeTraceValue(result.coverage), null, 2));
    lines.push("```");
  }

  const coreTraceKeys = new Set([
    "prompt_version",
    "provider_id",
    "model_name",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "stage_ms",
    "verification",
  ]);
  const extraTrace: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(trace)) {
    if (coreTraceKeys.has(key) || SENSITIVE_TRACE_KEY_RE.test(key)) continue;
    extraTrace[key] = sanitizeTraceValue(value);
  }
  if (Object.keys(extraTrace).length > 0) {
    lines.push("");
    lines.push("**Extra trace:**");
    lines.push("```json");
    lines.push(JSON.stringify(extraTrace, null, 2));
    lines.push("```");
  }

  lines.push("");
  lines.push(`### Nguồn dẫn chứng (${result.sources.length})`);
  lines.push("");
  if (result.sources.length === 0) {
    lines.push("_(Không có nguồn dẫn chứng.)_");
  } else {
    for (let i = 0; i < result.sources.length; i += 1) {
      lines.push(formatSourceLine(result.sources[i], i));
    }
  }

  return lines.join("\n");
}

export function buildConversationAgentLogMarkdown({
  assistant,
  conversation,
  turns,
  modelLabel,
}: ExportInput): string {
  const orderedTurns = [...turns].sort((a, b) => a.turn_no - b.turn_no);
  const nowIso = new Date().toISOString();

  const headerLines = [
    "# QNU AI — Nhật ký chẩn đoán hội thoại (Log cho AI)",
    "",
    "## Thông tin phiên hội thoại",
    "",
    "| Trường | Giá trị |",
    "| --- | --- |",
    `| Thời điểm xuất | ${escapeTableCell(formatTimestamp(nowIso))} |`,
    `| Trợ lý | ${escapeTableCell(assistant.name)} (\`${assistant.id}\`, rev \`${conversation.assistant_revision}\`) |`,
    `| Hội thoại | ${escapeTableCell(conversation.title || "Hội thoại mới")} (\`${conversation.id}\`) |`,
    `| Trạng thái | \`${conversation.status}\` |`,
    `| Mô hình hiện chọn | ${escapeTableCell(modelLabel || "Mặc định trợ lý")} |`,
    `| Số lượt hỏi đáp | ${orderedTurns.length} |`,
    `| Tạo lúc | ${escapeTableCell(formatTimestamp(conversation.created_at))} |`,
    `| Cập nhật lúc | ${escapeTableCell(formatTimestamp(conversation.updated_at))} |`,
    "",
    "## Tóm tắt các lượt",
    "",
    "| Lượt | Trạng thái | Kết quả / Route | Mô hình | Thời gian | Tokens | Nguồn | Ghi chú / Lỗi |",
    "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ...orderedTurns.map(formatTurnSummaryRow),
    "",
    "---",
    "",
  ];

  const turnSections = orderedTurns.map(formatTurnSection).join("\n\n---\n\n");
  return `${headerLines.join("\n")}${turnSections}\n`;
}

export function buildConversationLogFilename(
  conversation: Conversation,
): string {
  const now = new Date();
  const pad = (n: number) => String(n).padStart(2, "0");
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}`;
  const safeId = conversation.id.replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 24);
  return `qnu-chat-log-${safeId || "session"}-${stamp}.md`;
}

export function downloadConversationAgentLog(input: ExportInput): string {
  const markdown = buildConversationAgentLogMarkdown(input);
  const filename = buildConversationLogFilename(input.conversation);
  const blob = new Blob([markdown], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return filename;
}
