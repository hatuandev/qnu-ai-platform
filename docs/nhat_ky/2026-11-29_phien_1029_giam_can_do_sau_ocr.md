# Phiên 1029 — Giảm mục cần đối chiếu sau OCR

Đối chiếu ảnh nguồn và kết quả soát đã lưu của Quyết định 2402. Hai đề xuất trong ảnh phản ánh hai vấn đề khác nhau. Trang 5 xác nhận lỗi dấu OCR. Trang 9 xác nhận đề xuất đổi danh hiệu ở dòng khen thưởng sẽ làm sai nội dung tài liệu.

- Sửa `anchors.py` và `context.py` để phục hồi cặp trích dẫn khi AI lặp hoặc đảo trường trước và sau. Chỉ dùng đúng nội dung và vị trí đã ghim, từ chối trường hợp mơ hồ hoặc vượt giới hạn độ dài. Các quy tắc bảo vệ số liệu, mã, thuật ngữ và tên riêng vẫn được áp dụng.
- Prompt v8 yêu cầu chép câu trước sửa trực tiếp từ đoạn nguồn, chỉ đổi đúng vị trí trong câu sau sửa và giữ danh hiệu, bậc, xếp loại theo từng dòng.

## Kiểm chứng

- PASS — Đọc lại 65 mục đang được lưu ở nhóm đối chiếu lượt hai. Trên cùng dữ liệu và quy tắc còn lại, chỉ riêng phục hồi cặp trích dẫn đưa 19 đề xuất sang Chờ duyệt. Sáu đề xuất được xác nhận vị trí nhưng vẫn cần ảnh gốc. Lượt đầu có 25 đề xuất chuyển sang Chờ duyệt. Đây là số mục lưu trên từng lượt trước khi giao diện lọc và hợp nhất, chưa phải số sau khi gọi lại model hoặc tỷ lệ sửa đúng.
- PASS — 78 unit test, 8 ca integration trọng tâm trong DB cô lập, `ruff check` phạm vi và `git diff --check`. Ca API xác nhận đề xuất sửa được cặp trích dẫn trong phản hồi mà không ghi bản văn bản mới.
- FAIL — Suite đầy đủ với `--maxfail=5` dừng ở 5 lỗi chuẩn bị đăng nhập dev của `test_full_lifecycle_pipeline.py` giai đoạn 1–5, như lần kiểm tra trước.
- NOT RUN — Qwen thật, chạy lại tài liệu hoặc khởi động lại backend/worker. Lượt đã lưu dùng prompt v5 và vẫn có 5 đoạn ngoài phạm vi đã soát. Phiên này không ghi lại kết quả trong kho.
