---
name: qnu-benchmark-verify
description: >-
  Use before measuring, claiming, or acting on any performance speedup, latency, throughput, indexing speed, or RAG/OCR benchmark number in QNU AI Platform. Ensures fair tuning, error counting, limiter identification, and reproducible runs.
---

# Kiểm Chứng Số Đo Hiệu Năng & Benchmark (QNU AI Platform)

> **Nguồn chuyển thể**: Chuyển thể từ `benchmark-checklist` và `principle-explain-the-number` trong [`cursor/plugins/pstack`](https://github.com/cursor/plugins/tree/main/pstack) (MIT) cho hệ thống QNU AI Platform (FastAPI, PostgreSQL, Qdrant, S3/MinIO, RAG & OCR).

Không bao giờ tin hay báo cáo một con số (*"nhanh hơn X lần"*, *"giảm còn Y ms"*, *"độ chính xác Z%"*) khi chưa giải thích được **yếu tố giới hạn (limiter)** và loại trừ khả năng con số đó đang đo nhầm thứ khác.

---

## 1. Bốn Quy Tắc Trước Khi Đo & Trước Khi Báo Cáo

1. **Chốt quyết định trước khi chạy**: Nêu rõ mức chênh lệch đủ để đổi quyết định và mức nhiễu nền (noise floor). Nếu độ dao động giữa các lần chạy lớn hơn chênh lệch đo được → kết luận **chưa đủ cơ sở (inconclusive)**.
2. **Hỏi *"Vì sao không nhanh gấp đôi?"***: Chỉ rõ tài nguyên hoặc đoạn code đang chặn tốc độ (S3 I/O, khóa DB `FOR SHARE`/`FOR UPDATE`, JSON parse CPU, GPU embedding/LLM, network RTT, DB pool) bằng log/timing/profile thực chạy — đoán bằng mắt khi đọc code **không** phải limiter.
3. **Loại trừ các trường hợp đo nhầm**: Kiểm tra xem số nhanh bất thường có phải do:
   - Request trả lỗi nhanh (`401`/`400`/`409`/`429`) hoặc bị bỏ qua (`skipped`/`no_op`).
   - Dính cache ấm (warm cache) ở một bên còn bên kia là cache lạnh (cold cache).
   - Code lazy/async chưa thực sự `await` hoặc chỉ đo 1 phần quá nhỏ của luồng người dùng chờ.
4. **Luôn đi kèm bối cảnh đầy đủ**: Mọi con số báo cáo phải nêu rõ **đơn vị, số lần chạy, khoảng dao động (min–max / median), quy mô dữ liệu thật (số file/đoạn) và limiter**.

---

## 2. Danh Sách Kiểm Tra 7 Câu Hỏi (Benchmark Checklist)

Áp dụng cho mọi lần đo tối ưu tốc độ (lập chỉ mục, truy xuất RAG, `/summary`, OCR, soát chính tả):

1. **Limiter là gì?** Đo bằng timer/log trên đúng đường chạy thật (ví dụ thời gian `embedding_completed` vs khoảng trống giữa 2 batch, thời gian SQL vs S3 `read_artifact`).
2. **Hai bên có được cấu hình công bằng không?** So sánh trên cùng phiên bản dữ liệu, cùng cấu hình DB/pool/cache/reasoning policy (`reasoning_policy_v1`). Không lấy bản đã warm cache so với bản cold cache trừ khi ghi tách bạch `cold` và `warm`.
3. **Số đo có vượt giới hạn vật lý/toán học không?** Nếu phần sửa chỉ chiếm 10% tổng thời gian thì toàn luồng chỉ nhanh hơn tối đa ~11% — nếu thấy nhanh gấp 5 lần là dấu hiệu đang đo nhầm hoặc bỏ sót việc.
4. **Có lỗi ẩn không?** Luôn đếm số request lỗi, timeout, retry, `skipped` và xác minh đầu ra đúng nội dung (ví dụ `allowed=40, skipped=0`, `status=ready`).
5. **Có lặp lại ổn định không?** Khi so sánh hai phương án gần nhau, chạy lặp nhiều lượt xen kẽ (`A, B, A, B,...`), báo trung vị (median) và khoảng dao động.
6. **Có ý nghĩa đầu cuối (end-to-end) không?** Đặt kết quả vi mô cạnh thời gian người dùng thực sự chờ (TTFT chat RAG, thời gian mở trang tài liệu, tổng thời gian lập chỉ mục cả kho).
7. **Công việc có thực sự diễn ra trong vùng bấm giờ không?** Xác nhận request đã đi qua server/DB/Qdrant/S3 thật và đọc hết phản hồi.

---

## 3. Mẫu Báo Cáo Chuẩn

- **Kết luận đầu tiên**: Nhanh hơn / chậm hơn / không khác biệt rõ / chưa đủ cơ sở.
- **Số liệu đầy đủ**: Ví dụ *"Mở trạng thái Trợ lý AI trên kho `DemoNew` (40 tài liệu xuất bản): `~8,200 ms → 52.6 ms` (đo trực tiếp, `40/40 served`, `status=ready`; trước đây bị chặn bởi tải S3 tuần tự + tràn LRU 32 mục, nay chỉ còn 3 câu SQL DB)."*
- **Liên kết đánh giá RAG**: Với benchmark chất lượng truy xuất/trích dẫn RAG (Recall, Precision, năm/nguồn), dùng kết hợp [qnu-rag-evaluation](../qnu-rag-evaluation/SKILL.md).
