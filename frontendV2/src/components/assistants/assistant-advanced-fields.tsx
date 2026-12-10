import { CircleHelp } from "lucide-react";
import type { RagPolicy } from "@/api/assistants";
import type { CatalogItem } from "@/api/modelops";
import { Field, FieldDescription, FieldLabel } from "@/components/admin/field";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectSeparator,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Slider } from "@/components/ui/slider";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { localityLabel, providerLabel } from "./model-label";

export function FieldHelpTooltip({ text }: { text: string }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          className="inline-flex size-4 shrink-0 cursor-help items-center justify-center rounded-full text-muted-foreground/70 transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
          aria-label="Giải thích cấu hình"
        >
          <CircleHelp className="size-3.5" />
        </button>
      </TooltipTrigger>
      <TooltipContent
        side="top"
        className="max-w-xs text-xs font-normal leading-relaxed"
      >
        {text}
      </TooltipContent>
    </Tooltip>
  );
}

export const AUTO_POLICY_TARGET = "auto";

export type RagPolicyFormState = {
  retrievalMode: RagPolicy["retrieval_mode"];
  candidateK: string;
  rrfK: string;
  rerankProviderId: string;
  dataYear: string;
  issuedYear: string;
  effectiveOn: string;
  program: string;
  intake: string;
  scopeResolution: RagPolicy["scope_resolution"];
  contextWindow: string;
  contextMaxBytes: string;
  verificationMode: RagPolicy["verification_mode"];
  verificationProviderId: string;
  verificationMaxOutputTokens: string;
  temperature: string;
};

/** Creation defaults match `NewAssistantRagPolicy` in the backend schema. */
export const NEW_ASSISTANT_POLICY: RagPolicy = {
  retrieval_mode: "hybrid",
  candidate_k: 30,
  rrf_k: 60,
  rerank_provider_id: null,
  metadata_filter: {},
  scope_resolution: "catalog",
  context_window: 1,
  context_max_bytes: 32000,
  verification_mode: "off",
  verification_provider_id: null,
  verification_max_output_tokens: null,
  temperature: null,
  suggested_prompts: [],
};

type ChoiceOption<T extends string> = {
  value: T;
  label: string;
  hint: string;
};

export const RETRIEVAL_OPTIONS: ChoiceOption<RagPolicy["retrieval_mode"]>[] = [
  {
    value: "hybrid",
    label: "Smart Hybrid (Khuyên dùng)",
    hint: "Ngữ nghĩa, từ khoá và lọc cấu trúc — nhanh, không cần reranker.",
  },
  {
    value: "hybrid_rerank",
    label: "Kết hợp + xếp hạng lại",
    hint: "Thêm mô hình reranker ngoài (tốn thêm token và độ trễ).",
  },
  {
    value: "dense",
    label: "Ngữ nghĩa",
    hint: "Chỉ tìm theo ngữ nghĩa.",
  },
];

export const SCOPE_OPTIONS: ChoiceOption<RagPolicy["scope_resolution"]>[] = [
  {
    value: "catalog",
    label: "Theo tài liệu",
    hint: "Mở rộng theo phạm vi của tài liệu tìm được.",
  },
  {
    value: "explicit",
    label: "Chỉ theo bộ lọc",
    hint: "Chỉ dùng tài liệu khớp đúng bộ lọc dữ kiện.",
  },
];

export const VERIFICATION_OPTIONS: ChoiceOption<
  RagPolicy["verification_mode"]
>[] = [
  {
    value: "off",
    label: "Tắt",
    hint: "Không chạy bước kiểm chứng.",
  },
  {
    value: "observe",
    label: "Theo dõi",
    hint: "Vẫn trả lời, ghi nhận cảnh báo.",
  },
  {
    value: "enforce",
    label: "Bắt buộc",
    hint: "Chặn câu trả lời thiếu căn cứ.",
  },
];

type MetadataFilterFields = {
  data_year?: number;
  issued_year?: number;
  effective_on?: string;
  program?: string;
  intake?: string;
};

export function ragPolicyToForm(policy: RagPolicy): RagPolicyFormState {
  const filter = policy.metadata_filter as MetadataFilterFields;
  return {
    retrievalMode: policy.retrieval_mode,
    candidateK: String(policy.candidate_k),
    rrfK: String(policy.rrf_k),
    rerankProviderId: policy.rerank_provider_id ?? AUTO_POLICY_TARGET,
    dataYear: filter.data_year != null ? String(filter.data_year) : "",
    issuedYear: filter.issued_year != null ? String(filter.issued_year) : "",
    effectiveOn: filter.effective_on ?? "",
    program: filter.program ?? "",
    intake: filter.intake ?? "",
    scopeResolution: policy.scope_resolution,
    contextWindow: String(policy.context_window),
    contextMaxBytes: String(policy.context_max_bytes),
    verificationMode: policy.verification_mode,
    verificationProviderId:
      policy.verification_provider_id ?? AUTO_POLICY_TARGET,
    verificationMaxOutputTokens:
      policy.verification_max_output_tokens != null
        ? String(policy.verification_max_output_tokens)
        : "",
    temperature:
      policy.temperature != null ? String(policy.temperature) : "auto",
  };
}

export function formToRagPolicy(
  form: RagPolicyFormState,
  base: RagPolicy,
): RagPolicy {
  const metadataFilter: Record<string, unknown> = {};
  if (form.dataYear.trim()) {
    metadataFilter.data_year = Number(form.dataYear);
  }
  if (form.issuedYear.trim()) {
    metadataFilter.issued_year = Number(form.issuedYear);
  }
  if (form.effectiveOn.trim()) {
    metadataFilter.effective_on = form.effectiveOn.trim();
  }
  if (form.program.trim()) {
    metadataFilter.program = form.program.trim();
  }
  if (form.intake.trim()) {
    metadataFilter.intake = form.intake.trim();
  }
  const attributes = base.metadata_filter.attributes;
  if (attributes != null) {
    metadataFilter.attributes = attributes;
  }
  return {
    retrieval_mode: form.retrievalMode,
    candidate_k: Number(form.candidateK),
    rrf_k: Number(form.rrfK),
    rerank_provider_id:
      form.retrievalMode === "hybrid_rerank" &&
      form.rerankProviderId !== AUTO_POLICY_TARGET
        ? form.rerankProviderId
        : null,
    metadata_filter: metadataFilter,
    scope_resolution: form.scopeResolution,
    context_window: Number(form.contextWindow),
    context_max_bytes: Number(form.contextMaxBytes),
    verification_mode: form.verificationMode,
    verification_provider_id:
      form.verificationMode !== "off" &&
      form.verificationProviderId !== AUTO_POLICY_TARGET
        ? form.verificationProviderId
        : null,
    verification_max_output_tokens: form.verificationMaxOutputTokens.trim()
      ? Number(form.verificationMaxOutputTokens)
      : null,
    temperature:
      form.temperature === "auto" || !form.temperature.trim()
        ? null
        : Number(form.temperature),
    suggested_prompts: base.suggested_prompts ?? [],
    visible_chat_provider_ids: base.visible_chat_provider_ids ?? null,
    fallback_chat_provider_ids: base.fallback_chat_provider_ids ?? [],
  };
}

function isYear(value: string): boolean {
  const year = Number(value);
  return Number.isInteger(year) && year >= 1000 && year <= 9999;
}

export function validateRagPolicy(
  form: RagPolicyFormState,
  topK: number,
): string | null {
  const candidateK = Number(form.candidateK);
  if (!Number.isInteger(candidateK) || candidateK < 1 || candidateK > 100) {
    return "Số ứng viên truy xuất phải là số nguyên từ 1 đến 100.";
  }
  if (form.retrievalMode !== "dense" && candidateK < topK) {
    return "Số ứng viên truy xuất phải lớn hơn hoặc bằng số đoạn trích dẫn.";
  }
  const rrfK = Number(form.rrfK);
  if (!Number.isInteger(rrfK) || rrfK < 1 || rrfK > 1000) {
    return "Hằng số RRF phải là số nguyên từ 1 đến 1000.";
  }
  if (form.dataYear.trim() && !isYear(form.dataYear)) {
    return "Năm dữ liệu phải là số nguyên từ 1000 đến 9999.";
  }
  if (form.issuedYear.trim() && !isYear(form.issuedYear)) {
    return "Năm ban hành phải là số nguyên từ 1000 đến 9999.";
  }
  if (form.effectiveOn.trim()) {
    const valid =
      /^\d{4}-\d{2}-\d{2}$/.test(form.effectiveOn) &&
      !Number.isNaN(Date.parse(form.effectiveOn));
    if (!valid) return "Ngày hiệu lực không hợp lệ.";
  }
  const window = Number(form.contextWindow);
  if (!Number.isInteger(window) || window < 0 || window > 5) {
    return "Số đoạn ngữ cảnh lân cận phải là số nguyên từ 0 đến 5.";
  }
  const bytes = Number(form.contextMaxBytes);
  if (!Number.isInteger(bytes) || bytes < 256 || bytes > 128000) {
    return "Ngân sách ngữ cảnh phải là số nguyên từ 256 đến 128000 byte.";
  }
  if (form.verificationMaxOutputTokens.trim()) {
    const tokens = Number(form.verificationMaxOutputTokens);
    if (!Number.isInteger(tokens) || tokens <= 0) {
      return "Giới hạn token kiểm chứng phải là số nguyên dương hoặc để trống.";
    }
  }
  if (form.temperature !== "auto" && form.temperature.trim()) {
    const temp = Number(form.temperature);
    if (Number.isNaN(temp) || temp < 0 || temp > 2) {
      return "Độ linh hoạt (Temperature) phải là số từ 0.0 đến 2.0 hoặc chọn Tự động.";
    }
  }
  return null;
}

export function ModelOption({ item }: { item: CatalogItem }) {
  const provider = providerLabel(item);
  const locality = localityLabel(item.provider_type);
  const meta = locality ? `${provider} · ${locality}` : provider;
  return (
    <span className="flex w-full items-center justify-between gap-3 text-xs">
      <span className="truncate font-medium text-foreground">
        {item.model_name}
      </span>
      <span className="shrink-0 text-xs text-muted-foreground">{meta}</span>
    </span>
  );
}

function PolicySelect<T extends string>({
  label,
  value,
  options,
  disabled,
  onChange,
}: {
  label: string;
  value: T;
  options: ChoiceOption<T>[];
  disabled?: boolean;
  onChange: (value: T) => void;
}) {
  return (
    <Select
      value={value}
      onValueChange={(next) => onChange(next as T)}
      disabled={disabled}
    >
      <SelectTrigger className="h-9 bg-background text-xs">
        <SelectValue placeholder={label} />
      </SelectTrigger>
      <SelectContent>
        {options.map((option) => (
          <SelectItem
            key={option.value}
            value={option.value}
            description={option.hint}
          >
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

export function RetrievalFields({
  form,
  onChange,
  rerankModels,
  disabled,
}: {
  form: RagPolicyFormState;
  onChange: (patch: Partial<RagPolicyFormState>) => void;
  rerankModels: CatalogItem[];
  disabled?: boolean;
}) {
  return (
    <div className="space-y-3.5">
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <Field>
          <div className="flex items-center gap-1.5">
            <FieldLabel className="text-xs font-medium">
              Cách tìm tri thức
            </FieldLabel>
            <FieldHelpTooltip text="Kết hợp tìm theo ngữ nghĩa (vector) và từ khóa (BM25), có thể kèm xếp hạng lại để tăng độ chính xác cho mã ngành, số hiệu văn bản và số liệu." />
          </div>
          <PolicySelect
            label="Cách tìm tri thức"
            value={form.retrievalMode}
            options={RETRIEVAL_OPTIONS}
            disabled={disabled}
            onChange={(value) =>
              onChange({
                retrievalMode: value,
                ...(value !== "hybrid_rerank"
                  ? { rerankProviderId: AUTO_POLICY_TARGET }
                  : {}),
              })
            }
          />
        </Field>

        {form.retrievalMode === "hybrid_rerank" && (
          <Field>
            <div className="flex items-center gap-1.5">
              <FieldLabel className="text-xs font-medium">
                Mô hình xếp hạng lại
              </FieldLabel>
              <FieldHelpTooltip text="Mô hình Rerank chấm điểm lại các đoạn ứng viên để đưa đoạn liên quan nhất lên đầu. Nếu tạm gián đoạn, hệ thống tự chuyển về tìm kiếm kết hợp." />
            </div>
            <Select
              value={form.rerankProviderId}
              onValueChange={(value) => onChange({ rerankProviderId: value })}
              disabled={disabled}
            >
              <SelectTrigger className="h-9 bg-background text-xs">
                <SelectValue placeholder="Chọn mô hình xếp hạng" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={AUTO_POLICY_TARGET} description="Mặc định">
                  Tự động theo hệ thống
                </SelectItem>
                <SelectSeparator />
                {rerankModels.map((item) => (
                  <SelectItem
                    key={item.id}
                    value={item.id}
                    description={
                      localityLabel(item.provider_type)
                        ? `${providerLabel(item)} · ${localityLabel(item.provider_type)}`
                        : providerLabel(item)
                    }
                  >
                    {item.model_name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {rerankModels.length === 0 ? (
              <p className="rounded-md border border-warning/30 bg-warning/10 px-2.5 py-1.5 text-xs text-warning">
                Chưa có mô hình xếp hạng khả dụng; hệ thống dùng truy xuất kết
                hợp.
              </p>
            ) : null}
          </Field>
        )}
      </div>

      <div className="grid grid-cols-1 items-stretch gap-3 md:grid-cols-2">
        <Field className="space-y-1.5 rounded-lg border border-border/60 bg-muted/20 p-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5">
              <FieldLabel className="text-xs font-medium">
                Ứng viên trước xếp hạng lại
              </FieldLabel>
              <FieldHelpTooltip text="Số đoạn ứng viên lấy ra ở bước tìm kiếm thô trước khi xếp hạng lại (tối thiểu bằng số đoạn trích dẫn Top-K)." />
            </div>
            <span className="rounded-md bg-primary/10 px-2 py-0.5 text-xs font-bold text-primary">
              {form.candidateK || 40} đoạn
            </span>
          </div>
          <div className="pt-1.5">
            <Slider
              min={10}
              max={100}
              step={5}
              value={[Number(form.candidateK) || 40]}
              onValueChange={([val]) => onChange({ candidateK: String(val) })}
              disabled={disabled}
            />
          </div>
          <div className="flex justify-between text-xs font-medium text-muted-foreground/60">
            <span>10</span>
            <span>40 (khuyên dùng)</span>
            <span>100</span>
          </div>
        </Field>
        <Field className="space-y-1.5 rounded-lg border border-border/60 bg-muted/20 p-3">
          <div className="flex items-center gap-1.5">
            <FieldLabel className="text-xs font-medium">
              Ngưỡng hợp nhất thứ hạng (RRF)
            </FieldLabel>
            <FieldHelpTooltip text="Hằng số cân bằng thứ hạng giữa tìm kiếm ngữ nghĩa và từ khóa (Reciprocal Rank Fusion). Mặc định 60 phù hợp cho đa số trường hợp." />
          </div>
          <Input
            type="number"
            min={1}
            max={1000}
            value={form.rrfK}
            onChange={(event) => onChange({ rrfK: event.target.value })}
            className="h-9 bg-background text-xs"
            disabled={disabled || form.retrievalMode === "dense"}
          />
          <FieldDescription>
            Chỉ áp dụng ở chế độ truy xuất kết hợp.
          </FieldDescription>
        </Field>
      </div>
    </div>
  );
}

export function ContextFields({
  form,
  onChange,
  disabled,
}: {
  form: RagPolicyFormState;
  onChange: (patch: Partial<RagPolicyFormState>) => void;
  disabled?: boolean;
}) {
  return (
    <div className="space-y-3.5">
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <Field>
          <div className="flex items-center gap-1.5">
            <FieldLabel className="text-xs font-medium">
              Phạm vi dữ kiện
            </FieldLabel>
            <FieldHelpTooltip text="Cách hệ thống tự động thu hẹp phạm vi theo năm, tên văn bản hoặc mục lục khi câu hỏi nêu rõ phạm vi." />
          </div>
          <PolicySelect
            label="Phạm vi dữ kiện"
            value={form.scopeResolution}
            options={SCOPE_OPTIONS}
            disabled={disabled}
            onChange={(value) => onChange({ scopeResolution: value })}
          />
        </Field>

        <Field>
          <div className="flex items-center gap-1.5">
            <FieldLabel className="text-xs font-medium">
              Ngân sách ngữ cảnh (byte)
            </FieldLabel>
            <FieldHelpTooltip text="Dung lượng tối đa của phần trích dẫn gửi cho mô hình (256 – 128.000 byte) để kiểm soát chi phí và tránh tràn ngữ cảnh." />
          </div>
          <Input
            type="number"
            min={256}
            max={128000}
            step={1}
            value={form.contextMaxBytes}
            onChange={(event) =>
              onChange({ contextMaxBytes: event.target.value })
            }
            className="h-9 bg-background text-xs"
            disabled={disabled}
          />
          <FieldDescription>Từ 256 đến 128.000 byte.</FieldDescription>
        </Field>
      </div>

      <Field>
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            <FieldLabel className="text-xs font-medium">
              Đoạn liền kề mở rộng
            </FieldLabel>
            <FieldHelpTooltip text="Tự động lấy thêm các đoạn văn đứng ngay trước và sau mỗi đoạn tìm thấy để tránh bị cắt ngang ý hoặc mất tiêu đề bảng." />
          </div>
          <span className="rounded-md bg-primary/10 px-1.5 py-0.5 text-xs font-semibold text-primary">
            {Number(form.contextWindow) === 0
              ? "Tự động"
              : `+${form.contextWindow} đoạn`}
          </span>
        </div>
        <div className="grid grid-cols-6 gap-1.5 pt-1 md:max-w-md">
          {[0, 1, 2, 3, 4, 5].map((num) => {
            const isSelected = Number(form.contextWindow) === num;
            return (
              <button
                key={num}
                type="button"
                disabled={disabled}
                onClick={() => onChange({ contextWindow: String(num) })}
                className={cn(
                  "flex h-8 cursor-pointer items-center justify-center rounded-md text-xs font-medium transition-colors",
                  isSelected
                    ? "bg-primary font-semibold text-primary-foreground shadow-2xs"
                    : "border border-input bg-background text-muted-foreground hover:bg-muted hover:text-foreground",
                )}
              >
                {num === 0 ? "Tự động" : `+${num}`}
              </button>
            );
          })}
        </div>
      </Field>
    </div>
  );
}

export function VerificationFields({
  form,
  onChange,
  chatModels,
  disabled,
}: {
  form: RagPolicyFormState;
  onChange: (patch: Partial<RagPolicyFormState>) => void;
  chatModels: CatalogItem[];
  disabled?: boolean;
}) {
  return (
    <div className="space-y-3">
      <div
        className={cn(
          "grid grid-cols-1 gap-3",
          form.verificationMode !== "off" ? "md:grid-cols-3" : "md:grid-cols-2",
        )}
      >
        <Field>
          <div className="flex items-center gap-1.5">
            <FieldLabel className="text-xs font-medium">
              Chế độ kiểm chứng
            </FieldLabel>
            <FieldHelpTooltip text="Đối chiếu lại câu trả lời với tài liệu gốc: Tắt (nhanh nhất), Chỉ ghi nhật ký (cảnh báo nền), hoặc Bắt buộc (chặn thông tin suy diễn ngoài tài liệu)." />
          </div>
          <PolicySelect
            label="Chế độ kiểm chứng"
            value={form.verificationMode}
            options={VERIFICATION_OPTIONS}
            disabled={disabled}
            onChange={(value) =>
              onChange({
                verificationMode: value,
                ...(value === "off"
                  ? { verificationProviderId: AUTO_POLICY_TARGET }
                  : {}),
              })
            }
          />
          <FieldDescription>
            {form.verificationMode === "off" &&
              "Tắt bước kiểm chứng để phản hồi nhanh nhất."}
            {form.verificationMode === "observe" &&
              "Ghi nhận cảnh báo căn cứ vào nhật ký."}
            {form.verificationMode === "enforce" &&
              "Chặn câu trả lời nếu phát hiện suy diễn ngoài tài liệu."}
          </FieldDescription>
        </Field>

        {form.verificationMode !== "off" && (
          <>
            <Field>
              <div className="flex items-center gap-1.5">
                <FieldLabel className="text-xs font-medium">
                  Mô hình kiểm chứng
                </FieldLabel>
                <FieldHelpTooltip text="Mô hình ngôn ngữ chuyên trách kiểm tra từng ý trong câu trả lời có căn cứ từ tài liệu hay không." />
              </div>
              <Select
                value={form.verificationProviderId}
                onValueChange={(value) =>
                  onChange({ verificationProviderId: value })
                }
                disabled={disabled}
              >
                <SelectTrigger className="h-9 bg-background text-xs">
                  <SelectValue placeholder="Chọn mô hình kiểm chứng" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={AUTO_POLICY_TARGET} description="Mặc định">
                    Mô hình trò chuyện của trợ lý
                  </SelectItem>
                  <SelectSeparator />
                  {chatModels.map((item) => (
                    <SelectItem
                      key={item.id}
                      value={item.id}
                      description={
                        localityLabel(item.provider_type)
                          ? `${providerLabel(item)} · ${localityLabel(item.provider_type)}`
                          : providerLabel(item)
                      }
                    >
                      {item.model_name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
            <Field>
              <div className="flex items-center gap-1.5">
                <FieldLabel className="text-xs font-medium">
                  Giới hạn kiểm chứng (tokens)
                </FieldLabel>
                <FieldHelpTooltip text="Ngân sách token tối đa cho bước kiểm chứng. Để trống để hệ thống tự tối ưu." />
              </div>
              <Input
                type="number"
                min={1}
                value={form.verificationMaxOutputTokens}
                onChange={(event) =>
                  onChange({
                    verificationMaxOutputTokens: event.target.value,
                  })
                }
                placeholder="Tự động theo mô hình"
                className="h-9 bg-background text-xs"
                disabled={disabled}
              />
            </Field>
          </>
        )}
      </div>
    </div>
  );
}

export function AssistantAdvancedFields({
  form,
  onChange,
  chatModels,
  rerankModels,
  disabled,
}: {
  form: RagPolicyFormState;
  onChange: (patch: Partial<RagPolicyFormState>) => void;
  chatModels: CatalogItem[];
  rerankModels: CatalogItem[];
  disabled?: boolean;
}) {
  return (
    <TooltipProvider delayDuration={180}>
      <div className="space-y-5">
        <section className="space-y-3">
          <div>
            <h3 className="text-xs font-semibold text-foreground">Truy xuất</h3>
            <p className="text-xs text-muted-foreground">
              Cách hệ thống tìm và xếp hạng đoạn trích dẫn trong kho tri thức.
            </p>
          </div>
          <RetrievalFields
            form={form}
            onChange={onChange}
            rerankModels={rerankModels}
            disabled={disabled}
          />
        </section>

        <section className="space-y-3 border-t border-border/60 pt-4">
          <div>
            <h3 className="text-xs font-semibold text-foreground">
              Ngữ cảnh trả lời
            </h3>
            <p className="text-xs text-muted-foreground">
              Lượng ngữ cảnh lân cận và giới hạn bằng chứng gửi cho mô hình.
            </p>
          </div>
          <ContextFields form={form} onChange={onChange} disabled={disabled} />
        </section>

        <section className="space-y-3 border-t border-border/60 pt-4">
          <div>
            <h3 className="text-xs font-semibold text-foreground">
              Kiểm chứng câu trả lời
            </h3>
            <p className="text-xs text-muted-foreground">
              Đối chiếu câu trả lời với dẫn chứng bằng một mô hình ngôn ngữ.
            </p>
          </div>
          <VerificationFields
            form={form}
            onChange={onChange}
            chatModels={chatModels}
            disabled={disabled}
          />
        </section>
      </div>
    </TooltipProvider>
  );
}
