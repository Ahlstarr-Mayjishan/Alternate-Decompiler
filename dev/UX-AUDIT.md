# UX và độ tin cậy 0.4.3

Kiểm tra ngày 2026-10-02, Windows x64. Kết quả từng lần nằm trong
`validation/RELEASE-GATE.json` và các báo cáo cùng thư mục ở bản phát hành.
Các báo cáo gốc 0.2/0.3 được giữ làm mốc đối chiếu.

| Phần việc | Thay đổi | Bằng chứng |
| --- | --- | --- |
| Gỡ tác vụ chặn UI | Đọc thư mục/input/lưu cài đặt trên worker cố định; giữ yêu cầu mới nhất; cache giới hạn; bảng cha–con tạo một lần | Rust kiểm tra 10.000 yêu cầu dồn/kết quả cũ; tải đến 20.001 node |
| Chuột và vẽ | Wheel đổi viewport, không đổi focus; hover đổi hàng, click chọn file; gộp input; cập nhật kích thước sau khi chờ event; gửi buffer cùng lượt | Soak hơn 460.000 sự kiện ở lần kiểm tra đầu; resize/focus; Windows Terminal thật |
| Bảo vệ kết quả | Staging riêng; công bố khi xong; Esc hủy; Q/đóng terminal dọn tác vụ; quản lý converter/con; log đầy đủ | Hủy khi đang ghi; mất quyền ghi; lỗi log; con chạy sót; output có sẵn và đường dẫn sâu |
| Môi trường thật | Nightbound -> đối chiếu độc lập -> Rojo -> Studio edit context; AHL từ Potassium thật | 380 node/169 nguồn đúng SHA256; Studio 308 instance đích; AHL cây thử và một module thật |
| Luồng sử dụng | Tên input chọn; loading sau xác nhận; I xem đường dẫn/lỗi; L xem log; sáu bộ đếm theo input; thống kê tự đổi vị trí ở cửa sổ nhỏ; icon folder | Kiểm tra 96/110/131/160/240 cột; loading vẫn thấy khi status dài; hover trong lúc đọc/chuyển |
| Phát hành/rollback | Build/test/package; kiểm tra version/hash; backup bản cũ; launcher chọn bản hiện hành; cài/rollback có xác minh | 7 ca release-safety, gồm tamper/junction/khóa file thật và retry; ZIP hai lần khớp byte |

Cuộn không chuyển lựa chọn vào hàng đang hiện. Khi lựa chọn ngoài viewport có thể
không thấy hàng sáng; đây là trạng thái hợp lệ. Test yêu cầu tối đa một hàng active
và hover sau đợt cuộn xác định đúng một hàng.

Lỗi phát hiện trong executor thật: Source đọc được nhưng rỗng, còn decompiler lấy
được 2.208 byte từ cùng ModuleScript. Exporter đã bỏ cách báo chuỗi rỗng là khôi
phục thành công, thử native decode và ghi rõ nguồn chưa xác minh được. Converter
giữ status/error từng script trong studio-import-manifest.json.

Lần gate đầy đủ 0.4.0 đầu: hover p95 17,859 ms trong console riêng; Nightbound chuyển
2,073 giây với peak working set lấy mẫu khoảng 9,75 MiB. Các số này phụ thuộc máy,
input và cache; chưa đại diện ổ mạng/font/executor khác. Xem báo cáo mỗi lần chạy.

Phiên thật 0.4.1 bỏ 30.266 script hệ thống, giữ 956 script/34 remote trong
1.268 node. AHL hoàn tất sau 18,187 giây: 884 script có nguồn được khôi phục,
72 script ghi lỗi rõ ràng. Native RBXLX hoàn tất sau 3,766 giây. Bộ lọc AHL giữ
CoreGui do game tạo và thư mục game trùng tên CorePackages; duyệt cả con của
container không có Parent. Reader nhận dạng nội dung thay vì đoán từ đuôi file.

Giới hạn Studio bỏ mất remote/script trong container runtime đã được xử lý ở
0.4.2. RobloxReplicatedStorage, Player và PlayerGui được biểu diễn thành Folder
lưu trữ chỉnh sửa; giữ tên, quan hệ cha–con, nội dung nguồn và lớp gốc trong
attributes/manifest. Thư mục thường trùng tên không bị đổi. Kiểm tra Studio thật
cho cả AHL và native giữ đủ 990 instance đích: 956 script và 34 remote. AHL có
884 nguồn khôi phục/72 placeholder; native có 841 trường Source/115 placeholder.
0.4.3 đã kiểm chứng lại bằng Studio sau đăng nhập với đúng binary mới, cùng bốn
scope native/AHL/manifest-properties/exporter-fixture. Mẫu manifest v2 được đối
chiếu thuộc tính Disabled/RunContext với input trước khi kiểm chứng trong Studio.
Capture là dữ liệu đã cung cấp trước đó, không tự coi đây là game snapshot mới.
Attributes truy nguyên của cả ba nhánh AHL và một nhánh native đều được kiểm tra.

Vòng rà soát tiếp theo tìm thấy manifest v2 bỏ mất Disabled/RunContext do parser
chỉ đọc identity/source. Bản 0.4.3 đọc và kiểm tra hai thuộc tính theo cùng quy tắc
AHL, giữ script đang tắt đúng trạng thái và từ chối dữ liệu sai ngay ở preview.
Hai ca hồi quy Rust thất bại trước sửa, đạt sau sửa; kiểm tra Rojo thực tế bổ sung
xác nhận Disabled=true và RunContext=Client trong kết quả. Không chạy mã import.

## Giới hạn còn lại

- Windows Terminal đã kiểm tra ô ký tự/màu ConPTY, chưa chứng minh pixel-level cho mọi GPU/font.
- Lần chạy Potassium mới đã gắn hash exporter và TUI cuối: cây thử, nil-root, module thật, AHL toàn phiên và native RBXLX đều được đối chiếu độc lập qua converter/Rojo.
- Đã thử inventory nil và native save trong phiên thật; không thể chứng nhận đối tượng server-only/không truy cập được. Nội dung native XML phụ thuộc executor. Script không thể áp hạn chót cứng cho API native opaque.
- Studio Nightbound, AHL toàn phiên và native đã qua kiểm tra edit context. Folder lưu trữ giữ dữ liệu nhưng không tái tạo đặc quyền engine, người chơi đang kết nối hoặc hành vi dịch vụ gốc. Không Play/require/chạy mã import.
- Tắt cưỡng bức có thể để lại staging riêng cho chẩn đoán; không tự xóa output sẵn có của người dùng.

## Vòng rà soát binary 0.4.3

File binary 49/52 byte bị cắt hoặc khối nén quá ngắn từng làm decoder panic,
có thể kết thúc luồng preview. Guard mới kiểm tra header/chunk trước khi chuyển
cho decoder; ca hồi quy giữ nguyên luồng rồi đọc AHL hợp lệ tiếp theo đã đạt.
Không tạo output/staging khi lỗi. Cả LZ4, ZSTD và không nén đã đối chiếu cùng
inventory; signature detection vẫn hỗ trợ binary mang đuôi XML. Thêm giới hạn
header scene/class và tổng độ dài chunk giải nén khai báo, chưa chứng nhận mọi
cấp phát nội bộ của DOM. Không dùng catch-panic hoặc đổi panic hook toàn cục.

Khối LZ4/ZSTD đầy đủ nhưng khai sai độ dài giải nén cũng từng làm panic dù đã
qua guard header. Ca nhỏ 53/61 byte tái hiện 32/32 lỗi CLI; sửa đúng assertion
trong runtime rbx_binary 3.0.0 thành InvalidData. Vendor snapshot kiểm tra từ
archive upstream đúng checksum, giữ codec hiện có; delta mới bao gồm hai file runtime.
Ca cùng worker trả lỗi ở cả hai codec rồi đọc AHL hợp lệ, không mất preview.
Source của binary hợp lệ được đối chiếu byte với XML ở cả ba kiểu nén/bốn đuôi.
Quy trình build/package kiểm tra delta, giấy phép và hash toàn bộ vendor input;
cache Cargo global không đổi. Chuỗi Source/META thiếu byte cũng được báo lỗi,
thay vì xuất thành công một phần nội dung; cùng worker tiếp tục đọc AHL hợp lệ.
Không cấp phát trước theo độ dài chuỗi chưa xác thực. Ca khai chuỗi gần 4 GB từ
file nhỏ bị từ chối, còn tên Unicode/CRLF/nguồn 2 MiB giữ byte chính xác.
Đây chưa phải chứng nhận mọi semantic count hoặc aggregate DOM allocation.

## Vòng rà soát Content binary 0.4.4

Bốn file QA nhỏ có bảng Content thiếu URI/Object/count hoặc external bytes bị
cắt từng gây 48 panic và 16 lần chấp nhận dữ liệu thiếu qua 64 thao tác; tám
workspace được công bố. 0.4.4 kiểm tra số byte tối thiểu trước cấp phát, bỏ unwrap
từ dữ liệu chưa xác thực và không tạo buffer cho bảng external chỉ cần bỏ qua.
Cùng ca trả 64 lỗi rõ ràng, không panic/output; worker vẫn đọc AHL hợp lệ sau đó.
Bảy ca malformed vào gate lâu dài, cùng ca None/URI Unicode/Object/external hợp
lệ giữ nguyên Source. Vendor delta hiện gồm chunk/core/state, được audit bằng
đảo ngược exact patch và hash upstream; codec/dependency graph không đổi.

Studio kiểm chứng lại bốn scope với binary 0.4.4: native/AHL đều đủ 990 instance
đích, manifest Disabled/RunContext và fixture exporter giữ dữ liệu. Ca AHL đầu
chưa tới marker QA và log startup ghi lỗi DNS; sau khi DNS phản hồi lại, các ca
mới đạt. Báo cáo thất bại trước đó vẫn được giữ. Đây là capture
đã được cấp trước đó, không khẳng định snapshot game mới. Gateway chưa xác thực
được bằng credential cục bộ; không tự đổi PID hoặc chạy ở client khác. Giới hạn
semantic count/interleaved arrays và tổng cấp phát DOM vẫn cần rà soát.

## Tham khảo

Ca tải vượt giới hạn trong vòng rà soát 0.4.3 cho thấy manifest/source 512 MiB +
1 byte từng làm peak working set lên khoảng 1,08 GB. Reader mới từ chối trước
khi đọc vào bộ nhớ, khoảng 8 MB trên cùng máy. Giới hạn vẫn được kiểm soát khi
file tăng kích thước trong lúc đọc; phải có EOF thật để tránh chấp nhận dữ liệu
bị cắt. Ca hồi quy được đưa vào bộ tải lớn và Rust. Giới hạn này áp dụng từng
file. Manifest v2 nay còn kiểm tra tổng source ngoài trước khi đọc (512 MiB),
trừ byte thực tế khỏi ngân sách khi đọc và chia sẻ buffer theo canonical path.
Ca 64 alias của một source 1 MiB từng giữ khoảng 74 MiB, nay khoảng 11 MiB;
toàn bộ 64 SHA256 và sourceFile ban đầu đều giữ nguyên. Hai source khác nhau
vượt tổng bị từ chối ở preflight, không xuất workspace dở dang. Ngân sách byte
không chứng nhận toàn bộ working set hoặc cấp phát nội bộ của DOM binary.

- [Superfile](https://github.com/yorukot/superfile): bố cục browser và bảng bên dưới.
- [Microsoft ConPTY](https://learn.microsoft.com/en-us/windows/console/creating-a-pseudoconsole-session): đường console của Windows Terminal.
- [Windows Terminal CLI](https://learn.microsoft.com/en-us/windows/terminal/command-line-arguments): cửa sổ QA riêng.
- [Studio CLI](https://create.roblox.com/docs/studio/command-line-interface): RunScript trong edit context.
- [Ratatui buffer](https://ratatui.rs/concepts/rendering/under-the-hood/): nguyên tắc cập nhật ô.

Dùng nguyên tắc bố cục/kiến trúc, không sao chép source Superfile hoặc Ratatui vào app.

## Vòng rà soát PRNT binary 0.4.5 candidate

Mười input nhỏ tái hiện 80 panic/80 lần chấp nhận/40 output qua 160 thao tác.
Nguyên nhân: tham chiếu cha/con chưa kiểm tra và DOM chỉ lấy cây từ root, làm
thành phần chu trình hoặc thiếu liên kết biến mất. Kiểm tra số node/byte trước
cấp phát và một lượt duyệt đồ thị đầy đủ nay trả lỗi ở cả 160 ca, không output.
Không đổi order hợp lệ; tên trùng, Unicode, Source và script con vẫn giữ đúng.
Worker đọc tiếp AHL sau lỗi. Hai ca Rust mới, 12 ca CLI âm và một roundtrip dương
vào gate; audit đảo patch khôi phục đúng upstream. Lỗi CRLF trong helper cập nhật
vendor làm audit đầu thất bại đã được sửa về LF, không bỏ qua gate.

Gate độc lập đạt 86 Rust/25 exporter/39 direct-import/13 legacy, tải, chuột,
Windows Terminal và Nightbound. Median binary 10.000 script trước/sau 72,2/72,8 ms
trên máy này; không suy rộng thành bảo đảm tốc độ. Nightbound qua binary Rojo
giữ 380 node/169 Source/139 remote. Không chạy Source của bản export.

Studio 0.4.5 native/AHL và thuộc tính đạt; fixture xác minh dữ liệu nhưng không
thoát trong hạn, retry không trả marker. Log startup có lỗi DNS Roblox; chưa
chứng minh quan hệ nhân quả. Giữ report thất bại, không tính đạt hoặc hạ gate.
0.4.4 vẫn dùng chính; 0.4.5 chỉ là candidate. Gateway 401 không dispatch mã,
không đổi client và chưa xác nhận anti-AFK. INST/META/interleaved và tổng DOM
allocation còn cần rà soát. Đối chiếu PRNT: https://dom.rojo.space/binary.html#prnt-chunk
(tài liệu định dạng của nhóm rbx-dom, không phải đặc tả chính thức Roblox).

## Hoàn tất phát hành 0.4.5

Sau khi máy khởi động lại, retry trong sandbox thoát ngay và không có log Studio;
retry với quyền ghi cache/log của ứng dụng qua approval tự động đạt fixture trong
13,375 giây, không đổi validator hoặc timeout. Bốn scope 0.4.5 giờ đủ bằng chứng
binary/source/hash; giữ tất cả report thất bại trước đó. Helper resume ban đầu
dừng đúng vì scripts/RELEASE.md đã được chốt ở vòng trước: chỉ delta tài liệu
được đối chiếu before/after hash với DOCUMENTATION và snapshot gate, không bỏ
qua mọi file Markdown hoặc nới kiểm tra runtime. Không mở phiên/client mới.

Gate cuối có Studio Nightbound/Terminal/tải/chuột và source bindings đầy đủ.
Tài liệu phát hành được chốt riêng; source/runtime/tests không đổi sau gate.
0.4.4 giữ để rollback. Gateway sau restart không kết nối; anti-AFK chưa xác nhận.
PRNT đã sửa không chứng nhận mọi count/cấp phát DOM, mọi executor hoặc GPU pixel.
Các tính năng tìm/lọc/chất lượng/preview vừa đề xuất chưa được triển khai.
