# Potassium Reference 1.0.0

Tiện ích hậu xử lý độc lập: Python 3.11 trở lên, chỉ dùng thư viện chuẩn.
Không chạy source Luau, không sửa bản export, không cần Rojo hoặc executor.
Không thay bản cài TUI/converter khi chỉ chạy analyzer.

Native export (`Potassium Native Exporter.luau`) cũng convert sang hierarchy-v2
rồi chạy bước này. Tovek fill (nếu có bytecode fail) xảy ra **trước** khi tạo
workspace; xem `NATIVE-EXPORTER.md`.

## Tích hợp nền trong TUI

Build `0.4.5-background-ref.1` nhúng đúng mã phân tích vào exe. Sau khi bạn
xác nhận và convert xong, ứng dụng tự tìm Python 3.11+ có sẵn, chạy ẩn và tạo
`_ref/`. Không cần mở `.py` hoặc dùng launcher Python riêng.

Loading tiếp tục ở bước `Mapping script links`; chuột/cuộn vẫn dùng được.
Esc hủy tác vụ. Khi workspace đã convert xong, lỗi/hủy bước nối sẽ giữ toàn bộ
dữ liệu đã xuất và báo `links incomplete`/`link analysis cancelled`.
I có đường dẫn INDEX/CHANGES và thống kê; L có log đầy đủ. `--convert` trong
TUI exe cũng tự chạy bước này, trả mã 2 nếu đã convert nhưng phân tích lỗi.
Schema 1 cũ được giữ workspace và thông báo chưa có bản đồ hierarchy-v2.

Tuỳ chọn đã có của Python có thể cấu hình cho giao diện trong
`potassium-rojo-tui.json` của workspace:

```json
{
  "referencePrevious": "older-export",
  "referenceWatch": "watch.txt"
}
```

Giữ các trường cấu hình đang có. Hai đường dẫn này có thể là tuyệt đối hoặc
tương đối với workspace; đều chỉ đọc. Không có `referencePrevious` thì tạo
baseline, không tự đoán ghép hai game. Không có `referenceWatch` thì không
tự coi file ví dụ là danh sách hook của bạn. Chưa có bộ chọn riêng cho hai
tùy chọn này trong giao diện.

Runtime Python không được tải/cài tự động. Nếu chưa có, chi tiết báo cần
Python 3.11+, hoặc runtime portable tại `runtime/python.exe` cạnh ứng dụng.
Các App Execution Alias có thể mở Store không được tự khởi chạy. Trình phân
tích chạy trong job quản lý tiến trình của ứng dụng, không mở cửa sổ phụ,
bỏ PYTHONPATH/user-site và không import code ở thư mục game.

## Chạy

Kéo thả **thư mục đã convert** lên `Build Reference.cmd`, hoặc chạy:

```powershell
py -3 "D:\Roblox Site\Scripting\Potassium Rojo TUI\scripts\potassium_ref.py" "D:\Exports\Game-rojo"
```

Thư mục phải có `default.project.json` với `tree.$path = "src"`,
`studio-import-manifest.json` schemaVersion **2**, và `src/`.
File AHL/RBXL/RBXLX cần được TUI convert trước. Schema 1 bị từ chối vì không
giữ đủ danh tính Instance. Lỗi định dạng/đường dẫn/UTF-8 dừng trước khi tạo `_ref`.

Lần sau, dùng snapshot cũ và watchlist **ở ngoài `_ref`**:

```powershell
py -3 "D:\Roblox Site\Scripting\Potassium Rojo TUI\scripts\potassium_ref.py" "D:\Exports\Game-new" --previous "D:\Exports\Game-old" --watch "D:\Exports\watch.txt"
```

`--previous` cũng nhận đường dẫn `_ref` cũ. Chỉ đọc snapshot cũ và watchlist.
`reference-watch.example.txt` có ví dụ Grapple; đây không phải danh sách đầy đủ
những module NULLSCAPE hook. Không tự thay danh sách theo dõi từ source game.
Mỗi dòng không rỗng/không bắt đầu bằng `#` là một đường dẫn tên gốc; khớp theo
các đoạn cuối đường dẫn. Không dùng tên đã thêm hậu tố, không có wildcard.

## Kết quả

Mọi file sinh ra, staging, khóa và journal phục hồi đều ở **`export/_ref/`**.
Không lưu chỉnh sửa thủ công tại đây vì các lần chạy sẽ tạo lại kết quả.
Đã có `_ref` không mang dấu sở hữu của công cụ thì dừng, không xóa.

- `README.md`: trang mở đầu cho dev và AI agent. Mỗi mảng (mạng, module, framework, tag,
  UI, mechanics, luồng, cấu hình, state, dữ liệu người chơi, ECS, hitbox, chuyển động, admin,
  kiểm kiểu, thư viện chung) một dòng: mức phân tích, game này có gì, trang nào, lệnh MCP nào.
  MCP `lookup {"section": "areas"}` trả cùng bảng dạng JSON.
- `libraries/list.md`: thư viện đã nhận diện theo nhóm, kèm phiên bản, độ chắc và thư mục gốc.
- `CHANGES.md`: thay đổi source/API/remote và cảnh báo watchlist, liên kết tới
  `changes/` nếu cần thêm trang. Chưa có snapshot thì ghi baseline.
- `INDEX.md`: tổng quan nhóm thư mục và số lượng ModuleScript; chi tiết phân
  trang trong `index/`, gồm REQUIRES, REQUIRED BY, REMOTES và EXPORTS.
- `REMOTES.md`: tổng quan, liên kết danh sách từng remote/bindable trong `remotes/`.
  Chia rõ gửi/gọi, nghe, gán callback, gỡ callback và chỉ tham chiếu event.
- `UNRESOLVED.md`: liên kết tất cả trường hợp chưa nối được, code và dòng gốc
  trong `unresolved/`. Không loại bỏ chi tiết để rút ngắn tài liệu chính.
- `readable/`: bản sao nguồn, đuôi `.server.luau`, `.client.luau`, `.luau` theo class.
  Script có con vẫn giữ được cây. Nguồn gốc không có header và không bị chỉnh.
- `graph.json`: node, đường dẫn gốc dạng mảng đoạn tên/class, edges kèm bằng chứng,
  exports, source thiếu, vấn đề phân tích và thống kê.
- `hashes.json`: SHA-256 **byte source gốc**, exports và người dùng remote để so sánh.
- `watch.txt`: bản ghi watchlist hiệu lực, không phải nơi chỉnh cấu hình.
- `PATH-MAP.tsv`: mỗi script một dòng (`roblox_path`, `readable_path`, `src_path`, `class`, `lines`), đã sắp xếp; script mồ côi ở gốc nằm dưới `readable/_Unparented/`. MCP đọc qua resource `ref:///PATH-MAP.tsv`.
- Quyền riêng tư (Wave 20): tên tài khoản không xuất hiện trong đường dẫn, thư mục `readable/`, markdown, `graph.json`, `query.sqlite`. Người chơi cục bộ thành `<LocalPlayer>`, người khác gộp thành `<OtherPlayer>`; chuẩn hóa một lần trong `potassium_ref_pkg/privacy.py` rồi quét lại mọi file văn bản khi ghi. Attribute cũ được lọc: chuỗi giống enum giữ nguyên, chuỗi khác thành `<string>`, bỏ `Name`/`DisplayName`/`Owner*`, số giống UserId thành `<UserId>`.
- `worldtree/attrs-N.md` giữ đủ mọi attribute (nhóm theo tiền tố); `dataschemas/schema-N.md` giữ schema đầy đủ từng bảng dữ liệu; `ANTI-CHEAT-MAP.md` chỉ đếm theo lý do các phát hiện nhiễu đã loại.

Header luôn **10 dòng**, ghi `offset +10`: dòng gốc = dòng trong bản sao − 10.
Danh sách dài trong header được rút gọn và có DETAILS trỏ đúng mục chi tiết.
CRLF/LF và byte nội dung source được giữ; BOM UTF-8 vẫn ở đầu bản sao.

## Phân tích và độ chắc chắn

Nhận `game.X.Y`, `game:GetService("X")`, `workspace`, `script`, `.Parent`,
`WaitForChild`, `FindFirstChild` không đệ quy, khóa chuỗi `['x']` và chuỗi biến
local có giá trị xác định. Biến bị gán lại, tham số chưa biết, tên tính động,
con trùng tên hoặc nguồn không có trong manifest thì giữ unresolved.

Nhận require theo Instance và chuỗi Roblox: `./`, `../`, `@self/`, `@game/`.
Không tải asset/module ngoài, không suy đoán custom alias hay `Init` ngầm.
Tham khảo [Roblox require](https://create.roblox.com/docs/reference/engine/globals/LuaGlobals#require).
Quy tắc chuỗi áp dụng cho cây Instance, không phải đường dẫn đĩa.

Exports là các khai báo hàm của bảng module trả về: dạng chấm, dấu hai chấm,
gán function hoặc table constructor; nhận bảng đi qua `setmetatable`/`table.freeze`
khi xác định được. Đây là bằng chứng tĩnh, không bảo đảm nhánh đó đã chạy.
Hàm bị ghi đè/xóa và giá trị trả về động được ghi unresolved.

Bộ đọc cú pháp nhận scope, comment, chuỗi thường/long string, escapes UTF-8,
hàm, điều kiện/vòng lặp và một phần type annotation. Không phải toàn bộ compiler
Luau. File có cú pháp ngoài phạm vi sẽ không công bố các edges phân tích nửa vời;
string interpolation được đánh dấu phân tích một phần và không đoán phần biểu thức.
Tham khảo [Luau grammar](https://luau.org/grammar/).

Tỉ lệ require/remote tính theo các vị trí sử dụng nhận diện được, gồm unresolved.
`0/0` là N/A. Báo riêng nguồn thiếu và file phân tích một phần/thất bại vì có thể
còn các tham chiếu không đếm được trong vùng chưa đọc hiểu. Fire/Invoke qua
framework signal chưa xác định cũng giữ unresolved, không tự nhận là Engine remote.
Không giảm mẫu số bằng cách bỏ require asset, đường dẫn động hay source server thiếu.

Remote không có handler server được xác nhận được ghi rõ trong báo cáo. Không
diễn giải không tìm được handler thành chứng minh server không có handler.
Bindable có trong manifest mới nối được; bản export cũ bỏ Bindable thì không
khôi phục danh tính của chúng từ tên trong code.

## Tên, so sánh và độ ổn định

Tên gốc dùng để nối mã; tên an toàn chỉ phục vụ đĩa. Hậu tố `~2`, `~3` được
phân phối theo ID đã sắp thứ tự, có xét trùng hoa/thường, sau khi thay ký tự,
tên Windows dành riêng, dấu chấm/khoảng trắng cuối tên và xung đột file/thư mục.
Đường dẫn quá sâu/dài chuyển vào `readable/_p/` với khóa băm; header/graph vẫn
chứa toàn bộ đường dẫn Roblox gốc. Không thay thiết lập long-path của Windows.

Hai lần chạy cùng input, tham số và phiên bản công cụ cho cùng byte kết quả;
thời gian chạy chỉ in ra terminal. Snapshot trước phải cùng phiên bản phân tích.
Các ID tuần tự không dùng làm danh tính giữa hai snapshot: ghép đường dẫn gốc
và class. Nếu trùng danh tính và không phân biệt chắc được, ghi `ambiguous` thay
vì gán tùy ý. Rename/move hiện thể hiện là xóa/thêm, không suy đoán đổi tên.

Ba tài liệu chính được giới hạn **10000 byte UTF-8/file**, chi tiết phân trang.
Đây là ngân sách gần đúng cho mục tiêu 5k token, không phải tokenizer chính xác.
Hiệu năng phải đọc cùng số file, tổng byte, máy và trạng thái ổ đĩa; không hứa
dưới 10 giây cho mọi bộ 2000 file bất kể kích thước.

## Dữ liệu và phục hồi

Từ chối ID trùng, thiếu cha, chu trình, path thoát `src`, link/junction, source
không phải UTF-8, `_ref` có hard link hoặc file đặc biệt. Giới hạn 200000 node,
512 MiB mỗi input JSON/source và 512 MiB tổng source đường dẫn duy nhất.
Kiểm tra lại input trước khi công bố. Các kiểm tra không chống lại một tiến
trình khác cố tình thay đường dẫn liên tục trong khi chạy.

Chỉ công bố sau khi tạo đủ bản sao và báo cáo. Lỗi công bố có backup/journal
trong `_ref`; lần chạy sau phục hồi trạng thái hoàn chỉnh trước đó. Hủy bằng
Ctrl+C giữ dữ liệu gốc; không chạy đồng thời hai writer vào cùng `_ref`.
Nếu không thể phục hồi do quyền ghi/khóa file, giữ backup và báo lỗi, không
xóa dữ liệu để ép chạy tiếp. Không sửa/xóa `.backup-*` thủ công khi chưa xem lỗi.

## Kiểm thử

```powershell
py -3 -B tests/reference_analysis.py --report qa/reference-checks.json --benchmark 2000
py -3 -B tests/reference_real.py --export "D:\Exports\Game-rojo" --report qa/reference-real.json
```

Kiểm thử thật tạo/cập nhật `_ref` của export được chỉ định, so sánh toàn bộ file
gốc trước/sau, byte source sau header, hai lần chạy và liên kết tài liệu. Không
đưa source game hoặc report QA chứa source vào gói công cụ phát hành.
