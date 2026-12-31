"""An (i) button next to the input of the processing dialogs (not in the C++ app): clicking it shows what
"Dữ liệu đầu vào" the tool needs.

The notes live here, by dialog class name, so they can be read and corrected in one place; MainController
adds the button to every dialog it opens (`add_input_note`).
"""

from qgis.PyQt.QtCore import QPoint, QSize, Qt
from qgis.PyQt.QtWidgets import (
    QAbstractSpinBox, QBoxLayout, QComboBox, QDialog, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLayout, QLineEdit, QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from vgeoint.common.utils import get_icon

BUTTON_OBJECT_NAME = "inputInfoBtn"
POPUP_STYLE = (
    "QFrame#inputNotePopup { background: #eef6fc; border: 1px solid #8fb8d8; border-radius: 4px; }"
    " QLabel { color: #1d3b53; }"
)

# class name -> list of lines (HTML allowed). Keep each line short: what to give, and what it must be like.
INPUT_NOTES: dict[str, list[str]] = {
    # ---- Hiển thị
    "ColorCompositeDialog": [
        "1 lớp ảnh raster trong dự án (kể cả lớp đang tắt), có từ 2 kênh trở lên (ảnh đa phổ).",
        "Chọn kênh cho R, G, B (cần ít nhất 1 kênh); ảnh đang hiển thị xám/giả màu được chuyển sang tổ hợp màu RGB.",
        "Chỉ đổi cách hiển thị, không tạo file mới.",
    ],
    "BandMathDialog": [
        "Một hoặc nhiều lớp raster mở từ file (GeoTIFF...); kênh được gọi là <i>tên_lớp@k&lt;số kênh&gt;</i> "
        "(lớp trùng tên được đánh số <i>tên_2</i>, <i>tên_3</i>...).",
        "Biểu thức phải dùng ít nhất một kênh; các lớp được dùng phải <b>cùng hệ tọa độ</b>. Kết quả phủ vùng hợp "
        "của các lớp đó, độ phân giải mịn nhất.",
        "Kết quả: 1 ảnh GeoTIFF (.tif) số thực Float32; chia cho 0 hay vùng không dữ liệu thành nodata.",
    ],
    "BrightnessContrastDialog": [
        "1 lớp ảnh raster trong dự án (mọi loại ảnh, kể cả lớp đang tắt); chỉ đổi cách hiển thị, không tạo file mới.",
        "Kéo thanh trượt để xem trước; <b>Xác nhận/Đồng ý</b> giữ thay đổi, <b>Hủy</b> trả lại như cũ.",
    ],
    # ---- Công cụ
    "ImageFilterDialog": [
        "1 lớp ảnh raster trên bản đồ và 1 kênh của nó: 8 bit, 16 bit (Sentinel-2, Landsat...) hoặc số thực.",
        "Lọc làm mịn (Trung bình, Trung vị, Gaussian) giữ nguyên kiểu và giá trị; lọc biên ra Float32 "
        "(ảnh 8 bit: 8 bit); Canny ra ảnh 0/255. Vùng không có dữ liệu được giữ nguyên.",
        "Kết quả: 1 ảnh GeoTIFF (.tif), giữ nguyên tọa độ.",
    ],
    "ImageSplitDialog": [
        "1 lớp ảnh raster trên bản đồ có <b>từ 2 kênh</b> trở lên, và thư mục lưu kết quả (tự tạo nếu chưa có).",
        "Tên file mặc định theo tên kênh trong ảnh (vd. <i>ảnh-B02</i>); tên không được trùng nhau hay chứa "
        "<i>\\ / : * ? \" &lt; &gt; |</i>.",
        "Kết quả: mỗi kênh một file .tif (giữ kiểu dữ liệu, tọa độ, tên kênh và giá trị nodata).",
    ],
    "ImageConcatenatingDialog": [
        "Danh sách các lớp raster trên bản đồ, theo thứ tự kênh mong muốn (dùng nút lên/xuống).",
        "Các ảnh phải <b>cùng vùng phủ và hệ tọa độ</b>; ảnh khác độ phân giải được lấy mẫu lại theo ảnh đầu tiên.",
        "Kết quả: 1 ảnh GeoTIFF (.tif) nhiều kênh theo thứ tự danh sách, kiểu dữ liệu đủ chứa mọi kênh "
        "(ví dụ Byte + UInt16 → UInt16).",
    ],
    "ColorSpaceConvertionDialog": [
        "1 lớp ảnh raster; chọn kênh cho từng thành phần (R, G, B…), tự chọn theo tên kênh B04/B03/B02, red/green/blue.",
        "Ảnh RGB 16 bit / số thực (Sentinel-2, Landsat, PlanetScope) được kéo giãn 2–98% về 8 bit; ảnh HSV, HLS, "
        "IHS, Lab, CMYK phải là ảnh 8 bit do công cụ này tạo ra. CMYK → RGB cần 4 kênh.",
        "Kết quả: GeoTIFF 8 bit, kênh theo thứ tự tên (HSV → H, S, V). Thang: H của HSV/HLS 0–179 (= 0–360°), "
        "H của IHS 0–255; Lab: L×2,55, a và b +128; CMYK 0–255 = 0–100% mực.",
    ],
    "ImageEnhancementDialog": [
        "1 lớp ảnh raster mở từ file trên máy (mọi kiểu dữ liệu, cả lớp đang tắt); chọn các kênh cần tăng cường. "
        "Xử lý từng kênh, dùng được với ảnh lớn (cảnh Sentinel-2 đủ kênh).",
        "Kết quả: GeoTIFF 8 bit (.tif), mỗi kênh đã chọn một kênh, giữ tọa độ, tên kênh ghi kênh gốc và phương pháp. "
        "Không được trùng ảnh đầu vào hay một lớp đang mở trên bản đồ.",
    ],
    "PcaDialog": [
        "1 lớp ảnh raster mở từ file trên máy (cả lớp đang tắt), chọn <b>ít nhất 2 kênh</b>.",
        "Kết quả: ảnh các thành phần chính PC1…PCk (float32) và bảng thống kê .csv.",
    ],
    "ChangeDetectionDialog": [
        "2 lớp raster khác nhau: ảnh <b>trước</b> và ảnh <b>sau</b>; chỉ dùng <b>kênh 1</b> của mỗi ảnh.",
        "Hai ảnh nên cùng khu vực, hệ tọa độ và cùng loại (cùng cảm biến / cùng kênh).",
    ],
    "MotionDetectionDialog": [
        "2 ảnh Sentinel-2 L2A (trước / sau), mỗi ảnh <b>10 kênh</b> theo thứ tự B2, B3, B4, B5, B6, B7, B8, B8A, B11, B12.",
        "Hai ảnh cùng khu vực, cùng lưới pixel. Lấy ảnh đúng chuẩn: <i>Tải ảnh miễn phí › Sentinel-2 › 10 kênh cho "
        "Phát hiện biến động</i> (có kèm lớp mây SCL để loại mây).",
    ],
    "ObjectTrackingDialog": [
        "1 file video (.mp4, .avi, .mov, .mkv, .wmv), ví dụ video vệ tinh / UAV quay phương tiện; và thư mục lưu kết quả.",
        "Xử lý tối đa 300 khung hình đầu. Kết quả: video có khung và mã theo dõi đối tượng.",
    ],
    "ShipDetectionDialog": [
        "1 ảnh vệ tinh (lớp trên bản đồ hoặc chọn file: .tif, .jpg, .png, .jp2, .img, .vrt).",
        "Ảnh PlanetScope 4 hoặc 8 kênh (16 bit, có tọa độ) được nhận tự động; ảnh khác đọc như ảnh màu RGB 8 bit.",
        "Ảnh GeoTIFF có tọa độ → kết quả Shapefile; ảnh thường → ảnh .jpg có khung tàu.",
    ],
    "ShipTrackingDialog": [
        "1 thư mục ảnh/video chụp <b>nhiều thời điểm</b> (.tif, .png, .jpg, .img, .mp4...), hoặc mỗi thời điểm một thư mục con.",
        "Ngày lấy từ tên file/thư mục: dd-mm-yyyy, yyyy-mm-dd hoặc dd-mm. Ảnh có tọa độ cho vị trí thật.",
    ],
    "VehicleTrackingDialog": [
        "1 thư mục ảnh chụp liên tiếp (UAV/vệ tinh: .tif, .jpg, .png), tên file chứa thời gian chụp, "
        "ví dụ <i>20260328_162146_477_DJI_0260_V.JPG</i>.",
        "Ảnh GeoTIFF có tọa độ cho khoảng cách và vận tốc thật; ảnh thường tính theo pixel.",
    ],
    "BuildingSegmentationDialog": [
        "1 ảnh vệ tinh / UAV độ phân giải cao (khoảng 0,3–1,5 m/pixel) trên bản đồ; dùng kênh 1-2-3 (RGB).",
        "Ảnh có tọa độ → kết quả mặt nạ nhà và Shapefile đa giác nhà đúng vị trí.",
    ],
    "WaterExtractionDialog": [
        "1 ảnh Sentinel-2 L2A có đủ 6 kênh <b>B2, B3, B4, B8, B11, B12</b>; ảnh 3 kênh màu không dùng được.",
        "Lấy ảnh: <i>Tải ảnh miễn phí › Sentinel-2 › 10 kênh cho Phát hiện biến động</i>.",
        "Chỉ cần một phần ảnh: chọn <i>Khu vực › Chọn khu vực trong ảnh</i>, rồi vẽ hình chữ nhật trên bản đồ.",
        "Ruộng ngập nước và bãi bồi ướt cũng được tính là mặt nước. Chưa thử với ảnh nhiều mây.",
    ],
    "TankDetectionDialog": [
        "1 ảnh màu RGB 8 bit (vệ tinh / UAV) trên bản đồ.",
        "Ảnh GeoTIFF có tọa độ → kết quả Shapefile; ảnh thường → ảnh .jpg có khung.",
    ],
    "ImageBlendingDialog": [
        "2 ảnh khác nhau cùng khu vực: ảnh <b>toàn sắc (PAN, 1 kênh)</b> và ảnh <b>đa phổ (MS)</b>, từ lớp "
        "trên bản đồ (cả lớp đang tắt) hoặc file.",
        "Ảnh MS khác độ phân giải / lưới với PAN được tự nắn về lưới PAN (OTB Superimpose); hai ảnh phải chồng "
        "lên nhau. Cần cài Orfeo Toolbox (OTB).",
        "Kết quả: GeoTIFF (.tif) cùng kiểu dữ liệu với ảnh MS, độ phân giải của PAN; không được trùng ảnh đầu "
        "vào hay một lớp đang mở.",
    ],
    "MetadataViewerDialog": [
        "Lớp đang chọn trong danh sách lớp (raster hoặc vector).",
    ],
    "AutoClassificationDialog": [
        "1 ảnh Sentinel-2 <b>10 kênh</b> (B2, B3, B4, B5, B6, B7, B8, B8A, B11, B12), như ảnh của Phát hiện biến động.",
        "Lấy ảnh: <i>Tải ảnh miễn phí › Sentinel-2 › 10 kênh cho Phát hiện biến động</i>.",
    ],
    "IntelReportDialog": [
        "Ít nhất 1 lớp kết quả phát hiện (điểm hoặc đa giác) trên bản đồ: tàu thuyền, xe tăng, máy bay, tòa nhà, quỹ đạo...",
        "Hoặc kết quả của Đường cơ động, Bãi đáp trực thăng, Nhiều điểm đứng chân, Phân tích địa hình đang có trên bản đồ.",
        "Loại, vị trí, độ tin cậy lấy tự động từ lớp; bỏ dấu tích ở mục tiêu báo nhầm, sửa được loại và ghi chú.",
        "Tờ bản đồ dùng ảnh và các lớp đang bật, trừ ảnh nền trực tuyến. Kết quả: DOCX, PDF và ảnh PNG.",
    ],
    # ---- Tải ảnh
    "GoogleEarthEngineDialog": [
        "Tài khoản Google đã đăng ký Earth Engine và mã dự án Google Cloud.",
        "Vùng quan tâm (khung nhìn bản đồ, phạm vi lớp, hoặc vẽ trên bản đồ), thời gian, % mây; tối đa khoảng 48 MB/lần.",
    ],
    "FreeImageryDialog": [
        "Không cần tài khoản. Chọn bộ dữ liệu, tổ hợp kênh, khoảng thời gian, % mây.",
        "Vùng quan tâm: khung nhìn bản đồ, phạm vi một lớp, hoặc vẽ hình chữ nhật trên bản đồ.",
    ],
    "SeaMonitorDialog": [
        "Khu vực biển (tối đa 80 × 80 km): khung nhìn bản đồ, phạm vi một lớp, hoặc vẽ hình chữ nhật; và khoảng thời gian.",
        "Không cần tài khoản, cần Internet: ảnh Sentinel-1 (radar) và Sentinel-2 được tự tải về.",
        "Mô hình AI cho ảnh Sentinel-1 là tùy chọn, cần gói AI và file <i>ship_sentinel1_ai2.pth</i>.",
        "Chỉ tìm tàu lớn (từ khoảng 100 m). Kết quả từng ngày đưa được sang Lập báo cáo tin.",
    ],
    "WatchesDialog": [
        "Khu vực, loại ảnh và tùy chọn lấy từ hộp thoại giám sát tương ứng: bấm “Theo dõi định kỳ...” trong hộp thoại đó.",
        "Không cần tài khoản, cần Internet và phần mềm đang mở lúc đến hạn; nếu đang tắt thì kiểm tra bù khi mở lại.",
        "Kết quả lưu trong thư mục của từng khu vực; lần có thay đổi được giữ lại, lần không có gì mới chỉ giữ 3 lần gần nhất.",
    ],
    "YearlyImagesDialog": [
        "Khu vực tối đa 30 × 30 km và ít nhất 2 năm, từ năm 2016 (năm đầu có ảnh Sentinel-2 miễn phí nét 10 m).",
        "Không cần tài khoản, cần Internet: mỗi năm tải khoảng 15–30 giây, tùy mạng và khu vực.",
        "Mở lại kết quả đã tải: <i>Mở kết quả cũ</i>, chọn summary.json trong thư mục đã lưu; không cần Internet.",
    ],
    "RegionReportDialog": [
        "Các khu vực trong <i>Giám sát định kỳ</i> đã có kết quả kiểm tra; không tải thêm ảnh.",
        "Chỉ có số liệu của thời gian đã theo dõi. Vệ tinh vài ngày mới chụp lại, nên kỳ 7 ngày có thể chỉ có 1–2 ảnh.",
    ],
    "ConstructionMonitorDialog": [
        "Khu vực đất liền (tối đa 30 × 30 km) và thời gian giám sát từ 2 tháng đến 2 năm, nên chọn một năm.",
        "Không cần tài khoản, cần Internet: ảnh Sentinel-2 (nét 10 m) được tự tải về, kể cả ảnh của năm trước để so sánh.",
        "Trên ruộng, thời gian giám sát nên dài hơn 4 tháng để phân biệt với đất trống giữa hai vụ.",
    ],
    "FireMonitorDialog": [
        "Khu vực đất liền (tối đa 50 × 50 km) và thời gian giám sát, dài nhất một năm.",
        "Không cần tài khoản, cần Internet: điểm cháy của VIIRS, MODIS và ảnh Sentinel-2 được tự tải về.",
        "7 ngày gần nhất dùng VIIRS (375 m); trước đó dùng MODIS (1 km), số liệu ra chậm khoảng 10 đến 20 ngày.",
    ],
    "FloodMonitorDialog": [
        "Khu vực đất liền (tối đa 50 × 50 km), thời gian giám sát và một khoảng thời gian khô để so sánh.",
        "Không cần tài khoản, cần Internet: ảnh radar Sentinel-1 được tự tải về, chụp được qua mây và ban đêm.",
        "Thời gian khô nên ngay trước đợt mưa lũ, dài ít nhất 40 ngày, chưa có ngập.",
        "Kết quả từng ngày đưa được sang Lập báo cáo tin.",
    ],
    "PostsDialog": [
        "Không cần file đầu vào: bấm từng điểm đứng chân trên bản đồ (tối đa 20 điểm), kết quả hiện ngay.",
        "Cần Internet để tải địa hình, không cần tài khoản.",
        "Bản đồ phải có hệ tọa độ (ảnh có tọa độ hoặc bản đồ nền).",
    ],
    "RouteDialog": [
        "Không cần file đầu vào: bấm điểm xuất phát rồi điểm đến trên bản đồ, cách nhau tối đa 60 km.",
        "Cần Internet, không cần tài khoản: địa hình, sông nước, lớp phủ, đường sá và cầu được tự tải về.",
        "Bản đồ phải có hệ tọa độ (ảnh có tọa độ hoặc bản đồ nền).",
        "Muốn đi tránh: đưa kết quả Giám sát ngập lụt, Giám sát cháy hoặc một lớp vùng lên bản đồ, và đánh dấu cầu, đường bị hỏng.",
    ],
    "LandingDialog": [
        "Không cần file đầu vào: bấm vào giữa khu vực trên bản đồ, tìm trong bán kính tối đa 15 km.",
        "Cần Internet, không cần tài khoản: địa hình, lớp phủ, ảnh mới, đường sá, đường dây điện được tự tải về (khoảng 1 phút).",
        "Khoảng trống và độ dốc tối đa: nhập theo quy định cho loại máy bay sử dụng.",
    ],
    "TargetBookDialog": [
        "Ảnh có tọa độ hoặc lớp kết quả phát hiện đang mở: bấm vào mục tiêu trên bản đồ là vào sổ, kèm ảnh cắt tại chỗ.",
        "Khi có ảnh mới: mở ảnh, bấm Thêm ảnh mới, rồi xem từng ảnh và cho biết mục tiêu còn hay không.",
        "Ngày chụp đọc từ tên ảnh (20260415..., 15/04/2026); tên không có ngày thì nhập trong Hồ sơ.",
        "Sổ nằm trong Documents\\SoMucTieu trên máy này, không gửi đi đâu; chép cả thư mục để sao lưu.",
    ],
    "InfrastructureDialog": [
        "Không cần file đầu vào: bấm vào một điểm trên bản đồ, tìm trong bán kính tối đa 50 km.",
        "Cần Internet, không cần tài khoản: tra bản đồ mở OpenStreetMap (khoảng 10 đến 40 giây). Điểm bấm được gửi tới máy chủ này.",
        "Kết quả là những gì cộng đồng đã vẽ, có thể thiếu hoặc cũ; tải trọng cầu phải lấy theo biển báo tại chỗ hoặc cơ quan quản lý.",
    ],
    "CriticalDialog": [
        "Không cần file đầu vào: bấm vào giữa khu vực trên bản đồ, bán kính tối đa 40 km.",
        "Cần Internet hoặc khu vực đã tải trong Bản đồ ngoại tuyến, không cần tài khoản. Điểm bấm được gửi tới máy chủ OpenStreetMap khi dùng Internet.",
        "Phần mềm thử bỏ từng cầu, nút giao rồi tìm đường lại (khoảng 20 giây đến 2 phút). Đây là tính trên bản đồ, không phải lưu lượng xe thật.",
    ],
    "SimilarDialog": [
        "Không cần file đầu vào: bấm vào giữa một nơi đã biết, nên rộng từ khoảng 1 ha. Tìm trong bán kính tối đa 25 km.",
        "Cần Internet, không cần tài khoản: tải đặc trưng mặt đất AlphaEarth của Google (50 đến 200 MB, khoảng 30 giây đến vài phút). Thêm mẫu ở cùng khu vực thì không phải tải lại.",
        "Dữ liệu theo từng năm, chi tiết 10 m (bán kính từ 6 km là 20 m, từ 13 km là 40 m): không thấy xe, tàu, nhà nhỏ hay thay đổi vài tuần gần đây.",
    ],
    "GroundChangeDialog": [
        "Không cần file đầu vào: chọn hai năm (từ 2017 đến năm trước) rồi bấm vào giữa khu vực, bán kính tối đa 25 km.",
        "Cần Internet, không cần tài khoản: tải đặc trưng mặt đất AlphaEarth của Google cho cả hai năm (100 đến 400 MB, khoảng 1 đến vài phút), rồi tự tải ảnh Sentinel-2 của hai năm cho cột ảnh. Đổi một năm thì chỉ tải thêm năm đó.",
        "So cả năm với cả năm, chi tiết 10 m (bán kính từ 6 km là 20 m, từ 13 km là 40 m): để theo dõi từng tháng, dùng Giám sát công trình mới.",
    ],
    "OfflineDialog": [
        "Không cần file đầu vào: phóng bản đồ tới khu vực cần dùng rồi bấm tải. Tải thêm 10 km quanh vùng để các công cụ chạy được cả ở mép.",
        "Lúc tải cần Internet, không cần tài khoản: độ cao Copernicus DEM, lớp phủ ESA WorldCover, đường sá và công trình OpenStreetMap. Vị trí vùng được gửi tới các máy chủ này.",
        "Máy không có mạng: tải ở máy có mạng, bấm Xuất, chép tệp sang rồi bấm Nhập.",
        "Không gồm ảnh vệ tinh: các công cụ giám sát và ảnh nền Google, Esri vẫn cần mạng.",
    ],
    "ImpactDialog": [
        "Kết quả của Giám sát ngập lụt hoặc Giám sát cháy: chọn một lượt trong bảng rồi bấm “Ảnh hưởng...”.",
        "Cần Internet, không cần tài khoản: tra đường sá, công trình của bản đồ mở OpenStreetMap (khoảng 10 đến 60 giây). Vị trí khu vực giám sát được gửi tới máy chủ này.",
        "Khu vực rộng trên 1500 km² thì không tra đường trong khu dân cư.",
    ],
    "UnitListDialog": [
        "Tệp Excel (.xlsx, .xls), .ods hoặc .csv, mỗi dòng một điểm, có cột tọa độ; nên có tên, loại, ghi chú, ngày.",
        "Tọa độ: kinh vĩ độ (thập phân hoặc độ phút giây), VN-2000, UTM (mét) hoặc MGRS; ghi ở một cột hay hai cột đều được.",
        "Nên ghi hệ tọa độ ở tiêu đề, ví dụ VN-2000 múi 48 hoặc kinh tuyến trục 105°00'; không ghi thì phải chọn trong cửa sổ.",
        "Đọc ngay trên máy này, không gửi đi đâu. Tệp gốc không bị sửa.",
    ],
    "BasesDialog": [
        "Không cần file đầu vào: bấm vào giữa khu vực trên bản đồ, tìm trong bán kính tối đa 200 km.",
        "Cần Internet, không cần tài khoản: tra bản đồ mở OpenStreetMap (khoảng 10 đến 30 giây). Điểm bấm được gửi tới máy chủ này.",
        "Kết quả là những nơi cộng đồng đã vẽ, không phải danh sách chính thức; cần đối chiếu với ảnh.",
        "Cột ảnh vệ tinh tự tải từ Esri World Imagery cho những dòng đang nhìn thấy; rê chuột vào ảnh để xem to.",
    ],
    "AccuracyDialog": [
        "Một lớp kết quả phát hiện đang có trên bản đồ (tàu thuyền, xe tăng, máy bay, tòa nhà...) và ảnh của nó.",
        "Không cần nhãn: xem từng kết quả, bấm Đúng hoặc Báo nhầm; bấm lên bản đồ vào chỗ máy bỏ sót, bấm lại để xóa.",
        "Nếu có sẵn nhãn: lớp điểm hoặc đa giác (.gpkg, .shp, .geojson); cột loai hoặc class nếu có nhiều loại.",
        "Nên dùng ảnh chưa đưa vào huấn luyện mô hình, có từ 30 đối tượng trở lên.",
    ],
    "CoordinatesDialog": [
        "Không cần file đầu vào: bấm một điểm trên bản đồ, hoặc gõ tọa độ rồi nhấn Enter.",
        "Gõ được: độ thập phân, độ phút giây, mét (X, Y), MGRS. Bản đồ phải có hệ tọa độ (ảnh có tọa độ hoặc bản đồ nền).",
    ],
    "AlertZonesDialog": [
        "Chọn kết quả, rồi vẽ vùng trên bản đồ: kết quả hiện ngay. Vùng được giữ lại cho lần sau.",
        "Các lần Giám sát biển đã chạy có sẵn trong danh sách. File khác: summary.json, hoặc file điểm của các công cụ quỹ đạo và theo dõi (.shp, .geojson).",
        "Kết quả phải có tọa độ địa lý; ảnh UAV không có tọa độ thì không xét được.",
    ],
    "TerrainDialog": [
        "Khu vực tối đa 100 × 100 km. Độ cao Copernicus 30 m được tự tải về, không cần tài khoản, cần Internet.",
        "Không có Internet: dùng file độ cao (DEM) của bạn, có hệ tọa độ, đơn vị mét.",
        "Phân tích khu vực trước, sau đó mới chọn điểm đứng chân hoặc vẽ đường mặt cắt trên bản đồ.",
    ],
    # ---- Phát hiện đối tượng / quỹ đạo
    "UavTrajectoryDialog": [
        "1 thư mục ảnh UAV chụp liên tiếp (ít nhất 2 ảnh: .tif, .jpg, .png) và thư mục lưu kết quả.",
        "Thời gian chụp lấy từ metadata.txt/.csv trong thư mục hoặc tên file; ảnh không có tọa độ dùng GSD (m/pixel).",
    ],
    "SatelliteTrajectoryDialog": [
        "1 thư mục ảnh PlanetScope SuperDove 8 kênh (<i>*_AnalyticMS_8b.tif</i>), ít nhất 2 thời điểm.",
    ],
    "TankObjectDialog": [
        "1 ảnh vệ tinh / UAV, cả thư mục ảnh, hoặc lớp raster đang chọn (.tif, .jpg, .png, .bmp).",
        "GeoTIFF có tọa độ → kết quả đa giác trên bản đồ (GeoJSON, Shapefile); ảnh thường tính theo pixel.",
    ],
    "AircraftObjectDialog": [
        "1 ảnh vệ tinh / UAV, cả thư mục ảnh, hoặc lớp raster đang chọn (.tif, .jpg, .png, .bmp).",
        "GeoTIFF có tọa độ → kết quả đa giác trên bản đồ (GeoJSON, Shapefile); ảnh thường tính theo pixel.",
    ],
}


class NotePopup(QFrame):
    """The note, shown under the (i) button; closes on the next click anywhere."""

    def __init__(self, html: str, parent: QWidget):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("inputNotePopup")
        self.setStyleSheet(POPUP_STYLE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.label = QLabel(html, self)
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setFixedWidth(460)
        layout.addWidget(self.label)


# class name -> the input widget the (i) button goes after: attribute name, or "edits:<key>" for the
# dialogs that keep their path fields in a dict. Without an entry: the first combo box / path field.
ANCHORS: dict[str, str] = {
    "ColorCompositeDialog": "rasterLayerCbx", "BandMathDialog": "bandLswg",
    "BrightnessContrastDialog": "rasterLayerCbx", "ImageFilterDialog": "rasterLayerCbx",
    "ImageSplitDialog": "rasterLayerCbx", "ImageConcatenatingDialog": "rasterLayerCbx",
    "ColorSpaceConvertionDialog": "rasterLayerCbx", "ImageEnhancementDialog": "layer_combo",
    "PcaDialog": "layer_combo", "ChangeDetectionDialog": "beforeRasterLayerCbx",
    "MotionDetectionDialog": "beforeRasterLayerCbx", "ObjectTrackingDialog": "videoPathLedr",
    "ShipDetectionDialog": "inputLayerComboBox", "ShipTrackingDialog": "inputDirLineEdit",
    "VehicleTrackingDialog": "inputDirLineEdit", "BuildingSegmentationDialog": "inputLayerComboBox",
    "WaterExtractionDialog": "inputLayerComboBox",
    "TankDetectionDialog": "inputLayerComboBox", "ImageBlendingDialog": "pan_layer_combo",
    "AutoClassificationDialog": "inputLayerComboBox", "GoogleEarthEngineDialog": "dataset_combo",
    "FreeImageryDialog": "dataset_combo", "UavTrajectoryDialog": "edits:input_dir",
    "SatelliteTrajectoryDialog": "edits:input_dir", "TankObjectDialog": "edits:source",
    "AircraftObjectDialog": "edits:source",
    "IntelReportDialog": "image_combo", "SeaMonitorDialog": "area_edit",
    "ConstructionMonitorDialog": "area_edit",
    "FireMonitorDialog": "area_edit", "FloodMonitorDialog": "area_edit", "TerrainDialog": "source_combo",
    "AlertZonesDialog": "source_combo", "WatchesDialog": "remove_btn",
    "RegionReportDialog": "details_check", "YearlyImagesDialog": "area_edit",
    "CoordinatesDialog": "go_btn", "RouteDialog": "slope_spin", "LandingDialog": "size_spin", "AccuracyDialog": "source_combo", "TargetBookDialog": "images_btn", "BasesDialog": "radius_spin", "InfrastructureDialog": "radius_spin", "CriticalDialog": "radius_spin", "SimilarDialog": "radius_spin", "GroundChangeDialog": "radius_spin", "OfflineDialog": "name_edit", "ImpactDialog": "details_btn", "UnitListDialog": "details_btn", "PostsDialog": "target_spin",
}


def note_html(lines: list[str]) -> str:
    items = "".join(f"<li>{line}</li>" for line in lines)
    return f"<b>Dữ liệu đầu vào</b><ul style='margin:2px 0 0 -24px'>{items}</ul>"


def _is_input(widget: QWidget) -> bool:
    if isinstance(widget, QComboBox):
        return True
    # the line edits inside spin boxes / combo boxes are not inputs of their own
    return isinstance(widget, QLineEdit) and not isinstance(widget.parentWidget(), (QAbstractSpinBox, QComboBox))


def find_input(dialog: QDialog) -> QWidget | None:
    """The data input of the dialog (ANCHORS), else the first combo box / path field in tab order."""
    name = ANCHORS.get(type(dialog).__name__)
    if name:
        if name.startswith("edits:"):
            widget = getattr(dialog, "edits", {}).get(name.split(":", 1)[1])
        else:
            widget = getattr(dialog, name, None)
        if isinstance(widget, QWidget):
            return widget
    widget = dialog.nextInFocusChain()
    while widget is not None and widget is not dialog:
        if _is_input(widget) and dialog.isAncestorOf(widget):
            return widget
        widget = widget.nextInFocusChain()
    return None


def _find_layout(layout: QLayout, widget: QWidget) -> tuple[QLayout, int] | None:
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item.widget() is widget:
            return layout, i
        if item.layout() is not None:
            found = _find_layout(item.layout(), widget)
            if found:
                return found
    return None


def _place_after(anchor: QWidget, button: QToolButton) -> bool:
    """Put the button right after the anchor widget, in the anchor's own layout cell."""
    parent = anchor.parentWidget()
    found = _find_layout(parent.layout(), anchor) if parent and parent.layout() else None
    if not found:
        return False
    layout, index = found
    if isinstance(layout, QBoxLayout):
        # after the field's own browse / add button ("...", "Chọn tệp...", "Thêm") when it has one
        nxt = layout.itemAt(index + 1)
        if nxt is not None and isinstance(nxt.widget(), (QToolButton, QPushButton)):
            index += 1
        layout.insertWidget(index + 1, button)
        return True
    row_box = QHBoxLayout()
    row_box.setContentsMargins(0, 0, 0, 0)
    row_box.setSpacing(4)
    if isinstance(layout, QGridLayout):
        row, col, rows, cols = layout.getItemPosition(index)
        layout.takeAt(index)
        row_box.addWidget(anchor, 1)
        row_box.addWidget(button)
        layout.addLayout(row_box, row, col, rows, cols)
        return True
    if isinstance(layout, QFormLayout):
        row, role = layout.getItemPosition(index)
        layout.takeAt(index)
        row_box.addWidget(anchor, 1)
        row_box.addWidget(button)
        layout.setLayout(row, role, row_box)
        return True
    return False


def show_note(button: QToolButton, html: str) -> NotePopup:
    popup = NotePopup(html, button)
    popup.adjustSize()
    pos = button.mapToGlobal(QPoint(0, button.height()))
    screen = button.screen().availableGeometry()
    pos.setX(max(screen.left(), min(pos.x(), screen.right() - popup.width())))
    if pos.y() + popup.height() > screen.bottom():
        pos.setY(button.mapToGlobal(QPoint(0, 0)).y() - popup.height())
    popup.move(pos)
    popup.show()
    return popup


def add_input_note(dialog: QDialog) -> QToolButton | None:
    """Add the (i) button after the dialog's first input (INPUT_NOTES); None when it has no note."""
    lines = INPUT_NOTES.get(type(dialog).__name__)
    if not lines or dialog.findChild(QToolButton, BUTTON_OBJECT_NAME) is not None:
        return None
    html = note_html(lines)
    button = QToolButton(dialog)
    button.setObjectName(BUTTON_OBJECT_NAME)
    button.setIcon(get_icon("Information.svg"))
    button.setIconSize(QSize(18, 18))
    button.setAutoRaise(True)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setToolTip("Dữ liệu đầu vào: bấm để xem")
    button.clicked.connect(lambda *_: show_note(button, html))
    anchor = find_input(dialog)
    if anchor is not None and _place_after(anchor, button):
        return button
    # no input field (e.g. a folder picked with a button): at the top left of the dialog
    layout = dialog.layout()
    if isinstance(layout, QBoxLayout):
        layout.insertWidget(0, button, 0, Qt.AlignmentFlag.AlignLeft)
        return button
    if isinstance(layout, QGridLayout):
        layout.addWidget(button, 0, layout.columnCount(), Qt.AlignmentFlag.AlignTop)
        return button
    button.deleteLater()
    return None
