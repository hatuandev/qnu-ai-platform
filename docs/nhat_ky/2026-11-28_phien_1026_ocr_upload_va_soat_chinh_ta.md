# Phiên 1026 — Ổn định OCR và soát chính tả khi tải nhiều tệp

Đợt 39 tệp trong kho quy chế có 38 bản nháp sẵn sàng và một PDF 52 trang thất bại ở bước tổng hợp. Trang 21 và 23 có ảnh nhúng và MinerU chỉ trả khối hình. Năm tài liệu có lỗi `ocr_spelling_invalid` trong các lượt soát chính tả.

## Xử lý

- `ocr/mineru_execution.py` và `ocr/image_ocr.py` nhận dạng lại ảnh nhúng của riêng trang scan mà lượt đầu chỉ trả khối hình. Các tác vụ dùng lại ảnh gốc có kiểm tra hash, checkpoint OCR ảnh và ánh xạ vị trí trên trang. `ocr/artifacts/validate.py` cho phép bản nháp có cảnh báo khi trang vẫn chỉ có hình và mọi ảnh nhúng của trang đều có ghi nhận chưa đọc được. Quy trình hiện có yêu cầu xác nhận cảnh báo trước khi xuất bản.
- `ocr/review/schemas.py`, `context.py` và `detection.py` kiểm tra cấu trúc toàn phản hồi rồi kiểm tra từng gợi ý. Gợi ý sai bị loại theo mã dẫn chứng. Phần đã kiểm tra và các gợi ý đúng được giữ. Nếu gợi ý sai không xác định được đoạn nguồn, nhóm đó chưa được tính vào tiến độ soát. JSON sai cấu trúc toàn phản hồi hoặc lỗi gọi model vẫn báo lỗi.

## Kiểm chứng

- PASS — Từ `backendV1`, `uv run --no-sync pytest` trên các tệp `test_ocr_spelling_anchors_797`, `test_ocr_spelling_batches`, `test_ocr_spelling_multi_pass`, `test_ocr_context_review_801`, `test_ocr_validate`, `test_ocr_image_warnings_870` và `test_mineru_823` đạt 85 test. Hai test cũ về thiếu ngữ cảnh đã cập nhật kỳ vọng để xác nhận gợi ý bị loại đúng đoạn và không sinh chỉnh sửa.
- PASS — `uv run --no-sync python scripts/run_isolated_tests.py` chạy 7 ca trọng tâm qua API và 3 ca tổng hợp qua worker. Kiểm tra OCR ảnh có/không khôi phục được chữ, giữ gợi ý đúng và báo số đoạn soát còn thiếu. PostgreSQL kiểm thử được dọn sau khi chạy. MinerU và model chat được mô phỏng.
- PASS — Đọc và kiểm tra hash artifact thật của PDF 52 trang. Trang 21 và 23 khớp điều kiện nhận dạng lại. Tạo được đầu vào OCR từ ảnh gốc của cả hai trang trong bộ nhớ, gồm ảnh toàn vùng và các vùng con.
- PASS — `ruff check` trong phạm vi, Biome trên API client OCR, `npm run build` của FE V2 và `git diff --check`. `ruff format --check` còn 5 tệp có khác biệt định dạng đã tái hiện trên bản trước sửa.
- FAIL — Lượt tích hợp mở rộng trên hai tệp test có 54 PASS và 5 FAIL trước khi thêm hai ca tham số mới. Cùng 5 test đã lỗi khi đối chứng với phần rà soát trước sửa trên checkout riêng: `test_whole_document_spelling_waits_and_reuses_automatic_coverage`, `test_automatic_retry_reuses_only_compatible_progress[False-True]`, `test_rerun_queues_unique_spelling_job_for_version`, `test_rerun_retries_failed_check_with_retry_job`, `test_ignored_suggestions_persist_per_check_without_touching_text`. Bộ kiểm thử đầy đủ được dừng sớm sau khi báo lỗi. Harness đã dọn PostgreSQL kiểm thử.
- NOT RUN — Nhận dạng trực tiếp lại PDF qua MinerU thật, gọi lại model soát chính tả trên lô cũ và tải lại cả 39 tệp. Chưa nạp lại mã cho API và worker dev.
