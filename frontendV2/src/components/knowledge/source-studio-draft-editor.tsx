import { Plus, Trash2, X } from "lucide-react";
import type { EditableDraft } from "@/components/knowledge/source-studio-helpers";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";

export function SourceStudioDraftEditor({
  editableDraft,
  onChangeDraft,
  editReason,
  onChangeEditReason,
  onClose,
}: {
  editableDraft: EditableDraft;
  onChangeDraft: (next: EditableDraft) => void;
  editReason: string;
  onChangeEditReason: (value: string) => void;
  onClose: () => void;
}) {
  return (
    <div className="space-y-4 bg-card border border-border/70 rounded-xl p-6 shadow-2xs">
      <div className="flex items-center justify-between border-b border-border/60 pb-3">
        <div>
          <h3 className="font-semibold text-sm text-foreground">
            Chỉnh sửa nội dung bản biên soạn
          </h3>
          <p className="text-xs text-muted-foreground">
            Hiệu đính câu chữ, bổ sung hoặc điều chỉnh đoạn văn trước khi duyệt.
          </p>
        </div>
        <Button
          variant="ghost"
          size="sm"
          onClick={onClose}
          className="size-7 p-0"
          aria-label="Đóng chỉnh sửa"
        >
          <X className="size-4" />
        </Button>
      </div>

      {/* Document Title Input */}
      <div className="space-y-1">
        <label
          htmlFor="doc-title"
          className="text-xs font-semibold text-foreground"
        >
          Tiêu đề tài liệu
        </label>
        <input
          id="doc-title"
          type="text"
          value={editableDraft.title}
          onChange={(e) =>
            onChangeDraft({
              ...editableDraft,
              title: e.target.value,
            })
          }
          className="w-full h-9 px-3 rounded-md border border-border/70 text-xs bg-background focus:ring-1 focus:ring-primary focus:outline-hidden"
        />
      </div>

      {/* Sections list */}
      <div className="space-y-4 pt-2">
        {editableDraft.sections.map((section) => (
          <div
            key={section.id}
            className="p-4 rounded-lg border border-border/60 bg-muted/20 space-y-3"
          >
            <div className="flex items-center justify-between gap-2">
              <input
                type="text"
                value={section.heading}
                onChange={(e) => {
                  onChangeDraft({
                    ...editableDraft,
                    sections: editableDraft.sections.map((s) =>
                      s.id === section.id
                        ? { ...s, heading: e.target.value }
                        : s,
                    ),
                  });
                }}
                placeholder="Tiêu đề mục..."
                className="font-semibold text-xs text-foreground bg-transparent border-b border-border/50 pb-1 focus:outline-hidden focus:border-primary flex-1"
              />
              {editableDraft.sections.length > 1 && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() => {
                    onChangeDraft({
                      ...editableDraft,
                      sections: editableDraft.sections.filter(
                        (s) => s.id !== section.id,
                      ),
                    });
                  }}
                  className="size-6 p-0 text-muted-foreground hover:text-destructive"
                  title="Xóa mục này"
                  aria-label="Xóa mục này"
                >
                  <Trash2 className="size-3" />
                </Button>
              )}
            </div>

            {/* Paragraphs in section */}
            <div className="space-y-2">
              {section.paragraphs.map((p) => (
                <div key={p.id} className="space-y-1">
                  <div className="flex items-start gap-2">
                    <Textarea
                      value={p.text}
                      onChange={(e) => {
                        onChangeDraft({
                          ...editableDraft,
                          sections: editableDraft.sections.map((s) =>
                            s.id === section.id
                              ? {
                                  ...s,
                                  paragraphs: s.paragraphs.map((para) =>
                                    para.id === p.id
                                      ? {
                                          ...para,
                                          text: e.target.value,
                                        }
                                      : para,
                                  ),
                                }
                              : s,
                          ),
                        });
                      }}
                      rows={3}
                      className="text-xs leading-relaxed bg-background"
                      placeholder="Nội dung đoạn văn..."
                    />
                    {section.paragraphs.length > 1 && (
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => {
                          onChangeDraft({
                            ...editableDraft,
                            sections: editableDraft.sections.map((s) =>
                              s.id === section.id
                                ? {
                                    ...s,
                                    paragraphs: s.paragraphs.filter(
                                      (para) => para.id !== p.id,
                                    ),
                                  }
                                : s,
                            ),
                          });
                        }}
                        className="size-6 p-0 text-muted-foreground hover:text-destructive shrink-0 mt-1"
                        title="Xóa đoạn này"
                        aria-label="Xóa đoạn này"
                      >
                        <Trash2 className="size-3" />
                      </Button>
                    )}
                  </div>
                </div>
              ))}

              <Button
                variant="ghost"
                size="sm"
                onClick={() => {
                  const newPId = `p_${Date.now()}_${Math.random().toString(36).substring(2, 7)}`;
                  onChangeDraft({
                    ...editableDraft,
                    sections: editableDraft.sections.map((s) =>
                      s.id === section.id
                        ? {
                            ...s,
                            paragraphs: [
                              ...s.paragraphs,
                              {
                                id: newPId,
                                text: "",
                                citations: [],
                              },
                            ],
                          }
                        : s,
                    ),
                  });
                }}
                className="h-6 text-xs gap-1 text-primary hover:bg-primary/10"
              >
                <Plus className="size-3" />
                <span>Thêm đoạn văn</span>
              </Button>
            </div>
          </div>
        ))}

        <Button
          variant="outline"
          size="sm"
          onClick={() => {
            const newSecId = `sec_${Date.now()}_${Math.random().toString(36).substring(2, 7)}`;
            const newPId = `p_${Date.now()}_${Math.random().toString(36).substring(2, 7)}`;
            onChangeDraft({
              ...editableDraft,
              sections: [
                ...editableDraft.sections,
                {
                  id: newSecId,
                  heading: `Mục mới ${editableDraft.sections.length + 1}`,
                  paragraphs: [
                    {
                      id: newPId,
                      text: "",
                      citations: [],
                    },
                  ],
                },
              ],
            });
          }}
          className="h-7 text-xs gap-1.5"
        >
          <Plus className="size-3.5" />
          <span>Thêm mục mới</span>
        </Button>
      </div>

      {/* Edit Reason */}
      <div className="space-y-1 pt-2 border-t border-border/60">
        <label
          htmlFor="doc-edit-reason"
          className="text-xs font-medium text-muted-foreground"
        >
          Lý do chỉnh sửa
        </label>
        <input
          id="doc-edit-reason"
          type="text"
          value={editReason}
          onChange={(e) => onChangeEditReason(e.target.value)}
          placeholder="VD: Cập nhật chỉ tiêu tuyển sinh, đính chính số liệu bảng học phí..."
          className="w-full h-8 px-2.5 rounded-md border border-border/70 text-xs bg-background"
        />
      </div>
    </div>
  );
}
