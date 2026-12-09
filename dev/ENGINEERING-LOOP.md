# Vòng phát triển Potassium

Người dùng yêu cầu tiếp tục tìm giới hạn, tái hiện lỗi, sửa và kiểm chứng.
Lịch `Rà soát Potassium` đang hoạt động mỗi giờ trong chat hiện tại.
ID lịch: `r-so-t-potassium`. Không tạo thêm lịch trùng.

Mỗi vòng: đọc bản đang cài và nhật ký; chọn vấn đề có căn cứ; ghi bằng chứng
trước/sau; sửa nhỏ; kiểm tra thích hợp. Chỉ cài bản mới sau khi gate đạt và giữ
rollback. Không đưa dữ liệu game riêng hoặc thông tin gateway vào ZIP.
Không chạy mã script nhập từ export trong Studio.

Điều kiện hoàn tất trong phạm vi kiểm chứng: hai vòng độc lập liên tiếp không tìm
thấy lỗi tái hiện hoặc cải tiến khả thi còn cần làm. Khi đó báo kết quả và tạm
dừng lịch. Điều này không chứng nhận mọi executor, GPU, font hoặc dữ liệu chưa thử.

## Phiên thử nghiệm

Phiên hiện tại được người dùng cho phép sau khi khởi động lại: PID `12544`.
Phiên trước: `11968`. Gateway cục bộ. Không gửi script
lên mọi client hoặc tự chuyển sang phiên Roblox khác. Danh sách kết nối phải
được kiểm tra trước mỗi lần dispatch.

Anti-AFK riêng ở `qa/keepalive.luau`, trạng thái ở `qa/keepalive_status.luau`.
Đã cài và kiểm tra một lần gọi VirtualUser thành công ngày 2026-10-02.
Phiên trước đã xử lý bốn lần Idled, năm pulse tổng cộng, không có lỗi. Sau khi
người dùng khởi động lại máy và yêu cầu chạy lại, đã cài trên PID 12544 và kiểm tra
một startup pulse thành công (`qa/KEEPALIVE-RESTART-20261002.json`).
Sau lần reconnect, trạng thái cũ đã mất; đã cài lại riêng callback trên PID 12544.
Kiểm tra mới nhất `qa/KEEPALIVE-STATUS-CONTINUE-20261002.json` ghi 7 Idled,
8 pulse, không có lỗi. Credential cache cục bộ bị từ chối; credential được
người dùng cung cấp trong ngữ cảnh vẫn hoạt động. Không sao chép credential
vào nhật ký; kiểm tra gateway phải phân biệt lỗi xác thực với mất phiên.
Sau gate mới, `qa/KEEPALIVE-STATUS-CANDIDATE-20261002.json` xác nhận callback
vẫn kết nối: 28 Idled, 29 pulse, 0 lỗi, đúng PID 12544.
Nó có một callback Idled; chạy lại thay callback riêng, không vô hiệu hóa các
callback khác. Tắt trong phiên bằng `getgenv()._PotassiumQAIdleGuardV1.stop()`.
Anti-AFK không tự cập nhật dữ liệu và không nối lại gateway khi đã ngắt.
Khởi động lại/đổi phiên cần kiểm tra lại; không chứng nhận chống AFK vô hạn.
Không lưu token trong nhật ký hoặc prompt của lịch. Dùng credential cục bộ đã
được cấp hoặc ngữ cảnh người dùng; thiếu kết nối thì tiếp tục các kiểm tra độc lập.

## Vòng 1 — 2026-10-02

- Bản nền đang cài: 0.4.2; giữ nguyên payload versioned.
- Phát hiện: exporter legacy v2 ghi `properties.Disabled` và `RunContext`, nhưng
  converter bỏ qua chúng. Script đang tắt có thể thành bật trong kết quả.
- Tái hiện: `qa/manifest-properties-case/manifest.json` chuyển bằng converter
  0.4.2 sang `qa/manifest-properties-before-043`: project của Script không có
  `$properties`. Hai ca Rust mới đều thất bại trước sửa.
- Sửa: parser manifest đọc/kiểm tra thuộc tính cùng quy tắc AHL, truyền vào writer
  chung; preview và chuyển đổi đều từ chối giá trị sai. Không thêm dependency.
- Sau sửa: hai ca Rust mới đạt; đang chuẩn bị gate phát hành 0.4.3 và kiểm tra
  Rojo thực tế. Cập nhật mục này khi cài đặt được xác minh.
- Gate trước Studio đã đạt, nhưng sau reboot Studio yêu cầu đăng nhập lại;
  `qa/STUDIO-NATIVE-043-final.json` không có marker kiểm thử. Không dùng lần
  này làm bằng chứng đạt và chưa thay bản 0.4.2 đang cài.
- Vòng tiếp theo: kiểm tra giới hạn kích thước/tài nguyên cho manifest và nguồn
  bên ngoài; rà khả năng hủy đọc dài và các đường lỗi. Đây là hướng kiểm tra,
  chưa khẳng định có lỗi khi chưa tái hiện.

## Vòng 2 — giới hạn đọc file

- Tái hiện độc lập trên binary đã qua gate vòng 1: file manifest/source
  536870913 byte đi qua đọc dữ liệu trước khi lỗi. Peak working set khoảng
  1.08 GB; AHL tương ứng từ chối sớm ở khoảng 8 MB. Bằng chứng:
  `qa/RESOURCE-BOUNDS-BEFORE-043.json`. Hai ca Rust mới thất bại trước sửa,
  trong đó source toàn NUL còn tạo được output trước khi được kiểm soát.
- Sửa candidate 0.4.3: mở file một lần để kiểm tra kích thước trên handle;
  giới hạn 512 MiB cho tất cả input/source, kiểm soát cả việc file lớn lên
  khi đang đọc, yêu cầu EOF thật và giữ khả năng hủy. CLI không giữ raw JSON
  buffer để quyết định v1/v2 nữa. Thêm ca hồi quy cho buffer, EOF/hủy và
  các đường CLI/preview vào bộ tải lớn.
- 68 ca Rust đã đạt sau sửa; phải chạy gate mới vì mã nguồn đã thay đổi.
- Gate mới đã đạt mọi bước ngoài Studio ở
  `.build/release-043-prestudio-2/reports/RELEASE-GATE.json`: 68 ca Rust,
  25 exporter, 12 direct-import, 13 integration, ca vượt giới hạn file,
  Nightbound/Rojo, 460800 sự kiện/192 resize, Windows Terminal thật và
  7 ca an toàn phát hành. TUI hash:
  `bc21a7ac40ada32565452009828a5fdf8491ccdd3e55c21dfef0a7b63c08b941`.
  Gate vòng 1 và pregate trước đó dùng binary cũ; không dùng làm bằng chứng
  cho binary mới. Studio sau reboot vẫn chờ đăng nhập của người dùng.
- Candidate ZIP nằm ở `.build/release-043-prestudio-2/potassium-rojo-0.4.3.zip`,
  SHA256 `aa0eef6c6b1efb8698a2898d6eebebfcb420beff56f7a40594c21bdab221222e`.
  228 file, deterministic ZIP đã kiểm tra. Chưa cài và chưa thay ZIP ở root.
  `current-release.json` và hai binary root vẫn 0.4.2.
- Đối chiếu bộ export thật với đúng binary này đã đạt ở
  `qa/EXECUTOR-VALIDATION-043-bounds-final.json`; exporter giữ nguyên hash
  đã chạy thật. Peak các ca quá giới hạn trong gate mới dưới 8 MiB,
  không có output/staging còn sót. Thông báo chỉ rõ file gây lỗi.
- Giới hạn còn cần điều tra: tổng dung lượng các source khác nhau và DOM
  binary đã giải nén. Không tuyên bố giới hạn file đã giải quyết cả bộ nhớ.
- Đã đối chiếu format binary trên tài liệu và source upstream:
  [rbx-dom binary format](https://github.com/rojo-rbx/rbx-dom/blob/master/docs/binary.md).
  Source rbx_binary 3.0.0 đang khóa dùng số lượng instance/class và độ dài chunk
  để dự trù bộ nhớ. Cần kiểm tra thêm dữ liệu sai/khối nén; chưa có bằng chứng
  giới hạn đầu vào bảo vệ mọi cấp phát của decoder. Không thử dữ liệu có thể
  làm hết bộ nhớ hệ thống mà thiếu cô lập tài nguyên.

## Vòng 3 — binary bị cắt và preview chết

- Heartbeat 2026-10-02 04:24 tiếp tục từ pregate-2, không đổi bản cài 0.4.2.
- Tái hiện file 49/52 byte có header/chunk hợp lệ một phần: 32 panic/48 thao
  tác inspect/convert ở hai binary và bốn đuôi; các ca còn lại trả codec error.
  `qa/BINARY-FRAMING-BEFORE-043.json` gắn đúng hash binary pregate-2.
- Nguyên nhân: rbx_binary 3.0.0 đọc prefix compression [0..4] và assert độ dài
  body mà chưa bảo đảm có đủ byte. Preview worker không tồn tại sau panic.
- Sửa candidate: FrameReader kiểm tra header đầy đủ trước khi chuyển bất kỳ
  byte header nào cho decoder; kiểm tra body/độ dài và số lượng; không quét lại
  toàn file, không copy raw file, không patch dependency hoặc đổi panic hook.
  Lỗi validation không thể bị bỏ qua bằng cách gọi read lại.
- Giới hạn binary bổ sung: 1000000 scene instance, 200000 class và tổng decoded
  chunk length khai báo 512 MiB. Vẫn cần kiểm tra semantic counts/string length
  bên trong chunk và tổng source bên ngoài; không tuyên bố chặn mọi OOM/panic.
- 74 ca Rust đã đạt, có ca cùng worker lỗi rồi đọc AHL hợp lệ; LZ4/ZSTD/None
  cùng inventory. Thêm 3 nhóm CLI malformed binary vào direct-import (15 nhóm).
  Sau sửa 48/48 thao tác qua, 0 panic: `qa/BINARY-FRAMING-AFTER-043.json`.
- Gate mới `.build/release-043-prestudio-3` đạt mọi bước ngoài Studio: 74 Rust,
  25 exporter, 15 direct-import, 13 integration, tải lớn, Nightbound/Rojo,
  460800 mouse events/192 resize, Windows Terminal và 7 release-safety.
  Binary TUI mới: `3d82a3cc0d9fdcd74ea9e91f07a0713fa951179410ea771728e2a1046b92644f`.
  Bằng chứng export thật cùng hash: `qa/EXECUTOR-VALIDATION-043-binary.json`.
- ZIP candidate mới: `.build/release-043-prestudio-3/potassium-rojo-0.4.3.zip`,
  229 file; SHA256 `32d6d8e656f1c803e6860a641d5aaf11c5897cc2426172c0c1b8742fecb82e99`.
  Per-file checksum/source snapshot và binary binding đã được kiểm tra thêm:
  `qa/CANDIDATE-043-BINARY.json`. Bản dùng chính và root exe vẫn 0.4.2.
- Anti-AFK PID 12544 còn nối: 41 Idled, 42 pulse, 0 lỗi;
  `qa/KEEPALIVE-STATUS-HEARTBEAT-20261002-0424.json`. Không cài lại callback.
- Studio chưa có thay đổi đăng nhập được xác nhận. Không lặp lại lời hỏi;
  chưa nâng bản chính, không dùng Studio proof cũ để khẳng định bản mới đạt.
- Vòng tiếp theo ưu tiên semantic counts/string length của binary và tổng
  source ngoài manifest. Nếu thử giới hạn cấp phát lớn phải cô lập/tải có chặn,
  không dùng mẫu có thể làm hệ thống hết RAM. Số vòng không có phát hiện vẫn 0.

## Vòng 4 — source alias và tổng dung lượng manifest

- Heartbeat 2026-10-02 05:24 đọc pointer, vòng 3 và bằng chứng trước khi làm.
  Bản cài vẫn 0.4.2; không lặp lại yêu cầu đăng nhập Studio đang chờ.
- Tái hiện có giới hạn: 64 relative alias của một source QA 1 MiB làm converter
  giữ 74.129 MiB. Node/sourceFile đều khác spelling nhưng cùng
  canonical path; cache cũ dùng spelling. `qa/SOURCE-ALIASES-BEFORE-043.json`
  gắn hash pregate-3. Không chạy mã nhập hay thử payload gây cạn RAM.
- Sửa SourcePlan: chuẩn hóa/kiểm tra đường dẫn, chia sẻ bytes theo canonical
  path, kiểm tra tổng metadata trước khi đọc và giới hạn 512 MiB tổng source
  ngoài của manifest v2. Reader trừ byte thực tế khỏi ngân sách còn lại và
  phát hiện file lớn lên sau preflight hoặc trong lúc đọc, yêu cầu EOF thật.
  Giữ nguyên spelling sourceFile, node identity, UTF-8, traversal và hủy.
- Sau sửa cùng ca còn 11.102 MiB; SHA256 đủ 64 source khớp.
  `qa/SOURCE-ALIASES-AFTER-043.json` gắn hash binary mới. Hai file mỗi file
  dưới 512 MiB nhưng vượt tổng bị từ chối trước đọc, không output/staging;
  `qa/SOURCE-BUDGET-LOAD-043.json` và gate mới có ca này. Thêm 5 Rust hồi quy.
- Gate `.build/release-043-prestudio-4` đạt 79 Rust, 25 exporter, 15 direct-import,
  13 integration, tải lớn, Nightbound/Rojo, 460800 mouse events/192 resize,
  Windows Terminal thật và 7 release-safety. Studio vẫn skipped rõ ràng.
  TUI SHA256: `44960b5dd51fd05d00470e07cf5bbec8896ad55b51bb350a59a0a7bcf4e3fa1c`.
- Các capture executor thật đã được đối chiếu lại bằng đúng binary mới tại
  `qa/EXECUTOR-VALIDATION-043-sources.json`: hierarchy, source, lỗi và Rojo
  đều khớp; exporter giữ hash đã chạy thật. Đây là revalidation các capture
  đã có, không tự tuyên bố một lần exporter live mới hoặc Studio mới đã đạt.
  Proof capture nằm ngoài candidate ZIP; final gate phải nhận -ExecutorReport.
- Candidate ZIP: `.build/release-043-prestudio-4/potassium-rojo-0.4.3.zip`,
  228 file; SHA256 `1f68f685bb0c9117f3fc262360197bd097f44820816ae6180a52a6cf0411ff27`. Đã kiểm tra
  checksum, source snapshot, binary binding, không qa/gateway/source game;
  `qa/CANDIDATE-043-SOURCES.json`. Root exe, pointer và ZIP 0.4.2 giữ nguyên.
- Guard PID 12544 còn nối: 61 Idled, 62 pulse, 0 lỗi;
  `qa/KEEPALIVE-STATUS-HEARTBEAT-20261002-0524.json`. Không cài lại callback.
- Giới hạn còn lại: canonical path không nhận diện mọi hard-link/case alias,
  những path khác nhau bị tính riêng; ngân sách byte không phải giới hạn RAM
  toàn tiến trình. Cần tiếp tục rà semantic count/string length và decoded
  content của binary với payload nhỏ hoặc cô lập tài nguyên. Không sửa dependency
  cache, không patch mù. Số vòng không có phát hiện vẫn 0; lịch hourly giữ nguyên.

## Vòng 5 — decoded length của khối nén đầy đủ

- Heartbeat 2026-10-02 06:26 đọc pointer, vòng gần nhất và candidate source
  budget trước khi làm. Studio vẫn chưa có phiên mới; không hỏi lại hoặc đổi
  trạng thái gate cũ. Bản dùng chính giữ 0.4.2.
- Tái hiện file đầy đủ 53/61 byte: LZ4/ZSTD thật giải nén 4 byte, chunk khai
  8 byte. FrameReader header/payload đều hợp lệ nhưng rbx_binary 3.0.0 assert
  tại Chunk::decode. 32/32 CLI thao tác panic: `qa/COMPRESSED-CONTENT-BEFORE-043.json`
  gắn hash pregate-4. Ca Rust mới thất bại trước sửa được lưu ở
  `qa/COMPRESSED-CONTENT-REGRESSION-BEFORE-043.log`. Không thử payload lớn/OOM.
- Sửa đúng một điểm runtime: assertion độ dài thành InvalidData. Vendor snapshot
  rbx_binary lấy từ .crate đúng checksum upstream, giữ codec/dependency/version,
  license và source gốc; PATCH.diff/PROVENANCE.json mô tả toàn bộ delta. Runtime
  manifest chỉ bỏ dev/benchmark targets. Không sửa cache Cargo global và không
  giải nén thêm một lượt. Đây là lựa chọn mới so với guard-header ở vòng 3 vì
  header hợp lệ không chứng minh độ dài nội dung đã giải nén.
- Source audit xác minh 173 file còn lại không đổi, chỉ src/chunk.rs có delta;
  build snapshot hash mọi vendor input, package chứa source/delta/license.
  Dependency graph/codec versions so với pregate-4 giữ nguyên. Quy trình dùng
  format project riêng để không thay formatting upstream và yêu cầu review
  lại delta/provenance khi sửa/nâng dependency. Không dùng panic hook/catch
  trong implementation để che lỗi.
- Sau sửa 32/32 CLI ca báo lỗi, 0 panic, không output/staging;
  `qa/COMPRESSED-CONTENT-AFTER-043.json`. Cùng preview worker xử lý short block,
  LZ4 và ZSTD mismatch rồi đọc AHL hợp lệ. Binary hợp lệ None/LZ4/ZSTD ở bốn
  đuôi đã đối chiếu source byte với XML. Rust tổng 80 ca đạt, direct-import 17.
- Gate `.build/release-043-prestudio-5` đạt ngoài Studio: source audit, 80 Rust,
  25 exporter, 17 direct-import, 13 integration, tải lớn, Nightbound/Rojo,
  460800 sự kiện/192 resize, Windows Terminal thật và 7 release-safety.
  TUI SHA256 `86ff19447b0358d65d42ee29756b911800807205085967481b7cd8c9eb08d6d8`. `EXECUTOR.json` trong ZIP
  chứa revalidation các capture thật với đúng hash mới; exporter vẫn c9fd.
  Không tự tuyên bố một lần live exporter/Studio mới đã chạy.
- Candidate ZIP `.build/release-043-prestudio-5/potassium-rojo-0.4.3.zip`,
  414 file; SHA256 `44ec1bfab75792a408637dc16583a5eb2a72088cd81efca7f899496a913b1687`.
  `qa/CANDIDATE-043-CODEC.json` kiểm tra source/binary/checksum/license, cache
  gốc và bản cài không đổi, không credential/gateway/QA-private trong ZIP.
- Guard PID 12544 còn nối: 90 Idled, 91 pulse, 0 lỗi;
  `qa/KEEPALIVE-STATUS-HEARTBEAT-20261002-0626.json`. Không cài lại callback.
- Giới hạn còn lại: semantic counts/string length trong DOM binary, những
  kiểu malformed khác và aggregate DOM allocation chưa được chứng nhận.
  Vòng sau dùng payload nhỏ/cô lập tài nguyên nếu thử cấp phát lớn; tiếp tục
  kiểm tra đường lỗi/UX thay vì khẳng định đã chặn mọi lỗi. Vendor delta phải
  được bảo trì khi cập nhật upstream. Số vòng không có phát hiện vẫn 0.

Tài liệu codec đã đối chiếu với source đang khóa:
[LZ4 block format](https://github.com/lz4/lz4/blob/dev/doc/lz4_Block_format.md),
[ZSTD compression format](https://github.com/facebook/zstd/blob/dev/doc/zstd_compression_format.md).
Các mẫu nhỏ dùng literal/raw block có độ dài thực đã kiểm tra bằng codec;
không coi metadata độ dài ngoài là bằng chứng nội dung khớp.

## Vòng 6 — chuỗi binary phải đủ byte

- Heartbeat 2026-10-02 07:28 đọc pointer, vòng 5 và candidate trước sửa.
  Bản cài 0.4.2 giữ nguyên; Studio vẫn pending đăng nhập, không hỏi lại hoặc
  gán bằng chứng Studio 0.4.2 cho binary mới.
- Tái hiện Source khai 80 byte nhưng còn 9, META value khai 80 nhưng còn 5.
  Ngoại vi chunk đầy đủ nên guard framing không phát hiện. Upstream read_take
  nhận EOF mà không kiểm tra đủ byte; preview báo nguồn đầy đủ, conversion
  xuất thành công. `qa/BINARY-STRING-BEFORE-043.json` gắn hash pregate-5:
  32/32 CLI thao tác chấp nhận, 16 conversion công bố output. Ca Rust mới
  thất bại trước sửa: `qa/BINARY-STRING-REGRESSION-BEFORE-FINAL-043.log`.
- Sửa src/core.rs của snapshot vendored: đọc tối đa 8 KiB/lượt, chỉ tăng Vec
  theo byte thực bằng try_reserve; EOF trước đủ độ dài thành UnexpectedEof.
  Không đặt trước capacity từ độ dài chưa xác thực. Interrupted retry, lỗi I/O
  khác trả về; read_string dùng cùng reader rồi UTF-8 strict, raw binary không
  bị áp encoding. src/chunk.rs giữ sửa decoded-length của vòng 5.
- Audit đảo ngược exact delta để kiểm tra hash upstream: 172 runtime file
  khác nguyên vẹn; chỉ chunk/core đổi. PATCH.diff/PROVENANCE, license, docs,
  source snapshot và package đồng bộ. Cargo.lock/codec versions không đổi;
  cache gốc cả hai file không đổi. Không sửa bytecode/hook để giấu lỗi.
- `qa/BINARY-STRING-AFTER-043.json`: 32 lỗi rõ, không output/staging/panic.
  Worker preview xử lý ba ca codec và hai ca chuỗi rồi đọc AHL hợp lệ, cùng
  thread. Rust còn kiểm tra u32::MAX ở bốn đuôi; nguồn rỗng/Unicode/CRLF giữ
  byte. `qa/BINARY-STRING-LOAD-AFTER-043.json` có tám CLI ca file nhỏ khai
  4,294,967,295 byte, peak đo lớn nhất 22.145 MiB, đều lỗi.
  Không thử độ dài lớn trên bản cũ thiếu bảo vệ.
- Nguồn hợp lệ 2 MiB trước/sau còn nguyên hash; median inspect khoảng
  27–28 ms, conversion peak dưới 30 MiB trên máy này. Đây là đo có phạm vi,
  không bảo đảm toàn bộ máy/dữ liệu. Hai ca nguồn lớn và tám độ dài giả đã
  vào load gate; direct-import 19, Rust 82.
- Gate `.build/release-043-prestudio-6` đạt ngoài Studio: source audit,
  clippy/build, 82 Rust, 25 exporter, 19 direct, 13 integration, tải lớn,
  460800 sự kiện/192 resize, Windows Terminal thật (2880 sự kiện, max một
  hàng chọn, 18 loading frames), Nightbound380/169/139 và 7 release-safety.
  Capture Potassium thật đối chiếu lại với đúng binary mới, không chạy Source.
  TUI SHA256 `cb37b4e28aed12ff8be03be3badbdc0e01a081e33c40ba5e54b7c6939aebccdc`.
- Candidate ZIP `.build/release-043-prestudio-6/potassium-rojo-0.4.3.zip`,
  416 file; SHA256 `ca2165bf7e50b1098b149088776fc11293e7ab9ad10cc84db3595070479b01ae`. Checksum toàn ZIP,
  source binding, license, cache/dependency và bản cài không đổi được chứng
  minh ở `qa/CANDIDATE-043-STRINGS.json`. Không ship QA-private/gateway/token.
- Guard PID12544 nối, 122 Idled/123 pulse/0 lỗi ở đầu vòng;
  `qa/KEEPALIVE-STATUS-HEARTBEAT-20261002-0728.json`, không cài lại callback.
- Còn semantic count/interleaved arrays, aggregate DOM allocation, các kiểu
  malformed khác và Studio candidate chưa xác minh. Lần tiếp dùng input nhỏ
  hoặc cô lập tài nguyên khi khảo sát cấp phát, không chạy claim lớn thiếu
  guard. Có phát hiện và sửa kiểm chứng, số vòng độc lập sạch vẫn 0.

## Vòng 7 — Studio thật, đăng ký AHL và kích hoạt 0.4.3 (2026-10-02)

- Người dùng đã đăng nhập Studio. Tạo output mới từ capture native-place/AHL,
  fixture exporter và manifest v2 bằng đúng binary cb37. Bốn Studio RunScript
  edit-context kiểm tra tên/lớp/cha-con, toàn bộ Source, archive provenance và
  Disabled/RunContext; không Play và không chạy Source nhập. Native/AHL đều
  giữ 990 script/remote instance, 956 script, 34 remote; một/ba archive. Fixture
  có 17 target instance/14 script; manifest property có hai script. Đối chiếu
  property trực tiếp từ manifest gốc, không chỉ dựa vào rebuilt XML.
  `qa/studio-043-final-1/STUDIO-BINDING.json` và EXECUTOR-RELEASE.json gắn hash
  input/report/validator/binary/exporter. Đây là tái kiểm tra capture cũ bằng
  binary mới; không coi đó là một export live-game mới.
- Gate final-1 thất bại tại hover-preview. Frame lưu cho thấy hàng y=8 trống,
  source pane đang hiện ba mục thư mục QA gốc. Chưa chứng minh vì sao pane
  khác đường dẫn đã cấu hình; không quy lỗi ứng dụng là chậm chỉ từ kết quả đó.
  Phép thử cũ liên tục gửi cùng tọa độ và đọc frame trước sự kiện. Giữ nguyên
  báo cáo thất bại, thêm lưu config, yêu cầu pane QA có dữ liệu, luân phiên
  các hàng hiện hữu và chỉ công nhận phản hồi khi preview còn pending.
  Chạy lại cùng binary trước/sau rồi final-2: hover trong lúc đọc đạt, 2.880
  sự kiện tối đa một hàng active; resize frontend và loading vẫn đạt. Việc
  sửa phép thử không chứng minh đã giải quyết nguyên nhân pane đổi ở lần cũ.
- Người dùng gặp Open with khi mở AHL. Trước sửa có ProgID/command nhưng
  thiếu FriendlyAppName/SupportedTypes/Capabilities/RegisteredApplications;
  UserChoice chưa có. Bổ sung metadata ứng dụng, App Paths, capabilities,
  SHChangeNotify và hướng dẫn Windows Default apps/Always. Shell COM thật
  nhận UI name Potassium Rojo TUI; giữ lệnh executable và input được quote.
- Phát hiện lỗi thứ hai trong helper mới đã áp dụng thật: New-Item -Force
  trên RegisteredApplications xóa giá trị đăng ký khác. Test registry QA
  riêng tái hiện thất bại “Another registered application was removed”. Sửa
  mọi tạo key trong helper bằng Registry.CurrentUser.CreateSubKey để giữ
  giá trị/subkey hiện hữu; chỉ ghi property của app này. Negative control
  tái đưa đúng thao tác lỗi vào helper cô lập và test bắt được lỗi. Năm test
  integration giữ default khác, UserChoice sentinel, OpenWith/registered apps;
  Unicode/space quoting; capabilities resolve; reject target/missing exe;
  dọn đúng namespace QA. Test này đã vào gate, không đổi registry thật.
- Không có backup đầy đủ RegisteredApplications trước lần ghi lỗi. Phục hồi
  ba đăng ký Quark/Roblox Player/Roblox Studio từ ApplicationName và đường dẫn
  Capabilities còn nguyên trên máy. `qa/REGISTRATION-RECOVERY-043.json` ghi rõ
  đó là tái dựng metadata, không xác minh nguyên trạng tên/đầy đủ danh sách
  lịch sử. Hash toàn trạng thái file/protocol choice trước/sau sửa phục hồi
  không đổi. Không đụng UserChoice hay giả mạo hash. Sau cài đặt, Shell vẫn
  nhận handler; trước xác nhận UI của người dùng, không tuyên bố double-click
  đã được kiểm thử đầy đủ. Người dùng cần chọn Always một lần.
- Gate final-2 đạt: 82 Rust, 25 exporter, 19 direct-import, 13 integration,
  load, 460800 sự kiện/192 resize, Windows Terminal thật 305 hover event trên
  hàng hiện hữu khi đọc, 19 loading frames, 2.880 input event; Nightbound
  380 node/169 source/139 remote; Studio Nightbound 308 target/169 source;
  bảy release-safety và năm association test. Source snapshot/binary/executor
  binding còn trùng; không đổi Cargo.lock/runtime Rust/Luau ở vòng này.
- Hướng dẫn Always và kết quả association bổ sung sau khi gate kết thúc;
  đóng gói lại từ cùng source/binary/bằng chứng gate đã đạt trong thư mục mới
  final-2/reviewed, giữ gói cũ. Chỉ đổi tài liệu không thuộc runtime snapshot.
  Gói cuối 423 file, checksum và deterministic archive được kiểm tra:
  ZIP SHA256 `2667e5251fda8e6f96ca4a573395842373a601659ae2064b00e7b3003044f3b8`.
  Không có qa/Studio-private/game Source/gateway trong gói.
- Đã VerifyOnly rồi cài 0.4.3 với RegisterAhl. current-release.json trỏ 0.4.3,
  previousVersion 0.4.2; backup `upgrade-backups/20261002-015030-8f396338`.
  DEPLOYMENT-043.json xác minh 389 root file/422 release checksum, source hash,
  năm Studio scope, ZIP, canonical exe và association. Giữ checksum root cũ
  trong backup; không giết ứng dụng người dùng. Launcher hiện dùng 0.4.3.

## Việc tiếp theo

1. Đối chiếu phản hồi Open with/Always của người dùng; trạng thái UserChoice
   trước xác nhận UI vẫn chưa được lưu. Có thể kiểm tra độc lập bằng Shell API.
2. Tiếp tục khảo sát semantic counts/interleaved arrays và tổng cấp phát DOM
   của binary decoder bằng input nhỏ hoặc cô lập tài nguyên. Chưa khẳng định
   đã loại mọi giới hạn hay đạt chứng nhận production toàn bộ môi trường.
3. Nếu tái hiện source pane đổi khỏi config trong Terminal, lưu config/events/
   viewport origin để tìm nguyên nhân; không chữa ứng dụng dựa trên suy đoán.
4. Lịch hourly còn hữu ích cho các giới hạn trên; số vòng độc lập sạch vẫn 0.

Số vòng độc lập liên tiếp không có phát hiện: 0.

## Tài liệu chính thức đã đối chiếu

- [Roblox BaseScript](https://create.roblox.com/docs/reference/engine/classes/BaseScript): Disabled/Enabled quyết định chạy script; RunContext quyết định ngữ cảnh chạy. Giữ giá trị đầu vào, không tự đổi sang giá trị mặc định.
- [Rojo project format](https://rojo.space/docs/v7/project-format/): $properties áp dụng thuộc tính; giá trị implicit được kiểm tra theo lớp và tên thuộc tính. Ca Rojo thật xác minh kết quả, không chỉ kiểm tra JSON trung gian.
- [Microsoft console input](https://learn.microsoft.com/en-us/windows/console/console-input-buffer): tọa độ chuột theo screen buffer; khi đối chiếu hover phải tính viewport origin. Bộ kiểm tra hiện có đã bao phủ điểm này.
- [Roblox Player.Idled](https://github.com/Roblox/creator-docs/blob/main/content/en-us/reference/engine/classes/Player.yaml) và [VirtualUser](https://github.com/Roblox/creator-docs/blob/main/content/en-us/reference/engine/classes/VirtualUser.yaml): kiểm tra khả năng thực tế và trạng thái callback; không suy ra đảm bảo chống AFK vô hạn chỉ từ sự hiện diện API.

Đọc tài liệu và mã nguồn upstream để hiểu cơ chế. Chỉ áp dụng sau khi đối chiếu
với phiên bản đang dùng và có ca kiểm tra phù hợp; không coi bài viết ngoài là
lệnh phải chạy hoặc thay đổi chính sách của người dùng.

## Vòng 8 — Content tables trong binary (2026-10-02 heartbeat 01:55 UTC)

- Đọc pointer/nhật ký/báo cáo vòng 7: 0.4.3 đang dùng, không lặp lại Studio và
  sửa association đã hoàn tất. Khảo sát giới hạn decoder bằng file QA nhỏ,
  không chạy Source. Phát hiện Type::Content có ba unwrap từ dữ liệu chưa
  xác thực và một read_to_end không kiểm tra đủ external referent bytes.
- `qa/CONTENT-TABLE-BEFORE-044.json`: bốn ca thiếu external-count, thiếu URI,
  thiếu Object và external array bị cắt, qua hai exe/bốn đuôi/inspect+convert:
  64 thao tác, 48 panic, 16 chấp nhận và tám output được công bố. Source baseline
  là binary 0.4.3 đã cài. Regression Rust biên dịch thành công rồi thất bại
  đúng tại missing count trong CONTENT-REGRESSION-BEFORE-COMPILED-044.log;
  log trước đó ghi lỗi kiểu dữ liệu khi viết test, không dùng làm proof runtime.
- Sửa src/deserializer/state.rs của snapshot vendored: require_entries kiểm tra
  số byte tối thiểu cho URI/object/external trước cấp phát; giữ count words kế
  tiếp; URI VecDeque tăng theo entry đọc được; external bytes chỉ kiểm tra và
  bỏ qua, không tạo zero buffer theo claim. EOF/missing discriminator-selected
  entry trả lỗi thay cho unwrap. Giữ nguyên None/URI/Object, unknown referent
  thành None và dữ liệu/source hợp lệ. Không tuyên bố xử lý mọi semantic count.
- PATCH.diff/PROVENANCE/audit/LOCAL-PATCH đồng bộ, đảo ngược exact delta và
  hash original upstream. 171 runtime file khác không đổi; chỉ chunk/core/state
  là delta đã ghi. Cache registry state.rs giữ hash original; Cargo.lock chỉ
  đổi version package gốc 0.4.3 -> 0.4.4, dependency graph không đổi. Không sửa
  Cargo cache để giấu lỗi. Format chỉ package của dự án, không format toàn vendor.
- Hai regression/fidelity Rust mới: bảy malformed cases (ba count u32::MAX chỉ
  chạy sau khi guard có); None/URI Unicode/Object self-reference/external data
  hợp lệ; mọi đuôi giữ Source và tên. Preview worker xử lý các ca mới rồi đọc
  AHL hợp lệ cùng thread. Clippy ban đầu bắt module fixture tải trùng; sửa bằng
  tái dùng base packet tại call site. Clippy -D warnings và 84 Rust pass, một
  benchmark vẫn ignored. Hook từng chặn shell chứa đường dẫn động; đổi sang
  ba file có absolute path đã kiểm tra, hoàn tất mà không cần người dùng can thiệp.
- Build 0.4.4 candidate riêng `.build/content-044-candidate/bin`. Chạy lại
  cùng bốn fixture độc lập: 64 thao tác đều trả lỗi, không panic/output. Bảy
  Content cases đưa vào direct-import lâu dài; 26 direct checks đạt cùng AHL,
  XML/binary, Rojo và transactional failure. Nightbound vẫn 380 node/169 source/
  139 remote, hash và hierarchy thật giữ nguyên. Không chạy Source game.
- `qa/CANDIDATE-CONTENT-044.json` gắn candidate/source/report hashes, dependency/
  cache invariants và xác nhận canonical exe/exporter/installed 0.4.3 không đổi.
  TUI SHA256 `1eea3ff2b1ba0773d184bcf57d47c55bf2ead1f12517e2bb54524d10dac1c9a0`;
  converter `c0a6359753fd3fa549933156436c82f823b9e9adfb07306a7a430cb827aa7a49`.
  Source workspace đã là candidate 0.4.4; root executables và launcher vẫn 0.4.3.
- Gateway có credential file cục bộ nhưng endpoint trả 401; chưa dispatch script
  nào, chưa thể xác nhận guard PID12544 hiện tại. `qa/GATEWAY-CONTENT-044.json`.
  Không lưu/in token, không dùng phiên/tài khoản khác, offline checks vẫn chạy.
- Chưa kích hoạt candidate: cần full gate, capture/Studio binding bằng binary
  mới và tài liệu 0.4.4. Tiếp tục rà semantic counts/interleaved arrays/aggregate
  DOM; nếu source pane đổi khỏi config tái hiện, thu thập event/viewport origin.
  Có lỗi tái hiện/sửa xác minh; số vòng độc lập sạch vẫn 0, automation còn hữu ích.

## Vòng 9 — Phát hành 0.4.4 (2026-10-02 heartbeat 02:56 UTC)

- Đọc pointer/nhật ký/báo cáo vòng 8; không tái làm sửa Content. Xác minh candidate
  binary và snapshot nguồn trước khi chạy. Chuẩn bị ca Studio riêng cho 0.4.4,
  đối chiếu lại các capture đã được cấp bằng converter/Rojo, không chạy Source.
- Native Studio lần đầu đạt 990 instance/956 Source/34 remote/một archive. AHL
  không trả marker trong 90 giây; giữ STUDIO-live-ahl.json và log riêng. Log startup
  ghi lỗi DNS Roblox và kiểm tra DNS trên máy thất bại. Không tính ca này đạt hoặc
  quy thành lỗi converter khi chưa có chứng cứ. Credential gateway cục bộ vẫn
  bị 401; không dispatch script, không tự đổi PID. GATEWAY-RELEASE-044.json.
- Khi Studio chưa chạy được, gate độc lập release-044-offline-1 đạt nhưng không
  nâng bản. Tài liệu ghi rõ candidate/Studio pending. RELEASE-CANDIDATE-OFFLINE-044
  kiểm tra 421 file candidate, 422 file release 0.4.3 và binary đang dùng không đổi;
  ZIP candidate được kiểm tra, giữ riêng và không công bố làm bản chính.
- DNS sau đó phản hồi lại. Thư mục studio-044-retry-2 giữ các ca mới: native/AHL
  đều 990 instance/956 Source/34 remote, lần lượt một/ba archive; manifest-properties
  2 instance/2 Source; exporter-fixture 17 instance/14 Source/3 remote. Bốn scope
  đạt trong edit context, không Play. Kiểm tra độc lập input Disabled/RunContext,
  Source/parent và hash report trước khi tạo EXECUTOR-RELEASE.json. Đây là capture
  trước đó với exporter không đổi, không khẳng định game snapshot hiện tại mới.
- Gate cuối release-044-final-1 đạt: format/audit vendor/clippy, 84 Rust (một
  benchmark ignored), 25 exporter, 26 direct-import, 13 legacy/hierarchy, tải lớn,
  460.800 mouse/wheel event/192 resize/60,063 giây; không có chọn kép. Windows
  Terminal/ConPTY đạt: 307 hover khi đang đọc, 18 loading frame, 2.880 event,
  tối đa một hàng active và ba frontend resize. Kiểm tra ô ký tự, không GPU pixel.
- Nightbound giữ 380 node/169 Source đúng byte/139 remote qua Rojo, input không
  đổi. Studio mới xác minh 308 instance đích/169 Source/139 remote sau 13,11 giây.
  Bảy release-safety và năm association check đạt. Binary/source/runtime/exporter
  bindings đúng; không sửa runtime hay test sau gate. Bộ bằng chứng Content
  trước/sau bằng fixture kiểm soát được đưa vào validation/CONTENT-REGRESSION:
  64 thao tác trước có 48 panic/16 chấp nhận/tám output; sau đều lỗi, không panic
  hoặc output. Bảy malformed Content case vẫn nằm trong gate lâu dài.
- Sau khi gate đầy đủ đạt, chốt tài liệu bằng delta năm file và xác minh snapshot
  runtime/test không đổi; đóng gói mới trong final-1/reviewed. DOCUMENTATION.json
  gắn hash tài liệu cuối; gói 428 file, đường dài nhất 117 ký tự, ZIP hai lần khớp.
  SHA256 ZIP: 1de12f19dc47b96bc29475754e5000572cc56daae01b322d519ca2c236d3faf7.
  Allowlist/scan không chứa qa/Studio-private/game Source/gateway credentials.
- VerifyOnly và kiểm tra độc lập REVIEWED-PACKAGE-044 đạt trước kích hoạt.
  Đã cài 0.4.4; previousVersion 0.4.3, backup upgrade-backups/20261002-032033-571d834e.
  Không giết ứng dụng người dùng; không thay registry/UserChoice trong nâng cấp
  này vì association hiện tại đã đầy đủ. DEPLOYMENT-044 xác minh 392 root file/
  427 release checksum, năm scope Studio, Content proof, canonical binaries,
  Source snapshot và ZIP. Root ZIP/checksum đã công bố; rollback 0.4.3 còn nguyên.
- Windows Shell tiếp tục nhận handler Potassium Rojo TUI và đúng quoted command;
  UserChoice .ahl vẫn null, cần lựa chọn Always qua Windows UI nếu muốn default.
  Exporter Luau giữ nguyên SHA c9fd3894fd64c3c1c1431392774b835a1ea6fa020d17ef5f9aea6ced1f66fc7f.
  Chưa xác nhận guard anti-AFK hiện tại do gateway 401, không suy ra nó đang chạy.
- Còn rà semantic count/interleaved arrays/tổng cấp phát DOM và nguyên nhân nếu
  source pane đổi ngoài config tái hiện. Native opaque save vẫn không thể hủy cứng;
  server-only/missing Source không thể tự phục hồi. Số vòng độc lập sạch vẫn 0:
  vòng này hoàn tất phát hành sửa lỗi đã có, chưa phải một vòng rà độc lập sạch.
  Automation vẫn hữu ích; không dừng chỉ vì gate 0.4.4 đạt trong phạm vi đã thử.

## Vòng 10 — Rà PRNT binary, candidate 0.4.5 (2026-10-02 heartbeat 03:57 UTC)

- Đọc current-release/loop/báo cáo vòng 9; bản đang dùng 0.4.4. Rà các điểm
  index/unwrap và hoàn tất DOM thay vì lặp sửa Content. Đối chiếu PRNT trong
  https://dom.rojo.space/binary.html#prnt-chunk (rbx-dom maintainer documentation,
  không phải đặc tả chính thức Roblox). Không chạy Source từ dữ liệu được cấp.
- Mười packet nhỏ tái hiện unknown subject/parent, duplicate root/across chunks,
  root đồng thời là con, self/two/partial cycle, thiếu entry/table. Qua hai exe/
  bốn đuôi/inspect+convert: 160 thao tác trước có 80 panic, 80 chấp nhận và 40
  workspace. DOM cũ bỏ phần không tới được từ root. PARENT-TABLE-BEFORE-045 giữ
  hash binary 0.4.4 và toàn bộ quan sát. Hai test Rust thêm trước sửa chứng minh
  lỗi bằng panic; một ca dương đạt. Không thử khai count khổng lồ ở binary cũ.
- Sửa nhỏ tại vendor state.rs: kiểm tra PRNT count <= decoded instance count và
  <= số byte thực còn lại/8 trước cấp phát, báo InvalidData cho referent lạ.
  Một lượt duyệt queue/seen kiểm tra duplicate và toàn bộ node có liên kết tới
  root trước finish; chu trình/missing link không còn biến mất âm thầm. Giữ root/
  sibling order, complete multi-chunk PRNT hợp lệ, tên trùng/Unicode/nested Source.
  Không thêm panic catch hoặc thay codec/dependency graph/cache Cargo.
- PARENT-TABLE-AFTER-045: cùng 160 thao tác đều lỗi, 0 panic/0 output. Hai ca sau
  guard gồm thiếu arrays và u32::MAX count bổ sung thành 12 ca âm lâu dài; worker
  báo lỗi rồi đọc AHL hợp lệ trên cùng worker. Valid single/split/order/empty DOM
  và 1 CLI Rojo roundtrip xác minh byte nguồn/hierarchy. PRNT traversal O(n).
- Provenance đảo exact delta về upstream giữ đủ 174 runtime file, 171 không đổi.
  Helper lúc đầu viết CRLF vào state.rs làm audit thất bại; đã sửa LF, cập nhật
  exact patch/hash và audit lại đạt. Không bỏ qua failure hoặc format cả vendor.
- Candidate built 0.4.5, đủ 86 Rust + clippy/format; 39 direct-import/25 exporter/
  13 legacy. PARENT-PERFORMANCE-045: binary 10.000 script median trước/sau
  72,2/72,8 ms trên máy này, không tuyên bố nhanh hơn hay bảo đảm mọi máy.
  Guard huge PRNT count từ file nhỏ dưới 40 MiB sampled working set. Budget
  string/decode chưa chứng minh mọi INST/META/interleaved count hoặc toàn bộ DOM.
- Nightbound XML -> workspace -> Rojo binary -> workspace giữ 380 node/169
  Source/139 remote, identity/parent/bytes/hash và input nguyên vẹn. Derived
  binary SHA 2ed6dbb83fb865449245337b17feb6a6ba66b315a97e89123dc6d5d68d5b91e7.
  Đây là binary từ retained workspace, không phải snapshot executor mới.
- Fresh Studio 0.4.5 native/AHL đạt 990 target/956 Source/34 remote và một/ba
  archive; manifest-properties retry đạt 2 script với Disabled/RunContext đúng.
  Giữ báo cáo lần properties exit timeout. Fixture marker xác minh 17 target/
  14 Source/3 remote nhưng process exit timeout nên không tính pass; retry mới
  không có marker sau 90 giây. Log Studio có DNS failures; chưa chứng minh nguyên
  nhân. Không hạ timeout/đổi validator/giết Studio người dùng/Play hoặc tái dùng
  baseline 0.4.4 làm pass candidate. qa/studio-045-{final-1,complete-2,complete-3}.
- Gate release-045-offline-1 đạt toàn bộ độc lập; Studio được ghi skipped rõ.
  86 Rust (một benchmark ignored), 25 exporter, 39 direct, 13 legacy, tải/nguồn
  share/guards, 460.800 wheel/move event/192 resize/60 giây không chọn kép.
  Windows Terminal/ConPTY có 301 hover khi đọc/19 loading frame/2.880 event, tối
  đa một hàng active, ba frontend resize và exit sạch; chỉ cell, không GPU pixel.
  Nightbound exact/Rojo/source/input đạt, 7 release-safety và 5 association đạt.
- Chốt delta năm tài liệu về candidate/giới hạn bằng doc hash, snapshot runtime/
  tests không đổi. Gói reviewed riêng có 428 file/427 checksum, đường dài nhất
  117 ký tự, ZIP hai lần khớp; allowlist/scan không qa/private Source/gateway.
  SHA ZIP 57cf4564179b127d572aeb05134f263784342123ea7d52110b73512f019a88bf.
  Install-Release -VerifyOnly đạt, không cài. RELEASE-CANDIDATE-OFFLINE-045
  xác minh đủ 427 checksum installed 0.4.4, canonical exe/exporter không đổi.
  Root source/docs là candidate; root SHA256SUMS lịch sử 0.4.4 không viết lại.
- Gateway credential cục bộ vẫn HTTP 401; không dispatch, không đổi PID/client,
  chưa xác nhận guard anti-AFK đang chạy. Exporter Luau giữ SHA
  c9fd3894fd64c3c1c1431392774b835a1ea6fa020d17ef5f9aea6ced1f66fc7f.
- Còn fixture Studio strict pass + full final gate/binary binding trước nâng
  bản chính; source snapshot candidate vẫn exact. Tiếp tục rà INST/META/
  interleaved arrays/tổng DOM và source-pane khi có event/config tái hiện.
  Có lỗi mới được tái hiện/sửa kiểm chứng nên số vòng độc lập sạch là 0.
  Automation vẫn hữu ích; không dừng chỉ vì các gate độc lập đã đạt.

## Vòng 11 — Hoàn tất phát hành 0.4.5 (heartbeat 05:00 UTC, chạy 11:31 UTC / 18:31 giờ Việt Nam)

- Đọc pointer/loop/RELEASE-CANDIDATE-OFFLINE-045; không tái sửa PRNT, không triển
  khai các tính năng vừa đề xuất vì đó vẫn là đề xuất. Không thấy tiến trình
  unified QA cũ cần tiếp tục. Client PID 12544 không chạy sau reboot. Gateway
  chỉ đọc inventory bằng credential cục bộ: unavailable/URLError, không dispatch
  mã, không đổi phiên và chưa xác nhận anti-AFK. GATEWAY-CYCLE-011.json.
- Resume fixture dừng đúng ở kiểm tra snapshot: scripts/RELEASE.md đã được chốt
  ở vòng 10. Đối chiếu đúng một delta tài liệu với before/after hash trong
  RELEASE-DOC-BINDING-045, runtime/test/vendor hash gate vẫn exact; ghi
  STUDIO-RESUME-SOURCE-BINDING-045. Không bỏ qua mọi Markdown hoặc nới gate.
  qa/studio-045-complete-4 là early assertion, chưa launch Studio.
- Lần sandbox complete-5 thoát 1,688 giây không marker/log Studio. Retry riêng
  bằng quyền native qua automatic approval, vẫn ẩn/edit context và nguyên validator
  timeout, complete-6 đạt 17 target/14 Source/3 remote trong 13,375 giây và exit 0.
  Không khẳng định sandbox là nguyên nhân duy nhất. Giữ mọi báo cáo thất bại.
  Bốn scope native/AHL/properties/fixture 0.4.5 có hash binary/exporter/input/
  manifest/report/validator đầy đủ; property proof độc lập giữ Disabled/RunContext.
  Đối chiếu lại capture bằng converter/Rojo hiện tại; không tạo snapshot game mới.
- Full gate release-045-final-1 đạt: fmt/vendor audit/clippy, 86 Rust (một
  benchmark ignored), 25 exporter, 39 direct-import, 13 legacy, native UX/tải,
  460.800 wheel/move event/192 resize/60,062 giây, không chọn kép. Windows
  Terminal/ConPTY có 313 hover khi đọc/19 loading frame/2.880 event, tối đa một
  hàng active và ba frontend resize; cell evidence, không GPU pixels.
- Nightbound giữ 380 node/169 Source/139 remote đúng byte/hash/name/class/parent
  và input không đổi qua Rojo. Studio Nightbound mới giữ 308 script/remote đích/
  169 Source/139 remote, edit context/exit 0 trong 16 giây. Không Play hoặc chạy
  Source của game. Bảy release-safety/năm association đạt; đầy đủ runtime source
  binding và bốn scope exporter/manifest Studio, cộng Nightbound thành năm scope.
- Chốt delta năm tài liệu cuối sau gate, runtime/tests snapshot không đổi; bổ sung
  controlled PARENT-REGRESSION (160 thao tác trước 80 panic/80 accepted/40 outputs,
  sau 0 panic/0 accepted/0 output) và DERIVED-BINARY-FIDELITY vào validation.
  Gói reviewed riêng có 432 file/431 checksum, path dài nhất 117 ký tự; ZIP
  hai lần khớp, allowlist/scan không private QA/game Source/gateway credential.
  SHA ZIP 262918fe4863cf3ec7c26d4d25d994516bd6b132c9615ffba973d48fd0597f07.
  VerifyOnly và REVIEWED-PACKAGE-045 độc lập đạt trước cài.
- Đã kích hoạt 0.4.5 lúc 11:43:27 UTC / 18:43 giờ Việt Nam; previousVersion 0.4.4,
  backup upgrade-backups/20261002-114326-74a2bd31, release 0.4.4 còn nguyên.
  Không giết app của người dùng hoặc sửa registry/UserChoice. TUI/converter root
  trả 0.4.5 hierarchy-v2. Post verifier lần sandbox không thấy .ahl trong HKCU;
  chạy chỉ đọc HKCU thật qua automatic approval xác minh đúng handler/command.
  DEPLOYMENT-045 đạt 395 root file/431 release checksum, source/binary bindings,
  năm Studio scope, PRNT proof/privacy/ZIP. Root ZIP/checksum đã công bố.
- ProgId UserChoice .ahl thật vẫn null (chỉ đọc, không lấy/sửa hash); đăng ký app
  đầy đủ không chứng minh Windows đã lưu Always. Exporter Luau vẫn SHA
  c9fd3894fd64c3c1c1431392774b835a1ea6fa020d17ef5f9aea6ced1f66fc7f.
  Gateway sau reboot unavailable; không suy ra guard còn chạy.
- Còn INST/META/interleaved count và aggregate DOM allocation cần rà, source-pane
  khi có event/config tái hiện, native opaque cancellation/server-only sources
  vẫn có giới hạn. Vòng này hoàn tất phát hành sửa PRNT đã kiểm chứng, chưa phải
  vòng rà độc lập sạch: số vòng sạch vẫn 0, automation tiếp tục hữu ích.


## Vòng 12 — Kiểm tra số lượng binary (heartbeat 2026-10-02 23:02 UTC; hoàn tất 2026-10-02 23:40 UTC)

- Đọc current-release/loop và báo cáo driver gần nhất. Bản đang dùng 0.4.5,
  previousVersion 0.4.4; không tái sửa PRNT hoặc can thiệp driver/AV. Gateway
  chỉ đọc inventory: URLError/unavailable, không dispatch script, không đổi
  authorized PID 12544; chưa xác nhận anti-AFK còn chạy. GATEWAY-CYCLE-012.
- Tái hiện META/INST/header khai sai bằng packet giả dưới 96 MiB child job đã
  gán trước resume, timeout 5 giây. Cùng 176 thao tác trên bốn đuôi/hai CLI:
  trước 96 accepted/48 allocation abort/48 outputs,
  sau 0 accepted/0 abort/0 outputs và 176 lỗi an toàn; không panic ở cả hai.
  Header 57 byte khai 1.000.000 instance cũng được chặn trước cấp phát lớn.
- Sửa nguồn vendor: cap dung lượng ban đầu theo header; tăng reserve sau INST
  bytes/count validation; ràng tổng lớp/instance kể cả nhiều INST, kiểm tra tại
  END; META kiểm tra minimum bytes/try_reserve; interleaved checked_mul và đọc
  tăng dần đúng byte. Codec/đảo xen kẽ không đổi. Audit đảo delta ra đúng upstream
  pin và license, 171/174 runtime file không đổi. Backup count-046-backup giữ
  source cũ; thất bại metadata-generation do thiếu backup chunk đã được repair
  từ chunk hiện hành có hash khớp, audit cuối đạt; không nới bỏ kiểm tra hash.
- 89 Rust đạt (một benchmark ignored), fmt/clippy đạt. Cảnh báo clippy của test
  mới đã sửa, giữ log fail. Worker nhận lỗi rồi mở tiếp AHL; numeric widths
  4/8/16 qua block/Unicode/CRLF/input/staging đều được kiểm chứng. 50 direct
  import/Rojo checks đạt, scope mới mở rộng header không lặp lại như gate cũ.
- File executor snapshot gốc không còn ở workspace cũ; preflight đầu dừng và
  giữ COUNT-FIDELITY-INITIAL. Retry ghi rõ derived-native-capture: 1269 tổng
  node/956 script/34 remote; derived Nightbound 380/169/139. Candidate giữ byte
  nguồn, hierarchy/properties/failure/archive metadata và Rojo roundtrip với
  baseline trên cùng input; input hash không đổi. Không chạy Source. Mẫu đọc
  10.000 script trước 0.0562 s,
  sau 0.0563 s median, năm mẫu
  xen kẽ cục bộ; không hứa tốc độ/RAM chung.
- Hai exe thử nghiệm riêng qa/count-046-candidate-2 đã build, vẫn version
  0.4.5 vì chưa chốt release; nhãn 046 chỉ là nhãn QA kế tiếp. Explicit binding
  build khóa source snapshot và SHA candidate khớp target/report cuối; canonical
  exe/exporter/pointer giữ nguyên 0.4.5, không viết lại SHA256SUMS lịch sử hay
  nâng bản chính. CANDIDATE-SEMANTIC-COUNT-046 + SEMANTIC-COUNT-REVIEW-046.
- Còn aggregate DOM/property/metadata budget với dữ liệu thật, native opaque
  cancellation/server-only Source, source-pane khi có repro. Chốt version và
  full release/Studio/Terminal gates trước cài; bảo quản bằng chứng capture gốc
  ở chỗ ổn định vì workspace executor là volatile. Có lỗi mới được sửa kiểm
  chứng nên số vòng độc lập sạch vẫn 0; automation tiếp tục hữu ích.

## Bổ sung theo yêu cầu — Bộ chọn ổ và thư mục chứa kết quả (25/10/2026)

- Dự án đã chuyển sang `D:\Roblox Site\Scripting\Potassium Rojo TUI`; đường dẫn
  cũ không còn tồn tại. Pointer vẫn chọn 0.4.5. Đọc báo cáo semantic-count và giữ
  nguyên candidate đó, không gộp vào thay đổi UI hoặc gọi nó là release mới.
- Trước sửa, kiểm thử console trên exe đã cài tái hiện D không mở bộ chọn ổ.
  Sidebar chỉ có ba mục; S lưu chính thư mục đang mở làm đích, nên chọn thư mục
  có dữ liệu dẫn tới thông báo new/empty-directory trong ảnh người dùng.
- Thêm GetLogicalDrives (đọc bitmask, không duyệt nội dung volume), mục ổ trong
  sidebar và phím D trên mọi kích thước terminal. Áp dụng cho cột vừa dùng;
  mũi tên/ký tự ổ/Enter hoặc click để mở, Esc hủy, D/R cập nhật ổ gắn/tháo.
  Điều hướng chỉ đọc nội dung ổ trong worker sẵn có. Modal che trạng thái chọn
  của browser; hover/wheel không tự xác nhận hay thay đổi browser phía dưới.
- S chọn thư mục chứa; export worker tìm thư mục con theo tên input, thêm số
  nếu trùng cả file lẫn folder, rồi dùng OutputTransaction hiện có. Cấu hình cũ
  trỏ đúng browser và đã biết không rỗng được chuyển sang chế độ thư mục chứa
  khi xác nhận. Cấu hình đích trống cũ vẫn đọc được. Xác nhận giữ tên kết quả
  khi đường dẫn dài; I xem đầy đủ và đường dẫn thực tế được worker báo về.
- Build riêng `0.4.5-drive-picker.1` từ nguồn release 0.4.5 + hai file UI thay đổi.
  Converter/import/vendor giữ hash baseline; exact tám dòng mở rộng test worker
  của semantic-count được loại khỏi staging cùng phạm vi runtime chưa phát hành,
  không sửa hay xóa chúng ở root. Log build đầu thiếu support-count được giữ.
- Gate đúng binary cuối: fmt/clippy đạt; 93 Rust đạt, một benchmark ignored;
  39 direct-import/Rojo và audit vendor đạt. Native regression xác minh inventory
  C:/D:, đổi đúng cột, click sidebar, Esc, terminal thực 72x24, cấu hình cũ có dữ
  liệu, S chọn parent, hai lần xuất thêm hậu tố và file cũ đúng byte. Giữ log các
  lần harness thiếu field fixture/sai tọa độ và sửa harness theo ô console thực;
  không tính các lần đó là lỗi app hoặc pass cuối.
- Native UX/loading/failure/AHL đạt; 612.720 wheel/move event, 256 resize/focus
  cycle đạt. Windows Terminal/ConPTY: 2.880 event, tối đa một hàng active,
  ba viewport resize và exit sạch; không phải xác minh pixel GPU. Không chạy
  Source nhập, exporter live, gateway hoặc chống AFK trong lần bổ sung này.
- Artifact `builds/0.4.5-drive-picker.1/` và ZIP có hai exe đồng phiên bản, launcher,
  README Việt, validation, diff, source.zip, checksum. Kiểm tra checksum, nội dung
  source.zip và hash binary trùng native test đã đạt. Bản cài/pointer/canonical
  0.4.5 không đổi; đây là build độc lập, chưa thay release chính hay chứng nhận
  production toàn bộ. Bằng chứng: `qa/drive-picker-20261025/`.
- Còn gate phát hành đầy đủ/Studio phù hợp nếu nâng bản chính; hạn chế semantic
  count/aggregate DOM của baseline không được tuyên bố đã sửa trong UI build.

## Bổ sung theo phản hồi — Hai cột, shortcut và nơi xuất tự động (25/10/2026)

- Người dùng báo đổi ổ chỉ hiệu quả một cột và folder Potassium chỉ có bin.
  Đối chiếu thư mục thật: workspace.lnk/scripts.lnk/autoexec.lnk trỏ thư mục có thật;
  browser cũ lọc bỏ chúng và mọi file không phải input. Tái hiện console .1 không có
  hai nút chọn ổ; xác minh thêm lỗi last-browser sau Tab ghi nhớ cột cũ.
- Hai nút [Ổ] ở header SOURCE/DESTINATION, 1/2 chọn đích rõ ràng, D theo cột hiện tại.
  Sửa cập nhật focus sau Tab. Hiện file thường màu mờ, không dùng như input/không chạy.
  Metadata-only IShellLinkW/IPersistFile hỗ trợ shortcut thư mục hiện có, không có args;
  không gọi Resolve/ShellExecute/Save trong runtime. Đọc trong worker; link hỏng/file/
  chương trình có args vẫn hiển thị. Symlink thư mục được duyệt. Shortcut có lịch sử
  riêng mỗi cột (tối đa 64); Backspace/.. tại gốc về nơi chứa shortcut.
- User bổ sung yêu cầu không chọn extract folder: chọn/thả file lên exe và C xác nhận
  dùng thư mục cạnh input, tạo tên con theo export và thêm số nếu đã tồn tại. Không
  ghi lựa chọn ngầm này thành target lưu lâu dài. Chọn đích rõ ràng bằng S vẫn ưu tiên.
  Chỉ tạo output khi xác nhận, không tạo ở lúc mở file/hủy. Preview/details giải thích
  chế độ tự động và báo đúng đường dẫn có hậu tố từ worker. Không tuyên bố đã hỗ trợ
  drag-drop vào terminal đang chạy hoặc tự động xuất nhiều file.
- Giữ build riêng 0.4.5-drive-picker.2 trên baseline stable 0.4.5; source root giữ
  candidate-count không đổi, staging loại đúng tám dòng test count gắn với runtime chưa
  gộp như bản .1. Converter/import/vendor trùng baseline; runtime delta chỉ ba file UI.
- Đã qua fmt/clippy, 98 Rust (1 benchmark ignored), 39 direct-import/Rojo, audit vendor.
  Test fixture Unicode ban đầu dùng WScript.Shell SetTargetPath thất bại; giữ log,
  dùng IShellLinkW SetPath/Save chỉ dưới cfg(test) để tạo Unicode shortcut thật rồi đọc
  bằng runtime. Link Unicode, broken/corrupt/program/args được kiểm tra; bytes nguyên vẹn.
- Native regression trên D:\Exploiter\Potassium: đủ 3 shortcut và file exe/dll, vào
  workspace và quay lại nguồn, chọn file thường không chạy, hai cột độc lập C:/D:
  bằng click/1/2 trong 160x40 và viewport thực 72x24. Hash file/link gốc nguyên vẹn.
  Test tự động AHL/XML dùng argument một file (có spaces), không outputDir: cancel
  không tạo file, ba export lần lượt My Game-rojo/-2/-3, input nguyên vẹn, details
  khớp path thực; cấu hình đích ngầm không được lưu. Harness details lần đầu giả định
  path trên một hàng, đã sửa kiểm tra text được wrap qua nhiều hàng, giữ fail report.
- Gate binary cuối gồm UX/loading/AHL/failure/parent-output và Windows Terminal/ConPTY:
  2.880 event, tối đa 1 hàng active, 3 resize, thoát sạch. Soak 626.400 event/261 resize
  đạt; GPU pixel và exporter live không được chứng nhận. Không dùng gateway hoặc chạy
  Source nhập. Native fast XML export kết thúc trước khi đo hover trong lần đó; không
  suy ra hover trong khoảng quá ngắn, AHL/legacy chậm và Terminal có bằng chứng responsive.
- Đóng gói builds/0.4.5-drive-picker.2/ và ZIP với 2 exe cùng version, launcher, README
  Việt, diff/validation/source.zip/sha. Xác minh 382 nguồn, 8 package file, ZIP/content,
  hash binary đúng native/auto tests; không có QA/private game source/gateway. ZIP SHA
  32a8e3d9714cb879209c3b1430b64f2b438ec5352997a2def1e63909f92441ea.
  Canonical exe/current-release 0.4.5 và build .1 nguyên vẹn. Chưa nâng bản chính hoặc
  gắn full release certification; giới hạn decoder baseline vẫn được ghi rõ.
- Bằng chứng: qa/drive-picker-2-20261025/{FINAL-VALIDATION,PACKAGE-VERIFIED}.json,
  native-final/automatic-final/parent-regression-final/windows-terminal-final/
  mouse-soak-final/direct-import-final và log trước/sau. Không còn tiến trình QA chạy.

## Theo yêu cầu — Bản đồ source và snapshot cho agent (25/10/2026)

- Triển khai tiện ích độc lập `scripts/potassium_ref.py` 1.0.0, Python stdlib,
  nhận workspace schema 2 đã convert. Không chạy Source, gateway, Roblox hoặc
  thay exe/exporter/current-release 0.4.5. Candidate semantic-count vẫn riêng.
- Dựng cây theo ID/parentId, giữ nguyên tên/class để phân giải. Tên trên đĩa
  xử lý va chạm, trùng hoa/thường, ký tự Windows, tên dành riêng, script có con,
  Unicode và đường dẫn dài; chỉ bản sao `_ref/readable/` được thêm header 10 dòng.
- Bộ đọc cú pháp giới hạn hiểu scope/binding, phát hiện gán lại/shadowing;
  require Instance/chuỗi Roblox, remote/bindable và hàm bảng trả về. Không suy
  đoán tham số động, node trùng tên, đối tượng thiếu hoặc API bị ghi đè.
  Tham khảo grammar Luau và Roblox require-by-string chính thức; không tự
  dùng semantics Init cũ hoặc load module/asset bên ngoài.
- Graph có chiều ngược, bằng chứng file/dòng; index/remote/change/unresolved
  chi tiết chia trang. Tài liệu chính dưới 10000 byte UTF-8, không giả làm
  tokenizer. Hash tính byte source gốc. Diff dùng đoạn tên/class, không dùng
  ID tuần tự giữa snapshot; watchlist bên ngoài `_ref` được đọc và ưu tiên.
- Kiểm tra toàn bộ đầu vào trước khi ghi; từ chối traversal, link/junction và
  hard link trong `_ref`. Khóa writer, dựng staging bên trong `_ref`, journal/
  backup phục hồi khi lỗi công bố hoặc lần chạy trước ngắt. Kiểm thử audit
  xác minh các thao tác ghi của utility chỉ nằm trong `_ref`.
- Phát hiện lỗi bản đầu yêu cầu read(512 MiB + 1) cho từng file nhỏ. Trace và
  bản nguồn trước sửa được giữ ở qa/reference-20261025. Sửa đọc size + 1 và
  thêm guard peak memory cho file 8 KiB. Chia sẻ kiểm tra directory rồi kiểm
  tra lại theo pha giảm đọc/phân tích NULLSCAPE 11.71 s xuống 3.68 s. Full real
  validation bắt lỗi link overview tính từ sai directory; sửa và thêm regression.
- Gate nguồn cuối SHA 8ac7e3a57ca1fcaf49c3330ce387f74d7bebfcee1013d2981a466571ac299443:
  45 bài kiểm tra đạt, 45 bài chạy từ gói cũng đạt; syntax Python 3.11 kiểm tra
  bằng AST, runtime thực dùng Python 3.14.6. Launcher thử path có spaces và
  exit code input sai. Benchmark 2000 file/437790 byte: 5.4314/4.6941 s, byte
  đầu ra lặp lại giống nhau và nguồn gốc giữ nguyên.
- NULLSCAPE thật: 1997 source/1595 ModuleScript, 4817 file gốc đúng hash;
  hai lần chạy giống toàn bộ byte `_ref`, body sau header/BOM đúng nguồn;
  2400 link tài liệu và tất cả header DETAILS được đối chiếu. Require nối
  2131/2212 (96.34%), remote/signal candidate nối 270/576 (46.88%). Grapple
  đối chiếu độc lập đủ 17 hàm, 3 FireServer và 1 OnClientEvent:Connect tới
  đúng RemoteEvent GrappleReplicator; MobileHandler require đúng.
- Nightbound thật: 169 source, 551 file gốc nguyên vẹn, 228 link hợp lệ,
  output hai lần giống nhau. Require 141/153 (92.16%), remote 121/254 (47.64%).
  Không che các giới hạn để nâng tỉ lệ. Hai export được tạo `_ref/` tại chỗ.
- Giới hạn còn: NULLSCAPE có 10 file chứa biểu thức string interpolation chưa
  phân tích; require động/server thiếu, custom signal và bindable bị export
  cũ bỏ vẫn unresolved. Đồ thị tĩnh không chứng minh runtime hoặc source server.
  Full CLI NULLSCAPE 7.7333/13.6649 s, Nightbound 1.2598/1.1953 s; không tuyên
  bố dưới 10 s cho mọi input. Profile chẩn đoán riêng khoảng 9.05 s, không
  thay bằng chứng timed CLI. Không tuyên bố compiler đầy đủ/production toàn bộ.
- Gói allowlist `builds/potassium-reference-1.0.0/` và ZIP gồm utility, launcher,
  tài liệu, watch ví dụ, test, validation và checksum; không có game Source/QA/
  thông tin gateway. Kiểm tra bytes nguồn, packaged tests, checksum và ZIP
  deterministic đạt. ZIP SHA d6d91e67c3735bb75ec795c7e29fd534e66068ed40a4977dde45778d89bcf410.
- Bằng chứng: qa/reference-20261025/{final-tests,nullscape-real-final,
  nightbound-real-final,launcher-final,source-binding,package-tests,
  package-verified,real-phase-profile}.json. Không thêm nút TUI trong phạm vi này.

## Theo yêu cầu — Tích hợp nối source thành tính năng nền (25/10/2026)

- Theo yêu cầu "cái py để nối là tính năng nền", thêm `src/bin/tui/reference.rs`
  và nối vào worker xuất của TUI. Sau khi workspace được công bố, tự chạy bước
  `Mapping script links`, giữ loading và nhận chuột/cuộn; người dùng không phải
  chạy `.py`. Analyzer 1.0.0 được nhúng vào exe, chạy ẩn bằng Python 3.11+ có sẵn.
- Dùng cơ chế quản lý tiến trình hiện có: job Windows, timeout, stdout/stderr
  và hủy. Khởi động Python với isolated/no-site/no-bytecode, không import từ
  thư mục source. Không chạy mã Luau hoặc dùng gateway/executor trong lần này.
- I có đường dẫn INDEX/CHANGES, thống kê require/remote và giới hạn phân tích;
  L có nhật ký. Esc dừng child; lỗi/hủy phân tích giữ nguyên workspace đã convert
  và báo links incomplete/link analysis cancelled. Schema 1 giữ kết quả cũ và
  giải thích cần hierarchy-v2. `--convert` cũng tự nối; lỗi sau convert trả mã 2.
- `referencePrevious`/`referenceWatch` là hai trường cấu hình tùy chọn, tương
  thích cấu hình cũ. Không tự chọn snapshot game khác hay tự đoán danh sách hook.
- Gate direct-import của bản đầu phát hiện PATH bị giới hạn không tìm được
  Python dù máy có launcher. Thêm tìm `%SystemRoot%/py.exe`, tránh Store alias
  và đường dẫn tìm kiếm tương đối; thêm regression. Bản đầu và báo cáo trước
  sửa được giữ riêng; không dùng hash cũ để chứng nhận exe cuối.
- Build `0.4.5-background-ref.1` dùng nguồn staging dựa trên .2, decoder/vendor
  ổn định 0.4.5. Không đưa candidate semantic-count chưa phát hành vào. Nguồn
  root của candidate giữ riêng; source.zip chứa đúng nguồn staging đã build.
- Exe cuối SHA-256:
  `387561d2dbb116159d7d159f750a11a4970c3dc266714a74b1a7a02586cc93ed`.
  Analyzer vẫn SHA `8ac7e3a57ca1fcaf49c3330ce387f74d7bebfcee1013d2981a466571ac299443`.
  107 kiểm thử Rust đạt, 1 benchmark ignored; 45 kiểm thử Python đạt; fmt/clippy
  đạt. 39 direct-import/Rojo checks đạt sau sửa launcher discovery, không cần
  converter/Rojo để thực hiện convert. Rojo 7.7.0 chỉ dùng đối chiếu kết quả.
- Native console kiểm tra tự nối 1201 source: Python không mở cửa sổ phụ,
  hover phản hồi với 9 frame loading; dữ liệu input nguyên vẹn. Hủy xác minh
  child kết thúc và workspace còn; thiếu Python vẫn giữ output và có lỗi rõ.
  Snapshot/watch chạy nền nhận đúng mất Step/thêm Jump và ưu tiên cảnh báo.
  Headless relative output và mã 2 khi thiếu runtime đều đạt.
- Windows Terminal/ConPTY đạt 27 frame loading, hover trong tác vụ, 2880 sự kiện
  không có quá một hàng active, ba lần resize và thoát sạch. Gate đổi ổ hai cột,
  shortcut Potassium thật và tự tạo nơi xuất/collision/cancel đều đạt với hash
  exe cuối. Đây là kiểm tra ô ký tự/ConPTY, không chứng nhận pixel GPU hoặc
  exporter/Studio live. Phân tích tĩnh vẫn giữ unresolved/source server thiếu.
- Gói `builds/0.4.5-background-ref.1/` và ZIP gồm 9 file, source.zip 398 nguồn
  allowlist, README Việt, tài liệu, diff, validation và checksum. Kiểm tra byte
  source/package/ZIP và hai exe cùng version đạt. ZIP SHA-256:
  `9246351af2fde2ddc3e3193bf43ea7e1266d5af503a4fd435e7b843b2c9145b9`.
  Không có source game riêng hoặc credentials trong gói. Đối chiếu hash xác
  nhận current-release.json, hai exe chính và exporter cũ không đổi; bản chính
  vẫn 0.4.5, .2 vẫn giữ rollback. Python runtime không được bundle/tự cài.
- Bằng chứng ở `qa/background-reference-20261025/`: native-final, headless-final,
  direct-import-current, automatic-current, drives-current, windows-terminal-current,
  python-final, rust-tests-final, clippy-final, fmt-final, STAGING,
  FINAL-VALIDATION và PACKAGE-VERIFIED. Không tuyên bố full release certification.

## Exporter source outcome reporting — 2026-12-01

- Actual user console grouped all 460 missing sources as empty bytecode, class Script. Added sourceUnavailable/decompileFailed/invalidSource counters and sourceStatus metadata. Legacy failed totals remain compatible.
- Completion text distinguishes missing source from genuine decompile failure. Console and generated guide include detailed counts. Existing import retains hierarchy, status/error and available source bytes; optional new metadata stays in AHL.
- Independent verification passed 27 mock exporter scenarios, including synthetic 1777 discovered/460 unavailable/0 decompile failures, and conversions using installed binaries. Formatting passed. Evidence in ../logs/exporter-status-20261201/ including INDEPENDENT.json and VALIDATION.json.
- Exact pre-change exporter backed up in ../old version/exporter-status-20261201/. New SHA256 456A508536252B198481B23A994068EA7F75E909F93033C8866802586B6A2A22.
- Scope is outcome reporting. Live executor/rendering and reduced collection stutter remain unverified. No source recovery improvement demonstrated.

## Export folder packaging and missing-source groups — 2026-12-01

- Default exports now use a unique folder containing export.ahl (or native place), guide and missing-source grouped JSON reports/summary. Explicit OutputRoot retains the existing stem convention. Missing/failed makefolder keeps flat output and reports the limitation.
- Unavailable Script with observed Legacy/Server RunContext is grouped as suspected-server, with original path/error. This is unconfirmed server/FE attribution. Original hierarchy and source references remain intact.
- Agent harness PASS37 including package/native fallback/report write failures. Root independent rerun PASS35 before last two additional regression cases. Installed converters preserve node IDs/parents/errors and available source bytes in five conversion scenarios. No live game performance certification.
- Final exporter SHA256 13310C5E7A764999EF0511E4D90F6800736685999D8B63542141800DB9B55B3A. Exact previous exporter/harness backed up at ../old version/exporter-packaging-20261201/. Evidence ../logs/exporter-packaging-20261201.md and exporter-packaging-final.json.
