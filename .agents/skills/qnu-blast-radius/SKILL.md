---
name: qnu-blast-radius
description: >-
  Use before shipping or reviewing a risky change in QNU AI Platform to trace what it could break beyond the diff (DB/S3 contracts, worker queues, API schemas, frontend callers) and prove the core safety fact by running real code.
---

# Đánh Giá Vùng Ảnh Hưởng (Blast Radius — QNU AI Platform)

> **Nguồn chuyển thể**: Chuyển thể từ `blast-radius` trong [`cursor/plugins/pstack`](https://github.com/cursor/plugins/tree/main/pstack) (MIT) cho kiến trúc `backendV1/` + `frontendV2/` của QNU AI Platform.

Mục tiêu không phải liệt kê lại danh sách caller mà `grep` tìm được trong 1 giây, mà là **tìm những điểm gãy ẩn ngoài diff** (JSON wire format, cột DB, khóa `idempotency_key` / ARQ `job_id`, cache LRU, trạng thái `TextVersion` / `IndexRun` / `PublicationDecision`, lifecycle & UI polling) và **chứng minh sự kiện cốt lõi giúp thay đổi an toàn bằng cách chạy code thật**.

---

## 1. Thang Mức Độ Tin Cậy Của Bằng Chứng

Với mỗi giả định an toàn quan trọng, đẩy bằng chứng xuống càng sâu càng tốt và nói rõ đã dừng ở mức nào:

1. **Chỉ nói bằng lời**: Không có giá trị chứng minh.
2. **Chỉ đúng dòng code**: Dẫn chính xác `file:line` trong repo hoặc thư viện đã ghim.
3. **Chứng minh đường lỗi không thể xảy ra**: Lần từng bước điều kiện rẽ nhánh và xác nhận nhánh hỏng không với tới.
4. **Chạy code thật**: Viết test hoặc script ngắn gọi đúng hàm/module thật (không giả lập phần cốt lõi đang kiểm) để nó fail rõ nếu giả định sai.
5. **Tái hiện trực tiếp trên runtime đang chạy**: Kiểm chứng qua API/worker/UI thực tế (`scripts/run_v1.py dev`).

---

## 2. Quy Trình Thực Hiện

1. **Đọc kỹ diff thực tế**: Mọi ký hiệu thêm/sửa/xóa và hành vi ngầm thay đổi (ví dụ default argument, thứ tự sắp xếp, giá trị `None` vs `""`, thời điểm `commit`/`rollback`).
2. **Tìm 1–2 sự kiện cốt lõi làm thay đổi an toàn**: Thay vì viết danh sách dài các rủi ro mơ hồ, xác định đúng sự kiện quyết định (ví dụ *"fast-path DB chỉ bỏ qua S3 khi cả 5 trường định danh và `serving_revision_no` khớp 100%; mọi sai khác đều rơi về `read_published()`"*).
3. **Đi sâu hơn chỗ `grep` dừng lại**:
   - **Backend V1**: Kiểm tra contract API/Pydantic, SQLAlchemy session/greenlet sau `rollback`, ARQ `job_id` trùng trong Redis (`keep_result`), khóa `FOR UPDATE`/`FOR SHARE`, cache in-process (`artifact_cache.py`), `workspace` access (`resolve_workspace_access`).
   - **Frontend V2**: Kiểm tra type API sinh ra/khai báo tay, `localStorage` draft cũ, query key TanStack Query, `refetchInterval`, chuyển trạng thái giữa `isLoading`/`isError`/`empty`, deep-link URL params.
4. **Đánh giá trung thực từng rủi ro**: Nêu rõ cách hỏng, `file:line`, khả năng xảy ra, mức độ nghiêm trọng. Tách riêng mục **Rủi ro đã xác nhận** và **Hạng mục đã kiểm tra & loại trừ**.
5. **Chạy kiểm chứng thật**: Chạy unit test / script xác minh đúng sự kiện cốt lõi và ghi lại output thực tế.

---

## 3. Cấu Trúc Kết Quả Trả Về

- **Thay đổi thực chất**: Tóm tắt ngắn gọn cái đổi, gồm cả hành vi không lộ rõ trên bề mặt diff.
- **Sự kiện cốt lõi bảo đảm an toàn**: Nêu rõ sự kiện, đạt mức mấy (1–5) và dẫn bằng chứng thực chạy (nếu chưa chứng minh được thì ghi rõ *chưa chứng minh*).
- **Rủi ro còn lại**: Cơ chế hỏng, `file:line`, xác suất/tác động và cách kiểm tra.
- **Đã kiểm tra & an toàn**: Các luồng liên đới đã rà và lý do không bị ảnh hưởng.
- **Bước kiểm tra rẻ nhất trước khi chốt**: Lệnh test/repro cụ thể cần chạy.
