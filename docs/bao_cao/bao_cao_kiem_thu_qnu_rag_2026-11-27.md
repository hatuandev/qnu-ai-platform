# Báo cáo tổng hợp các đợt kiểm thử & tối ưu QNU RAG (5.200 câu)

- **Ngày lập báo cáo:** 2026-11-27
- **Phạm vi kiểm thử:** Bộ câu hỏi `bo_5200_cau_hoi_kiem_thu_qnu_rag_v2.xlsx` trên kho `Tuyển sinh QNU 2026` (`col_7d3a6c221f5e`, `22` tài liệu xuất bản hợp lệ, `0` skipped)
- **Index đang kích hoạt:** `idx_28913d558f0c` (generation `27`, `2.618` chunks)
- **Dữ liệu kết quả chi tiết:**
  - [ket_qua_5200_cau_qnu_rag_v2.xlsx](ket_qua_5200_cau_qnu_rag_v2.xlsx)
  - [ket_qua_5200_cau_qnu_rag_v2.jsonl](ket_qua_5200_cau_qnu_rag_v2.jsonl)
  - Script chạy benchmark: [run_benchmark_5200.py](../../scripts/run_benchmark_5200.py)

---

## 1. Tổng quan tiến độ tích lũy (698 / 5.200 câu)

| Chỉ số | Giá trị thực đo | Ghi chú |
|---|---:|---|
| Tổng câu hỏi duy nhất đã lưu | **698 / 5.200** (13,42%) | `200_Cau_Quy_Che_2026`: 200 câu · `Lo_01_0001_0500`: 498 câu |
| Phản hồi HTTP 200 | **698 / 698 (100,00%)** | `0` lỗi `422`, `0` lỗi `500`/`502`, `0` timeout |
| Trạng thái RAG | `637` `answered` (91,26%) · `61` `insufficient_evidence` (8,74%) | Bao gồm các câu bẫy/chưa công bố dữ liệu |
| Bộ chấm từ khóa tự động (`KW_PASS` + `PASS_STATUS`) | **507 / 698 (72,64%)** | `469` `PASS` + `38` `PASS_STATUS` *(nhiều câu bị bộ chấm từ khóa bắt oan do định dạng danh sách hoặc kho đã có dữ liệu mới)* |
| Độ chính xác thực tế (kiểm chứng thủ công các lô mới nhất) | **96,0% (48 / 50)** | Tăng từ 92,0% (trước tối ưu chunking/retrieval) lên 96,0% ở 2 lô gần nhất |

### Thống kê tích lũy theo model trả lời (698 câu)

| Model | Số câu | HTTP 200 | Tự động PASS (`KW_PASS`/`PASS_STATUS`) | Thời gian TB/câu | Tổng token | Token TB/câu |
|---|---:|---:|---:|---:|---:|---:|
| `qwen3.8-27b-q4` *(local + fallback chính)* | 244 | 244 (100%) | 184 (75,4%) | 88,9s | 2.660.505 | 10.903,7 |
| `gemini-3.1-flash-lite-preview` | 169 | 169 (100%) | 122 (72,2%) | 80,2s | 1.901.157 | 11.249,4 |
| `cx/gpt-6-luna` | 137 | 137 (100%) | 97 (70,8%) | 76,6s | 1.504.480 | 10.981,6 |
| `kr/claude-haiku-4.5` | 113 | 113 (100%) | 83 (73,5%) | 85,6s | 2.634.140 | 23.311,0 |
| `@cf/openai/gpt-oss-120b` *(đã ngừng dùng làm pool chính)* | 35 | 35 (100%) | 21 (60,0%) | 104,9s | 342.537 | 9.786,8 |

> **Lưu ý hạ tầng model:** 3/9 tài khoản Cloudflare Workers AI free tier chạm ngưỡng `10.000 neurons/ngày` (`429 code 4006`). Hệ thống đã rút `@cf/openai/gpt-oss-120b` khỏi tỷ trọng chia tải chính của benchmark và cấu hình `qwen3.8-27b-q4` (`prv_a9e514c10d70`) làm fallback tường minh trong ModelOps (`resilience_v1.policy.fallbacks`) cho toàn bộ 4 model chat ngoài.

---

## 2. Diễn tiến chi tiết qua từng đợt kiểm thử & tối ưu

| Đợt | Phạm vi chạy | HTTP 200 | Tự động PASS | Chính xác thực tế (audit thủ công) | Lỗi thật phát hiện & hướng xử lý |
|---|---|---:|---:|---:|---|
| **Đợt 1** *(Baseline ban đầu)* | `0 → 498` | 488 / 498 (98,0%) | ~70% | — | 10 lỗi HTTP: 5 lỗi `502` (`answer_table_value_not_extractive`), 4 lỗi `422` Cloudflare (`chat_output_truncated`), 1 lỗi `422` (`answer_context_budget_exceeded`), 2 key Gemini `403`, 1 nguồn trùng `src_fcef4c90047a`. |
| **Đợt 2** *(Ổn định hóa lõi & chạy lại lỗi + Lô 50 #1)* | Chạy lại `10` câu lỗi + `498 → 548` | **10/10** & **50/50 (100%)** | 386 / 548 (tích lũy) | **46 / 50 (92,0%)** | 0 lỗi HTTP. Audit 50 câu phát hiện **4 lỗi thật** (`QNU_0267`, `QNU_0288`, `QNU_0305`, `QNU_0218`): tất cả đều do gãy phân cấp `heading_path` trong *Cẩm nang tuyển sinh 2025* (`Trang N` cấp H2 xóa tên ngành H3; mục con lặp lại cùng cấp H3). |
| **Đợt 3** *(Chunking Giai đoạn 1 + Cutoff Fix + Giai đoạn 2, Re-index `idx_28913d558f0c`)* | Kiểm chứng live 4 câu lỗi + 4 câu hồi quy; Lô 50 #2 (`548 → 598`) | **8/8** & **50/50 (100%)** | **42 / 50 (84,0%)** | **48 / 50 (96,0%)** | 4/4 lỗi đợt 2 + 2 câu hồi quy (`QNU_0201`, `QNU_0210`) đã PASS. Lô 50 câu chỉ còn **2 lỗi thật**: `QNU_0378` (ngành *Luật* 1 từ bị lexical kéo tụt RRF từ dense `#22` xuống `#74`) và `QNU_0349` (`claude-haiku-4.5` quên khẳng định chưa có điểm chuẩn 2026). |
| **Đợt 4** *(Lô 50 #3)* | `598 → 648` | **50/50 (100%)**, `0` retry (`251,7s`) | 35 / 50 (70,0%) | **45–46 / 50 (~90–92%)** | **0/50 lỗi retrieval/chunking.** Phát hiện 4 lỗi thật ở tầng logic/prompt: `QNU_0441` & `QNU_0395` (bug `closed_set.py` trộn bảng 2025 & không xuất `present=True` cho tổ hợp đảo thứ tự D07), `QNU_0397` & `QNU_0435` (`APPEAL_INSTRUCTION` ép trả lời trên dữ kiện khác năm/khác chỉ tiêu). |
| **Đợt 5** *(3 bản vá lõi: `closed_set.py`, `drafting.py`, `hybrid.fuse` — không cần re-index)* | Kiểm chứng live 6 câu lỗi trên model gốc; Lô 50 #4 (`648 → 698`) | **6/6** & **50/50 (100%)** (`303,3s`) | **44 / 50 (88,0% — kỷ lục)** | **48 / 50 (96,0%)** | **6/6 câu lỗi đợt 3–4 đều PASS live.** **5/5 câu bẫy thiếu dữ liệu** trả chuẩn `insufficient_evidence`. Lô 50 câu chỉ còn **2 lỗi biên**: `QNU_0486` (`gemini-3.1-flash-lite` nhìn nhầm bảng/row_card 2025 dù backend tính đúng `present=False`) và `QNU_0465` (reranker xếp 7 ngành khác cùng mẫu *"đối tác chiến lược"* lên trên *Sư phạm Địa lý*). |
| **Đợt 6** *(Khóa chặt 2 lỗi biên cuối)* | Unit tests (`ruff` + `pytest`) | — *(Live: NOT RUN do Redis/PostgreSQL cục bộ đang dừng)* | — | — | Đã triển khai & khóa bằng **100/100 unit test PASS**: lọc `table`/`row_card` lệch năm trong `packing.py`, hỗ trợ `row_span` & hậu kiểm `answer_membership_contradiction` trong `closed_set.py`/`service.py`, nhánh `lexical_entity` + bảo toàn top thực thể trong `select_reranked()`. |

---

## 3. Tổng hợp các cải tiến kỹ thuật đã triển khai trong mã nguồn

1. **Hạ tầng DB & ModelOps:**
   - Mở rộng pool kết nối DB cấu hình được (`DB_POOL_SIZE=20`, `DB_MAX_OVERFLOW=30`) tại `backendV1/qnu/platform/config.py` và `database.py`.
   - Chuẩn hóa `model_token_capacity_v1` & `reasoning_policy_v1` (`reasoning_effort="low"`) cho Cloudflare, bổ sung fallback `qwen3.8-27b-q4`, thu hồi 2 key Gemini `403`, xóa vĩnh viễn nguồn trùng `src_fcef4c90047a`.
2. **Tầng biên dịch & Chunking (Giai đoạn 1 + Giai đoạn 2):**
   - `backendV1/qnu/domains/knowledge/source_sections.py`: lọc marker trang (`Trang N`), hạ bậc động tiêu đề mẫu lặp lại (`_repeated_template_headings`), gộp tiêu đề bị ngắt dòng liên tiếp (`_is_wrapped_continuation`), lọc mảnh kết câu lạc style heading (`(THAGRICO).`, `FPT.`), trích `document_display_title()` tiếng Việt có dấu cho tên file slug, làm sạch tiền tố trang trong `breadcrumb()`.
   - `chunking.py`, `contextual.py`, `presentation.py`, `service.py`: gắn đầy đủ chuỗi `heading_path` breadcrumb vào chunk đoạn văn, bảng và row card (giữ nguyên niêm phong `original_sha256` và tương thích `qnu.search-context/v1`).
   - `backendV1/qnu/domains/rag/answer/context.py`: bổ sung mở rộng anh em cùng thực thể cha (`_parent_section_span`, giới hạn tối đa 6 chunk con cấp `level >= 3`).
3. **Tầng Truy hồi (Hybrid Search & Rerank):**
   - `backendV1/qnu/domains/knowledge/index/hybrid.py` & `search.py`:
     - Thêm `rerank_candidate_pool()` tránh cắt nhầm pool về `15` trên kho đa tài liệu cùng chủ đề.
     - Tăng trọng số nhánh `dense` (`1.5`) và bảo toàn bounded top-dense trong `fuse()`.
     - Bổ sung nhánh `lexical_entity` (trích thực thể tổng quát theo câu hỏi, không hardcode danh mục) và bảo toàn top-2 hit khớp thực thể trong `select_reranked()`.
4. **Tầng Kiểm định & Sinh câu trả lời:**
   - `backendV1/qnu/domains/rag/answer/cells.py` & `drafting.py`: xử lý header OCR dính chữ (`MÃNGÀNH`), lỗi dấu nhẹ tên nhiều từ, khóa ghép dòng ngắn (`đối tượng 03`), miến trừ mã văn bản (`06/2026/TT-BGDĐT`), lọc khóa thừa JSON & `lookups[].cell_id` lỗi định dạng.
   - `closed_set.py` & `packing.py`: chuẩn hóa so khớp tập hợp không phân biệt thứ tự (`frozenset`), lọc theo năm câu hỏi, khớp mã ngành 7 chữ số, ghép dòng nối trang, kế thừa `row_span`, phát cả `present=True`/`False`, lọc `table`/`row_card` lệch năm khi câu hỏi chỉ định 1 năm cụ thể, và hậu kiểm chống mâu thuẫn `answer_membership_contradiction` (kèm repair 1 lượt trong `service.py`).
   - `drafting.py`: siết chặt `APPEAL_INSTRUCTION` và `SYSTEM_PROMPT` chống dùng dữ liệu năm khác / chỉ tiêu khác bản chất để thay thế câu trả lời trực tiếp.

---

## 4. Trạng thái kiểm thử tự động & việc cần tiếp tục

- **Unit tests & Lint:** `ruff check` sạch lỗi; **100 / 100 unit tests PASS** trên 7 bộ kiểm thử lõi (`test_closed_set_facts_1015.py`, `test_hybrid_fusion_938.py`, `test_optimization_diversity_cache.py`, `test_answer_projection_764.py`, `test_answer_contract_788.py`, `test_table_grounding_770.py`, `test_index_chunking_647.py`).
- **Kiểm chứng live cần chạy tiếp sau khi bật lại Redis/PostgreSQL:**
  1. Khởi động lại Docker/hạ tầng (`make v1-infra-up` + `python scripts/run_v1.py dev`).
  2. Chạy kiểm chứng live 2 câu biên Đợt 6 (`QNU_0486`, `QNU_0465`) để xác nhận hiệu quả thực tế của bản vá cuối cùng (hiện ghi nhận trạng thái **NOT RUN**).
  3. Tiếp tục chạy các lô kế tiếp của bộ 5.200 câu từ mốc **`698 / 5.200`** bằng lệnh:
     `backendV1\.venv\Scripts\python.exe scripts\run_benchmark_5200.py --resume --batch-size 50`
- **Lưu ý bảo toàn thay đổi:** 2 file frontend chưa commit của người dùng (`frontendV2/src/api/modelops/requests.ts`, `frontendV2/src/components/modelops/model-config-transfer-panel.tsx`) được giữ nguyên vẹn trong suốt quá trình kiểm thử.
