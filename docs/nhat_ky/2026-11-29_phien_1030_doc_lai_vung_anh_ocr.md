# Phiên 1030 — Đối chiếu vùng ảnh gốc khi soát chính tả

## Đo trên Quyết định 2402

Đối chiếu thủ công 30 vùng với ảnh gốc. Mẫu gồm 20 vùng từng bị giữ ở lượt v5 và
10 vùng đối chứng. Xác định 17 vùng có lỗi OCR và 13 vùng đúng ở vị trí đang chấm.
Đây là mẫu tập trung vào các ca khó, nên tỷ lệ đo được chỉ mô tả mẫu này.

- Qwen v8 chạy hai lượt, mỗi lượt có ba nhóm 10 vùng. Tổng thời gian 101,3 giây,
  29.410 token theo provider. Chấm đề xuất của hai lượt theo vùng, trước khi gộp
  trạng thái của tác vụ nền. Có 4/17 vùng lỗi nhận phương án đúng trong nhóm có
  thể duyệt và 4/17 nhận phương án đúng trong nhóm giữ lại, với một vùng trùng
  hai nhóm. Một trong 13 vùng đúng nhận đề xuất duyệt nhầm.
- MinerU đọc lại 12 vùng từ các tọa độ đã ghim, tạo 0 phương án đủ căn cứ. Hai
  vùng ở trang 5 và 9 vẫn lặp lỗi OCR cũ khi thử ảnh tăng tương phản, làm nét,
  ngưỡng đen trắng và kéo giãn chiều cao.
- Với hai phương án được đối chiếu trực tiếp từ ảnh ở trang 5 và 9 làm đầu vào,
  Qwen chọn đúng 2/2, dùng 268 token trong khoảng 1,3 giây. Kết quả chứng minh
  bước chọn trên đầu vào đã có căn cứ. Môi trường hiện chỉ có một OCR đang hoạt
  động, nên chưa đo được chuỗi tự động với OCR thứ hai.

## Thay đổi

- `visual.py` đọc khung nghi ngờ từ bản nguồn hoặc bản PDF render có checksum.
  Giới hạn tối đa sáu vùng và thêm tối đa 90 giây cho lượt cuối, có tính thời
  gian còn lại của tác vụ. OCR thứ hai chỉ nhận PNG của vùng đã chọn.
- OCR thứ hai dùng adapter Nemotron, quyền và ngân sách ảnh trong ModelOps, có
  biên nhận sử dụng riêng từng vùng. Biến `OCR_SPELLING_VISUAL_PROVIDER_ID` để
  trống theo mặc định. Lượt nền chỉ chạy bước này khi đã chỉ định model khác
  nguồn OCR đầu tiên. API soát một nhóm vẫn theo luồng cũ.
- Căn cứ xác minh gồm ngữ cảnh trùng khớp, chữ cái cơ sở giữ nguyên và quy tắc
  bảo vệ tên, số, mã và thuật ngữ. Mô hình ngôn ngữ chỉ chọn trong các phương án
  đã dựng. Mục đủ căn cứ vào **Chờ duyệt**, người dùng vẫn quyết định có lưu hay
  không. Các thử nghiệm giữ nguyên tài liệu và lượt soát đang dùng trong kho.

## Kiểm tra

- PASS `ruff check` trên cấu hình, worker, soát tự động, đọc ảnh và test mới.
- PASS `ruff format --check` trên module soát, worker và test. `config.py` có
  một dòng định dạng tồn tại từ trước ở `model_config`, được giữ nguyên.
- PASS 108 unit thuộc soát chính tả và MinerU, gồm tọa độ trang xoay, ngữ cảnh
  không khớp, tên hoặc số được bảo vệ, lựa chọn sai phạm vi và lỗi provider.
- FAIL bộ integration `test_ocr_text_review_651.py` và `test_spelling_defaults.py`
  trên DB cô lập khi bước đọc bổ sung tắt mặc định. Kết quả 48 đạt và 5 lỗi.
  Các ca lỗi gồm `test_whole_document_spelling_waits_and_reuses_automatic_coverage`
  (hết thời gian chờ), `test_automatic_retry_reuses_only_compatible_progress[False-True]`
  (thiếu mã provider trong đề xuất được khôi phục),
  `test_rerun_queues_unique_spelling_job_for_version` và
  `test_rerun_retries_failed_check_with_retry_job` (tham số tác vụ lệch kỳ vọng),
  `test_ignored_suggestions_persist_per_check_without_touching_text` (trường
  trạng thái nhiều lượt lệch kỳ vọng). DB cô lập đã được dọn.
- FAIL full suite cô lập. Dừng sau năm lỗi chuẩn bị xác thực môi trường dev
  tại `TestFullLifecyclePipeline.test_stage_1_workspace` đến
  `test_stage_5_feedback_benchmark`. Cơ sở dữ liệu thử đã được dọn.
- NOT RUN xác minh trực tiếp provider OCR thứ hai và thao tác trên FE V2. Môi
  trường dev chưa có provider thứ hai tương thích và worker chưa được nạp lại.
