# Phiên 1025 — Đồng bộ lưới nhà cung cấp tích hợp sẵn

- `frontendV2/src/components/modelops/provider-grid-view.tsx` dùng một, hai hoặc bốn cột cho nhóm tích hợp sẵn tùy độ rộng, kể cả khi có ít thẻ. Lưới kết nối tự thêm đã dùng bốn cột ở kích thước desktop trong ảnh yêu cầu.
- Trình duyệt xác nhận Embedding và Reranker có bốn cột cho cả hai nhóm ở 1900 px. Embedding có hai cột tại 768 px và một cột tại 390 px. OCR hiển thị trạng thái rỗng trong lượt kiểm tra và chưa xác minh bằng thẻ OCR có dữ liệu.
- Biome trên tệp sửa và `npm run build` trong `frontendV2` đạt. Build có cảnh báo kích thước bundle chính.
