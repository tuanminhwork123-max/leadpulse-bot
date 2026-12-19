# Ghi Chú Học Tập — LeadPulse Automator (Tiếng Việt)

Tài liệu này tóm tắt các kỹ thuật thực chiến được áp dụng trong dự án **LeadPulse Automator** (Async Scraper + Hybrid Scoring + SQLite Deduplication + Formula-Safe CSV + Telegram Bot) cùng 5 câu hỏi thường gặp khi phỏng vấn / call trực tiếp với khách hàng Upwork.

---

## 1. Async Scraping với `httpx.AsyncClient` & `asyncio.gather`

Trong `app/scraper.py`, thay vì gọi từng nguồn dữ liệu tuần tự bằng `requests.get()` (blocking — nếu có 10 nguồn, mỗi nguồn mất 2 giây thì tổng thời gian lên tới 20 giây), hệ thống dùng:

- **`httpx.AsyncClient(timeout=8.0)`**: Chia sẻ connection pool và đặt giới hạn timeout rõ ràng để không bao giờ treo worker khi một website nguồn phản hồi chậm.
- **`asyncio.gather(..., return_exceptions=True)`**: Chạy song song tất cả các request mạng cùng lúc. Nếu một RSS/JSON feed bị lỗi 404, 500 hoặc timeout, lỗi được cô lập trong hàm `_fetch_remote_source()` và trả về `[]` thay vì làm sập toàn bộ chu kỳ quét.
- **Parser chịu lỗi (Defensive Parsing)**:
  - `parse_rss_xml` dùng `xml.etree.ElementTree`, bắt `ET.ParseError` và bỏ qua các `<item>` thiếu `title` hoặc `link`.
  - `parse_html_board` dùng `BeautifulSoup(..., "html.parser")`, cho phép thiếu các trường tùy chọn như `budget`, `summary`, `published_at`.
  - `parse_json_feed` bắt `json.JSONDecodeError` và kiểm tra kiểu `dict`/`list`.

---

## 2. Chống Trùng Lặp Tuyệt Đối bằng SQLite + SHA-256 Canonical URL Hash

Một bài toán kinh điển của bot săn lead là: *chạy cron mỗi 15 phút nhưng không được lưu trùng lead và càng không được spam tin nhắn Telegram nhiều lần cho cùng một job*.

Cách `app/scorer.py` và `app/storage.py` giải quyết:

1. **Chuẩn hóa URL (`normalize_url`)**:
   - Đưa `scheme` và `domain` về chữ thường (`HTTPS://Example.COM/job/` -> `https://example.com/job`).
   - Loại bỏ các tham số tracking như `utm_source`, `utm_medium`, `utm_campaign`, `ref` và sắp xếp lại query params còn lại.
   - Bỏ dấu `/` thừa ở cuối đường dẫn và bỏ `#fragment`.
2. **Băm SHA-256 (`compute_url_hash`)**: Tạo chuỗi hash cố định 64 ký tự từ canonical URL.
3. **Ràng buộc ở tầng Database (`url_hash TEXT UNIQUE NOT NULL`) + `INSERT OR IGNORE`**:
   - Nếu `cursor.rowcount == 1`: Lead mới hoàn toàn -> đưa vào danh sách kích hoạt Telegram alert (nếu `priority == "HIGH"`).
   - Nếu `cursor.rowcount == 0`: Lead đã từng tồn tại -> tăng bộ đếm `duplicate_count` và bỏ qua việc gửi alert.
   - Ưu điểm: Hoạt động **idempotent** (chạy 1 lần hay 100 lần đều không tạo dữ liệu rác) và không bị race condition nhờ constraint ở mức SQLite.

---

## 3. Phòng Chống CSV Formula Injection (An Toàn cho Excel & Google Sheets)

Khi scrape tiêu đề hoặc mô tả job từ internet rồi xuất ra CSV để khách hàng mở bằng Excel / Google Sheets, kẻ tấn công có thể chèn chuỗi bắt đầu bằng `=`, `+`, `-`, `@` (ví dụ: `=HYPERLINK(...)` hoặc `=cmd|' /C calc'!A0`). Khi người dùng mở file CSV, Excel/Sheets có thể thực thi công thức độc hại.

Trong `app/notifier.py`, hàm `_sanitize_csv_cell()` kiểm tra:
- Nếu giá trị (hoặc giá trị sau khi bỏ khoảng trắng đầu) bắt đầu bằng `=`, `+`, `-`, `@`, `\t`, `\r`, hệ thống tự động thêm dấu nháy đơn `'` ở đầu (ví dụ `'=cmd...`).
- Excel và Google Sheets sẽ hiểu ô đó là **văn bản thuần (plain text)** thay vì công thức, đồng thời giữ nguyên cấu trúc chuẩn RFC-4180 (`csv.writer` với `lineterminator="\r\n"`).

---

## 4. Telegram Bot API & Graceful Degradation (Dry-Run Preview)

- Khi có `TELEGRAM_BOT_TOKEN` và `TELEGRAM_CHAT_ID`, `dispatch_alert()` gửi HTTP POST JSON tới:
  `https://api.telegram.org/bot<TOKEN>/sendMessage` với `parse_mode="HTML"` và `disable_web_page_preview=True`.
- **Xử lý lỗi an toàn**: Nếu token sai (`401`), Telegram lỗi (`500`), hoặc mất mạng (`httpx.HTTPError`), hàm KHÔNG `raise` exception mà ghi nhận `status="failed_http_401"` / `"failed_network"` vào bảng `alerts` để đội vận hành theo dõi.
- **Chế độ Dry-Run Preview**: Khi chưa cấu hình secret (lúc demo cho khách hàng hoặc chạy local), hệ thống vẫn format đúng thẻ HTML (đã escape bằng `html.escape`) và trả về `mode="dry_run_preview"` để hiển thị ngay khung chat Telegram mẫu trên Dashboard.
- **Unit test không phụ thuộc mạng thật**: Dùng thư viện `respx` để mock phản hồi `200`, `401`, `500` của Telegram API trong `tests/test_leadpulse.py`.

---

## 5. 5 Câu Hỏi Thường Gặp Khi Call Với Khách Hàng Upwork (Kèm Cách Trả Lời)

### Q1: "Nếu nguồn tin (website/RSS) thay đổi giao diện HTML hoặc tạm thời bị lỗi 503 thì bot có bị chết không?"
> **Trả lời:** Không. Mỗi nguồn được chạy tách biệt trong `asyncio.gather(..., return_exceptions=True)` với timeout 8 giây và parser có cơ chế bỏ qua từng mục lỗi. Nếu 1 trong 10 nguồn bị sập, 9 nguồn còn lại vẫn chạy bình thường, dữ liệu cũ không bị mất, và ta chỉ cần cập nhật CSS selector ở một hàm duy nhất trong `scraper.py`.

### Q2: "Làm sao đảm bảo team sales không bị spam tin nhắn Telegram cho cùng một khách hàng tiềm năng?"
> **Trả lời:** Hệ thống chuẩn hóa URL (loại bỏ `utm_*`, `ref`, dấu `/` cuối), băm SHA-256 và khóa `UNIQUE` trực tiếp trong SQLite (`INSERT OR IGNORE`). Chỉ những lead có `rowcount == 1` (lần đầu xuất hiện) VÀ đạt ngưỡng `min_alert_score` mới được đẩy vào hàng đợi Telegram.

### Q3: "Tại sao bạn dùng chấm điểm kết hợp (Deterministic + Optional AI) thay vì đẩy 100% qua ChatGPT/Gemini?"
> **Trả lời:** Chấm điểm deterministic chạy trong vài mili-giây, chi phí bằng 0, giải thích được rõ ràng từng từ khóa khớp và hoạt động ngay cả khi API LLM hết quota. Ta chỉ gọi Gemini (`gemini-2.5-flash`) ở bước làm giàu (enrichment) cho các lead đã vượt vòng lọc sơ bộ — giúp tiết kiệm 70–85% chi phí token và đảm bảo độ trễ thấp.

### Q4: "Team tôi hay đổi tiêu chí tìm khách (ví dụ tuần này tìm FastAPI, tuần sau tìm Shopify/CRM), tôi có phải sửa code không?"
> **Trả lời:** Không cần đụng code. Mọi từ khóa mục tiêu, từ khóa loại trừ và ngưỡng điểm báo động đều lưu trong SQLite và chỉnh trực tiếp ngay trên panel **Alert Filters** của Dashboard. Bấm **Save Filters** là toàn bộ pipeline hiện có tự động tính lại điểm và phân loại ngay lập tức.

### Q5: "Hệ thống này có dễ mở rộng lên chạy tự động mỗi 15 phút hoặc đồng bộ thẳng sang Google Sheets / HubSpot không?"
> **Trả lời:** Rất dễ. Kiến trúc đã tách rõ 4 lớp (`scraper`, `scorer`, `storage`, `notifier`) và có sẵn endpoint `POST /api/scan` cùng `WEBHOOK_URL`. Bạn có thể gắn Render Cron Job / GitHub Actions gọi `POST /api/scan` mỗi 15 phút, hoặc trỏ `WEBHOOK_URL` thẳng vào Zapier / Make / n8n / HubSpot để đồng bộ CRM mà không phải viết lại core pipeline.
