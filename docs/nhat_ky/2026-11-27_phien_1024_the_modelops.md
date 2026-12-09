# Phiên 1024 — Đồng bộ thẻ Embedding, Reranker và OCR

- Áp dụng bố cục thẻ gọn từ trang Nhà cung cấp cho ba trang trong `frontendV2/src/components/modelops/provider-grid-view.tsx`. Tên được xuống tối đa hai dòng. Công tắc, menu và đường dẫn sang chi tiết giữ cách hoạt động hiện có.
- Kiểm tra ba trang ở trình duyệt tại 1280 và 390 px. Thẻ từ 164–192 px trước sửa xuống 74–92 px. Tên và số lượng hiển thị đủ cho các kết nối đang có. Kiểm tra mở menu và đi đến trang chi tiết đúng mục trên cả ba trang. Không ghi thay đổi vào các kết nối.
- Biome trên tệp sửa, `npm run build` trong `frontendV2` và `git diff --check` đều đạt. Build có cảnh báo kích thước bundle chính.
