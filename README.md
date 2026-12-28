---
title: ClipDrop Media Downloader
emoji: ⬇️
colorFrom: pink
colorTo: blue
sdk: docker
app_port: 7860
pinned: false
---

# ClipDrop — Multi-Platform Video & Image Downloader

Web tải video, âm thanh và ảnh đa nền tảng có xem trước (thumbnail, thời lượng, dung lượng), tự động chuẩn hóa MP4 (H.264 + AAC), riêng tư từng thiết bị (`sessionStorage`, không lưu lịch sử trên server) và có kiểm soát hàng đợi đa thiết bị.

## Chạy ở máy (Localhost)

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```

Mở trình duyệt tại: `http://127.0.0.1:8000`

## Chạy kiểm thử

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

## Deploy 24/24 miễn phí

### Cách 1: Hugging Face Spaces (16 GB RAM Free, không cần thẻ) + UptimeRobot 24/7
1. Tạo Space mới trên `huggingface.co/new-space` → chọn SDK **Docker (Blank)**.
2. Đẩy toàn bộ thư mục dự án lên repo của Space (file `README.md` và `Dockerfile` đã cấu hình sẵn `app_port: 7860`).
3. Truy cập trực tiếp tại `https://<username>-<space>.hf.space`.
4. Tạo 1 monitor miễn phí trên `uptimerobot.com` ping `https://<username>-<space>.hf.space/api/health` mỗi 15 phút để hoạt động liên tục 24/24.

### Cách 2: Kết hợp thêm tên miền Google Firebase Hosting (`.web.app`)
1. Deploy Backend theo Cách 1 để có URL `https://<username>-<space>.hf.space`.
2. Deploy thư mục `public/` lên Firebase Hosting (`npx firebase-tools login` → `npx firebase-tools deploy --only hosting`).
3. Cấu hình URL Backend trong nút bánh răng trên web (hoặc đặt mặc định trong `public/app.js`).
