# AGENTS.md

## Quy tắc bắt buộc trước khi thực hiện mọi thay đổi

1. **Luôn lập kế hoạch (Plan) trước khi sửa đổi:**
   - Trước khi chỉnh sửa, thêm, xóa bất kỳ tệp mã nguồn, cấu hình, hoặc chạy lệnh làm thay đổi trạng thái dự án, AI agent **BẮT BUỘC** phải lập kế hoạch chi tiết trước.
   - Kế hoạch phải nêu rõ:
     - Mục tiêu và vấn đề cần giải quyết.
     - Danh sách các tệp sẽ tạo mới, chỉnh sửa hoặc xóa.
     - Tóm tắt cụ thể nội dung thay đổi ở từng tệp và tác động dự kiến.
     - Cách kiểm thử/xác minh sau khi sửa.

2. **Chờ người dùng phê duyệt (Approve) trước khi thay đổi:**
   - Trình bày rõ ràng kế hoạch cho người dùng xem trước.
   - **KHÔNG** được phép thực hiện bất kỳ thao tác ghi/sửa/xóa file (`edit_file`, `write_file`, `delete_file`) hoặc chạy lệnh ghi đổi trạng thái dự án cho đến khi người dùng **đồng ý rõ ràng** (approve).
   - Nếu người dùng yêu cầu điều chỉnh kế hoạch, phải cập nhật lại kế hoạch và xin xác nhận lại trước khi tiến hành.

3. **Sau khi được phê duyệt:**
   - Thực hiện đúng phạm vi đã được duyệt.
   - Chạy bộ kiểm thử (`python -m unittest discover -s tests -v`) để đảm bảo không phát sinh lỗi mới.
   - Tóm tắt ngắn gọn các thay đổi đã áp dụng (kèm `git status` / `git diff` nếu cần).
