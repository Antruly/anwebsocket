# anwebsocket

纯 AnLang 实现的 **sans-IO WebSocket（RFC 6455）协议层**，可选支持
**permessage-deflate（RFC 7692）**，用于嵌入调用方自己的 I/O 循环。本库
**不做** socket / TCP / IO / 事件循环 / 服务器：调用方喂入收到的字节，并发送
协议层产出的字节。

- 服务端与客户端 HTTP Upgrade 握手解析/生成（HTTP/1.1 Upgrade、
  `Sec-WebSocket-Accept`、子协议选择、扩展协商、101/400/405/426/431 响应、客户端
  响应校验）。
- RFC 6455 帧编解码：FIN/RSV/操作码校验、7/16/64 位长度与最短编码检查、掩码方向
  约束、控制帧限制、分片与重组、未掩码载荷零拷贝 span 视图、可配置
  `max_frame`/`max_message`。
- 跨分片、跨 TCP 切分及帧内部分载荷的增量、快速失败 UTF-8 校验（`u8x32` SIMD
  ASCII 快路径 + 范围 DFA 慢路径）。
- Close 处理：状态码/原因解析、可发送/合法状态码规则、空/1 字节载荷规则、自动
  回 close、ping→pong、pong 消费、close 后状态处理。
- RFC 7692 permessage-deflate 协商与原始 DEFLATE 流，支持上下文 takeover /
  no-context-takeover 语义以及解压输出上限。
- 句柄式、无闭包的 AnLang API，带 pinned 零拷贝事件队列、原地 `bytes` 句柄
  span API（`mask_inplace_pat`/`mask_inplace_fast`、`ws_recv_bytes`、`write_frame_range_at`、
  `parse_frame_bytes`）及可复用 deflate 缓冲。
- SHA-1 通过 OpenSSL EVP，Base64 通过 `std.codec`，DEFLATE 通过 zlib 与小型 FFI
  桥接层（`ffi/`）；不手写哈希或压缩算法。

## 仓库结构

```text
src/
  model.anl      常量、选项、结果/事件/帧类型
  crypto.anl     accept key（OpenSSL SHA-1 + std.codec Base64）
  utf8val.anl    流式 UTF-8 校验（SIMD ASCII + 范围 DFA）
  mask.anl       掩码/去掩码（原地 bytes XOR + 兼容复制路径）
  frame.anl      帧头/载荷解析、编码、close 载荷
  deflate.anl    RFC 7692 原始 DEFLATE/INFLATE 包装
  handshake.anl  服务端/客户端 Upgrade 握手与扩展协商
  conn.anl       连接状态机、事件队列、收发 API
  capi.anl       C ABI 共享库封装（anws_ 解析器/结果/辅助函数）
  main.anl       行式测试/诊断 CLI
include/         anwebsocket.h（C11/C++ 公共头文件）
ffi/             OpenSSL SHA-1 + zlib 桥接与 .anlbind/ABI 绑定
tests/           logic_test.anl 与 Python 向量/Autobahn/压缩/split/fuzz 测试、
                 capi_smoke.py 与 capi_c_smoke.c
tests/bench/     uWS WebSocketProtocol 基准、AnLang 基准、C ABI 微基准
docs/            COMPLIANCE.md、BENCHMARKS.md、C_API.md
```

## 快速开始

依赖：AnLang 工具链（`anlangc` + 标准库）、`clang`/`clang++`、OpenSSL 与 zlib
开发库、GNU Make、Python 3。Makefile 默认指向工作区快照，可覆盖：

```sh
make check                 # 对所有源码模块与测试执行 ffi-check
make build                 # build/anwebsocket + build/logic_test（--cpu native）
make test                  # logic + vectors + Autobahn 移植 + 压缩 + split + fuzz
make autobahn-matrix       # 完整 12.x/13.x 压缩矩阵（216 用例 x 1000 消息）
make build-bench           # build/bench_uws、build/bench_anwebsocket(+_baseline)
make bench                 # REPEATS=3 ROUNDS=15 交替基准
make lib                   # C ABI 共享库 build/libanwebsocket.so
make capi-test             # C ABI ctypes + C11 smoke 测试
make conn-extra-test       # 额外流式/压缩/关闭/window bits 检查
make e2e-transport-test    # 真实回环 TCP + TLS 端到端测试
make bench-capi            # 可选 C ABI 微基准（非 HttpArena 结果）
```

```make
ANLANGC ?= /home/zwy/projects/wsrpc-refs/toolchain/anlangc
ANLANG_STD ?= /home/zwy/projects/wsrpc-refs/toolchain/std
CPU ?= native
UWS_DIR ?= /home/zwy/projects/wsrpc-refs/uwebsockets
AUTOBAHN_DIR ?= /home/zwy/projects/wsrpc-refs/autobahn
```

`scripts/build_anl.sh` 使用 `anlangc ffi-emit-llvm` 与
`ffi/x86_64-linux.anlabi`、`ffi/anwebsocket.anlbind`，编译
`ffi/anwebsocket_bridge.c`，再用 clang 链接 `libanlangrt.a`（依次探测 `anlangc`
同目录、`build/libanlangrt.a`、`/home/zwy/projects/AnLangCode/build/`）。可用
`RUNTIME_LIB=/path/to/libanlangrt.a` 显式指定。

## API 概览

协议状态全部使用 `i64` 句柄，不使用闭包/回调。源码位于 [`src/`](src)。

### 握手

```lisp
(import "handshake.anl"
  (only handshake_server handshake_server_opts handshake_client_request
        handshake_client_parse_opts))
(import "model.anl" (only ws_server_opts ws_client_opts))

;; 服务端：解析 HTTP Upgrade 请求并生成 101 响应。
(let opts (make ws_server_opts
  (field subprotocol "chat")
  (field enable_deflate (const bool true))
  (field no_context_takeover (const bool true))
  (field server_max_window_bits (const u32 15))
  (field client_max_window_bits (const u32 15))
  (field max_header_bytes (const u64 65536))))
(let hs (call handshake_server_opts request_bytes opts))
;; (get hs ok) (get hs response) (get hs accept) (get hs protocol)
;; (get hs deflate) (get hs server_no_context_takeover) (get hs extensions)
;; (get hs http_status) (get hs err); (drop hs)
```

`handshake_server(request_bytes)` 使用默认选项（不选子协议、不启用扩展）。
出错时结果包含 `http_status`（400/405/426/431）与可直接发送的 `response`。

```lisp
;; 客户端：生成请求并校验服务器 101 响应。
(let req (call handshake_client_request key_b64 client_opts))
;; (get req response) 为 HTTP 请求字节。
(let hs (call handshake_client_parse_opts response_bytes key_b64 client_opts2))
;; 校验 101、Upgrade/Connection token、Sec-WebSocket-Accept、子协议与扩展响应。
```

`accept_key(key)` 返回 `Base64(SHA1(key + GUID))`（RFC 6455 示例：
`dGhlIHNhbXBsZSBub25jZQ==` → `s3pPLMBiTxaQ9kYGzzhZRbK+xOo=`）。

### 连接 API

```lisp
(import "conn.anl"
  (only ws_conn_new ws_conn_apply_handshake ws_recv ws_recv_bytes
        ws_next_event ws_has_event ws_send_text ws_send_binary ws_send_ping
        ws_send_pong ws_send_close ws_send_text_frag ws_conn_append_frame
        ws_send_begin ws_send_write ws_send_end ws_conn_set_mask_key
        ws_conn_set_paused ws_conn_paused ws_conn_timeout_close ws_flush
        ws_conn_free))
(import "model.anl" (only ws_options options_default))

(let opts (make ws_options
  (field max_frame (const u64 16777216))
  (field max_message (const u64 67108864))
  (field allow_non_minimal (const bool false))
  (field auto_pong (const bool true))
  (field auto_close_reply (const bool true))
  (field permessage_deflate (const bool false))
  (field client_no_context_takeover (const bool false))
  (field server_no_context_takeover (const bool false))
  (field client_max_window_bits (const u32 15))
  (field server_max_window_bits (const u32 15))
  (field auto_fragment_size (const u64 0))
  (field mask_seed (const u32 0))   ;; 0 = OpenSSL RAND_bytes CSPRNG
  (field validate_utf8 (const bool true))))
(let h (call ws_conn_new (const u32 0) opts))  ;; 0 服务端，1 客户端

;; 任意切分喂入字节；不完整帧会在内部缓冲。
(let consumed (call ws_recv h bytes off len))
(while (call ws_has_event h) (do
  (let ev (call ws_next_event h))
  ;; (get ev kind) (get ev opcode) (get ev code) (get ev flags)
  ;; (get ev payload) (get ev reason)
  (drop ev)))

;; 发送帧（客户端自动掩码；服务端不掩码）。
(let wire (call ws_send_text h "hello"))
(let pong (call ws_send_ping h "probe"))
(let bin  (call ws_send_binary h payload))
(let close_frame (call ws_send_close h (const u32 1000) "bye"))

;; 增量流式发送（任意分块、可选压缩/自动分片）：
(call ws_send_begin h (const u32 1))
(let sf1 (call ws_send_write h "part one"))
(let sf2 (call ws_send_end h))

;; 接收时自动排队的 pong/close 回复：
(let replies (call ws_flush h))
(call ws_conn_free h)
```

`ws_conn_apply_handshake(h, hs)` 将握手结果中的 permessage-deflate 参数
（启用标志、no-context 标志、窗口位数）应用到用 `ws_options` 创建的连接；
`ws_conn_new` 本身也会按角色映射选项字段，两种方式均可。收到的压缩消息按
分片增量解压（同时增量校验 UTF-8 并限制输出）；`ws_conn_set_paused`/
`ws_conn_paused` 支持暂停/恢复接收，`ws_conn_timeout_close` 是 sans-IO 的
close 超时钩子。`mask_seed == 0` 时客户端逐帧使用 OpenSSL `RAND_bytes`
CSPRNG 掩码键；非零 seed 或 `ws_conn_set_mask_key` 用于可复现测试/调用方注入。

### 事件、状态与错误

| 事件 | 值 | 字段 |
| --- | ---: | --- |
| `ev_message_start` | 1 | `opcode`（1 文本、2 二进制）、`flags` 压缩位 |
| `ev_fragment` | 2 | 消息 `opcode`、`flags` FIN/压缩、`payload` |
| `ev_message_complete` | 3 | `opcode`、`payload`（未掩码单帧为零拷贝） |
| `ev_ping` | 4 | `payload` |
| `ev_pong` | 5 | `payload` |
| `ev_close` | 6 | `code`、`reason` |
| `ev_error` | 7 | `code` = `err_*` 标识 |

连接状态：`st_open(0)`、`st_close_sent(1)`、`st_closed(2)`、`st_failed(3)`
（`ws_conn_state`）。协议错误通过 `error_close_code` 映射到 close 码：
`1002` 协议错误、`1007` 非法载荷/UTF-8/deflate、`1009` 帧/消息过大。

消息事件顺序为 `ev_message_start`、每帧一个 `ev_fragment`、最后
`ev_message_complete`。文本分片增量校验；非法字节在触发帧的任何事件之前
产生 `ev_error`（单帧内的部分载荷也支持快速失败）。close 产生 `ev_close`，
启用 `auto_close_reply` 时把 close 回复排入 outbox，close 之后的帧被忽略。
自动 pong 也进入 outbox，通过 `ws_flush`/`ws_take_out` 取出。

### 帧 / UTF-8 / 掩码 / 压缩辅助模块

- `frame.anl`：`parse_frame(data, off, end, role, allow_rsv1, allow_non_minimal,
  max_frame) -> ws_frame`（`status`：0 需更多字节、1 成功、2 错误）、
  `parse_frame_bytes(buf_h, off, end, ...)`、`peek_frame_header(...)`、
  `encode_frame(op, fin, rsv1, payload, masked, key)`、
  `append_frame_string`/`append_frame_range`、`write_frame_range_at`（预分配
  固定缓冲）、`parse_close_payload`、`encode_close_payload`、`close_code_valid`、
  `close_code_sendable`。
- `utf8val.anl`：`state_new`、`feed_bytes(data, off, len, state)`、
  `state_finish`、`valid`、`validate_range`。
- `mask.anl`：`key_from_header`、`key_from_bytes`、`pat_handle_new`、
  `mask_pattern_set`、`mask_inplace_pat`、`mask_inplace`、`mask_copy_pat`、
  `mask_copy`、`mask_copy_phase`、`mask_copy_vec4`、`mask_copy_simd32`，以及
  对齐感知热路径 `mask_buf_align`、`mask_inplace_pat_aligned`、
  `mask_inplace_pat_fast`、`mask_inplace_pat_gap0`、`mask_inplace_pat_gap16`、
  `mask_inplace_fast`（每个缓冲只查询一次基址对齐，用
  `bytes.xor_pattern_unchecked` 处理对齐中段，并用 8 字节未检查字 XOR /
  16 字节快路径处理短边缘）。
- `deflate.anl`：`deflate_default_level`、`zlib_deflate_new/free`、
  `zlib_inflate_new/free`、`compress_message`、`decompress_message`、
  `compress_once`、`decompress_once`、`compress_message_buf`、
  `decompress_message_buf`、`deflate_into`、`inflate_into`；桥接层使用 zlib
  `memLevel=4`，库默认压缩级别为 3（fast；显式 0–9 原样透传），解压时在一次
  调用内直接写入预分配的 bytes 句柄（高压缩比消息超出预估容量时回退到上下文
  缓冲）。基准热路径 deflate/inflate 各一次 FFI 调用，无逐次拷贝或分配。

### C ABI 共享库

`make lib` 由 `src/capi.anl` 与 `include/anwebsocket.h` 构建
`build/libanwebsocket.so`，导出 103 个 `anws_` 前缀符号：一次性解析器/结果句柄、
可复用解析器上下文（`anws_ctx_new/new_ex/free/reset/feed/step/info/
payload_ptr/payload_copy/mask_key`，复用待处理/载荷缓冲，稳态逐帧零分配，
`anws_frame_info` 快照，头完整时检查 `max_frame_size`）、零分配帧构建
`anws_build_frame`、零拷贝 `anws_mask_inplace`、零拷贝 SIMD UTF-8 校验
（`anws_utf8_validate/_ex` 与 `anws_utf8_ctx_*`）、close 载荷辅助、原始
deflate/inflate（含流式分块）与 permessage-deflate 上下文；CSPRNG 密钥
（`anws_random_bytes`/`anws_client_key_generate`）、服务端/客户端 HTTP Upgrade
握手解析与校验（子协议优先级、多 permessage-deflate offer、错误响应）、完整连接层
（`anws_conn_*`：事件、分片重组、UTF-8、自动 ping-pong/close、pause/resume、
close 超时、CSPRNG/注入掩码键、流式发送与 `ANWS_RC_AGAIN` 背压、流式压缩解压）。
句柄均为单线程对象；解析器
`feed`/一次性 `execute` 会拷贝输入，UTF-8/构建/掩码直接访问调用方缓冲，上下文
载荷指针在下次 feed/step/reset/free 前有效。API 细节、所有权、线程隔离、
libuvcpp 适配与微基准见 [docs/C_API.md](docs/C_API.md)。

## 测试 CLI

`build/anwebsocket` 从 stdin 读取按行分隔的命令（二进制值用 hex）：

```text
accept dGhlIHNhbXBsZSBub25jZQ==
utf8 68656c6c6f
hs-server <request_hex> [subproto=<hex>] [deflate=1] [noctx=1] [swb=15] [cwb=15]
hs-req key=<b64> [host=<hex>] [target=<hex>] [protocols=<hex>] [deflate=1] ...
hs-resp key=<b64> resp=<hex> [protocols=<hex>] [deflate=1] ...
open <slot 0|1> <role 0|1> [max_frame=..] [max_message=..] [nonminimal=1]
     [auto_pong=0] [auto_close=0] [deflate=1] [cnc=1] [snc=1] [cwb=9] [swb=9]
     [frag=1300] [seed=1] [utf8=0]
recv <slot> <hex>
recv-bytes <slot> <hex>   # 通过调用方 bytes 句柄接收（原地解掩码）
events <slot>             # EV k op code flags payload reason ... END
state <slot>              # STATE n
flush <slot>              # OUT <hex>
send-text <slot> <hex>    # FRAME <hex>
send-binary <slot> <hex>
send-text-frag <slot> <hex> <chunk>
send-ping <slot> <hex>
send-pong <slot> <hex>
send-close <slot> code=<n> reason=<hex>
free <slot>
```

## 测试与合规

最新本地运行（`make build` 后执行 Python 套件）：

| 套件 | 结果 |
| --- | --- |
| `build/logic_test` | 通过（AnLang API、UTF-8、掩码变体、帧、握手、连接、压缩、限制） |
| `tests/vectors_test.py` | 165 通过，0 失败 |
| `tests/autobahn_test.py` | 177 通过，0 失败（32 个用例组，含 7.13、9.7–9.9；移植 1.x–10.x） |
| `tests/autobahn_matrix.py` | 216 通过，0 失败（216 用例 / 216,000 消息；完整 12.x/13.x 矩阵，按用例 fork，3 GiB ulimit） |
| `tests/compression_test.py` | 13 通过，0 失败（RFC 7692，含外部 zlib 解码校验） |
| `tests/split_test.py` | 20 通过，0 失败（5227 个切分会话及 recv-bytes 对照） |
| `tests/fuzz_test.py` | 9 项检查通过，0 失败（2930 条随机/变异/合法流） |
| `tests/capi_smoke.py` | 953 通过，0 失败（ctypes 调 C ABI；连接层、可复用上下文、增量解压与 181 个移植用例） |
| `tests/capi_c_smoke.c` | 145 项检查通过（C11 链接/ABI smoke，含握手/连接/流式发送） |
| `tests/conn_extra_test.py` | 61 通过，0 失败（流式压缩 takeover/no-context、压缩炸弹上限、单次 feed 多消息、分片间 ping、跨分片非法 UTF-8、多 offer/window bits 8、CSPRNG 掩码键、延迟 outbox、内联 arena 复用/尾部分片回退、直接控制帧/关闭/错误、150 KiB 流式往返、no-context 多消息 pmd） |
| `tests/e2e_transport.py` | 16 通过，0 失败（真实回环 127.0.0.1 TCP 与 TLS：握手、压缩回显、流式二进制回显、ping/pong、关闭） |

RFC 条款映射、Autobahn 覆盖细节、协商语义和已知限制（已尝试上游 Autobahn
runner，但该包仅支持 Python 2.7，本机无法运行，改用完整 wire-level 移植）
见 [docs/COMPLIANCE.md](docs/COMPLIANCE.md)。

## 基准（摘要）

在 Intel Core Ultra 5 125H 上（powersave 调频，宿主负载均值约 7.4），使用
`REPEATS=3 ROUNDS=15 BENCH_CPU=1 ./tests/bench/run_bench.sh`、`taskset -c 1`，
报告中位数 / 最小值（ns/op）。完整口径、公平性说明、RSS 列与瓶颈分析见
[docs/BENCHMARKS.md](docs/BENCHMARKS.md)。

| 负载 | uWS 中位/最小 | anwebsocket native 中位/最小 | native 吞吐 | native / uWS |
| --- | ---: | ---: | ---: | ---: |
| mask_unmask_1k | 17.259 / 12.513 ns | 13.976 / 11.273 ns | 73268.8 MB/s | 1.23x |
| mask_unmask_64k | 1696.288 / 1506.987 ns | 1633.106 / 1446.664 ns | 40129.7 MB/s | 1.04x |
| frame_parse_small | 9.438 / 8.300 ns/frame | 3.559 / 3.113 ns/frame | 3.56 ns/frame | 2.65x |
| text_utf8_1k | 59.383 / 52.641 ns | 19.285 / 17.069 ns | 53097.3 MB/s | 3.08x |
| text_utf8_64k | 2602.790 / 2265.876 ns | 840.920 / 688.526 ns | 77933.7 MB/s | 3.10x |
| echo_roundtrip_1k | 88.725 / 75.670 ns | 61.661 / 54.622 ns | 16607.0 MB/s | 1.44x |
| echo_roundtrip_64k | 7395.904 / 6520.062 ns | 4514.300 / 3908.794 ns | 14517.4 MB/s | 1.64x |
| fragment_reassembly_64k | 7728.696 / 6285.458 ns | 3008.044 / 2583.825 ns | 21786.9 MB/s | 2.57x |
| permessage_deflate_4k | 18650.510 / 16258.915 ns | 7300.330 / 6380.288 ns | 561.1 MB/s | 2.55x |

第一阶段 **9/9 负载 ≥ 1.0×**，其中 8 项达到 ≥ 1.2×：deflate 通过 fast 默认
级别与单次 FFI 路径由 1.15× 提升到 2.55×，1 KiB 掩码 1.23×，echo/fragment/frame
通过未检查帧原语继续提升。剩余差距是 64 KiB 掩码（1.04×）：受原地读写缓存/内存
带宽限制；同核交替实测 C AVX2 XOR 参考中位数 1648.87 ns，anwebsocket 1644.97 ns
（最小值 1518.02 vs 1503.34 ns），该轮 uWS 中位数 1824.84 ns。要达到 1.2× 需低于
C AVX2 参考中位数并接近其最小样本，在该硬件上不可达。第二阶段（领先 HttpArena
最顶实现 30%）**未测量/未达到**（未构建运行 Proa/ntex/tako 等框架）。各负载峰值
RSS 均低于 uWS，详见 [docs/BENCHMARKS.md](docs/BENCHMARKS.md)。

另有独立的 C ABI 微基准（`make bench-capi`），对比一次性与可复用上下文
C 调用、libuvcpp 自有解析器、uWebSockets UTF-8 校验、直接 zlib，以及同源帧层/
模式参考，并新增握手、连接层 echo/分片/ping/close、压缩 takeover vs no-takeover
与流式发送负载。3×9 轮核心 0 绑核结果（宿主负载 11.00–10.27，`powersave`，
并发负载抬高绝对耗时）：帧层相对参考为 `frame_parse_small` 2.40×、
`frame_build_256` 5.57×、`text_utf8_1k` 2.47×、`text_utf8_64k` 2.24×，
掩码 8.55×/8.63×，`permessage_deflate_4k` 0.99×（zlib 物理地板）。握手没有
独立 uWS/libuvcpp 参考，报告绝对延迟/Ir（4.41 us / 5.82 us）；连接层 Ir
下降：echo1k 3345→1633（2.05×）、echo64 146,129→33,587（4.35×）、fragment
173,932→88,536（1.96×）、ping 1298→859（1.51×）、close 2013→1772（1.14×）、
stream 186,944→129,556（1.44×）、压缩 takeover/noctx 1.07×/1.16×；同轮墙钟
相对参考为 1.40×/1.51×/1.38×/1.85×/1.80×（echo1k/echo64/fragment/ping/close）、
压缩 0.88×/1.02×（两个模式互为参考，比例互逆）、流式 vs 一次性 0.97×。
要求的连接层 ≥2× 墙钟对拷贝受限 lane 未达到，对互逆的压缩两行及流式 vs
同拷贝一次性路径不可能同时成立；原始 JSON/CSV 与环境/CPU/hash 证据保存在
`results/`，详见 [docs/C_API.md](docs/C_API.md) 与
[docs/BENCHMARKS.md](docs/BENCHMARKS.md)。

## 贡献与许可

见 [CONTRIBUTING.md](CONTRIBUTING.md)、[GOVERNANCE.md](GOVERNANCE.md)、
[SECURITY.md](SECURITY.md)、[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)、
[DISCLAIMER.md](DISCLAIMER.md)、[AGENTS.md](AGENTS.md)、
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)、[CHANGELOG.md](CHANGELOG.md)。

MIT License，Copyright (c) 2026 zhuweiye。见 [LICENSE](LICENSE)。
