# Kế hoạch Tối ưu Tốc độ Xử lý Tài liệu V1 (3 Mức độ)

- **Ngày lập:** 2026-11-30
- **Phạm vi:** `backendV1/` (OCR, Render, Storage Artifact, ARQ Worker, Soát chính tả, Lập chỉ mục) và cấu hình upload từ `frontendV2/`.
- **Mục tiêu:** Đẩy tốc độ xử lý hàng loạt kho tri thức từ mức baseline hiện tại (~19–20 phút cho 39 PDF) xuống **4–6 phút (Mức 1: 3x–5x)**, **1–2 phút (Mức 2: 10x–20x)**, và **25–40 giây đến lúc sẵn sàng tra cứu RAG (Mức 3: 30x–50x)** mà vẫn giữ nguyên các bất biến an toàn dữ liệu trong `AGENTS.md`.

---

## 1. Số liệu Baseline Thực tế (Đo ngày 2026-11-30)

Tập kiểm thử: **39 tệp PDF**, tổng dung lượng **183.16 MB**, tổng cộng **941 trang** (trong đó **572 trang native text = 60.8%** và **369 trang cần OCR = 39.2%**).

| Giai đoạn | Kết quả đo thực tế | Nút cổ chai chính ghi nhận được |
|---|---|---|
| Upload HTTP (`39` tệp) | **10.03s** (`0` lỗi; tối đa `0.86s` cho file 37.3 MB) | Upload tuần tự từng tệp từ client |
| Bóc tách OCR (`39/39` tệp, `941` trang) | **604s (10 phút 04 giây)** (`AVG_Q_WAIT = 288.9s`, `MAX = 544.4s`) | Dùng chung 1 hàng đợi FIFO (`max_jobs = 5`); `MINERU_MAX_CONCURRENCY = 1` + `cooldown = 1.5s` |
| ↳ `MinerU OCR` (`prv_d6ad5655d0bb`) | **2,813.4s** tích lũy (`100` lần gọi; avg `28.1s`, max `70.5s`) | Gửi lẻ nhiều đợt qua 1 khe lock (`ocr_slot`), mỗi lượt nghỉ 1.5s |
| ↳ `read_pdf` (`pdf_inspector`) | **253.3s** tích lũy (avg `6.5s`, max **`47.6s`** cho 1 file 70 trang) | Chạy đơn tiến trình trên cả tài liệu gồm cả trang cần OCR |
| ↳ `store_artifact` (S3/MinIO) | **235.5s** tích lũy cho **`2,903` PUT tuần tự** (`page_image`: 941 lần / `102.2s`; `native_page`: 941 lần / `60.0s`; `embedded_image`: 429 lần / `30.9s`) | Upload từng trang/ảnh tuần tự một + commit DB lẻ |
| ↳ Render PNG & `ink_stats` | Thực thi trong `_render_lock` toàn cục cho cả **941 trang** | Khóa 1 tiến trình MuPDF; vòng lặp pixel Python thuần cho cả 572 trang native |
| Soát chính tả 2 pass (`automatic.py`) | Bắt đầu trễ **9 phút 30 giây** sau upload; chạy ~**9 phút 20 giây** (`404` batch LLM) | Bị 39 job OCR chặn hàng đợi; `qwen3.8-27b-q4` (`132` batch, avg `19.5s`) + `gemini-3.1-flash-lite-preview` (`272` batch, avg `8.3s`, max `201.7s`) |
| Lỗi phụ phát sinh khi tải cao | `2` lượt fail do `ocr_spelling_expired` (trong khi `3` lần `429` + `5` lần `503` đã tự phục hồi sạch) | Child batch `expires_at = timeout_seconds + 60 = 180s` tính cả lúc chờ hàng đợi |

---

## 2. Nguyên tắc & Bất biến Bắt buộc

1. **Giữ nguyên nguồn & truy vết (`AGENTS.md` #3, #10):** Mọi tối ưu render/storage/grouping không được làm mất JSON cấu trúc, tọa độ `bbox`, hash SHA-256 nguồn hay dẫn chứng trang/ô bảng.
2. **Không retry mù trên lỗi `uncertain` (`AGENTS.md` #5):** Các lỗi `chat_provider_uncertain` / `ocr_provider_timeout` (đã gửi request đi nhưng không rõ kết quả) tiếp tục giữ nguyên cơ chế không gửi trùng.
3. **Không nới kiểm định chống bịa/sai vị trí:** Giữ nguyên kiểm định `ContextSuggestion`, `cells.py` và trạng thái `Chưa đủ` khi model trả gợi ý không hợp lệ.
4. **Triển khai từng mức có đo đối chứng:** Mỗi mức phải qua `ruff check`, `pytest`, và chạy lại đúng bộ 39 PDF để xác nhận số liệu thực tế trước khi sang mức tiếp theo.

---

## 3. Lộ trình Triển khai 3 Mức

### Mức 1 — Tối ưu nội bộ Code & Worker (Mục tiêu: **3x – 5x**, còn **~4 – 6 phút**)
*Giữ nguyên toàn bộ tính năng, giữ MinerU nội bộ, giữ Qwen + Gemini và đủ 2 pass soát chính tả.*

| Hạng mục | File mục tiêu | Thay đổi kỹ thuật cụ thể | Tác động kỳ vọng |
|---|---|---|---|
| **1.1 Tách queue & worker pool theo loại tải** | `backendV1/qnu/workers/settings.py`, `qnu/adapters/queue/arq_queue.py`, `scripts/run_v1.py` | Tách ít nhất 2–3 worker pool/queue riêng: **(a) `ocr-io`** (OCR/MinIO), **(b) `llm-review`** (`spelling_check_job`, `compile_run` với `max_jobs = 10–15`), **(c) `index-prep`** (`preparation_job`, `index_run`). File nào OCR xong chạy soát chính tả & index ngay, không xếp đuôi sau 38 file OCR còn lại. | Triệt tiêu **~9.5 phút** chờ nối đuôi giữa OCR và Spelling/Index. |
| **1.2 Render PNG theo nhu cầu & đa nhân CPU** | `backendV1/qnu/domains/ocr/artifacts/render.py`, `qnu/domains/ocr/automatic.py`, `qnu/domains/ocr/execution.py` | (1) Kiểm tra native text bằng PyMuPDF/Inspector **trước**, bỏ render PNG đồng bộ cho các trang native sạch (`572/941` trang); chỉ render PNG khi trang có `needs_ocr=True` (hoặc tạo lazy/nền khi mở xem ảnh trang). (2) Thay `_render_lock` đơn tiến trình bằng `ProcessPoolExecutor` theo số nhân CPU (mỗi worker process tự mở PyMuPDF độc lập). (3) Vector hóa `ink_stats` bằng NumPy hoặc C stride thay vòng lặp Python pixel-by-pixel. | Giảm tải CPU render & `ink_stats` **20x–100x** (tiết kiệm hàng chục giây lock toàn cục). |
| **1.3 Gom & song song hóa `store_artifact`** | `backendV1/qnu/domains/ocr/automatic.py`, `qnu/domains/ocr/execution.py` | (1) Gom `native_page` của cả tài liệu vào 1 artifact JSON duy nhất hoặc batch (`941` PUT → `39` PUT), đọc theo offset/page index. (2) Upload `page_image` (các trang cần giữ) và `embedded_image` qua `asyncio.gather` có `asyncio.Semaphore(12)` thay vì `for` tuần tự. | Rút `store_artifact` từ **`235.5s` → dưới `15–20s`** (**10x–15x**). |
| **1.4 Tăng tốc `read_pdf` (`pdf_inspector`)** | `backendV1/qnu/domains/ocr/pdf_inspector.py` | Phân trang nhanh bằng PyMuPDF (< `0.2s`/file) để bỏ qua `find_tables`/`extract_text_in_regions_bytes` trên trang scan; chạy `pdf_inspector` trong `ProcessPoolExecutor` đa nhân hoặc chia cụm 15–20 trang cho file > 30 trang. | Rút `read_pdf` từ **`253.3s` (max `47.6s`) → ~`25–40s`**. |
| **1.5 Tối ưu concurrency & cooldown MinerU / ảnh nhúng** | `backendV1/qnu/platform/config.py`, `qnu/adapters/providers/mineru.py`, `qnu/domains/ocr/image_ocr.py` | Cấu hình `MINERU_MAX_CONCURRENCY` tương ứng năng lực GPU cụm MinerU (vd `4–8`), đặt `MINERU_JOB_COOLDOWN_SECONDS = 0.0` khi nội bộ không cần làm nguội; gộp các `embedded_image` nhỏ của 1 tài liệu thành 1 PDF đa trang để gửi MinerU 1 lần thay vì gọi lẻ 100 lượt. | Rút OCR MinerU từ **`10 phút` → ~`1.5 – 2.5 phút`**. |
| **1.6 Sửa lỗi `ocr_spelling_expired` ở child batch** | `backendV1/qnu/domains/ocr/review/detection.py` | Tính `expires_at` của child batch bằng `MODEL_CHAT_QUEUE_TIMEOUT_SECONDS + runtime.timeout_seconds + 60` (hoặc gia hạn lease sau khi rời `chat_slot`) để batch không hết hạn oan khi chờ hàng đợi kết hợp request chậm (~201s). | Loại bỏ lỗi `ocr_spelling_expired` ở lô lớn 39+ tệp. |

---

### Mức 2 — Mở rộng băng thông OCR & Soát chính tả thông minh (Mục tiêu: **10x – 20x**, còn **~1 – 2 phút**)
*Áp dụng toàn bộ Mức 1, cộng thêm tối ưu chiến lược OCR/LLM.*

| Hạng mục | Thành phần liên quan | Thay đổi cụ thể | Tác động kỳ vọng |
|---|---|---|---|
| **2.1 Song song hóa OCR Cloud / Cụm GPU** | ModelOps `/modelops/ocr`, `config.py` (`MISTRAL_OCR_MAX_CONCURRENCY`) | Dùng **Mistral OCR** (`MISTRAL_OCR_MAX_CONCURRENCY = 10–15`, `cooldown = 0`) cho các trang scan/ảnh hoặc mở rộng cụm GPU MinerU chạy `8–12` tài liệu song song. | Bóc xong `369` trang scan trong **`~30 – 50 giây`**. |
| **2.2 Soát chính tả tự động theo phạm vi rủi ro** | `backendV1/qnu/domains/ocr/review/defaults.py`, `automatic.py`, `workers/tasks/ocr.py`, `/settings` | Bổ sung chế độ cấu hình trên `/settings → Soát chính tả`: **(a)** *Tự động soát phần OCR/nghi ngờ* (chỉ gửi LLM các trang `needs_ocr=True` hoặc vùng có `pdf_inspector_text_requires_ocr` — bỏ qua ~60% trang native PDF sạch, vẫn cho phép người dùng bấm "Soát toàn bộ 2 pass" thủ công khi cần), **hoặc** **(b)** chạy tự động **Pass 1**, Pass 2 chạy theo yêu cầu. | Giảm **`50% – 75%` số lượt gọi LLM** (từ `404` xuống `~100–160` batch), tiết kiệm chi phí token & giảm một nửa thời gian soát. |
| **2.3 Model xử lý văn bản tốc độ cao & tắt `thinking` hoàn toàn** | ModelOps `/settings → Xử lý văn bản`, `providers/service.py` | Khi cần giữ **đủ 2 pass trên 100% nội dung**, sử dụng model API trả phí non-thinking (tránh `thinking = server_default` gây chậm `max 201.7s`) với tổng concurrency nhóm xử lý văn bản **`20–30` luồng** (và bỏ/giảm tỷ trọng model cục bộ chậm `19.5s/batch`). | `404` batch / `25` luồng × `2.5s` ≈ **`40 – 60 giây`**. |

---

### Mức 3 — Tách luồng "Sẵn sàng RAG ngay" khỏi Hậu kiểm Chính tả (Mục tiêu: **30x – 50x**, sẵn sàng dùng sau **~25 – 40 giây**)
*Tính từ lúc bấm Upload đến khi toàn bộ 39 tệp bóc tách + lập chỉ mục vector xong và hỏi đáp được trên Trợ lý AI.*

| Hạng mục | File mục tiêu | Thay đổi cụ thể | Tác động kỳ vọng |
|---|---|---|---|
| **3.1 Upload đồng thời & stream thẳng lên Object Storage** | `frontendV2/` upload hook, `qnu/domains/knowledge/sources/router.py` | Gửi `4–6` tệp song song có giới hạn từ Frontend V2 thay vì upload tuần tự từng file. | Upload 183 MB giảm từ **`10.03s` → ~`3 – 5s`**. |
| **3.2 Tách Index khỏi Spelling (RAG-first Pipeline)** | `qnu/domains/knowledge/preparation/service.py`, `qnu/domains/knowledge/index/execution.py`, `workers/tasks/ocr.py` | Cho phép `preparation_job` → `index_run` chạy **ngay lập tức** trên queue `index-prep` ngay khi mỗi tệp OCR hoàn tất; `spelling_check_job` chạy ở queue ưu tiên thấp hơn (hậu kiểm nền, không chặn chỉ mục hay UI sẵn sàng tra cứu). | Người dùng hỏi đáp RAG trên 39 tệp ngay sau OCR + Index; không phải chờ `~9.5 phút` soát chính tả. |
| **3.3 Tăng tốc Embedding & Upsert Qdrant** | `backendV1/qnu/platform/config.py`, `qnu/domains/knowledge/index/execution.py` | Tăng `INDEX_EMBED_BATCH_SIZE` (`16` → `48–64` phù hợp giới hạn provider), song song hóa 2–4 batch embedding đồng thời và tăng batch upsert Qdrant (`64` → `256` point/lượt), giảm `INDEX_SYNC_DEBOUNCE_SECONDS` (`8s` → `2s`) cho chế độ gộp theo kho. | Lập chỉ mục toàn bộ 941 trang trong **`~5 – 15 giây`**. |

---

## 4. Kế hoạch Kiểm chứng & Tiêu chí Nghiệm thu

Sau mỗi mức triển khai:
1. **Kiểm tra tĩnh & Unit/Integration Tests:** Chạy `ruff check`, `pytest` (toàn bộ bộ `test_ocr_*`, `test_mistral_ocr.py`, `test_compiler_*`, `test_index_*`) và `npm run typecheck` + `biome check` (nếu có sửa `frontendV2`).
2. **Benchmark đối chứng trên đúng tập 39 PDF (183.16 MB / 941 trang):**
   - Xóa sạch kho test → re-upload 39 PDF → đo từ `BENCHMARK_START_UTC` đến khi (a) `39/39` OCR xong, (b) `index_runs` active xong, (c) `spelling` xong.
   - Ghi nhận: `wall_clock_total_s`, `ocr_wall_s`, `spelling_wall_s`, `store_artifact_s`, `read_pdf_s`, số lỗi `0` (`ocr_spelling_expired == 0`, `pages_failed == 0`).
3. **Ngưỡng đạt tối thiểu:**
   - **Mức 1 đạt:** Tổng thời gian ≤ **6 phút**, `0` lỗi `ocr_spelling_expired`, giữ nguyên 100% artifact & JSON provenance.
   - **Mức 2 đạt:** Tổng thời gian ≤ **2 phút**, `0` trang lỗi.
   - **Mức 3 đạt:** Thời gian từ upload đến lúc Trợ lý AI hỏi đáp được đủ 39 tệp ≤ **45 giây** (và ≤ **20 giây** nếu toàn bộ là PDF chữ gốc).
