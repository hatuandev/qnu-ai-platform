import { useEffect, useState } from "react";
import { toast } from "sonner";
import {
  useCreateConnectionMutation,
  useUpdateConnectionMutation,
} from "@/api/modelops/queries";
import { createConnectionKey } from "@/api/modelops/requests";
import type {
  Capability,
  Connection,
  ConnectionFamily,
} from "@/api/modelops/types";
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import {
  CONNECTION_FAMILIES,
  ENGINE_PROTOCOLS,
  type EngineProtocolId,
  normalizeEngineProtocol,
} from "./constants";
import {
  type BuiltInProviderPreset,
  buildCloudflareAiUrl,
  extractCloudflareAccountId,
  ProviderBrandIcon,
} from "./provider-brand";

export function ConnectionFormDialog({
  open,
  onOpenChange,
  connection,
  defaultCapability,
  preset,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  connection?: Connection | null;
  defaultCapability?: Capability;
  preset?: BuiltInProviderPreset | null;
}) {
  const isEditing = Boolean(connection);
  const createMutation = useCreateConnectionMutation();
  const updateMutation = useUpdateConnectionMutation();

  const [name, setName] = useState("");
  const [family, setFamily] = useState<ConnectionFamily>("qnu");
  const [apiType, setApiType] = useState<EngineProtocolId>("vllm");
  const [baseUrl, setBaseUrl] = useState("");
  const [cloudflareAccountId, setCloudflareAccountId] = useState("");
  const [timeoutSeconds, setTimeoutSeconds] = useState(30);
  const [initialApiKey, setInitialApiKey] = useState("");
  const [isActive, setIsActive] = useState(true);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const isCloudflare =
    preset?.requiresAccountId ||
    baseUrl.toLowerCase().includes("api.cloudflare.com");

  useEffect(() => {
    if (!open) return;
    if (connection) {
      setName(connection.name);
      setFamily(connection.family);
      setApiType(
        normalizeEngineProtocol(connection.api_type, connection.provider_type),
      );
      setBaseUrl(connection.base_url);
      setCloudflareAccountId(extractCloudflareAccountId(connection.base_url));
      setTimeoutSeconds(connection.timeout_seconds || 30);
      setIsActive(connection.is_active);
      setInitialApiKey("");
    } else if (preset) {
      setName(preset.name);
      setFamily(preset.family);
      setApiType(preset.apiType);
      setBaseUrl(preset.defaultUrl);
      setCloudflareAccountId("");
      setTimeoutSeconds(60);
      setIsActive(true);
      setInitialApiKey("");
    } else {
      const initialProto: EngineProtocolId =
        defaultCapability === "ocr" ? "mineru" : "vllm";
      setName("");
      setFamily("qnu");
      setApiType(initialProto);
      setBaseUrl(ENGINE_PROTOCOLS[initialProto].defaultUrl);
      setCloudflareAccountId("");
      setTimeoutSeconds(30);
      setIsActive(true);
      setInitialApiKey("");
    }
  }, [connection, defaultCapability, preset, open]);

  const handleProtocolChange = (nextProto: EngineProtocolId) => {
    setApiType(nextProto);
    const protoPreset = ENGINE_PROTOCOLS[nextProto];
    const knownUrls = [
      ...Object.values(ENGINE_PROTOCOLS).map((p) => p.defaultUrl),
      ...Object.values(CONNECTION_FAMILIES).map((f) => f.defaultUrl),
    ];
    if (protoPreset && (!baseUrl || knownUrls.includes(baseUrl))) {
      setBaseUrl(protoPreset.defaultUrl);
    }
    if (nextProto === "openai_compatible" || nextProto === "mistral") {
      setFamily("openai");
    } else {
      setFamily("qnu");
    }
  };

  const handleCloudflareAccountChange = (accountId: string) => {
    setCloudflareAccountId(accountId);
    setBaseUrl(buildCloudflareAiUrl(accountId));
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) {
      toast.error("Vui lòng nhập tên nhà cung cấp");
      return;
    }
    if (isCloudflare && !cloudflareAccountId.trim()) {
      toast.error("Vui lòng nhập Cloudflare Account ID");
      return;
    }
    const resolvedUrl = isCloudflare
      ? buildCloudflareAiUrl(cloudflareAccountId)
      : baseUrl.trim();
    if (!resolvedUrl || resolvedUrl.includes("{ACCOUNT_ID}")) {
      toast.error("Vui lòng nhập Endpoint URL hợp lệ");
      return;
    }

    setIsSubmitting(true);
    try {
      if (isEditing && connection) {
        await updateMutation.mutateAsync({
          connectionId: connection.id,
          input: {
            name: name.trim(),
            family,
            api_type: apiType,
            base_url: resolvedUrl,
            timeout_seconds: timeoutSeconds,
            is_active: isActive,
          },
        });
        toast.success(`Đã cập nhật nhà cung cấp "${name}"`);
      } else {
        const newConn = await createMutation.mutateAsync({
          name: name.trim(),
          family,
          api_type: apiType,
          capabilities: defaultCapability ? [defaultCapability] : undefined,
          base_url: resolvedUrl,
          timeout_seconds: timeoutSeconds,
        });

        // If user provided an initial API key, save it now
        if (initialApiKey.trim() && newConn?.id) {
          try {
            await createConnectionKey(newConn.id, {
              name: `Khóa mặc định (${name})`,
              secret: initialApiKey.trim(),
              priority: 5,
            });
            toast.success(
              `Đã thêm nhà cung cấp "${name}" kèm API Key hoạt động`,
            );
          } catch {
            toast.warning(
              `Đã tạo nhà cung cấp "${name}", nhưng không thể lưu API key ban đầu. Vui lòng thêm lại trong phần Quản lý Khóa.`,
            );
          }
        } else {
          toast.success(`Đã thêm nhà cung cấp "${name}" thành công`);
        }
      }
      onOpenChange(false);
    } catch (err: unknown) {
      const msg =
        err instanceof Error
          ? err.message
          : "Có lỗi xảy ra khi lưu nhà cung cấp";
      toast.error(msg);
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <form onSubmit={handleSubmit}>
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              {preset && <ProviderBrandIcon brand={preset.id} size={22} />}
              <span>
                {isEditing
                  ? "Chỉnh sửa nhà cung cấp"
                  : preset
                    ? `Kết nối ${preset.name}`
                    : "Thêm nhà cung cấp AI"}
              </span>
            </DialogTitle>
            <DialogDescription>
              {isEditing
                ? "Cập nhật endpoint, thời gian chờ hoặc trạng thái."
                : preset
                  ? "Kết nối trực tiếp qua gateway nội bộ (chuẩn OpenAI Compatible)."
                  : "Khai báo máy chủ nội bộ hoặc endpoint AI tùy biến."}
            </DialogDescription>
          </DialogHeader>

          <div className="space-y-4 py-4">
            <Field>
              <FieldLabel htmlFor="conn-name">Tên nhà cung cấp *</FieldLabel>
              <Input
                id="conn-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="VD: Cloudflare Workers AI, vLLM Server QNU..."
                required
              />
            </Field>

            {isCloudflare && (
              <Field>
                <FieldLabel htmlFor="conn-cf-account">
                  Cloudflare Account ID *
                </FieldLabel>
                <Input
                  id="conn-cf-account"
                  value={cloudflareAccountId}
                  onChange={(e) =>
                    handleCloudflareAccountChange(e.target.value)
                  }
                  placeholder="VD: 8f3a2b1c9d0e4f5a6b7c8d9e0f1a2b3c"
                  className="font-mono"
                  required
                />
                <FieldDescription>
                  Lấy Account ID ở thanh bên phải trang Workers & Pages trên
                  Cloudflare Dashboard.
                </FieldDescription>
              </Field>
            )}

            {!preset && (
              <Field>
                <FieldLabel htmlFor="conn-protocol">
                  Giao thức / Engine AI *
                </FieldLabel>
                <Select
                  value={apiType}
                  onValueChange={(val) =>
                    handleProtocolChange(val as EngineProtocolId)
                  }
                >
                  <SelectTrigger
                    id="conn-protocol"
                    className="w-full justify-between text-left"
                  >
                    <SelectValue placeholder="Chọn giao thức">
                      {ENGINE_PROTOCOLS[apiType]?.label ?? "Chọn giao thức"}
                    </SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {Object.values(ENGINE_PROTOCOLS).map((proto) => (
                      <SelectItem key={proto.id} value={proto.id}>
                        <div className="flex flex-col">
                          <span className="font-medium">
                            {proto.label} · {proto.structuredOutput}
                          </span>
                          <span className="text-xs text-muted-foreground">
                            {proto.description}
                          </span>
                        </div>
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            )}

            <Field>
              <FieldLabel htmlFor="conn-url">Endpoint URL *</FieldLabel>
              <Input
                id="conn-url"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
                placeholder="https://api.openai.com/v1"
                className="font-mono text-xs"
                readOnly={Boolean(isCloudflare)}
                required
              />
              <FieldDescription>
                {isCloudflare
                  ? "Tự động tạo từ Cloudflare Account ID."
                  : "Đường dẫn gốc của API (không bao gồm /chat/completions hay /models)."}
              </FieldDescription>
            </Field>

            {!isEditing && (
              <Field>
                <FieldLabel htmlFor="conn-apikey">
                  API Key / Token
                  <span className="text-xs text-muted-foreground font-normal ml-1">
                    (Tùy chọn nhập ngay)
                  </span>
                </FieldLabel>
                <Input
                  id="conn-apikey"
                  type="password"
                  value={initialApiKey}
                  onChange={(e) => setInitialApiKey(e.target.value)}
                  placeholder={
                    preset?.keyPlaceholder ?? "sk-... (tối thiểu 8 ký tự)"
                  }
                  autoComplete="off"
                />
                <FieldDescription>
                  {preset?.keyHint ??
                    "Khóa API được mã hóa ở server. Có thể thêm sau."}
                </FieldDescription>
              </Field>
            )}

            <div className="grid grid-cols-2 gap-4">
              <Field>
                <FieldLabel htmlFor="conn-timeout">
                  Thời gian chờ (giây)
                </FieldLabel>
                <Input
                  id="conn-timeout"
                  type="number"
                  min={5}
                  max={300}
                  value={timeoutSeconds}
                  onChange={(e) =>
                    setTimeoutSeconds(Number(e.target.value) || 30)
                  }
                />
              </Field>

              {isEditing && (
                <Field className="flex flex-col justify-end">
                  <div className="flex items-center justify-between h-9 px-3 rounded-md border bg-muted/20">
                    <FieldLabel
                      htmlFor="conn-active"
                      className="text-xs cursor-pointer"
                    >
                      Trạng thái hoạt động
                    </FieldLabel>
                    <Switch
                      id="conn-active"
                      checked={isActive}
                      onCheckedChange={setIsActive}
                    />
                  </div>
                </Field>
              )}
            </div>
          </div>

          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              disabled={isSubmitting}
              onClick={() => onOpenChange(false)}
            >
              Hủy
            </Button>
            <Button type="submit" disabled={isSubmitting}>
              {isSubmitting
                ? "Đang lưu..."
                : isEditing
                  ? "Lưu thay đổi"
                  : "Tạo kết nối"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
