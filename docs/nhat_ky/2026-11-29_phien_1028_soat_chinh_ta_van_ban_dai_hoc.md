# Phiên 1028 — Soát chính tả văn bản đại học

Rà phần danh mục thuật ngữ dùng chung, ngữ cảnh tài liệu, hai lượt soát và migration do người dùng bổ sung. Backend trước sửa gửi toàn bộ danh mục mỗi nhóm, chưa kiểm mã hoặc thuật ngữ có cấu trúc ngoài việc so chữ số, và biến kiểu dữ liệu danh mục sai thành phản hồi lỗi không nhất quán.

- Chỉ đưa tối đa 16 thuật ngữ liên quan, 600 ký tự vào yêu cầu. Đoạn mở đầu dùng phần còn lại của ngân sách ngữ cảnh và tránh lặp các khối đã gửi. Ước lượng token dùng chỉ dẫn của lượt hiện hành. Khi phục hồi, kiểm hash ngữ cảnh và danh mục trước khi dùng lại kết quả cũ.
- Giữ mã học phần, mã tổ hợp, số hiệu, định dạng số và thuật ngữ đã cấu hình qua kiểm tra backend. Gợi ý có khả năng liên quan đến tên riêng chuyển sang đối chiếu bản gốc. Chỉ dẫn model nhấn mạnh tên riêng, chức danh, mốc hiệu lực và điều kiện trong quy chế.
- API báo HTTP 422 khi danh mục sai kiểu. Yêu cầu cập nhật cũ chỉ gửi các trường cài đặt đang dùng vẫn giữ danh mục và số lượt đã lưu. Đọc ngữ cảnh và cấu hình tiếp tục dùng quyền hiện có. Lỗi đọc được báo thay vì thay bằng cấu hình rỗng.

## Kiểm chứng

- PASS — 74 unit test trọng tâm về ngữ cảnh, chặn sửa dữ kiện, chia nhóm và nhiều lượt. 11 ca tích hợp trong lượt kiểm tra chính, cộng thêm lượt chạy xác nhận cuối 3 ca trọng tâm trên PostgreSQL cô lập và mô hình giả lập.
- PASS — `ruff check` trong phạm vi, Biome trên hai tệp giao diện cài đặt, `npm run build` và `git diff --check`. `ruff format --check` còn 7 tệp có khác biệt định dạng, trong đó có các đoạn ngoài phạm vi đã sửa.
- PASS — `alembic heads` có một head 0043. Harness chạy migration thành công trên PostgreSQL cô lập. Kiểm tra chỉ đọc thấy DB dev có cột `domain_glossary`.
- FAIL — Suite đầy đủ cô lập với `--maxfail=5` dừng tại 5 lỗi thiết lập đăng nhập dev của `test_full_lifecycle_pipeline.py` stage 1–5. Không kết luận toàn suite đạt.
- NOT RUN — Soát thực tế bằng Qwen và giao diện trực tiếp. Không chạy lại tài liệu, đổi cài đặt hoặc khởi động lại app dev trong phiên.
