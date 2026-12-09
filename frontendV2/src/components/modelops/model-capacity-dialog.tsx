import { Loader2, Save } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { useUpdateModelCapacityMutation } from "@/api/modelops/queries";
import type { ModelProvider, TokenLimits } from "@/api/modelops/types";
import { Field, FieldDescription, FieldLabel } from "@/components/admin/field";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

function positive(value: string): number | null {
  const parsed = Number(value.trim());
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
}

export function ModelCapacityDialog({
  connectionId,
  model,
  open,
  onOpenChange,
}: {
  connectionId: string;
  model: ModelProvider | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  if (!model) return null;
  return (
    <CapacityForm
      key={model.id}
      connectionId={connectionId}
      model={model}
      open={open}
      onOpenChange={onOpenChange}
    />
  );
}

function CapacityForm({
  connectionId,
  model,
  open,
  onOpenChange,
}: {
  connectionId: string;
  model: ModelProvider;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const mutation = useUpdateModelCapacityMutation(connectionId);
  const [context, setContext] = useState("");
  const [maxInput, setMaxInput] = useState("");
  const [maxOutput, setMaxOutput] = useState("");
  const [embeddingDim, setEmbeddingDim] = useState("");
  const [ocrWidth, setOcrWidth] = useState("");
  const [ocrHeight, setOcrHeight] = useState("");
  const [ocrPageTokens, setOcrPageTokens] = useState("");

  const supportsEmbeddingDimension = model.capabilities.includes("embedding");
  const supportsOcrPageBudget =
    model.capabilities.includes("ocr") &&
    model.provider_type !== "mineru" &&
    model.provider_type !== "mistral" &&
    Boolean(model.ocr_prompt_sha256);

  useEffect(() => {
    setContext(
      model.token_limits?.context_window_tokens
        ? String(model.token_limits.context_window_tokens)
        : "",
    );
    setMaxInput(
      model.token_limits?.max_input_tokens
        ? String(model.token_limits.max_input_tokens)
        : "",
    );
    setMaxOutput(
      model.token_limits?.max_output_tokens
        ? String(model.token_limits.max_output_tokens)
        : "",
    );
    setEmbeddingDim(
      model.embedding_dimension ? String(model.embedding_dimension) : "",
    );
    setOcrWidth(
      model.token_limits?.ocr_page_input?.max_image_width
        ? String(model.token_limits.ocr_page_input.max_image_width)
        : "",
    );
    setOcrHeight(
      model.token_limits?.ocr_page_input?.max_image_height
        ? String(model.token_limits.ocr_page_input.max_image_height)
        : "",
    );
    setOcrPageTokens(
      model.token_limits?.ocr_page_input?.input_tokens_upper_bound
        ? String(model.token_limits.ocr_page_input.input_tokens_upper_bound)
        : "",
    );
  }, [model]);

  const contextTokens = positive(context);
  const inputTokens = positive(maxInput);
  const outputTokens = positive(maxOutput);
  const embeddingDimension = positive(embeddingDim);
  const ocrW = positive(ocrWidth);
  const ocrH = positive(ocrHeight);
  const ocrTok = positive(ocrPageTokens);
  const hasAnyOcrField = Boolean(
    ocrWidth.trim() || ocrHeight.trim() || ocrPageTokens.trim(),
  );
  const hasCompleteOcr = Boolean(ocrW && ocrH && ocrTok);
  const ocrBudgetInvalid = hasAnyOcrField && !hasCompleteOcr;
  const embeddingDimInvalid =
    supportsEmbeddingDimension &&
    Boolean(embeddingDim.trim()) &&
    (embeddingDimension === null || embeddingDimension > 65536);
  const hasAnyValue = Boolean(
    contextTokens ||
      inputTokens ||
      outputTokens ||
      (supportsEmbeddingDimension && embeddingDimension),
  );
  const exceedsContext =
    contextTokens !== null &&
    ((inputTokens !== null && inputTokens > contextTokens) ||
      (outputTokens !== null && outputTokens > contextTokens));
  const isValid =
    hasAnyValue && !exceedsContext && !ocrBudgetInvalid && !embeddingDimInvalid;

  const handleApplyA4OcrPreset = () => {
    setOcrWidth("2480");
    setOcrHeight("3508");
    setOcrPageTokens("4096");
    if (!maxOutput.trim() && !context.trim() && !maxInput.trim()) {
      setMaxOutput("4096");
    }
  };

  const handleSave = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!isValid) return;
    const tokenLimits: TokenLimits = {};
    if (contextTokens) tokenLimits.context_window_tokens = contextTokens;
    if (inputTokens) tokenLimits.max_input_tokens = inputTokens;
    if (outputTokens) tokenLimits.max_output_tokens = outputTokens;
    if (
      supportsOcrPageBudget &&
      ocrW &&
      ocrH &&
      ocrTok &&
      model.ocr_prompt_sha256
    ) {
      tokenLimits.ocr_page_input = {
        max_image_width: ocrW,
        max_image_height: ocrH,
        input_tokens_upper_bound: ocrTok,
        prompt_sha256: model.ocr_prompt_sha256,
      };
    }
    try {
      await mutation.mutateAsync({
        providerId: model.id,
        tokenLimits:
          Object.keys(tokenLimits).length > 0 ? tokenLimits : undefined,
        embeddingDimension:
          supportsEmbeddingDimension && embeddingDimension !== null
            ? embeddingDimension
            : undefined,
      });
      toast.success(`Đã lưu thông số cho "${model.model_name}"`);
      onOpenChange(false);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Lưu thông số thất bại";
      toast.error(msg);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Thông số model</DialogTitle>
          <DialogDescription>
            <span className="font-mono">{model.model_name}</span> · giới hạn đã
            khai báo làm trần cho QNU; bỏ trống trường chưa biết.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSave} className="space-y-4">
          {supportsEmbeddingDimension && (
            <Field>
              <FieldLabel htmlFor="capacity-embedding-dim">
                Số chiều vector (Embedding)
              </FieldLabel>
              <Input
                id="capacity-embedding-dim"
                inputMode="numeric"
                value={embeddingDim}
                onChange={(event) => setEmbeddingDim(event.target.value)}
                placeholder="VD: 1024 (BGE-M3), 768, 1536, 3072"
                className="h-8 text-xs font-mono"
              />
              <FieldDescription>
                Bắt buộc để lập chỉ mục Qdrant khi nhà cung cấp không công bố số
                chiều.
              </FieldDescription>
            </Field>
          )}
          <Field>
            <FieldLabel htmlFor="capacity-context">Ngữ cảnh (token)</FieldLabel>
            <Input
              id="capacity-context"
              inputMode="numeric"
              value={context}
              onChange={(event) => setContext(event.target.value)}
              placeholder="VD: 200000"
              className="h-8 text-xs font-mono"
            />
          </Field>
          <Field>
            <FieldLabel htmlFor="capacity-input">
              Đầu vào tối đa (token, tùy chọn)
            </FieldLabel>
            <Input
              id="capacity-input"
              inputMode="numeric"
              value={maxInput}
              onChange={(event) => setMaxInput(event.target.value)}
              placeholder="Bỏ trống nếu endpoint dùng chung ngữ cảnh"
              className="h-8 text-xs font-mono"
            />
          </Field>
          <Field>
            <FieldLabel htmlFor="capacity-output">
              Đầu ra tối đa (token)
            </FieldLabel>
            <Input
              id="capacity-output"
              inputMode="numeric"
              value={maxOutput}
              onChange={(event) => setMaxOutput(event.target.value)}
              placeholder="VD: 64000"
              className="h-8 text-xs font-mono"
            />
            <FieldDescription>
              Lưu tại đây được ghi nhận là Quản trị viên khai báo. Dùng "Đồng bộ
              từ nhà cung cấp" để lấy số do endpoint công bố.
            </FieldDescription>
          </Field>
          {supportsOcrPageBudget && (
            <div className="space-y-3 border-t border-border/60 pt-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-foreground">
                  Ngân sách trang ảnh OCR
                </span>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-7 text-xs"
                  onClick={handleApplyA4OcrPreset}
                >
                  Điền chuẩn A4 (2480×3508)
                </Button>
              </div>
              <div className="grid grid-cols-3 gap-2">
                <Field>
                  <FieldLabel htmlFor="capacity-ocr-w">Rộng (px)</FieldLabel>
                  <Input
                    id="capacity-ocr-w"
                    inputMode="numeric"
                    value={ocrWidth}
                    onChange={(event) => setOcrWidth(event.target.value)}
                    placeholder="2480"
                    className="h-8 text-xs font-mono"
                  />
                </Field>
                <Field>
                  <FieldLabel htmlFor="capacity-ocr-h">Cao (px)</FieldLabel>
                  <Input
                    id="capacity-ocr-h"
                    inputMode="numeric"
                    value={ocrHeight}
                    onChange={(event) => setOcrHeight(event.target.value)}
                    placeholder="3508"
                    className="h-8 text-xs font-mono"
                  />
                </Field>
                <Field>
                  <FieldLabel htmlFor="capacity-ocr-tok">
                    Token/trang
                  </FieldLabel>
                  <Input
                    id="capacity-ocr-tok"
                    inputMode="numeric"
                    value={ocrPageTokens}
                    onChange={(event) => setOcrPageTokens(event.target.value)}
                    placeholder="4096"
                    className="h-8 text-xs font-mono"
                  />
                </Field>
              </div>
              <FieldDescription>
                Gắn hash prompt OCR hiện hành của model để chạy bóc tách PDF
                thật.
              </FieldDescription>
            </div>
          )}
          {embeddingDimInvalid && (
            <p className="text-xs text-destructive">
              Số chiều vector phải là số nguyên từ 1 đến 65536.
            </p>
          )}
          {ocrBudgetInvalid && (
            <p className="text-xs text-destructive">
              Nhập đủ cả 3 thông số trang OCR (rộng, cao, token/trang) hoặc để
              trống cả 3.
            </p>
          )}
          {exceedsContext && (
            <p className="text-xs text-destructive">
              Giới hạn đầu vào/đầu ra không được vượt ngữ cảnh dùng chung.
            </p>
          )}
          {!hasAnyValue && (
            <p className="text-xs text-muted-foreground">
              Cần khai báo ít nhất một giới hạn.
            </p>
          )}
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-8 text-xs"
              onClick={() => onOpenChange(false)}
            >
              Hủy
            </Button>
            <Button
              type="submit"
              size="sm"
              className="h-8 gap-1.5 text-xs"
              disabled={!isValid || mutation.isPending}
            >
              {mutation.isPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Save className="size-3.5" />
              )}
              <span>Lưu thông số</span>
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
