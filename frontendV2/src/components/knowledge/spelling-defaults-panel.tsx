import { Link } from "@tanstack/react-router";
import { ArrowDown, ArrowUp, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { useProvidersQuery } from "@/api/modelops/queries";
import {
  type SpellingDefaults,
  useSpellingDefaults,
} from "@/api/ocr/spelling-defaults";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { formatModelLabel } from "@/lib/default-models";
import { cn } from "@/lib/utils";

const SUGGESTED_QNU_GLOSSARY = [
  "ĐHQN",
  "QNU",
  "Trường Đại học Quy Nhơn",
  "Hội đồng trường",
  "Ban Giám hiệu",
  "HCTH",
  "VT",
  "TC-KT",
  "ĐTĐH",
  "SĐH",
  "ĐBCL",
  "KTNB",
  "KHCN",
  "CTSV",
  "AUN-QA",
  "SAR",
  "Hiệu trưởng",
  "Phó Hiệu trưởng",
  "Trưởng phòng",
  "Trưởng khoa",
  "Trưởng đơn vị",
  "Viện trưởng",
  "Tổ trưởng",
  "Bộ Giáo dục và Đào tạo",
  "BGDĐT",
  "GDĐT",
  "QĐ-ĐHQN",
  "NQ-HĐT",
  "TT-BGDĐT",
  "TT-BTC",
  "NĐ-CP",
  "UBND",
  "Ban Thường vụ Đảng ủy",
  "Hội đồng Khoa học và Đào tạo",
  "Hội đồng Thi đua - Khen thưởng",
  "Phòng Đào tạo",
  "Phòng Tổ chức - Nhân sự",
  "Phòng Kế hoạch - Tài chính",
  "Phòng Hành chính - Tổng hợp",
  "Phòng Khảo thí và Bảo đảm chất lượng",
  "Phòng Tuyển sinh và Công tác sinh viên",
  "Phòng KHCN & HTQT",
  "Trung tâm Số và Học liệu",
  "KHTC",
  "TCNS",
  "KTCL",
  "HTQT",
  "CSĐT",
  "CSGD",
  "CTĐT",
  "HĐTS",
  "HĐBT",
  "HĐDV",
  "HĐLĐ",
  "ĐGNL",
  "THPT",
  "TDTT",
  "NCKH",
  "VBCC",
  "PGS",
  "ThS",
  "NGND",
  "NGƯT",
  "IUC",
  "ACCA",
] as const;

function parseGlossaryInput(raw: string): string[] {
  const cleaned: string[] = [];
  const seen = new Set<string>();
  for (const part of raw.split(/[\r\n,]+/)) {
    const term = part.replace(/\s+/g, " ").trim();
    if (!term || term.length > 120) continue;
    const key = term.toLocaleLowerCase("vi");
    if (seen.has(key)) continue;
    seen.add(key);
    cleaned.push(term);
    if (cleaned.length >= 300) break;
  }
  return cleaned;
}

const fields = [
  { key: "ocr", label: "Chữ nhận dạng từ ảnh (OCR)" },
  { key: "pdf_text", label: "Chữ đọc trực tiếp từ PDF" },
  { key: "word_text", label: "Chữ đọc trực tiếp từ Word" },
] as const;

const PASS_OPTIONS = [
  {
    value: 1,
    label: "1 lượt",
    desc: "Chỉ rà soát lỗi ký tự và dấu thanh OCR (nhanh hơn).",
  },
  {
    value: 2,
    label: "2 lượt (Khuyên dùng)",
    desc: "Lượt 1 soát ký tự & dấu OCR; lượt 2 soát ngữ cảnh, thuật ngữ và bảng biểu.",
  },
] as const;

export function SpellingDefaultsPanel() {
  const { query, update } = useSpellingDefaults();
  const { data: providers = [] } = useProvidersQuery();
  const [edits, setEdits] = useState<Partial<SpellingDefaults>>({});
  const [glossaryDraft, setGlossaryDraft] = useState<string | null>(null);

  const chatModels = useMemo(
    () =>
      providers.filter(
        (p) =>
          !p.is_connection && p.is_active && p.capabilities.includes("chat"),
      ),
    [providers],
  );

  const visionModels = useMemo(
    () =>
      providers.filter(
        (p) =>
          !p.is_connection &&
          p.is_active &&
          p.capabilities.includes("ocr") &&
          p.provider_type !== "mineru" &&
          p.provider_type !== "mistral",
      ),
    [providers],
  );

  const policy = query.data;

  if (query.isPending) return <Skeleton className="h-48 w-full" />;
  if (query.isError || !policy) {
    return (
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <p role="alert">Không tải được cài đặt soát chính tả.</p>
        <Button
          variant="outline"
          size="sm"
          onClick={() => void query.refetch()}
        >
          Thử lại
        </Button>
      </div>
    );
  }

  const savedGlossary = policy.domain_glossary ?? [];
  const glossaryText = glossaryDraft ?? savedGlossary.join("\n");
  const parsedGlossary = parseGlossaryInput(glossaryText);
  const visionEnabled =
    edits.visual_verification_enabled ??
    policy.visual_verification_enabled ??
    true;
  const savedSpellingIds = policy.spelling_provider_ids ?? [];
  const selectedSpellingIds =
    "spelling_provider_ids" in edits
      ? (edits.spelling_provider_ids ?? [])
      : savedSpellingIds;
  const savedVisionIds =
    policy.visual_provider_ids && policy.visual_provider_ids.length > 0
      ? policy.visual_provider_ids
      : policy.visual_provider_id
        ? [policy.visual_provider_id]
        : [];
  const selectedVisionIds =
    "visual_provider_ids" in edits
      ? (edits.visual_provider_ids ?? [])
      : savedVisionIds;
  const values: SpellingDefaults = {
    ...policy,
    ...edits,
    domain_glossary: parsedGlossary,
    spelling_provider_ids: selectedSpellingIds,
    visual_verification_enabled: visionEnabled,
    visual_provider_id: selectedVisionIds[0] ?? null,
    visual_provider_ids: selectedVisionIds,
  };
  const activePasses = values.total_passes ?? 2;
  const activeOption =
    PASS_OPTIONS.find((opt) => opt.value === activePasses) ?? PASS_OPTIONS[1];
  const availableSpellingModels = chatModels.filter(
    (m) => !selectedSpellingIds.includes(m.id),
  );
  const readyVisionModels = visionModels.filter((m) =>
    Boolean(m.token_limits?.ocr_page_input),
  );
  const availableVisionModels = readyVisionModels.filter(
    (m) => !selectedVisionIds.includes(m.id),
  );
  const isSpellingModelsDirty =
    selectedSpellingIds.length !== savedSpellingIds.length ||
    selectedSpellingIds.some((id, idx) => id !== savedSpellingIds[idx]);
  const isVisionDirty =
    selectedVisionIds.length !== savedVisionIds.length ||
    selectedVisionIds.some((id, idx) => id !== savedVisionIds[idx]);
  const isGlossaryDirty =
    glossaryDraft !== null &&
    (parsedGlossary.length !== savedGlossary.length ||
      parsedGlossary.some((term, idx) => term !== savedGlossary[idx]));
  const isDirty =
    fields.some(({ key }) => values[key] !== policy[key]) ||
    activePasses !== (policy.total_passes ?? 2) ||
    visionEnabled !== (policy.visual_verification_enabled ?? true) ||
    isSpellingModelsDirty ||
    isVisionDirty ||
    isGlossaryDirty;

  const updateSpellingIds = (nextIds: string[]) => {
    setEdits((previous) => ({
      ...previous,
      spelling_provider_ids: nextIds,
    }));
  };

  const moveSpellingId = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= selectedSpellingIds.length) return;
    const next = [...selectedSpellingIds];
    [next[index], next[target]] = [next[target], next[index]];
    updateSpellingIds(next);
  };

  const updateVisionIds = (nextIds: string[]) => {
    setEdits((previous) => ({
      ...previous,
      visual_provider_ids: nextIds,
      visual_provider_id: nextIds[0] ?? null,
    }));
  };

  const moveVisionId = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= selectedVisionIds.length) return;
    const next = [...selectedVisionIds];
    [next[index], next[target]] = [next[target], next[index]];
    updateVisionIds(next);
  };

  const handleApplySuggestedQnu = () => {
    const merged = parseGlossaryInput(
      [...parsedGlossary, ...SUGGESTED_QNU_GLOSSARY].join("\n"),
    );
    setGlossaryDraft(merged.join("\n"));
  };

  return (
    <section className="space-y-4">
      <div>
        <h2 className="text-base font-semibold text-foreground">
          Tự động soát chính tả
        </h2>
        <p className="mt-0.5 text-xs text-muted-foreground">
          Tự động kiểm tra lỗi sau khi bóc tách; bạn vẫn có thể soát thủ công
          trong từng tài liệu.
        </p>
      </div>

      <Card className="border-border/70 bg-card shadow-2xs">
        <CardContent className="p-5 space-y-5">
          <div className="space-y-2">
            <Label className="text-sm font-medium">Số lượt soát tự động</Label>
            <fieldset
              aria-label="Số lượt soát tự động"
              className="inline-flex flex-wrap items-center rounded-lg border border-border/60 bg-muted/50 p-1 w-fit"
            >
              {PASS_OPTIONS.map((opt) => {
                const active = activePasses === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    aria-pressed={active}
                    disabled={update.isPending}
                    onClick={() =>
                      setEdits((prev) => ({ ...prev, total_passes: opt.value }))
                    }
                    className={cn(
                      "rounded-md px-3 py-1.5 text-xs transition-colors cursor-pointer disabled:opacity-50",
                      active
                        ? "bg-background text-foreground font-medium shadow-2xs"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </fieldset>
            <p className="text-xs text-muted-foreground">{activeOption.desc}</p>
          </div>

          <div className="space-y-1.5 pt-4 border-t border-border/60">
            <Label className="text-sm font-medium">Áp dụng tự động cho</Label>
            <div className="divide-y divide-border/60">
              {fields.map(({ key, label }) => (
                <div
                  key={key}
                  className="flex items-center justify-between gap-4 py-3 first:pt-2 last:pb-1"
                >
                  <Label
                    htmlFor={`spelling-${key}`}
                    className="cursor-pointer font-normal text-sm"
                  >
                    {label}
                  </Label>
                  <Switch
                    id={`spelling-${key}`}
                    checked={values[key]}
                    disabled={update.isPending}
                    onCheckedChange={(checked) =>
                      setEdits((previous) => ({ ...previous, [key]: checked }))
                    }
                  />
                </div>
              ))}
            </div>
          </div>

          <div className="space-y-2.5 pt-4 border-t border-border/60">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="space-y-0.5">
                <Label
                  htmlFor="spelling-chat-add"
                  className="text-sm font-medium"
                >
                  Model soát chính tả riêng (ưu tiên từ trên xuống)
                </Label>
                <p className="text-xs text-muted-foreground">
                  Chọn model ưu tiên cho soát chính tả, tách biệt khỏi Chat và
                  Biên dịch. Hệ thống dùng model #1 Chính trước; các model Dự
                  phòng chỉ tự động thế chỗ khi #1 lỗi hoặc hết hạn mức.
                </p>
              </div>
              <Select
                value=""
                onValueChange={(value) => {
                  if (value && !selectedSpellingIds.includes(value)) {
                    updateSpellingIds([...selectedSpellingIds, value]);
                  }
                }}
                disabled={
                  update.isPending || availableSpellingModels.length === 0
                }
              >
                <SelectTrigger
                  id="spelling-chat-add"
                  className="h-8 w-full bg-background text-xs sm:w-72"
                >
                  <SelectValue
                    placeholder={
                      availableSpellingModels.length > 0
                        ? `+ Thêm model soát (${availableSpellingModels.length})…`
                        : "Đã chọn hết model Chat khả dụng"
                    }
                  />
                </SelectTrigger>
                <SelectContent>
                  {availableSpellingModels.map((model) => (
                    <SelectItem
                      key={model.id}
                      value={model.id}
                      className="text-xs"
                    >
                      {formatModelLabel(model)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            <div className="divide-y divide-border/50 rounded-lg border border-border/70 bg-background">
              {selectedSpellingIds.length === 0 ? (
                <div className="px-3.5 py-2.5 text-xs text-muted-foreground">
                  Đang để mặc định: dùng chung nhóm model ở mục{" "}
                  <strong className="font-medium text-foreground">
                    Xử lý văn bản
                  </strong>{" "}
                  (hoặc mô hình Chat mặc định).
                </div>
              ) : (
                selectedSpellingIds.map((id, idx) => {
                  const model = providers.find((p) => p.id === id) ?? null;
                  const isReady = chatModels.some((m) => m.id === id);
                  return (
                    <div
                      key={id}
                      className="flex items-center justify-between gap-2 px-3 py-2 text-xs"
                    >
                      <div className="flex min-w-0 items-center gap-2">
                        <Badge
                          variant={idx === 0 ? "default" : "secondary"}
                          className="shrink-0 font-normal"
                        >
                          {idx === 0 ? "#1 Chính" : `#${idx + 1} Dự phòng`}
                        </Badge>
                        <span className="truncate font-medium text-foreground">
                          {model
                            ? formatModelLabel(model)
                            : "Model không còn tồn tại"}
                        </span>
                        {!isReady && (
                          <Badge
                            variant="outline"
                            className="shrink-0 border-amber-500/40 text-amber-700 dark:text-amber-400"
                          >
                            {model ? "Đang tắt" : "Không khả dụng"}
                          </Badge>
                        )}
                      </div>
                      <div className="flex shrink-0 items-center gap-0.5">
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="size-7 p-0 text-muted-foreground"
                          disabled={idx === 0 || update.isPending}
                          onClick={() => moveSpellingId(idx, -1)}
                          aria-label="Đưa lên ưu tiên cao hơn"
                          title="Đưa lên"
                        >
                          <ArrowUp className="size-3.5" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="size-7 p-0 text-muted-foreground"
                          disabled={
                            idx === selectedSpellingIds.length - 1 ||
                            update.isPending
                          }
                          onClick={() => moveSpellingId(idx, 1)}
                          aria-label="Đưa xuống ưu tiên thấp hơn"
                          title="Đưa xuống"
                        >
                          <ArrowDown className="size-3.5" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="size-7 p-0 text-muted-foreground hover:text-destructive"
                          disabled={update.isPending}
                          onClick={() =>
                            updateSpellingIds(
                              selectedSpellingIds.filter((x) => x !== id),
                            )
                          }
                          aria-label="Bỏ model này"
                          title="Bỏ khỏi danh sách"
                        >
                          <Trash2 className="size-3.5" />
                        </Button>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </div>

          <div className="space-y-3 pt-4 border-t border-border/60">
            <div className="flex items-center justify-between gap-4">
              <div className="space-y-0.5">
                <Label
                  htmlFor="spelling-visual-enabled"
                  className="cursor-pointer text-sm font-medium"
                >
                  Đối chiếu ảnh gốc bằng Vision (Cần dò)
                </Label>
                <p className="text-xs text-muted-foreground">
                  Tự cắt ảnh PDF gốc để kiểm chứng lại các vị trí ở thẻ Cần dò
                  (hỗ trợ Gemini, Qwen-VL, GPT-4o/5/6, Claude, Llama-Vision…
                  khác engine bóc tách gốc).
                </p>
              </div>
              <Switch
                id="spelling-visual-enabled"
                checked={visionEnabled}
                disabled={update.isPending}
                onCheckedChange={(checked) =>
                  setEdits((previous) => ({
                    ...previous,
                    visual_verification_enabled: checked,
                  }))
                }
              />
            </div>

            {visionEnabled && (
              <div className="space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <Label
                    htmlFor="spelling-visual-add"
                    className="text-xs font-medium text-foreground"
                  >
                    Model Vision đối chiếu (ưu tiên từ trên xuống)
                  </Label>
                  <Select
                    value=""
                    onValueChange={(value) => {
                      if (value && !selectedVisionIds.includes(value)) {
                        updateVisionIds([...selectedVisionIds, value]);
                      }
                    }}
                    disabled={
                      update.isPending || availableVisionModels.length === 0
                    }
                  >
                    <SelectTrigger
                      id="spelling-visual-add"
                      className="h-8 w-full bg-background text-xs sm:w-72"
                    >
                      <SelectValue
                        placeholder={
                          availableVisionModels.length > 0
                            ? `+ Thêm model Vision (${availableVisionModels.length})…`
                            : "Đã chọn hết model OCR + A4"
                        }
                      />
                    </SelectTrigger>
                    <SelectContent>
                      {availableVisionModels.map((model) => (
                        <SelectItem
                          key={model.id}
                          value={model.id}
                          className="text-xs"
                        >
                          {formatModelLabel(model)}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>

                <div className="divide-y divide-border/50 rounded-lg border border-border/70 bg-background">
                  {selectedVisionIds.length === 0 ? (
                    <div className="px-3.5 py-2.5 text-xs text-muted-foreground">
                      Chế độ tự động ({readyVisionModels.length} model sẵn
                      sàng): ưu tiên model có độ ưu tiên cao nhất và tự chuyển
                      sang model kế tiếp khi hết lượt/token.
                    </div>
                  ) : (
                    selectedVisionIds.map((id, idx) => {
                      const model = providers.find((p) => p.id === id) ?? null;
                      const isReady = readyVisionModels.some(
                        (m) => m.id === id,
                      );
                      return (
                        <div
                          key={id}
                          className="flex items-center justify-between gap-2 px-3 py-2 text-xs"
                        >
                          <div className="flex min-w-0 items-center gap-2">
                            <Badge
                              variant={idx === 0 ? "default" : "secondary"}
                              className="shrink-0 font-normal"
                            >
                              {idx === 0 ? "#1 Chính" : `#${idx + 1} Dự phòng`}
                            </Badge>
                            <span className="truncate font-medium text-foreground">
                              {model
                                ? formatModelLabel(model)
                                : "Model không còn tồn tại"}
                            </span>
                            {!isReady && (
                              <Badge
                                variant="outline"
                                className="shrink-0 border-amber-500/40 text-amber-700 dark:text-amber-400"
                              >
                                Chưa đủ OCR/A4
                              </Badge>
                            )}
                          </div>
                          <div className="flex shrink-0 items-center gap-0.5">
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              className="size-7 p-0 text-muted-foreground"
                              disabled={idx === 0 || update.isPending}
                              onClick={() => moveVisionId(idx, -1)}
                              aria-label="Đưa lên ưu tiên cao hơn"
                              title="Đưa lên"
                            >
                              <ArrowUp className="size-3.5" />
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              className="size-7 p-0 text-muted-foreground"
                              disabled={
                                idx === selectedVisionIds.length - 1 ||
                                update.isPending
                              }
                              onClick={() => moveVisionId(idx, 1)}
                              aria-label="Đưa xuống ưu tiên thấp hơn"
                              title="Đưa xuống"
                            >
                              <ArrowDown className="size-3.5" />
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              className="size-7 p-0 text-muted-foreground hover:text-destructive"
                              disabled={update.isPending}
                              onClick={() =>
                                updateVisionIds(
                                  selectedVisionIds.filter((x) => x !== id),
                                )
                              }
                              aria-label="Bỏ model này"
                              title="Bỏ khỏi danh sách"
                            >
                              <Trash2 className="size-3.5" />
                            </Button>
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>

                {readyVisionModels.length === 0 ? (
                  <p className="text-xs text-muted-foreground">
                    Chưa có model Vision nào bật OCR và chuẩn ảnh A4. Mở{" "}
                    <Link
                      to="/modelops/ocr"
                      className="font-medium text-primary underline underline-offset-2"
                    >
                      Hạ tầng AI → OCR
                    </Link>{" "}
                    → Giới hạn token → Điền chuẩn A4 để kích hoạt.
                  </p>
                ) : (
                  <p className="text-xs text-muted-foreground">
                    Chỉ chọn được model đã bật năng lực OCR và chuẩn A4.{" "}
                    {availableVisionModels.length === 0 && (
                      <>
                        Muốn thêm model dự phòng (GPT, Claude, Qwen-VL…), hãy
                        bật OCR + Điền chuẩn A4 tại{" "}
                        <Link
                          to="/modelops/ocr"
                          className="font-medium text-primary underline underline-offset-2"
                        >
                          Hạ tầng AI → OCR
                        </Link>
                        .{" "}
                      </>
                    )}
                    Hệ thống tự xoay vòng API Key, chuyển model kế tiếp nếu hết
                    token miễn phí, và thông báo ở màn rà soát khi tất cả đều
                    hết hạn mức.
                  </p>
                )}
              </div>
            )}
          </div>

          <div className="space-y-2.5 pt-4 border-t border-border/60">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="space-y-0.5">
                <Label
                  htmlFor="spelling-domain-glossary"
                  className="text-sm font-medium"
                >
                  Thuật ngữ & viết tắt đơn vị ({parsedGlossary.length})
                </Label>
                <p className="text-xs text-muted-foreground">
                  Mỗi dòng một cụm (hoặc ngăn cách bởi dấu phẩy). AI dùng danh
                  sách này làm ngữ cảnh chỉ-đọc để tránh báo nhầm viết tắt đúng
                  và bắt chuẩn chức danh/tên đơn vị.
                </p>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-8 text-xs shrink-0"
                disabled={update.isPending}
                onClick={handleApplySuggestedQnu}
              >
                Nạp mẫu QNU
              </Button>
            </div>
            <Textarea
              id="spelling-domain-glossary"
              value={glossaryText}
              onChange={(event) => setGlossaryDraft(event.target.value)}
              disabled={update.isPending}
              rows={4}
              placeholder={"Ví dụ:\nĐHQN\nQNU\nTrường Đại học Quy Nhơn\nHCTH"}
              className="bg-background text-sm"
            />
          </div>

          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 pt-4 border-t border-border/60">
            <p className="text-xs text-muted-foreground">
              {selectedSpellingIds.length > 0 ? (
                <>
                  Đang dùng{" "}
                  <strong className="font-medium text-foreground">
                    {selectedSpellingIds.length} model soát chính tả riêng
                  </strong>{" "}
                  (tự fallback về Xử lý văn bản nếu không khả dụng).
                </>
              ) : (
                <>
                  Sử dụng nhóm model cấu hình tại mục{" "}
                  <strong className="font-medium text-foreground">
                    Xử lý văn bản
                  </strong>
                  .
                </>
              )}
            </p>
            <Button
              size="sm"
              className="h-9 px-4 text-xs shrink-0"
              disabled={!isDirty || update.isPending}
              onClick={() =>
                update.mutate(values, {
                  onSuccess: () => {
                    setEdits({});
                    setGlossaryDraft(null);
                    toast.success("Đã lưu cài đặt soát chính tả.");
                  },
                  onError: () =>
                    toast.error("Chưa lưu được cài đặt soát chính tả."),
                })
              }
            >
              {update.isPending ? "Đang lưu…" : "Lưu thay đổi"}
            </Button>
          </div>
        </CardContent>
      </Card>
    </section>
  );
}
