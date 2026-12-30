# vGeoInt (Python / PyQGIS)

Bản viết lại của vGeoInt_v2 (C++) bằng Python + PyQGIS (QGIS 4, Qt6). Gồm 3 app: **vGeoInt** (chính), **vGeoCatalog**, **vGeoEngine**.

## Cài từ đầu trên máy Windows mới

Yêu cầu: Windows 10/11 64-bit, khoảng 10 GB trống (15 GB nếu dùng AI). Không cần Visual Studio, OSGeo4W,
Python hay OpenCV cài sẵn: mọi thứ (QGIS, Qt, GDAL, OpenCV...) được Pixi tải vào thư mục `.pixi/` của repo.

### 1. Cài Git và Pixi

Mở **PowerShell** và chạy:

```powershell
winget install --id Git.Git -e
winget install --id prefix-dev.pixi -e
```

Không có `winget` thì tải Git ở https://git-scm.com/download/win và cài Pixi bằng
`iwr -useb https://pixi.sh/install.ps1 | iex`.

**Đóng PowerShell và mở lại** để nhận PATH mới, rồi kiểm tra:

```powershell
git --version
pixi --version
```

Tuỳ chọn: ổ C ít chỗ thì đặt bộ đệm tải của Pixi sang ổ khác (mở lại PowerShell sau khi đặt):

```powershell
setx PIXI_CACHE_DIR D:\pixi-cache
```

### 2. Tải code

```powershell
cd D:\
git clone https://github.com/phamhuuhoang99/vGeoInt_py.git
cd vGeoInt_py
```

### 3. Cài môi trường và chạy

```powershell
pixi install          # lần đầu tải ~2 GB (QGIS, Qt, GDAL, OpenCV...) vào .pixi\
pixi run check-env    # kiểm tra môi trường + build icon (.rcc)
pixi run app          # app chính vGeoInt
```

Các lệnh khác:

```powershell
pixi run catalog      # vGeoCatalog (lưu bằng một tệp, không cần cài thêm)
pixi run engine       # vGeoEngine  (dữ liệu trong một tệp, xem bước 5)
pixi run test         # chạy test
pixi run build-resources   # build lại icon sau khi sửa resources\*.qrc
```

Luôn chạy các lệnh `pixi` trong thư mục `vGeoInt_py` (nơi có `pixi.toml`). Log và lỗi crash được ghi vào
`logs\<app>_log.txt` và `logs\<app>_crash.txt`.

### 4. Dữ liệu không có trong git (tuỳ chọn)

Các thư mục sau quá lớn nên không có trong git. Lấy từ máy/app cũ:

| Thư mục | Nội dung | Cần cho |
|---|---|---|
| `models\` | model AI (`vGeoInt_v2\models` của app cũ) | các chức năng AI |
| `models_extra\` | model thêm sau, ví dụ `ship_sentinel1_ai2.pth` (122 MB: file `best.pth` của mô hình phát hiện tàu Sentinel-1 `3dff445` trong https://github.com/allenai/vessel-detection-sentinels) | Giám sát biển (tùy chọn), nhận diện tòa nhà |
| `models_extra\water_s2_unetpp_b4.pth` | 84 MB: file `model.pth` của https://huggingface.co/giswqs/s2-water-unetplusplus-efficientnet-b4 (CC BY 4.0), đổi tên | Tách mặt nước |
| `data\catalog\` | bản đồ nền (`vGeoCatalog\data` của app cũ: `Data.shp`, `Data.ras`...) | vGeoCatalog |

Có thể copy vào, hoặc tạo junction tới thư mục sẵn có (trong `cmd`):

```bat
mklink /J models D:\vGeoInt_v2\vGeoInt_v2\models
mklink /J data\catalog D:\vGeoInt_v2\vGeoInt_v2\vGeoCatalog\data
```

Hoặc đặt biến môi trường `VGEOINT_MODELS_DIR` / `VGEOINT_CATALOG_DATA` trỏ tới các thư mục đó.

Phần AI chạy trong môi trường riêng (PyTorch, ultralytics... vài GB):

```powershell
pixi install -e ai
```

### 5. Dữ liệu của vGeoCatalog / vGeoEngine

Không cần cài database. Dữ liệu nằm trong tệp SQLite ở `Documents\vGeoInt`, người dùng không phải chọn gì. Hai tệp có sẵn
(`resources\database`) đi kèm bộ cài, lần chạy đầu được chép sang đó; cài bản mới hay gỡ cài đặt không đụng tới:

- **vGeoCatalog**: `kho_anh.sqlite`.
- **vGeoEngine**: `doi_tuong.sqlite`. Có sẵn dữ liệu của bộ cài cũ:
  nhóm/loại/kiểu đối tượng, 17 đối tượng, 438 ảnh nhỏ, 28 video, 164 tài liệu.
  Mở thẳng, không cần đăng nhập. Muốn mở ảnh/video/tài liệu gốc thì cần thư mục `vGeoInt_DB` của bộ cài cũ.

Nút **Sao lưu** của vGeoEngine:

- Tự sao lưu mỗi ngày (giữ 30 bản) và trước khi xóa, gộp, khôi phục (20 bản mỗi loại) vào `Documents\vGeoInt\SaoLuu`.
- *Lấy lại phần đã mất*: chọn những mục lỡ xóa, dữ liệu mới giữ nguyên. *Khôi phục toàn bộ*: về đúng như lúc sao lưu.
- *Gộp tệp của máy khác*: so theo tên và vị trí (nhóm, loại, kiểu, đối tượng), không theo số id. Mục mới được thêm vào, chỗ
  khác nhau thì hỏi. Đối tượng bị đổi tên trên một máy được coi là đối tượng mới. Tệp gốc của ảnh, video, tài liệu phải
  chép riêng.

Đưa sang máy khác thì chép tệp. Không để nhiều máy cùng ghi vào một tệp. Tệp không mã hóa: ai chép được tệp thì đọc được.

Bản cũ dùng PostgreSQL: commit `eb194a9` là bản cuối chép được dữ liệu từ PostgreSQL sang tệp.

### Lỗi thường gặp

- `pixi : The term 'pixi' is not recognized`: chưa mở lại PowerShell sau khi cài Pixi.
- `could not find pixi.toml`: đang đứng sai thư mục, `cd` vào `vGeoInt_py`.
- Không thấy icon trên toolbar: chạy `pixi run build-resources`.
- Chức năng AI báo thiếu môi trường / model: chạy `pixi install -e ai` và kiểm tra thư mục `models\` (bước 4).

## Cấu trúc

- `src/vgeoint/app|catalog|engine`: code 3 app
- `src/vgeoint/ai/scripts`: các script AI (chạy subprocess)
- `ui/`: file Qt Designer gốc, dùng lại nguyên vẹn
- `resources/`: icon/ảnh, `.qrc` được compile thành `.rcc` lúc chạy (`pixi run build-resources`)

## Môi trường AI

Các dialog AI chạy script trong `src/vgeoint/ai/scripts` bằng python của môi trường `ai`
(`vgeoint.ai.runner.ScriptRunner`), model lấy từ `models/` (xem bước 4 ở trên).

**GPU:** môi trường `ai` dùng PyTorch bản CUDA 12.8 (thư viện CUDA đi kèm, không cần cài CUDA Toolkit).
Mỗi lần chạy, script thử một phép tính nhỏ trên GPU (`vgeoint/ai/scripts/_device.py`):

| Máy | Kết quả |
|---|---|
| Card NVIDIA từ GTX 900 tới RTX 50, driver ≥ 528 | Chạy bằng GPU, log: `[OK] Dùng GPU: ...` |
| Không có card NVIDIA, card AMD/Intel | Chạy bằng CPU, log: `Không có GPU NVIDIA dùng được` |
| Driver NVIDIA quá cũ | Chạy bằng CPU, log ghi lý do; cập nhật driver để dùng GPU |
| Card quá cũ/quá mới so với bản PyTorch | Chạy bằng CPU, log: `GPU không chạy được với bản PyTorch này` |

Máy không có GPU NVIDIA mà cần `pixi install -e ai`: đặt `CONDA_OVERRIDE_CUDA=12.8` trước khi cài
(bộ cài `vGeoInt-AI-Setup` không cần).

Test chạy model thật: `pixi run pytest -m slow`.

## Đóng gói bộ cài (Windows)

Cần Inno Setup 6 (`C:\Program Files (x86)\Inno Setup 6\ISCC.exe`).

```bash
pixi run -e package package          # dist/vGeoInt-Setup-<version>.exe   (~0,9 GB)
pixi run -e package package --ai     # dist/vGeoInt-AI-Setup-<version>.exe (PyTorch GPU: môi trường ~8,5 GB khi cài)
pixi run -e package package --all    # cả hai
```

- **vGeoInt-Setup**: 3 app + môi trường QGIS (`pixi-pack` môi trường `runtime`) + bản đồ nền vGeoCatalog.
  Cài cho người dùng hiện tại (không cần quyền admin), tạo shortcut vGeoInt / vGeoCatalog / vGeoEngine.
  Khi cài, `pixi-unpack` giải nén môi trường vào `<thư mục cài>\env` và `make_launch_env.py` ghi lại
  biến môi trường; shortcut chạy `env\pythonw.exe launcher.pyw <module>`.
- **vGeoInt-AI-Setup**: môi trường `ai` + thư mục `models/`, tự cài vào thư mục của vGeoInt đã cài
  (`envs\ai`, `models`). Không cài gói này thì các chức năng AI báo "Chưa cài gói AI".
- Máy đích không cần Python, OSGeo4W hay Visual Studio. Dữ liệu của vGeoCatalog và vGeoEngine
  nằm trong tệp, không cần server (bước 5).
