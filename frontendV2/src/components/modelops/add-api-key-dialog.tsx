import { CheckCircle2, ExternalLink, Loader2, XCircle } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import {
  useAddKeyMutation,
  useTestConnectionMutation,
  useUpdateResiliencePolicyMutation,
} from "@/api/modelops/queries";
import type { ResiliencePolicy } from "@/api/modelops/types";
import { Field, FieldDescription, FieldLabel } from "@/components/admin/field";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import type { BuiltInProviderPreset } from "./provider-brand";

type Mode = "single" | "bulk";

export function AddApiKeyDialog({
  open,
  onOpenChange,
  connectionId,
  providerLabel,
  existingKeyCount,
  builtInPreset,
  resiliencePolicy,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  connectionId: string;
  providerLabel: string;
  existingKeyCount: number;
  builtInPreset?: BuiltInProviderPreset | null;
  resiliencePolicy?: ResiliencePolicy | null;
}) {
  const isCloudflare = Boolean(builtInPreset?.requiresAccountId);
  const addKeyMutation = useAddKeyMutation(connectionId);
  const testConnectionMutation = useTestConnectionMutation(connectionId);
  const updateResilienceMutation =
    useUpdateResiliencePolicyMutation(connectionId);

  const [mode, setMode] = useState<Mode>("single");
  const [name, setName] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [accountId, setAccountId] = useState("");
  const [bulkInput, setBulkInput] = useState("");
  const [priority, setPriority] = useState(1);
  const [isSaving, setIsSaving] = useState(false);
  const [checkResult, setCheckResult] = useState<{
    ok: boolean;
    latencyMs?: number | null;
    detail: string;
  } | null>(null);

  useEffect(() => {
    if (!open) return;
    setMode("single");
    setName("");
    setApiKey("");
    setAccountId("");
    setBulkInput("");
    setPriority(1);
    setCheckResult(null);
  }, [open]);

  const buildSingleSecret = (): string | null => {
    const token = apiKey.trim();
    if (!token) {
      toast.error("Vui lòng nhập API Key");
      return null;
    }
    if (isCloudflare) {
      const acct = accountId.trim();
      if (!acct) {
        toast.error("Vui lòng nhập Cloudflare Account ID");
        return null;
      }
      return `${acct}:${token}`;
    }
    return token;
  };

  const handleCheckKey = async () => {
    const secret = buildSingleSecret();
    if (!secret) return;
    setCheckResult(null);
    try {
      const res = await testConnectionMutation.mutateAsync({ api_key: secret });
      setCheckResult({
        ok: res.ok,
        latencyMs: res.latency_ms,
        detail: res.detail || (res.ok ? "Khóa hợp lệ" : "Khóa không hợp lệ"),
      });
    } catch (err: unknown) {
      setCheckResult({
        ok: false,
        detail: err instanceof Error ? err.message : "Không thể kiểm tra khóa",
      });
    }
  };

  const maybeEnableRotation = async (addedCount: number): Promise<boolean> => {
    const totalKeys = existingKeyCount + addedCount;
    if (
      resiliencePolicy &&
      !resiliencePolicy.key_pool_enabled &&
      totalKeys >= 2
    ) {
      try {
        const nextAttempts =
          resiliencePolicy.retry_owner === "qnu"
            ? Math.min(3, Math.max(2, totalKeys))
            : 1;
        await updateResilienceMutation.mutateAsync({
          ...resiliencePolicy,
          key_pool_enabled: true,
          max_key_attempts: nextAttempts,
        });
        return true;
      } catch {
        return false;
      }
    }
    return false;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsSaving(true);
    try {
      if (mode === "single") {
        const secret = buildSingleSecret();
        if (!secret) return;
        const label = name.trim() || `Key ${existingKeyCount + 1}`;
        await addKeyMutation.mutateAsync({
          name: label,
          secret,
          priority,
        });
        const rotated = await maybeEnableRotation(1);
        toast.success(
          rotated
            ? `Đã thêm "${label}" và tự bật xoay vòng`
            : `Đã thêm khóa "${label}"`,
        );
        onOpenChange(false);
        return;
      }

      const lines = bulkInput
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean);
      if (lines.length === 0) {
        toast.error(
          isCloudflare
            ? "Dán ít nhất 1 cặp ACCOUNT_ID:API_TOKEN"
            : "Dán ít nhất 1 API Key",
        );
        return;
      }
      if (isCloudflare) {
        const invalid = lines.find((line) => {
          const parts = line.split(":");
          return parts.length < 2 || !parts[0].trim() || !parts[1].trim();
        });
        if (invalid) {
          toast.error(
            "Cloudflare Bulk Add cần định dạng ACCOUNT_ID:API_TOKEN trên mỗi dòng.",
          );
          return;
        }
      }

      const prefix = name.trim() || "Key";
      let added = 0;
      for (let i = 0; i < lines.length; i++) {
        await addKeyMutation.mutateAsync({
          name: `${prefix} ${existingKeyCount + i + 1}`,
          secret: lines[i],
          priority,
        });
        added += 1;
      }
      const rotated = await maybeEnableRotation(added);
      toast.success(
        rotated
          ? `Đã thêm ${added} khóa và tự bật xoay vòng`
          : `Đã thêm ${added} khóa`,
      );
      onOpenChange(false);
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Không thể thêm khóa");
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md">
        <form onSubmit={(e) => void handleSubmit(e)}>
          <DialogHeader>
            <DialogTitle>Thêm {providerLabel} API Key</DialogTitle>
          </DialogHeader>

          <div className="space-y-4 py-4">
            {/* Single / Bulk Add Switcher (9Router style) */}
            <div className="inline-flex items-center gap-1 rounded-lg bg-muted p-1">
              <button
                type="button"
                onClick={() => {
                  setMode("single");
                  setCheckResult(null);
                }}
                className={cn(
                  "rounded-md px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer",
                  mode === "single"
                    ? "bg-primary text-primary-foreground shadow-2xs"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                Thêm 1 khóa
              </button>
              <button
                type="button"
                onClick={() => {
                  setMode("bulk");
                  setCheckResult(null);
                }}
                className={cn(
                  "rounded-md px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer",
                  mode === "bulk"
                    ? "bg-primary text-primary-foreground shadow-2xs"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                Thêm hàng loạt
              </button>
            </div>

            {mode === "single" ? (
              <>
                <Field>
                  <FieldLabel htmlFor="add-key-name">Tên khóa</FieldLabel>
                  <Input
                    id="add-key-name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="VD: Production Key hoặc email tài khoản"
                  />
                </Field>

                <Field>
                  <FieldLabel htmlFor="add-key-secret">API Key *</FieldLabel>
                  <div className="flex items-center gap-2">
                    <Input
                      id="add-key-secret"
                      type="password"
                      value={apiKey}
                      onChange={(e) => {
                        setApiKey(e.target.value);
                        setCheckResult(null);
                      }}
                      placeholder={builtInPreset?.keyPlaceholder ?? "sk-..."}
                      autoComplete="off"
                      className="flex-1 font-mono"
                      required
                    />
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="h-9 px-3 shrink-0 text-sm"
                      disabled={
                        testConnectionMutation.isPending || !apiKey.trim()
                      }
                      onClick={() => void handleCheckKey()}
                    >
                      {testConnectionMutation.isPending ? (
                        <Loader2 className="size-3.5 animate-spin" />
                      ) : (
                        "Kiểm tra"
                      )}
                    </Button>
                  </div>
                  {checkResult && (
                    <div
                      className={cn(
                        "mt-1.5 flex items-center gap-1.5 text-xs font-medium",
                        checkResult.ok
                          ? "text-emerald-700 dark:text-emerald-400"
                          : "text-destructive",
                      )}
                    >
                      {checkResult.ok ? (
                        <CheckCircle2 className="size-3.5 shrink-0" />
                      ) : (
                        <XCircle className="size-3.5 shrink-0" />
                      )}
                      <span className="truncate">
                        {checkResult.ok
                          ? `Hợp lệ${checkResult.latencyMs != null ? ` (${checkResult.latencyMs}ms)` : ""}`
                          : checkResult.detail}
                      </span>
                    </div>
                  )}
                </Field>

                {isCloudflare && (
                  <div className="rounded-lg border border-amber-500/25 bg-amber-500/5 p-3.5 space-y-2.5">
                    <div className="text-xs font-semibold text-foreground">
                      Cloudflare Workers AI
                    </div>
                    <Field>
                      <FieldLabel htmlFor="add-key-cf-account">
                        Account ID *
                      </FieldLabel>
                      <Input
                        id="add-key-cf-account"
                        value={accountId}
                        onChange={(e) => {
                          setAccountId(e.target.value);
                          setCheckResult(null);
                        }}
                        placeholder="abc123def456..."
                        className="font-mono bg-background"
                        required
                      />
                      <FieldDescription>
                        Lấy Account ID ở thanh bên phải tại{" "}
                        <a
                          href="https://dash.cloudflare.com"
                          target="_blank"
                          rel="noreferrer"
                          className="inline-flex items-center gap-0.5 text-primary hover:underline font-medium"
                        >
                          dash.cloudflare.com
                          <ExternalLink className="size-3" />
                        </a>
                      </FieldDescription>
                    </Field>
                  </div>
                )}
              </>
            ) : (
              <>
                <Field>
                  <FieldLabel htmlFor="bulk-key-prefix">
                    Nhãn nhóm (tùy chọn)
                  </FieldLabel>
                  <Input
                    id="bulk-key-prefix"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="Mặc định: Key 1, Key 2..."
                  />
                </Field>
                <Field>
                  <FieldLabel htmlFor="bulk-key-list">
                    Danh sách API Key (mỗi dòng 1 khóa) *
                  </FieldLabel>
                  <Textarea
                    id="bulk-key-list"
                    rows={4}
                    value={bulkInput}
                    onChange={(e) => setBulkInput(e.target.value)}
                    placeholder={
                      isCloudflare
                        ? "ACCOUNT_ID_1:API_TOKEN_1\nACCOUNT_ID_2:API_TOKEN_2"
                        : `${builtInPreset?.keyPlaceholder ?? "sk-..."}\n${builtInPreset?.keyPlaceholder ?? "sk-..."}`
                    }
                    className="font-mono text-base sm:text-sm"
                    required
                  />
                  <FieldDescription>
                    {isCloudflare
                      ? "Mỗi dòng 1 cặp ACCOUNT_ID:API_TOKEN. Tự bật xoay vòng khi có từ 2 khóa."
                      : "Mỗi dòng 1 API Key. Tự bật xoay vòng khi có từ 2 khóa."}
                  </FieldDescription>
                </Field>
              </>
            )}

            <Field>
              <FieldLabel htmlFor="add-key-priority">Độ ưu tiên</FieldLabel>
              <Input
                id="add-key-priority"
                type="number"
                min={1}
                max={10}
                value={priority}
                onChange={(e) => setPriority(Number(e.target.value) || 1)}
              />
              <FieldDescription>
                Để cùng mức (VD: 1) để xoay vòng đều; số lớn hơn dùng làm khóa
                dự phòng.
              </FieldDescription>
            </Field>
          </div>

          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={isSaving}
              onClick={() => onOpenChange(false)}
            >
              Hủy
            </Button>
            <Button type="submit" disabled={isSaving}>
              {isSaving ? (
                <Loader2 className="size-4 animate-spin mr-1.5" />
              ) : null}
              {mode === "single" ? "Lưu" : "Lưu tất cả"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
