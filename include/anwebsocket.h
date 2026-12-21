#ifndef ANWEBSOCKET_H
#define ANWEBSOCKET_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/*
 * anwebsocket C ABI
 *
 * Shared library: build/libanwebsocket.so (Linux ELF x86-64, System V ABI).
 * Link with -lanwebsocket or load with dlopen(); exported symbols use the
 * anws_ prefix.  This is a sans-IO RFC 6455 frame codec plus RFC 7692
 * permessage-deflate message helpers; it performs no socket or I/O work.
 *
 * Handles are opaque int64_t values holding native AnLang handles (64-bit
 * pointers; never truncate to 32 bits).  They are single-threaded objects.
 * The underlying AnLang runtime keeps process-global allocation state without
 * a lock; synchronize calls externally with a mutex, or isolate runtimes per
 * thread (for example dlmopen(LM_ID_NEWLM, ...) or separate .so copies).
 *
 * Ownership:
 *   - Parser handles own buffered partial input and at most one untaken result
 *     handle.  anws_parser_free releases everything; reset releases the
 *     buffered bytes, error state and any untaken result.
 *   - anws_parser_execute copies the supplied bytes it consumes.  On
 *     ANWS_FRAME_READY, anws_parser_take_result transfers an opaque result
 *     handle to the caller, who releases it with anws_result_free.  Calling
 *     execute again or reset/free without taking a result releases it.
 *   - Result handles own an unmasked copy of the payload.  Accessors and the
 *     payload pointer are valid until anws_result_free; the payload pointer is
 *     NULL for an empty payload or an invalid handle.
 *   - Compression contexts own zlib streams and reusable input/output buffers.
 *     Output pointers returned by *_output_ptr reference context-owned memory
 *     valid until the next compress/decompress call on the same context or its
 *     free.  Output length 0 yields a NULL pointer.
 *   - C input buffers are never retained after a call returns.  Output bytes
 *     are copied into caller buffers except for the explicit pointer accessors
 *     above.  Caller-buffer copy functions use two-phase semantics:
 *       * out_len must be non-NULL;
 *       * out == NULL with cap == 0 is a size query: non-empty data returns
 *         ANWS_RC_BUFFER_TOO_SMALL with *out_len = required, empty data
 *         returns ANWS_RC_OK with *out_len = 0;
 *       * out == NULL with cap > 0 is ANWS_RC_INVALID_ARGUMENT;
 *       * cap < len returns ANWS_RC_BUFFER_TOO_SMALL with *out_len = len and
 *         leaves out untouched;
 *       * cap >= len writes len bytes; if cap >= len + 1 a trailing NUL is
 *         also written (not counted in *out_len).
 */

typedef int64_t anws_parser;
typedef int64_t anws_result;
typedef int64_t anws_ctx;
typedef int64_t anws_pmd;

/* Parser execute status (non-negative); invalid args/alloc return ANWS_RC_*. */
typedef enum anws_status {
    ANWS_NEED_MORE = 0,
    ANWS_FRAME_READY = 1,
    ANWS_ERROR = 2
} anws_status;

/* Return codes for C ABI operations. */
typedef enum anws_rc {
    ANWS_RC_OK = 0,
    ANWS_RC_INVALID_ARGUMENT = -1,
    ANWS_RC_NO_MEMORY = -2,
    ANWS_RC_BUFFER_TOO_SMALL = -3,
    ANWS_RC_DEFLATE = -4
} anws_rc;

/* Protocol error identifiers (match anwebsocket model err_*). */
typedef enum anws_error {
    ANWS_ERR_NONE = 0,
    ANWS_ERR_PROTOCOL = 1,
    ANWS_ERR_INVALID_UTF8 = 2,
    ANWS_ERR_FRAME_TOO_BIG = 3,
    ANWS_ERR_MESSAGE_TOO_BIG = 4,
    ANWS_ERR_INVALID_CLOSE = 5,
    ANWS_ERR_RSV = 6,
    ANWS_ERR_OPCODE = 7,
    ANWS_ERR_MASK = 8,
    ANWS_ERR_NON_MINIMAL = 9,
    ANWS_ERR_FRAGMENTATION = 10,
    ANWS_ERR_CONTROL = 11,
    ANWS_ERR_DEFLATE = 12,
    ANWS_ERR_CLOSED = 13,
    ANWS_ERR_NEED_MORE = 14
} anws_error;

typedef enum anws_role {
    ANWS_ROLE_SERVER = 0, /* incoming frames must be masked */
    ANWS_ROLE_CLIENT = 1  /* incoming frames must be unmasked */
} anws_role;

/* Parser flags for anws_parser_new_ex(). */
enum {
    ANWS_PARSER_ALLOW_RSV1 = 1u,
    ANWS_PARSER_ALLOW_NON_MINIMAL = 2u
};

/* RFC 6455 opcodes. */
enum {
    ANWS_OPCODE_CONTINUATION = 0x0,
    ANWS_OPCODE_TEXT = 0x1,
    ANWS_OPCODE_BINARY = 0x2,
    ANWS_OPCODE_CLOSE = 0x8,
    ANWS_OPCODE_PING = 0x9,
    ANWS_OPCODE_PONG = 0xA
};

/* RSV bits accepted by anws_build_frame(). */
enum {
    ANWS_RSV1 = 0x01u,
    ANWS_RSV2 = 0x02u,
    ANWS_RSV3 = 0x04u
};

/* -------------------- Incremental frame parsing -------------------- */

/* anws_parser_new creates a strict server parser (role SERVER, flags 0).
 * max_frame_size is the per-frame payload limit; 0 means unlimited.  It is
 * checked once the frame length field (and complete header, including any
 * mask key) is available. */
anws_parser anws_parser_new(uint64_t max_frame_size);
anws_parser anws_parser_new_ex(uint64_t max_frame_size, uint32_t role,
                               uint32_t flags);
void anws_parser_free(anws_parser parser);
int64_t anws_parser_reset(anws_parser parser);
uint64_t anws_parser_max_frame_size(anws_parser parser);
int64_t anws_parser_error(anws_parser parser);

/* Feed data[0..len).  out_consumed (optional) receives the number of bytes of
 * this call consumed.  Returns ANWS_NEED_MORE after consuming all len bytes
 * into the parser buffer, ANWS_FRAME_READY when one complete frame is ready
 * (remaining caller bytes are not consumed; loop with data + consumed), or
 * ANWS_ERROR on a protocol/header error (all len bytes are consumed/discarded
 * and subsequent calls return ANWS_ERROR until reset).  On error,
 * anws_parser_error() holds the ANWS_ERR_* code.  Negative return values are
 * ANWS_RC_* argument/allocation errors. */
int64_t anws_parser_execute(anws_parser parser, const uint8_t *data, size_t len,
                            size_t *out_consumed);

/* Transfer the ready result handle to the caller; returns 0 if none and -1
 * for an invalid parser handle.  The caller must call anws_result_free(). */
anws_result anws_parser_take_result(anws_parser parser);

void anws_result_free(anws_result result);
int64_t anws_result_fin(anws_result result);
int64_t anws_result_rsv1(anws_result result);
int64_t anws_result_rsv2(anws_result result);
int64_t anws_result_rsv3(anws_result result);
int64_t anws_result_opcode(anws_result result);
int64_t anws_result_masked(anws_result result);
int64_t anws_result_header_len(anws_result result);
uint64_t anws_result_payload_len(anws_result result);
uint64_t anws_result_frame_len(anws_result result);

/* Copy the 4 wire-order mask key bytes into out[4]. */
int64_t anws_result_mask_key(anws_result result, uint8_t *out);
/* Result-owned unmasked payload pointer, or NULL for empty/invalid result. */
const uint8_t *anws_result_payload_ptr(anws_result result);
/* Copy the unmasked payload into a caller buffer. */
int64_t anws_result_payload_copy(anws_result result, uint8_t *out, size_t cap,
                                 size_t *out_len);

/*
 * Reusable parser context (lower-overhead incremental API).
 *
 * The context owns a reusable pending-input buffer and a reusable unmasked
 * payload buffer.  anws_ctx_feed() appends caller bytes to the pending buffer
 * (copying them once); repeated feeds preserve any incomplete trailing frame.
 * anws_ctx_step() parses at most one frame from the pending buffer.
 * In steady state no heap allocation happens per frame once the buffers have
 * grown to the working set.
 *
 * anws_ctx_feed() returns ANWS_RC_OK (0) and sets *out_consumed (optional) to
 * len on success, or a negative ANWS_RC_* error.  While the context is in the
 * sticky protocol-error state, feed accepts no bytes (*out_consumed = 0).
 *
 * anws_ctx_step() returns ANWS_NEED_MORE (0; *out_consumed = 0 and the
 * buffered bytes stay pending), ANWS_FRAME_READY (1; one frame was removed
 * from the pending buffer and *out_consumed = frame_len), ANWS_ERROR (2; the
 * pending bytes were discarded and *out_consumed is the discarded byte count
 * on the transition, 0 afterwards; sticky until reset), or a negative
 * ANWS_RC_* error.  When out is non-NULL on FRAME_READY it is filled with the
 * frame snapshot; otherwise use anws_ctx_info().  max_frame_size is checked
 * once the complete frame header (including any mask key) is buffered.
 *
 * Ownership/lifetime: feed never retains the caller buffer.  The payload
 * pointer in anws_frame_info and returned by anws_ctx_payload_ptr() refers to
 * context-owned memory (NULL for an empty payload) valid until the next
 * anws_ctx_feed(), anws_ctx_step(), anws_ctx_reset() or anws_ctx_free() on the
 * same context.  Unmasked payload bytes are a private copy.
 */
typedef struct anws_frame_info {
    uint64_t fin;
    uint64_t rsv1;
    uint64_t rsv2;
    uint64_t rsv3;
    uint64_t opcode;
    uint64_t masked;
    uint64_t header_len;
    uint64_t payload_len;
    uint64_t frame_len;
    uint64_t mask_key;      /* wire-order key in the low 32 bits */
    const uint8_t *payload; /* context-owned copy, NULL when payload_len == 0 */
} anws_frame_info;

typedef int64_t anws_pctx;
anws_pctx anws_ctx_new(uint64_t max_frame_size);
anws_pctx anws_ctx_new_ex(uint64_t max_frame_size, uint32_t role,
                          uint32_t flags);
void anws_ctx_free(anws_pctx ctx);
int64_t anws_ctx_reset(anws_pctx ctx);
uint64_t anws_ctx_max_frame_size(anws_pctx ctx);
int64_t anws_ctx_error(anws_pctx ctx);
int64_t anws_ctx_feed(anws_pctx ctx, const uint8_t *data, size_t len,
                      size_t *out_consumed);
int64_t anws_ctx_step(anws_pctx ctx, anws_frame_info *out,
                      size_t *out_consumed);
int64_t anws_ctx_info(anws_pctx ctx, anws_frame_info *out);
const uint8_t *anws_ctx_payload_ptr(anws_pctx ctx);
int64_t anws_ctx_payload_copy(anws_pctx ctx, uint8_t *out, size_t cap,
                              size_t *out_len);
int64_t anws_ctx_mask_key(anws_pctx ctx, uint8_t *out);

/* -------------------- Frame building and masking -------------------- */

uint64_t anws_frame_wire_size(size_t payload_len, bool masked);
/* Build one frame into out[0..cap).  mask_key == NULL builds an unmasked
 * frame; non-NULL points to 4 bytes and masks the payload.  rsv_bits uses
 * ANWS_RSV1/2/3.  Returns the written byte count (> 0) or negative ANWS_RC_*. */
int64_t anws_build_frame(uint8_t *out, size_t cap, uint32_t opcode, bool fin,
                         uint32_t rsv_bits, const uint8_t *payload,
                         size_t payload_len, const uint8_t *mask_key);

/* XOR mask caller memory in place.  offset is the starting byte offset in the
 * 4-byte key cycle. */
int64_t anws_mask_inplace(uint8_t *data, size_t len, const uint8_t key[4],
                          size_t offset);

/* -------------------- UTF-8 validation -------------------- */

/* Return 1 if data is complete valid UTF-8, 0 if invalid, negative ANWS_RC_*
 * for bad arguments. */
int64_t anws_utf8_validate(const uint8_t *data, size_t len);
/* Same, and stores the first invalid byte offset (feed_bytes bad_off; 0 when
 * valid or when the input is only a truncated trailing sequence). */
int64_t anws_utf8_validate_ex(const uint8_t *data, size_t len,
                              size_t *bad_offset);

/*
 * Reusable UTF-8 validation context.  Validation is zero-copy over the
 * caller buffer and uses the same strict SIMD ASCII fast path as
 * anws_utf8_validate()/_ex(); the context owns no per-call buffers and does
 * no allocation in steady state.  The caller buffer is never retained.  It
 * uses the same strict RFC 3629 semantics and return values; the handle is
 * single-threaded.
 */
typedef int64_t anws_utf8_ctx;
anws_utf8_ctx anws_utf8_ctx_new(void);
void anws_utf8_ctx_free(anws_utf8_ctx ctx);
int64_t anws_utf8_ctx_validate(anws_utf8_ctx ctx, const uint8_t *data,
                               size_t len);
int64_t anws_utf8_ctx_validate_ex(anws_utf8_ctx ctx, const uint8_t *data,
                                  size_t len, size_t *bad_offset);

/* -------------------- Close payloads -------------------- */

/* Parse a close payload.  Returns 0 if valid (out_code may be 1005 for an
 * empty payload), a positive ANWS_ERR_INVALID_CLOSE / ANWS_ERR_INVALID_UTF8
 * code for a protocol-invalid payload, or a negative ANWS_RC_*.  On success
 * the reason bytes are copied into reason with two-phase buffer semantics. */
int64_t anws_close_parse(const uint8_t *data, size_t len, uint16_t *out_code,
                         uint8_t *reason, size_t cap, size_t *reason_len);

/* Build a close payload with encode_close_payload semantics: code 0 yields an
 * empty payload; otherwise big-endian 2-byte code plus reason bytes.  Uses
 * two-phase buffer semantics. */
int64_t anws_close_build(uint32_t code, const uint8_t *reason,
                         size_t reason_len, uint8_t *out, size_t cap,
                         size_t *out_len);

/* Copy a human-readable error name for code 0..14 into out. */
int64_t anws_error_name(int64_t code, uint8_t *out, size_t cap,
                        size_t *out_len);

/* -------------------- Raw DEFLATE/INFLATE contexts -------------------- */

/* Raw zlib streams for RFC 7692 message compression.  For deflate,
 * window_bits is clamped by the bridge to 9..15 and level outside 0..9 maps to
 * the library default level 3.  Compression strips the 00 00 ff ff
 * Z_SYNC_FLUSH tail; decompression appends it before inflate.
 * max_out == 0 in decompress selects the default 64 MiB bound. */
anws_ctx anws_deflate_ctx_new(uint32_t window_bits, int32_t level);
void anws_deflate_ctx_free(anws_ctx ctx);
int64_t anws_deflate_ctx_compress(anws_ctx ctx, const uint8_t *data,
                                  size_t len);
uint64_t anws_deflate_ctx_output_len(anws_ctx ctx);
const uint8_t *anws_deflate_ctx_output_ptr(anws_ctx ctx);

anws_ctx anws_inflate_ctx_new(uint32_t window_bits);
void anws_inflate_ctx_free(anws_ctx ctx);
int64_t anws_inflate_ctx_decompress(anws_ctx ctx, const uint8_t *data,
                                    size_t len, uint64_t max_out);
uint64_t anws_inflate_ctx_output_len(anws_ctx ctx);
const uint8_t *anws_inflate_ctx_output_ptr(anws_ctx ctx);

/* -------------------- permessage-deflate context -------------------- */

/* Parameter names follow RFC 7692 / libuvcpp direction semantics:
 * client_* describes the client side and server_* the server side; this
 * context's is_server flag selects own/peer window bits and no-context flags.
 * A no-context flag on the relevant side recreates that direction's stream for
 * each message; otherwise the stream persists across messages. */
anws_pmd anws_pmd_new(bool is_server, bool client_no_context_takeover,
                      bool server_no_context_takeover,
                      uint32_t client_max_window_bits,
                      uint32_t server_max_window_bits, int32_t level);
void anws_pmd_free(anws_pmd pmd);
int64_t anws_pmd_compress(anws_pmd pmd, const uint8_t *data, size_t len);
int64_t anws_pmd_decompress(anws_pmd pmd, const uint8_t *data, size_t len,
                            uint64_t max_out);
uint64_t anws_pmd_output_len(anws_pmd pmd);
const uint8_t *anws_pmd_output_ptr(anws_pmd pmd);
/* Copy the Sec-WebSocket-Extensions header value for the negotiated params. */
int64_t anws_pmd_extension_header(anws_pmd pmd, uint8_t *out, size_t cap,
                                  size_t *out_len);

#ifdef __cplusplus
}
#endif

#endif /* ANWEBSOCKET_H */
