# Phiên 1022 — Sửa ba lỗi còn lại sau kiểm thử quy trình

## Thay đổi

- `operations/system_backup.py` xác minh tệp PostgreSQL `.dump` độc lập và thành phần `.dump` trong gói tổng hợp. `pg_restore` kiểm tra bằng cách sinh SQL mà không kết nối DB. API báo tệp hỏng hoặc công cụ kiểm tra không khả dụng. `backendV1/Dockerfile` cài PostgreSQL client 16 từ kho PGDG theo major version của Compose.
- `publications/public_service.py` ưu tiên nhà cung cấp đã cấu hình cho trợ lý. Nếu trợ lý theo cấu hình toàn hệ thống, mặc định đến từ ModelOps. Tên model trùng nhau ưu tiên đúng nhà cung cấp mặc định. API đọc lại model khi lấy thông tin đã cache. Route chatbot FE V2 chỉ gửi `model_name` khi khách chuyển khỏi mặc định.
- `conversations/document_export.py` ghi tiêu đề, đầu cột và dữ liệu bản nháp XLSX dưới dạng văn bản. Chuỗi giống công thức hoặc lỗi Excel giữ nguyên nội dung.
- Cập nhật fixture chatbot công khai để kiểm tra đúng giới hạn tốc độ, quota và phần hoàn lượt. Kiểm thử origin từ chối đường dẫn, query và fragment.

## Kiểm chứng

- Tám ca hồi quy trọng tâm thất bại trước khi sửa. Sau sửa, `uv run --no-sync pytest` trên bốn tệp unit liên quan đạt 67 ca. `scripts/run_isolated_tests.py tests/integration/test_publication_channel.py` đạt 12 ca. Harness dọn PostgreSQL test tự tạo và giữ sentinel.
- Image backend build thành công. `pg_restore` 16.16 chạy bằng user không đặc quyền trong container không mạng. Với bản sao PostgreSQL từ dữ liệu mẫu, xác minh được cả tệp độc lập và gói tổng hợp nguyên vẹn. Cả hai định dạng đều từ chối bản bị cắt và bản chỉ có chữ ký `PGDMP`. Không thực hiện khôi phục ghi vào DB.
- `ruff check` cho các tệp Python thay đổi, `docker compose config --quiet` và `npm run build` đạt. `vite build` có cảnh báo kích thước bundle. Kiểm tra định dạng toàn tệp còn báo các đoạn cũ. Biome báo các nhóm lỗi đã có ở `HEAD`.
- Chrome headless với API thử nghiệm xác nhận ba lượt gửi qua FE V2. Giữ mặc định thì không ghi `model_name` vào request. Chọn model khác thì gửi tên đã chọn. Quay về mặc định thì lại bỏ trường này.
- Toàn bộ unit bằng `scripts/run_isolated_tests.py tests/unit -q --tb=line --show-capture=no` đạt 1.659 ca, lỗi 19 ca. Cả 19 ID lỗi tái hiện trên bản mã sạch `9c6f4e07`, gồm nhóm answer cache, ngân sách phần rà soát, prompt RAG, recall và mở rộng nhóm bảng. Ca kiểm tra đơn vị chat không gắn kho đã được cô lập khỏi Redis sau lượt đầu phát hiện xung đột vòng lặp async.
- Full suite đã bắt đầu trên DB cô lập, báo lỗi ở các nhóm tích hợp trước khi hoàn tất. Dừng tiến trình pytest sau khoảng 6 phút 43 giây. Harness xác nhận đã dọn DB thử và giữ sentinel. Không có kết quả toàn suite.

Windows chạy backend trực tiếp cần `pg_restore` tương thích trong `PATH` khi kiểm tra hoặc khôi phục tệp `.dump`. Không khởi động lại ứng dụng đang chạy và không triển khai image kiểm thử.
