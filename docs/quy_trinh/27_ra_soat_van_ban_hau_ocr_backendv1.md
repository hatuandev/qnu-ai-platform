# 27 — Rà soát văn bản hậu OCR backendV1

Đầu vào là OCR đã hoàn tất với bản gốc bất biến. Đầu ra là phiên bản văn bản
người dùng đã sửa, có Markdown/JSON đồng bộ và mapping về nguồn ban đầu.

Người dùng đọc đoạn → kiểm tra chính tả → xem gợi ý → sửa theo gợi ý hoặc tự sửa
→ lưu → đọc/tải bản sửa. Gợi ý không tự ghi dữ liệu. Màn hình sẽ trình bày văn bản
thay cho mã; theo xác nhận người dùng, giao diện làm sau, đợt này chỉ backendV1.

Backend kiểm quyền, version/hash và trước/sau; tạo cả JSON lẫn Markdown trên
BlobStore rồi xác minh trước khi commit. Lỗi một tệp giữ phiên bản hiện tại;
sửa đồng thời gây conflict thay vì ghi đè. Mỗi lần lưu có lịch sử, idempotency và audit.

ModelOps chat phát hiện ứng viên lỗi trong phạm vi người dùng chọn, có usage,
trace và trạng thái durable. Gợi ý sai schema/span/nguồn bị chặn; hạ tầng lỗi
được báo đúng. Cần giữ bản người dùng đang soạn khi lưu lỗi và không auto retry model.
Khi mảng gợi ý đọc được nhưng một mục sai định dạng, hệ thống giữ các mục hợp lệ
và loại đoạn liên quan khỏi số đoạn đã soát. Nếu không xác định được đoạn nào,
nhóm đó chưa được tính vào tiến độ soát.

Danh sách kho hiển thị kết quả soát cạnh trạng thái bóc tách và dẫn đến màn rà
soát của đúng lượt xử lý nguồn. Chọn lượt trong màn rà soát nếu có nhiều lượt.
Bộ lọc **Sẵn sàng duyệt** loại các bản còn thiếu đoạn, gợi ý chưa xử lý, cảnh báo
ảnh hoặc điều kiện duyệt chưa đạt. Checkbox trên bảng chọn các dòng hiển thị.
**Chọn cả kho** và **Chọn cả thư mục** mở rộng phạm vi một cách tường minh.
**Duyệt tài liệu đã chọn** trình bày kết quả từng tệp và dừng ở trạng thái đã duyệt.
Với bản chưa có báo cáo rà soát biên soạn, người có quyền cần xác nhận riêng
trong hộp thoại. Phát hành vẫn được thực hiện ở bước riêng.

## Soát văn bản đại học

Trong **Cài đặt → Soát chính tả**, quản trị viên có thể lưu các thuật ngữ và
viết tắt dùng chung. **Nạp mẫu QNU** điền danh sách vào biểu mẫu để xem lại
trước khi lưu. Mỗi nhóm đoạn chỉ gửi các thuật ngữ liên quan, tối đa 16 mục
và 600 ký tự. Tiêu đề và đoạn đầu tài liệu cung cấp ngữ cảnh chỉ đọc.

Lượt đầu tập trung vào ký tự, dấu và thể thức. Lượt thứ hai soát cách dùng
thuật ngữ trong quy chế, đào tạo và bảng biểu. Backend loại đề xuất làm đổi
mã có cấu trúc, số hiệu, số liệu định dạng hoặc cụm đã có trong danh mục.
Thay đổi nằm trong chuỗi từ viết hoa có khả năng là tên riêng được giữ ở mục
cần đối chiếu bản gốc. Người dùng có thể sửa thủ công khi đã có căn cứ.

Nếu AI lặp hoặc đảo câu trích trước và sau, backend dựng lại cặp trích dẫn
khi chứng minh được đúng một cách từ vị trí và văn bản đã ghim. Sau bước này,
các gợi ý vẫn đi qua quy tắc bảo vệ dữ kiện và đối chiếu ảnh. Tên danh hiệu
và mức phân loại phải giữ đúng từng dòng trong văn bản gốc.

### Đọc lại vùng cần đối chiếu

Với nguồn MinerU và OCR thứ hai đã được cấp quyền, lượt soát nền cuối cắt tối đa
6 vùng văn bản còn nghi ngờ. Vùng cắt lấy theo tọa độ trang từ OCR và bản nguồn đã
ghim. Chỉ chọn đoạn có khung xác định, gồm các đoạn chưa được biên tập. Ô bảng và
tọa độ chỉ tương đối với ảnh nhúng vẫn cần đối chiếu thủ công.

OCR thứ hai dùng adapter Nemotron và ngân sách ảnh đã xác minh trong ModelOps.
Backend chỉ dựng phương án khi phần chữ xung quanh khớp và phần thay đổi giữ nguyên
các chữ cái cơ sở. Danh mục thuật ngữ, tên riêng và dữ kiện được bảo vệ tiếp tục đi
qua kiểm tra. Mô hình soát chính tả chỉ được chọn bản đang có, phương án đọc lại
hoặc chưa chắc. Phương án đủ căn cứ chuyển sang **Chờ duyệt**. Người dùng quyết định
áp dụng và lưu phiên bản kế tiếp. Nhật ký kỹ thuật giữ mã dẫn chứng, trang, tọa độ,
hash vùng ảnh và biên nhận sử dụng provider.

Quản trị hạ tầng đặt `OCR_SPELLING_VISUAL_PROVIDER_ID` cho mã model OCR thứ hai đã
đăng ký trong ModelOps. Thiết lập để trống theo mặc định. Bước bổ sung dùng tối đa
90 giây trong ngân sách tác vụ. Khi chưa có OCR thứ hai, gặp giới hạn hoặc kết quả
không khớp, các mục vẫn ở **Cần dò**.

Không ghi đè OCR gốc, không suy đã kiểm ảnh hoặc đã đúng chính tả, không thay
Compiler/publication/index đang ghim bằng chứng cũ. Từ [quy trình29](29_noi_hau_ocr_review_va_sua_compiler_backendv1.md),
Compiler chọn được số text version cụ thể; omission/0 dùng gốc, không tự lấy latest.

[Contract và quy tắc giao diện](../../backendV1/docs/ocr-text-review.md) ·
[Báo cáo651](../bao_cao/context651/REVIEW.md).

## Kiểm tra toàn tài liệu trên V1 (phiên831)

Nút **Kiểm tra chính tả** trên trang tài liệu mặc định chọn toàn bộ đoạn/ô có
chữ trong phiên bản đã lưu. Bấm **Bắt đầu kiểm tra** một lần; không cần mở từng
trang. Hệ thống tự chia theo trang, tối đa 20 đơn vị hoặc khoảng 8.000 ký tự
mỗi nhóm. Đây là quy tắc chia yêu cầu, không phải cam kết dung lượng token;
ModelOps và server vẫn kiểm tra giới hạn thực. Đơn vị dài được giữ nguyên,
không cắt bỏ chữ. Chỉ bỏ ảnh/figure và đơn vị không có chữ.

Mỗi nhóm dùng API hiện hữu với version/hash và khóa idempotency riêng.
ModelOps tính ngân sách đầu ra khi yêu cầu không chỉ định mức. Nhóm có nhiều
đoạn bị cắt đầu ra hoặc vượt ngân sách đầu vào/context được chia đôi và gửi
thành hai nhóm mới. Nhóm một đoạn còn lỗi xuất hiện trong báo cáo.
Kết quả được tổng hợp thành báo cáo: nhóm hoàn tất, gợi ý sửa,
mục cần đối chiếu ảnh, trang gặp lỗi và nhóm chưa chạy. Lỗi riêng một nhóm
không xóa kết quả thành công. Lỗi quyền, quota, cấu hình/model, xung đột nguồn
hoặc phản hồi chưa xác định sẽ dừng gửi nhóm mới. Từ phiên832, mỗi lượt kiểm tra
chạy bất đồng bộ tối đa **2 nhóm đồng thời**; nhóm xong nhận nhóm tiếp theo,
không đợi nhóm kia. Giới hạn này thuộc từng lượt trong trình duyệt, không phải
giới hạn toàn server/nhiều tab. Có thể dừng sau các nhóm đang chạy; hệ thống chờ
và ghi nhận đủ các phản hồi đã gửi, không tự hủy rồi gửi lại. Không tuyên bố toàn
tài liệu đã kiểm tra nếu còn nhóm lỗi/chưa chạy.

Giữ màn hình mở khi chạy. Đây là điều phối tại trình duyệt, không phải tác vụ
nền tự tiếp tục sau khi đóng trang. Các lượt check riêng vẫn được backend lưu;
báo cáo tổng hợp trong màn hình hiện tại có thể tải JSON gồm trạng thái và mã
lượt check, không chứa nội dung văn bản hay khóa API. Đổi tài liệu/phiên bản/
phiên đăng nhập sẽ chặn kết quả cũ và không gửi các nhóm còn lại.

Muốn chỉ kiểm tra một phần, chọn **Chọn trang…** hoặc đánh dấu từng đoạn.
Từ phiên833, cả hai lựa chọn này dùng chung bộ chia nhóm và giới hạn hai nhóm
đồng thời. Yêu cầu kiểm tra chính tả chờ kết quả từ backend theo thời hạn gọi
model của ModelOps, thay vì dùng thời hạn mặc định 30 giây của API client.
Gợi ý vẫn phải đối chiếu ảnh, **Áp dụng vào nháp → Lưu thay đổi** để tạo phiên
bản mới. Nội dung OCR gốc không đổi; không tự compiler/publish/reindex.
