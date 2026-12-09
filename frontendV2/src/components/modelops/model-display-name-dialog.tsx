import { Loader2, Save } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { useUpdateModelDisplayNameMutation } from "@/api/modelops/queries";
import type { ModelProvider } from "@/api/modelops/types";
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

export function ModelDisplayNameDialog({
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
    <DisplayNameForm
      key={model.id}
      connectionId={connectionId}
      model={model}
      open={open}
      onOpenChange={onOpenChange}
    />
  );
}

function DisplayNameForm({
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
  const mutation = useUpdateModelDisplayNameMutation(connectionId);
  const [displayName, setDisplayName] = useState(model.display_name ?? "");

  useEffect(() => {
    setDisplayName(model.display_name ?? "");
  }, [model]);

  const handleSave = async (event: React.FormEvent) => {
    event.preventDefault();
    const cleaned = displayName.trim() || null;
    try {
      await mutation.mutateAsync({
        providerId: model.id,
        displayName: cleaned,
      });
      toast.success(
        cleaned
          ? `Đã đặt tên hiển thị "${cleaned}"`
          : `Đã khôi phục tên hiển thị mặc định cho "${model.model_name}"`,
      );
      onOpenChange(false);
    } catch (err: unknown) {
      const msg =
        err instanceof Error ? err.message : "Cập nhật tên hiển thị thất bại";
      toast.error(msg);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Đổi tên hiển thị</DialogTitle>
          <DialogDescription>
            Mã định danh API:{" "}
            <span className="font-mono text-foreground">
              {model.model_name}
            </span>
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSave} className="space-y-4">
          <Field>
            <FieldLabel htmlFor="edit-model-display-name">
              Tên hiển thị
            </FieldLabel>
            <Input
              id="edit-model-display-name"
              value={displayName}
              onChange={(event) => setDisplayName(event.target.value)}
              maxLength={120}
              placeholder="VD: QNU Smart, Gemini Flash..."
              autoFocus
            />
            <FieldDescription>
              Hiển thị trong bộ chọn mô hình của người dùng. Bỏ trống để dùng
              lại mã định danh gốc.
            </FieldDescription>
          </Field>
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
              disabled={mutation.isPending}
            >
              {mutation.isPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Save className="size-3.5" />
              )}
              <span>Lưu</span>
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
