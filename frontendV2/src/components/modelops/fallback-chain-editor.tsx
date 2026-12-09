import {
  ArrowDown,
  ArrowUp,
  MoreHorizontal,
  Plus,
  Star,
  Trash2,
} from "lucide-react";
import type { ModelProvider } from "@/api/modelops/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { formatModelLabel } from "@/lib/default-models";

const MAX_COMBO_MODELS = 4; // 1 primary + up to 3 fallbacks

export function ModelComboList({
  chain,
  availableModels,
  providersMap,
  disabled,
  onChange,
}: {
  chain: string[];
  availableModels: ModelProvider[];
  providersMap: Map<string, ModelProvider>;
  disabled?: boolean;
  onChange: (nextChain: string[]) => void;
}) {
  const availableSet = new Set(availableModels.map((m) => m.id));
  const addableModels = availableModels.filter((m) => !chain.includes(m.id));

  const promote = (index: number) => {
    if (index === 0) return;
    const next = [...chain];
    const [item] = next.splice(index, 1);
    next.unshift(item);
    onChange(next);
  };

  const move = (index: number, delta: number) => {
    const target = index + delta;
    if (target < 0 || target >= chain.length) return;
    const next = [...chain];
    const [item] = next.splice(index, 1);
    next.splice(target, 0, item);
    onChange(next);
  };

  const remove = (index: number) => {
    onChange(chain.filter((_, i) => i !== index));
  };

  const append = (id: string) => {
    if (!id || chain.includes(id) || chain.length >= MAX_COMBO_MODELS) return;
    onChange([...chain, id]);
  };

  return (
    <div className="space-y-2 w-full">
      {chain.length > 0 && (
        <div className="divide-y divide-border/60 border-y border-border/60">
          {chain.map((id, index) => {
            const item = providersMap.get(id);
            const unavailable = !availableSet.has(id);
            const label = item
              ? formatModelLabel(item)
              : "Model không khả dụng";
            return (
              <div
                key={id}
                className="flex items-center justify-between gap-2 py-2 text-xs"
              >
                <div className="flex items-center gap-2 min-w-0">
                  <span className="w-4 shrink-0 text-center font-mono text-muted-foreground">
                    {index + 1}
                  </span>
                  <span className="truncate font-medium text-foreground">
                    {label}
                  </span>
                  {index === 0 ? (
                    <Badge
                      variant="secondary"
                      className="text-xs h-5 px-1.5 font-normal bg-primary/10 text-primary border-primary/20 shrink-0"
                    >
                      Chính
                    </Badge>
                  ) : (
                    <Badge
                      variant="outline"
                      className="text-xs h-5 px-1.5 font-normal shrink-0"
                    >
                      Dự phòng {index}
                    </Badge>
                  )}
                  {unavailable && (
                    <Badge
                      variant="destructive"
                      className="text-xs h-5 px-1.5 font-normal shrink-0"
                    >
                      Không khả dụng
                    </Badge>
                  )}
                </div>

                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      className="size-7 shrink-0"
                      disabled={disabled}
                      aria-label={`Thao tác cho ${label}`}
                    >
                      <MoreHorizontal className="size-4" />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem
                      disabled={index === 0 || disabled}
                      onSelect={() => promote(index)}
                    >
                      <Star className="size-3.5 mr-2" />
                      Đặt làm chính
                    </DropdownMenuItem>
                    <DropdownMenuItem
                      disabled={index === 0 || disabled}
                      onSelect={() => move(index, -1)}
                    >
                      <ArrowUp className="size-3.5 mr-2" />
                      Chuyển lên
                    </DropdownMenuItem>
                    <DropdownMenuItem
                      disabled={index === chain.length - 1 || disabled}
                      onSelect={() => move(index, 1)}
                    >
                      <ArrowDown className="size-3.5 mr-2" />
                      Chuyển xuống
                    </DropdownMenuItem>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem
                      className="text-destructive focus:text-destructive"
                      disabled={disabled}
                      onSelect={() => remove(index)}
                    >
                      <Trash2 className="size-3.5 mr-2" />
                      Gỡ bỏ
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              </div>
            );
          })}
        </div>
      )}

      {chain.length < MAX_COMBO_MODELS && (
        <Select
          value=""
          onValueChange={append}
          disabled={disabled || addableModels.length === 0}
        >
          <SelectTrigger className="h-8 w-full border-dashed bg-transparent hover:bg-muted/40 text-xs justify-center gap-1.5 text-muted-foreground">
            <Plus className="size-3.5 shrink-0" />
            <SelectValue
              placeholder={
                addableModels.length === 0
                  ? "Không còn model khả dụng"
                  : chain.length === 0
                    ? "Thêm model"
                    : `Thêm model dự phòng (${chain.length - 1}/${MAX_COMBO_MODELS - 1})`
              }
            />
          </SelectTrigger>
          <SelectContent className="text-xs max-h-72">
            {addableModels.map((m) => (
              <SelectItem key={m.id} value={m.id}>
                {formatModelLabel(m)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
    </div>
  );
}
