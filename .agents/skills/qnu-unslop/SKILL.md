---
name: qnu-unslop
description: >-
  Use when polishing technical docs, reports, UI copy, PR summaries, or reviewing a diff to strip AI-generated filler prose, dead code, redundant abstractions, and noisy comments while keeping QNU Vietnamese/English clear and concise.
---

# Dọn Rác AI & Làm Sắc Văn Bản / Diff (Unslop — QNU AI Platform)

> **Nguồn chuyển thể**: Chuyển thể từ `unslop` và `principle-subtract-before-you-add` trong [`cursor/plugins/pstack`](https://github.com/cursor/plugins/tree/main/pstack) (MIT) kết hợp Quy tắc #11 (*clean & concise*) của `AGENTS.md`.

Dùng skill này để **cắt bỏ dấu vết "AI slop"** ở cả **văn bản kỹ thuật / nhãn UI / báo cáo** lẫn **diff code** trước khi bàn giao.

---

## 1. Dọn Văn Bản, Báo Cáo, Tài Liệu & Nhãn Giao Diện

1. **Cắt câu mở/kết sáo rỗng**: Bỏ các cụm trang trí không mang thêm dữ kiện (kiểu *"nâng tầm trải nghiệm"*, *"đảm bảo tính liền mạch"*, *"là bước tiến quan trọng"*, *"không chỉ X mà còn Y"*). Nói thẳng vào kết luận và con số.
2. **Không dùng trích dẫn mơ hồ**: Tránh *"theo thực tế cho thấy"*, *"nhiều chuyên gia"*, *"nhìn chung"* — nếu có bằng chứng thì nêu đúng `file:line`, lệnh đã chạy hoặc số đo; không có thì bỏ.
3. **Một thuật ngữ cho một khái niệm**: Đừng đổi qua lại nhiều từ đồng nghĩa cho cùng một đối tượng (ví dụ đã gọi *kho tri thức* thì giữ thống nhất, không lúc *kho*, lúc *bộ sưu tập*, lúc *tập tài liệu*).
4. **Không ép ý thành bộ ba gượng gạo**: Chỉ liệt kê đúng số ý thật sự tồn tại.
5. **Giữ nhãn UI ngắn gọn, dễ đọc**: Không lặp thông tin đã hiển thị ngay cạnh (như lặp `model_id` khi tên hiển thị đã trùng); không nhét thuật ngữ kỹ thuật nội bộ vào thông báo cho cán bộ/sinh viên.
6. **Chính xác tiếng Việt UTF-8 NFC**: Đọc lại sau khi ghi; không trộn từ tiếng Anh vô nghĩa khi đã có từ tiếng Việt tự nhiên, rõ nghĩa.

---

## 2. Dọn "Code Slop" Trong Diff Hiện Tại

Chỉ dọn trong phạm vi thay đổi của task hiện tại (không tự tiện refactor file ngoài phạm vi):

1. **Trừ trước khi cộng**: Trước khi thêm helper, cờ cấu hình hay lớp trừu tượng mới, kiểm tra xem sửa thẳng chỗ gọi hoặc xóa nhánh chết có gọn hơn không.
2. **Xóa comment tường thuật hiển nhiên**: Không giữ comment lặp lại đúng câu lệnh (ví dụ `# increment counter`, `// set loading true`). Chỉ giữ comment giải thích **vì sao** (bất biến, ràng buộc khóa DB, lý do tránh bug).
3. **Xóa bọc thử/sai thừa và nhánh chết**: Bỏ `try/except` nuốt lỗi, `if` kiểm tra điều kiện luôn đúng/sai, tham số truyền qua 3 tầng không ai dùng, import thừa, `console.log`/`print` debug.
4. **Kiểm tra lặp logic**: Nếu vừa viết lặp cùng một đoạn kiểm tra ở 2 nơi trở lên trong phạm vi task, gom về 1 helper nhỏ đặt đúng domain.
5. **Không bịa giả định an toàn**: Xóa bỏ chú thích tự khen (*"100% safe"*, *"production-ready"*) và thay bằng kiểm chứng thực tế.
