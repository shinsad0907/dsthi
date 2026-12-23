# Tra danh sách thi Duy Tân

Web Flask bằng tiếng Việt. Nhập mã môn và lớp, ví dụ **CR 250 C**, **CR250C**, **IS 301 C** hoặc **SMI-ECO 152 C**. Nhập mã môn không kèm lớp để xem các kết quả của cả môn.

## Xem danh sách ngay trên trang
- Chọn **Xem danh sách** ở kết quả tra cứu hoặc ở một trong 5 thông báo mới nhất. Nếu có nhiều tệp, chọn tệp trong thanh công cụ.
- Với Excel (.xlsx, .xlsm, .xls), chọn trang tính và tìm tên có hoặc không dấu, mã sinh viên hoặc lớp. Dùng mũi tên để chuyển giữa các dòng khớp. Trên điện thoại, vuốt ngang để xem thêm cột. Bản xem trước giữ ô gộp và dùng giá trị đã lưu trong tệp. Ứng dụng bỏ qua hàng, cột và trang tính ẩn, không chạy macro hay tính lại công thức.
- Với PDF, dùng các mũi tên để chuyển trang. Máy chủ dựng từng trang thành ảnh để trình duyệt điện thoại cũng xem được. Các nút **−** và **+** đổi mức thu phóng. Chạm vào phần trăm để về 100%.
- Nếu trường đổi định dạng, tệp có mật khẩu hoặc tệp quá lớn, mở **Thông báo gốc** để kiểm tra. Giới hạn tệp là 12 MiB. Excel hỗ trợ tối đa 40 trang tính hiển thị, 200.000 ô tổng cộng, 15.000 hàng và 256 cột mỗi trang tính.

## Chạy trên Vercel

Nhập kho GitHub vào Vercel với cấu hình Flask hoặc chạy `npx vercel --prod` từ thư mục dự án đã liên kết. Vercel cấp địa chỉ `.vercel.app` cho bản triển khai. Các tệp giao diện nằm trong `public/static/`.

Mỗi phiên máy chủ bắt đầu với `exam-cache.json` đi kèm bản triển khai. Khi dữ liệu cũ hơn 10 phút, lượt truy cập tiếp theo sẽ cập nhật chỉ mục 67 trang trong bộ nhớ. Vercel kiểm tra hai trang đầu và trang cuối, rồi tải thêm từng nhóm trang đến khi nối được với dữ liệu cũ hoặc đã tải hết. Chỉnh sửa riêng lẻ ở các trang được dùng lại có thể chưa xuất hiện cho đến lượt quét đầy đủ. Các phiên máy chủ không dùng chung bộ nhớ. Nếu cổng trường không phản hồi, trang giữ bản gần nhất hiện có.

### Thống kê truy cập

Trong bảng điều khiển Vercel, chọn dự án **dsthi** rồi mở **Analytics** để xem số khách truy cập và lượt xem trang. Trang chỉ nạp Vercel Web Analytics khi `VERCEL_ENV=production`. Trước khi gửi thống kê, trang bỏ phần truy vấn và đoạn sau dấu # khỏi URL. Tìm kiếm trong Excel chạy ngay trên trình duyệt. Trang không hiển thị bộ đếm công khai.

## Chạy trên Windows (PowerShell)
Giải nén, mở PowerShell **trong thư mục chứa app.py**, cài Python 3.10+ nếu chưa có rồi chạy:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Mở http://127.0.0.1:8000. Lần đầu chưa có cache thì để bộ tải chạy và tải lại trang khi xong. Các lần sau app dùng ngay cache đã lưu. Ví dụ giới hạn số trang và tăng khoảng nghỉ:

```powershell
.\.venv\Scripts\python.exe app.py --pages 60 --refresh-minutes 20
```

Linux/macOS: thay `py` bằng `python3` và đường dẫn Python trong venv bằng `./.venv/bin/python`.

## Tốc độ và phạm vi
- Mặc định quét **67 trang mới nhất**, tương ứng 1.000 thông báo tại thời điểm cập nhật. Bản chạy trên máy quét lại sau mỗi **10 phút** tính từ khi lượt trước kết thúc. Tìm được cả mã đứng trước tên môn như `PSUACC421`.
- Bộ lập chỉ mục có **một pool tối đa 10 luồng** tải trang. Các yêu cầu của bộ này bắt đầu cách nhau ít nhất 0,5 giây. Nếu phía trường trả 403/429/503, dừng lượt tải và giãn trước khi thử lại. Không vượt chặn đăng nhập hay CAPTCHA.
- Flask chạy trên Waitress (12 luồng phục vụ web mặc định). Tra cứu theo chỉ mục trong bộ nhớ, không tải lại trang trường khi có người tìm. Bản sao cache JSON được ghi thay thế nguyên tử và giữ lại dữ liệu cũ nếu lượt tải thất bại.
- Mỗi máy chỉ chạy **một tiến trình cập nhật**; không chạy đồng thời `--refresh-once` với web đang chạy. Nếu cần nhiều máy, chuyển phần cập nhật thành một dịch vụ riêng và dùng kho dữ liệu chung; bản này không tự đồng bộ giữa nhiều máy.
- Chỉ lập chỉ mục **tiêu đề và đường dẫn thông báo công khai**. Khi người dùng mở bản xem trước, máy chủ lấy tệp từ thư mục `/uploads/Exam/` trên cổng trường. Tệp được dùng lại trong bộ nhớ tối đa 3 phút, với bộ nhớ đệm 32 MiB. Ứng dụng không ghi danh sách sinh viên vào cache JSON hay chuyển tệp cho dịch vụ xem tài liệu bên ngoài. Tìm trong trang tính được xử lý ngay trên trình duyệt.
- Nếu tiêu đề không ghi lớp, kết quả được xếp riêng. Hãy phân biệt giờ đăng thông báo với giờ thi và đối chiếu thông tin chính thức từ trường hoặc MyDTU.
- Cổng nguồn có thể chặn mạng máy chủ hoặc đổi HTML. “Không thấy” nghĩa là không thấy trong phạm vi dữ liệu đã tải. Khi trường báo lỗi, xem thông báo trạng thái trong web; không tăng số luồng để đi vòng chặn.
- Dùng nội bộ mạng tin cậy: chạy `app.py --host 0.0.0.0` và chỉ mở cổng TCP 8000 cho mạng đó, rồi dùng IP LAN của máy chủ. Nếu đưa ra Internet, dùng reverse proxy HTTPS và giới hạn lượt truy cập; không mở cổng Internet trực tiếp chỉ để chia sẻ.

API: `GET /api/search?q=CR+250+C`. `GET /health` cho biết đã có dữ liệu hay chưa. Kiểm thử: `python -m unittest -v` trong môi trường đã cài dependencies.

Nguồn dữ liệu: https://pdaotao.duytan.edu.vn/EXAM_LIST/Default.aspx?lang=VN  
Tài liệu Waitress: https://flask.palletsprojects.com/en/stable/deploying/waitress/
