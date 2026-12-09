# Phiên 1027 — Trạng thái soát chính tả và duyệt hàng loạt

Người dùng muốn xem kết quả soát chính tả ngay trong kho QCQD và chọn nhiều tài liệu để duyệt.

- Backend V1 trả tóm tắt theo phiên bản nguồn hiện hành cho cả trang nguồn. Trạng thái xét kết quả từng lượt soát, các đoạn đã kiểm tra và gợi ý còn chờ. Luồng đọc dùng truy vấn theo nhóm và quyền duyệt được lấy từ vai trò của người gọi.
- FE V2 hiển thị trạng thái bóc tách và soát chính tả riêng, mở từ trạng thái sang màn rà soát và cho chọn lượt. Checkbox chọn các dòng hiển thị. Phạm vi qua nhiều trang được chọn rõ bằng **Chọn cả kho** hoặc **Chọn cả thư mục**.
- Bộ lọc **Sẵn sàng duyệt** dùng trạng thái từ backend. Hộp duyệt hiển thị kết quả từng tệp, kiểm tra lại bản nháp và quyền, rồi dùng preview và commit hiện hành cho đúng phiên bản. Các bản còn cảnh báo hoặc gợi ý chưa xử lý cần xem riêng. Bản thiếu báo cáo rà soát biên soạn chỉ được duyệt nếu người dùng xác nhận riêng. Thao tác này dừng ở trạng thái đã duyệt.

## Kiểm chứng

- PASS — Ruff và `ruff format --check` trên 6 tệp backend liên quan. `uv run --no-sync pytest tests/unit/test_knowledge_review_overview.py -q` đạt 3 ca.
- PASS — Harness PostgreSQL cô lập chạy 3 ca về tải nguồn, kết quả soát một phần trên danh sách và duyệt tới trạng thái `approved` mà chưa phát hành.
- PASS — Biome trên 9 tệp FE V2, `npm run build` và `git diff --check`.
- PASS — Truy vấn chỉ đọc trên dữ liệu kho QCQD trả tóm tắt cho 39 tệp. Quyết định 2202 được phân loại chưa soát đủ dù lượt cuối hoàn tất.
- FAIL — Lượt suite rộng với `--maxfail=5` dừng ở 5 lỗi xác thực `invalid_token` của `test_full_lifecycle_pipeline.py` (stage 1–5). Ca phát hành chạy riêng trước đó đến được bước phát hành, nhưng bước đồng bộ chỉ mục trả `deferred` thay vì `building`.
- NOT RUN — Kiểm thử giao diện trực tiếp chưa hoàn tất vì công cụ trình duyệt không xác định được URL của cửa sổ Chrome. Backend dev chưa được khởi động lại để nạp mã mới. Phiên này không duyệt hoặc phát hành dữ liệu trong kho QCQD.
