/* C11 smoke test for the anwebsocket C ABI shared library. */
#include "anwebsocket.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int checks = 0;

#define CHECK(cond, what)                                                    \
    do {                                                                     \
        checks++;                                                            \
        if (!(cond)) {                                                       \
            fprintf(stderr, "capi_c_smoke FAIL: %s (line %d)\n", (what),     \
                    __LINE__);                                               \
            return 1;                                                        \
        }                                                                    \
    } while (0)

int main(void) {
    /* RFC 6455 section 5.7 masked "Hello" example. */
    static const uint8_t hello[11] = {0x81, 0x85, 0x37, 0xfa, 0x21,
                                      0x3d, 0x7f, 0x9f, 0x4d, 0x51, 0x58};
    anws_parser p = anws_parser_new(1024);
    CHECK(p > 0, "parser new");
    CHECK(anws_parser_max_frame_size(p) == 1024, "max frame getter");
    size_t consumed = 99;
    CHECK(anws_parser_execute(p, hello, sizeof(hello), &consumed) ==
              ANWS_FRAME_READY &&
              consumed == sizeof(hello),
          "masked Hello execute");
    anws_result r = anws_parser_take_result(p);
    CHECK(r > 0, "take result");
    CHECK(anws_result_fin(r) == 1 && anws_result_rsv1(r) == 0 &&
              anws_result_rsv2(r) == 0 && anws_result_rsv3(r) == 0 &&
              anws_result_opcode(r) == ANWS_OPCODE_TEXT &&
              anws_result_masked(r) == 1,
          "result flags/opcode/mask");
    CHECK(anws_result_payload_len(r) == 5 && anws_result_frame_len(r) == 11 &&
              anws_result_header_len(r) == 6,
          "result lengths");
    uint8_t key[4] = {0};
    CHECK(anws_result_mask_key(r, key) == ANWS_RC_OK &&
              memcmp(key, "\x37\xfa\x21\x3d", 4) == 0,
          "mask key bytes");
    CHECK(anws_result_payload_len(r) == 5 &&
              memcmp(anws_result_payload_ptr(r), "Hello", 5) == 0,
          "payload pointer");
    uint8_t buf[64];
    size_t out_len = 0;
    CHECK(anws_result_payload_copy(r, NULL, 0, &out_len) ==
                  ANWS_RC_BUFFER_TOO_SMALL &&
              out_len == 5,
          "payload copy size query");
    memset(buf, 0xAA, sizeof(buf));
    CHECK(anws_result_payload_copy(r, buf, 4, &out_len) ==
                  ANWS_RC_BUFFER_TOO_SMALL &&
              out_len == 5 && buf[0] == 0xAA,
          "payload copy too small");
    CHECK(anws_result_payload_copy(r, buf, sizeof(buf), &out_len) ==
                  ANWS_RC_OK &&
              out_len == 5 && memcmp(buf, "Hello", 5) == 0 && buf[5] == 0,
          "payload copy with NUL");

    /* Partial feed byte-by-byte and reset/free. */
    CHECK(anws_parser_reset(p) == ANWS_RC_OK, "parser reset");
    for (size_t i = 0; i < sizeof(hello); i++) {
        consumed = 77;
        int64_t st = anws_parser_execute(p, hello + i, 1, &consumed);
        if (i + 1 < sizeof(hello)) {
            CHECK(st == ANWS_NEED_MORE && consumed == 1, "bytewise need more");
        } else {
            CHECK(st == ANWS_FRAME_READY && consumed == 1,
                  "bytewise frame ready");
        }
    }
    anws_result r2 = anws_parser_take_result(p);
    CHECK(r2 > 0 && anws_result_payload_len(r2) == 5, "bytewise result");
    anws_result_free(r2);
    anws_result_free(r);
    CHECK(anws_parser_take_result(p) == 0, "no pending result");

    /* Multiple frames in one buffer; consumed loops. */
    static const uint8_t two[] = {
        0x81, 0x82, 0x01, 0x02, 0x03, 0x04, 0x69, 0x6b, /* "hi" masked */
        0x89, 0x80, 0x01, 0x02, 0x03, 0x04              /* ping masked */
    };
    size_t off = 0;
    int frames = 0;
    while (off < sizeof(two)) {
        consumed = 0;
        int64_t st = anws_parser_execute(p, two + off, sizeof(two) - off,
                                         &consumed);
        CHECK(st == ANWS_FRAME_READY && consumed > 0, "multi-frame step");
        off += consumed;
        anws_result fr = anws_parser_take_result(p);
        CHECK(fr > 0, "multi-frame take");
        frames++;
        if (frames == 1) {
            CHECK(anws_result_payload_len(fr) == 2 &&
                      memcmp(anws_result_payload_ptr(fr), "hi", 2) == 0,
                  "first frame payload");
        } else {
            CHECK(anws_result_opcode(fr) == ANWS_OPCODE_PING &&
                      anws_result_payload_len(fr) == 0,
                  "second frame ping");
        }
        anws_result_free(fr);
    }
    CHECK(frames == 2 && off == sizeof(two), "two frames consumed");

    /* Client role, RSV1 option, max frame error and error name. */
    anws_parser cp = anws_parser_new_ex(4, ANWS_ROLE_CLIENT,
                                        ANWS_PARSER_ALLOW_RSV1);
    CHECK(cp > 0, "client parser new_ex");
    CHECK(anws_parser_execute(cp, (const uint8_t *)"\xc1\x02hi", 4, &consumed) ==
                  ANWS_FRAME_READY &&
              consumed == 4,
          "rsv1 allowed client parse");
    anws_result rf = anws_parser_take_result(cp);
    CHECK(rf > 0 && anws_result_rsv1(rf) == 1 &&
              anws_result_payload_len(rf) == 2,
          "rsv1 result");
    anws_result_free(rf);
    CHECK(anws_parser_execute(cp, (const uint8_t *)"\x81\x05hello", 7,
                              &consumed) == ANWS_ERROR &&
              anws_parser_error(cp) == ANWS_ERR_FRAME_TOO_BIG,
          "max frame error");
    CHECK(anws_parser_execute(cp, (const uint8_t *)"\x81\x05hello", 7,
                              &consumed) == ANWS_ERROR &&
              consumed == 0,
          "error state sticky");
    CHECK(anws_parser_reset(cp) == ANWS_RC_OK &&
              anws_parser_error(cp) == ANWS_ERR_NONE,
          "error reset");
    anws_parser_free(cp);
    anws_parser_free(p);

    /* Reusable parser context (steady state and partial feeding). */
    anws_ctx pctx = anws_ctx_new(1024);
    CHECK(pctx > 0 && anws_ctx_max_frame_size(pctx) == 1024,
          "reusable ctx new");
    size_t feed_used = 99;
    CHECK(anws_ctx_feed(pctx, hello, sizeof(hello), &feed_used) == ANWS_RC_OK &&
              feed_used == sizeof(hello),
          "reusable ctx feed");
    anws_frame_info info;
    memset(&info, 0, sizeof(info));
    size_t step_used = 99;
    CHECK(anws_ctx_step(pctx, &info, &step_used) == ANWS_FRAME_READY &&
              step_used == sizeof(hello),
          "reusable ctx step");
    CHECK(info.fin == 1 && info.rsv1 == 0 && info.rsv2 == 0 &&
              info.rsv3 == 0 && info.opcode == ANWS_OPCODE_TEXT &&
              info.masked == 1 && info.header_len == 6 &&
              info.payload_len == 5 && info.frame_len == 11 &&
              (info.mask_key & 0xffffffffu) == 0x37fa213du,
          "reusable ctx info fields");
    CHECK(info.payload != NULL && memcmp(info.payload, "Hello", 5) == 0 &&
              anws_ctx_payload_ptr(pctx) == info.payload,
          "reusable ctx payload");
    CHECK(anws_ctx_payload_copy(pctx, buf, sizeof(buf), &out_len) ==
                  ANWS_RC_OK &&
              out_len == 5 && memcmp(buf, "Hello", 5) == 0,
          "reusable ctx payload copy");
    CHECK(anws_ctx_step(pctx, NULL, &step_used) == ANWS_NEED_MORE &&
              step_used == 0 && anws_ctx_error(pctx) == ANWS_ERR_NONE,
          "reusable ctx need more");
    CHECK(anws_ctx_reset(pctx) == ANWS_RC_OK, "reusable ctx reset");
    for (size_t i = 0; i < sizeof(hello); i++) {
        feed_used = 77;
        CHECK(anws_ctx_feed(pctx, hello + i, 1, &feed_used) == ANWS_RC_OK &&
                  feed_used == 1,
              "reusable ctx byte feed");
        step_used = 77;
        int64_t st = anws_ctx_step(pctx, NULL, &step_used);
        if (i + 1 < sizeof(hello)) {
            CHECK(st == ANWS_NEED_MORE && step_used == 0,
                  "reusable ctx byte need more");
        } else {
            CHECK(st == ANWS_FRAME_READY && step_used == sizeof(hello) &&
                      anws_ctx_info(pctx, &info) == ANWS_RC_OK &&
                      info.opcode == ANWS_OPCODE_TEXT && info.payload_len == 5,
                  "reusable ctx byte ready");
        }
    }
    anws_ctx_free(pctx);
    anws_ctx_free(0);
    CHECK(anws_ctx_reset(0) == ANWS_RC_INVALID_ARGUMENT &&
              anws_ctx_error(0) == -1 &&
              anws_ctx_feed(0, NULL, 0, NULL) == ANWS_RC_INVALID_ARGUMENT &&
              anws_ctx_step(0, NULL, NULL) == ANWS_RC_INVALID_ARGUMENT &&
              anws_ctx_payload_ptr(0) == NULL &&
              anws_ctx_mask_key(0, NULL) == ANWS_RC_INVALID_ARGUMENT,
          "reusable ctx invalid handles");
    static const uint8_t big_hdr[8] = {0x82, 0xfe, 0x03, 0xe8,
                                       0x01, 0x02, 0x03, 0x04};
    anws_ctx mctx = anws_ctx_new(4);
    CHECK(mctx > 0 &&
              anws_ctx_feed(mctx, big_hdr, sizeof(big_hdr), &feed_used) ==
                  ANWS_RC_OK &&
              anws_ctx_step(mctx, &info, &step_used) == ANWS_ERROR &&
              anws_ctx_error(mctx) == ANWS_ERR_FRAME_TOO_BIG &&
              step_used == sizeof(big_hdr),
          "reusable ctx header max_frame error");
    anws_ctx_free(mctx);

    /* Reusable UTF-8 validation context. */
    anws_ctx uctx = anws_utf8_ctx_new();
    CHECK(uctx > 0, "utf8 ctx new");
    CHECK(anws_utf8_ctx_validate(uctx, (const uint8_t *)"hello", 5) == 1 &&
              anws_utf8_ctx_validate(uctx, (const uint8_t *)"\xff", 1) == 0 &&
              anws_utf8_ctx_validate(uctx, NULL, 0) == 1 &&
              anws_utf8_ctx_validate(uctx, NULL, 1) ==
                  ANWS_RC_INVALID_ARGUMENT,
          "utf8 ctx validate");
    size_t uoff = 99;
    CHECK(anws_utf8_ctx_validate_ex(uctx, (const uint8_t *)"ab\xff", 3,
                                    &uoff) == 0 &&
              uoff == 2,
          "utf8 ctx bad offset");
    anws_utf8_ctx_free(uctx);
    anws_utf8_ctx_free(0);
    CHECK(anws_utf8_ctx_validate(0, NULL, 0) == ANWS_RC_INVALID_ARGUMENT,
          "utf8 ctx invalid handle");

    memset(buf, 0, sizeof(buf));
    out_len = 0;
    CHECK(anws_error_name(ANWS_ERR_INVALID_UTF8, NULL, 0, &out_len) ==
                  ANWS_RC_BUFFER_TOO_SMALL &&
              out_len == 13,
          "error name size query");
    CHECK(anws_error_name(ANWS_ERR_INVALID_UTF8, buf, sizeof(buf), &out_len) ==
                  ANWS_RC_OK &&
              out_len == 13 && memcmp(buf, "invalid UTF-8", 13) == 0 &&
              buf[13] == 0,
          "error name copy");
    CHECK(anws_parser_reset(0) == ANWS_RC_INVALID_ARGUMENT &&
              anws_result_fin(0) == -1 && anws_result_payload_len(0) == 0 &&
              anws_result_payload_ptr(0) == NULL,
          "invalid handle sentinels");
    anws_parser_free(0);
    anws_result_free(0);

    /* Frame builder and masking. */
    const uint8_t key2[4] = {0x37, 0xfa, 0x21, 0x3d};
    CHECK(anws_frame_wire_size(5, true) == 11 &&
              anws_frame_wire_size(126, false) == 130 &&
              anws_frame_wire_size(65536, true) == 65550,
          "wire sizes");
    uint8_t frame[64];
    CHECK(anws_build_frame(frame, sizeof(frame), ANWS_OPCODE_TEXT, true,
                           ANWS_RSV1, (const uint8_t *)"hi", 2, NULL) == 4 &&
              frame[0] == 0xC1 && frame[1] == 0x02 && frame[2] == 'h' &&
              frame[3] == 'i',
          "build unmasked rsv1");
    CHECK(anws_build_frame(frame, sizeof(frame), ANWS_OPCODE_TEXT, true, 0,
                           NULL, 0, NULL) == 2 &&
              frame[0] == 0x81 && frame[1] == 0x00,
          "build empty frame");
    uint8_t masked_payload[] = {'H', 'e', 'l', 'l', 'o'};
    CHECK(anws_mask_inplace(masked_payload, 5, key2, 0) == ANWS_RC_OK &&
              memcmp(masked_payload, "\x7f\x9f\x4d\x51\x58", 5) == 0,
          "mask in place");
    CHECK(anws_mask_inplace(masked_payload, 5, key2, 0) == ANWS_RC_OK &&
              memcmp(masked_payload, "Hello", 5) == 0,
          "unmask in place");
    uint8_t mbuf[16];
    memcpy(mbuf, "Hello", 5);
    CHECK(anws_mask_inplace(mbuf, 5, key2, 1) == ANWS_RC_OK &&
              mbuf[0] == ('H' ^ 0xfa) && mbuf[1] == ('e' ^ 0x21) &&
              mbuf[4] == ('o' ^ 0xfa),
          "mask offset phase");
    CHECK(anws_build_frame(frame, 11, ANWS_OPCODE_TEXT, true, 0,
                           (const uint8_t *)"Hello", 5, key2) == 11 &&
              memcmp(frame, hello, 11) == 0,
          "build masked Hello matches RFC");
    CHECK(anws_build_frame(frame, 1, ANWS_OPCODE_TEXT, true, 0, NULL, 0,
                           NULL) == ANWS_RC_BUFFER_TOO_SMALL,
          "build buffer too small");

    /* UTF-8 validation. */
    CHECK(anws_utf8_validate((const uint8_t *)"hello", 5) == 1 &&
              anws_utf8_validate((const uint8_t *)"\xed\xa0\x80", 3) == 0 &&
              anws_utf8_validate(NULL, 0) == 1 &&
              anws_utf8_validate(NULL, 1) == ANWS_RC_INVALID_ARGUMENT,
          "utf8 validate");
    size_t bad_off = 99;
    CHECK(anws_utf8_validate_ex((const uint8_t *)"ab\xff", 3, &bad_off) == 0 &&
              bad_off == 2,
          "utf8 bad offset");

    /* Close payload parse/build. */
    uint8_t close_pl[8];
    out_len = 0;
    CHECK(anws_close_build(1000, NULL, 0, close_pl, sizeof(close_pl),
                           &out_len) == ANWS_RC_OK &&
              out_len == 2 && close_pl[0] == 0x03 && close_pl[1] == 0xe8,
          "close build empty reason");
    uint16_t code = 0;
    size_t rlen = 0;
    CHECK(anws_close_parse(close_pl, 2, &code, NULL, 0, &rlen) == ANWS_RC_OK &&
              code == 1000 && rlen == 0,
          "close parse empty reason");
    CHECK(anws_close_parse(close_pl, 1, &code, NULL, 0, &rlen) ==
              ANWS_ERR_INVALID_CLOSE,
          "close parse one-byte payload");
    uint8_t close_pl2[32] = {0};
    out_len = 0;
    CHECK(anws_close_build(1001, (const uint8_t *)"bye", 3, close_pl2,
                           sizeof(close_pl2), &out_len) == ANWS_RC_OK &&
              out_len == 5 && close_pl2[2] == 'b' && close_pl2[4] == 'e',
          "close build reason");
    uint8_t reason[16];
    rlen = 0;
    CHECK(anws_close_parse(close_pl2, 5, &code, reason, sizeof(reason),
                           &rlen) == ANWS_RC_OK &&
              code == 1001 && rlen == 3 && memcmp(reason, "bye", 3) == 0 &&
              reason[3] == 0,
          "close parse reason");

    /* permessage-deflate contexts and extension headers. */
    anws_pmd srv = anws_pmd_new(true, false, false, 15, 15, -1);
    anws_pmd cli = anws_pmd_new(false, false, false, 15, 15, -1);
    CHECK(srv > 0 && cli > 0, "pmd new");
    const char *msg = "compressed message payload compressed message payload";
    const char *msgs[3] = {msg, "", "second message in the same stream"};
    int round_ok = 1;
    for (int i = 0; i < 3; i++) {
        size_t n = strlen(msgs[i]);
        if (anws_pmd_compress(srv, (const uint8_t *)msgs[i], n) != ANWS_RC_OK ||
            anws_pmd_output_len(srv) == 0 ||
            anws_pmd_output_ptr(srv) == NULL) {
            round_ok = 0;
            break;
        }
        size_t clen = (size_t)anws_pmd_output_len(srv);
        const uint8_t *cptr = anws_pmd_output_ptr(srv);
        if (anws_pmd_decompress(cli, cptr, clen, 0) != ANWS_RC_OK ||
            anws_pmd_output_len(cli) != n ||
            (n > 0 && memcmp(anws_pmd_output_ptr(cli), msgs[i], n) != 0)) {
            round_ok = 0;
            break;
        }
    }
    CHECK(round_ok, "pmd compress/decompress roundtrip");
    char hdr[128];
    size_t hlen = 0;
    CHECK(anws_pmd_extension_header(srv, NULL, 0, &hlen) ==
                  ANWS_RC_BUFFER_TOO_SMALL &&
              hlen == strlen("permessage-deflate"),
          "pmd extension header size");
    CHECK(anws_pmd_extension_header(srv, (uint8_t *)hdr, sizeof(hdr),
                                    &hlen) == ANWS_RC_OK &&
              hlen == strlen("permessage-deflate") &&
              memcmp(hdr, "permessage-deflate", hlen) == 0,
          "pmd extension header copy");
    anws_pmd_free(srv);
    anws_pmd_free(cli);
    anws_pmd noctx = anws_pmd_new(true, true, true, 9, 12, 3);
    CHECK(noctx > 0, "pmd no-context new");
    hlen = 0;
    CHECK(anws_pmd_extension_header(noctx, (uint8_t *)hdr, sizeof(hdr),
                                    &hlen) == ANWS_RC_OK &&
              hlen == strlen("permessage-deflate; client_no_context_takeover; "
                             "server_no_context_takeover; "
                             "client_max_window_bits=9; "
                             "server_max_window_bits=12") &&
              memcmp(hdr,
                     "permessage-deflate; client_no_context_takeover; "
                     "server_no_context_takeover; client_max_window_bits=9; "
                     "server_max_window_bits=12",
                     hlen) == 0,
          "pmd extension header params");
    anws_pmd_free(noctx);
    anws_pmd_free(0);

    /* Raw deflate/inflate context handles. */
    anws_ctx dctx = anws_deflate_ctx_new(15, -1);
    anws_ctx ictx = anws_inflate_ctx_new(15);
    CHECK(dctx > 0 && ictx > 0, "deflate/inflate ctx new");
    CHECK(anws_deflate_ctx_compress(dctx, (const uint8_t *)"abcabcabc", 9) ==
                  ANWS_RC_OK &&
              anws_deflate_ctx_output_len(dctx) > 0,
          "deflate ctx compress");
    size_t clen = (size_t)anws_deflate_ctx_output_len(dctx);
    const uint8_t *cptr = anws_deflate_ctx_output_ptr(dctx);
    CHECK(anws_inflate_ctx_decompress(ictx, cptr, clen, 0) == ANWS_RC_OK &&
              anws_inflate_ctx_output_len(ictx) == 9 &&
              memcmp(anws_inflate_ctx_output_ptr(ictx), "abcabcabc", 9) == 0,
          "inflate ctx decompress");
    anws_deflate_ctx_free(dctx);
    anws_inflate_ctx_free(ictx);
    anws_deflate_ctx_free(0);
    anws_inflate_ctx_free(0);

    /* Connection layer C11 smoke: CSPRNG keys, handshakes, streaming send,
     * event polling, pause/resume, close timeout, mask injection, chunks. */
    uint8_t rnd1[16] = {0}, rnd2[16] = {0};
    CHECK(anws_random_bytes(rnd1, sizeof(rnd1)) == ANWS_RC_OK,
          "random bytes");
    CHECK(anws_random_bytes(rnd2, sizeof(rnd2)) == ANWS_RC_OK &&
              memcmp(rnd1, rnd2, sizeof(rnd1)) != 0,
          "random bytes differ");
    size_t klen = 0;
    CHECK(anws_client_key_generate(NULL, 0, &klen) ==
                  ANWS_RC_BUFFER_TOO_SMALL &&
              klen == 24,
          "client key size query");
    char key24[32] = {0};
    CHECK(anws_client_key_generate((uint8_t *)key24, sizeof(key24),
                                  &klen) == ANWS_RC_OK &&
              klen == 24 && key24[22] == '=' && key24[23] == '=',
          "client key generate");

    static const char req[] =
        "GET /chat HTTP/1.1\r\nHost: example.com\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "Sec-WebSocket-Protocol: chat, superchat\r\n"
        "Sec-WebSocket-Extensions: permessage-deflate; "
        "client_max_window_bits\r\n\r\n";
    anws_server_options sop = anws_server_options_default();
    sop.subprotocols = "superchat, chat";
    sop.subprotocols_len = strlen(sop.subprotocols);
    sop.enable_deflate = 1;
    sop.no_context_takeover = 1;
    anws_hs hsr = anws_handshake_server((const uint8_t *)req,
                                        strlen(req), &sop);
    CHECK(hsr > 0 && anws_hs_ok(hsr) == 1 &&
              anws_hs_http_status(hsr) == 101 &&
              anws_hs_deflate(hsr) == 1 &&
              anws_hs_server_no_context_takeover(hsr) == 1 &&
              anws_hs_client_max_window_bits(hsr) == 15,
          "C handshake server fields");
    uint8_t hbuf[512];
    size_t hlen2 = 0;
    CHECK(anws_hs_copy(hsr, ANWS_HS_FIELD_ACCEPT, hbuf, sizeof(hbuf),
                       &hlen2) == ANWS_RC_OK &&
              hlen2 == 28 &&
              memcmp(hbuf, "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=", 28) == 0,
          "C handshake accept");
    CHECK(anws_hs_copy(hsr, ANWS_HS_FIELD_PROTOCOL, hbuf, sizeof(hbuf),
                       &hlen2) == ANWS_RC_OK &&
              hlen2 == 9 && memcmp(hbuf, "superchat", 9) == 0,
          "C handshake protocol");
    CHECK(anws_hs_copy(hsr, ANWS_HS_FIELD_RESPONSE, NULL, 0, &hlen2) ==
                  ANWS_RC_BUFFER_TOO_SMALL &&
              hlen2 > 0,
          "C handshake response size query");
    anws_hs_free(hsr);

    /* Client request with CSPRNG key, server response, client parse. */
    anws_client_options cop = anws_client_options_default();
    cop.host = "example.com";
    cop.host_len = strlen(cop.host);
    cop.target = "/";
    cop.target_len = 1;
    cop.subprotocols = "chat";
    cop.subprotocols_len = 4;
    cop.offer_deflate = 1;
    cop.client_no_context_takeover = 0;
    cop.server_no_context_takeover = 0;
    anws_hs hreq = anws_handshake_client_request(NULL, 0, &cop);
    CHECK(hreq > 0 && anws_hs_ok(hreq) == 1, "C client request random");
    uint8_t creq[1024], ckey[64];
    size_t creq_len = 0, ckey_len = 0;
    CHECK(anws_hs_copy(hreq, ANWS_HS_FIELD_RESPONSE, creq, sizeof(creq),
                       &creq_len) == ANWS_RC_OK &&
              anws_hs_copy(hreq, ANWS_HS_FIELD_KEY, ckey, sizeof(ckey),
                           &ckey_len) == ANWS_RC_OK &&
              ckey_len == 24,
          "C client request fields");
    anws_server_options sop2 = anws_server_options_default();
    sop2.subprotocols = "chat";
    sop2.subprotocols_len = 4;
    sop2.enable_deflate = 1;
    anws_hs hsr2 = anws_handshake_server(creq, creq_len, &sop2);
    uint8_t cresp[1024];
    size_t cresp_len = 0;
    CHECK(anws_hs_ok(hsr2) == 1 &&
              anws_hs_copy(hsr2, ANWS_HS_FIELD_RESPONSE, cresp,
                           sizeof(cresp), &cresp_len) == ANWS_RC_OK,
          "C server parses client request");
    anws_hs hcl = anws_handshake_client_parse(cresp, cresp_len, ckey,
                                              ckey_len, &cop);
    CHECK(hcl > 0 && anws_hs_ok(hcl) == 1 && anws_hs_deflate(hcl) == 1,
          "C client parses 101");

    /* Connection streaming send/receive with compressed fragmentation. */
    anws_conn_options so = anws_conn_options_default(ANWS_ROLE_SERVER);
    anws_conn_options co = anws_conn_options_default(ANWS_ROLE_CLIENT);
    co.auto_fragment_size = 64;
    co.mask_seed = 7;
    anws_conn sconn = anws_conn_new(&so);
    anws_conn cconn = anws_conn_new(&co);
    CHECK(sconn > 0 && cconn > 0 && anws_conn_state(sconn) == 0,
          "C conn new");
    CHECK(anws_conn_apply_handshake(sconn, hsr2) == ANWS_RC_OK &&
              anws_conn_apply_handshake(cconn, hcl) == ANWS_RC_OK,
          "C conn apply handshake");
    CHECK(anws_conn_send_begin(cconn, ANWS_OPCODE_TEXT) == ANWS_RC_OK,
          "C conn stream begin");
    static const char chunk1[] = "streamed compressed payload ";
    uint8_t bigmsg[2048];
    size_t biglen = 0;
    for (int i = 0; i < 60; i++) {
        memcpy(bigmsg + biglen, chunk1, strlen(chunk1));
        biglen += strlen(chunk1);
    }
    size_t used = 99;
    for (size_t off = 0; off < biglen; off += 256) {
        size_t n = biglen - off < 256 ? biglen - off : 256;
        CHECK(anws_conn_send_write(cconn, bigmsg + off, n, &used) ==
                      ANWS_RC_OK &&
                  used == n,
              "C conn stream write");
        size_t olen = 0;
        anws_conn_out_read(cconn, NULL, 0, &olen);
        if (olen > 0) {
            uint8_t *wire = (uint8_t *)malloc(olen);
            CHECK(wire != NULL &&
                      anws_conn_out_read(cconn, wire, olen, &olen) ==
                          ANWS_RC_OK,
                  "C conn stream drain");
            if (wire) {
                size_t fed = 0;
                CHECK(anws_conn_feed(sconn, wire, olen, &fed) == ANWS_RC_OK &&
                          fed == olen,
                      "C conn stream feed");
                free(wire);
            }
        }
    }
    CHECK(anws_conn_send_end(cconn) == ANWS_RC_OK,
          "C conn stream end");
    size_t olen = 0;
    anws_conn_out_read(cconn, NULL, 0, &olen);
    CHECK(olen > 0, "C conn final frames pending");
    uint8_t *wire = (uint8_t *)malloc(olen ? olen : 1);
    CHECK(wire != NULL &&
              anws_conn_out_read(cconn, wire, olen, &olen) == ANWS_RC_OK,
          "C conn final drain");
    size_t fed = 0;
    CHECK(anws_conn_feed(sconn, wire, olen, &fed) == ANWS_RC_OK &&
              fed == olen,
          "C conn final feed");
    free(wire);
    int got_complete = 0;
    while (anws_conn_has_event(sconn) == 1) {
        anws_event ev;
        CHECK(anws_conn_poll_event(sconn, &ev) == 1, "C conn poll");
        if (ev.kind == 3) {
            got_complete = (ev.opcode == ANWS_OPCODE_TEXT &&
                            ev.payload_len == biglen &&
                            memcmp(ev.payload, bigmsg, biglen) == 0);
        }
    }
    CHECK(got_complete, "C conn streamed compressed complete");

    /* Pause/resume and close timeout. */
    size_t used2 = 0;
    CHECK(anws_conn_pause(cconn) == ANWS_RC_OK &&
              anws_conn_is_paused(cconn) == 1,
          "C conn pause");
    const uint8_t pingf[4] = {0x89, 0x02, 0x70, 0x70};
    CHECK(anws_conn_feed(cconn, pingf, 0, &used2) == ANWS_RC_OK &&
              used2 == 0,
          "C conn paused feed consumes 0");
    CHECK(anws_conn_resume(cconn) == ANWS_RC_OK &&
              anws_conn_is_paused(cconn) == 0,
          "C conn resume");
    CHECK(anws_conn_send_close_ex(cconn, 1000, (const uint8_t *)"bye", 3,
                                  50, 100) == ANWS_RC_OK,
          "C conn close_ex");
    CHECK(anws_conn_state(cconn) == 1 &&
              anws_conn_tick(cconn, 149) == 0 &&
              anws_conn_tick(cconn, 150) == 1 &&
              anws_conn_state(cconn) == 2,
          "C conn close timeout tick");

    /* Mask key injection and outbox two-phase read. */
    anws_conn_options mo = anws_conn_options_default(ANWS_ROLE_CLIENT);
    mo.mask_seed = 0;
    anws_conn mc = anws_conn_new(&mo);
    const uint8_t mk[4] = {0x11, 0x22, 0x33, 0x44};
    CHECK(anws_conn_set_mask_key(mc, mk) == ANWS_RC_OK &&
              anws_conn_send_text(mc, (const uint8_t *)"hi", 2) ==
                  ANWS_RC_OK,
          "C conn mask inject send");
    uint8_t mw[16];
    size_t mlen = 0;
    CHECK(anws_conn_out_read(mc, mw, 4, &mlen) ==
                  ANWS_RC_BUFFER_TOO_SMALL &&
              mlen == 8 && anws_conn_out_len(mc) == 8,
          "C conn out_read too small preserves");
    CHECK(anws_conn_out_read(mc, mw, sizeof(mw), &mlen) == ANWS_RC_OK &&
              mlen == 8 && mw[0] == 0x81 && mw[1] == 0x82 &&
              memcmp(mw + 2, mk, 4) == 0,
          "C conn injected mask key bytes");
    anws_conn_free(mc);

    /* Raw zlib streaming chunks. */
    anws_ctx dc2 = anws_deflate_ctx_new(15, -1);
    anws_ctx ic2 = anws_inflate_ctx_new(15);
    CHECK(dc2 > 0 && ic2 > 0, "C chunk ctx new");
    const char *ca = "chunk-one-";
    const char *cb = "chunk-two";
    CHECK(anws_deflate_ctx_compress_chunk(dc2, (const uint8_t *)ca,
                                          strlen(ca), false) == ANWS_RC_OK,
          "C chunk compress a");
    uint64_t pa = anws_deflate_ctx_output_len(dc2);
    const uint8_t *ppa = anws_deflate_ctx_output_ptr(dc2);
    uint8_t cbuf[256];
    size_t cl = 0;
    if (pa) {
        CHECK(pa <= sizeof(cbuf), "C chunk a fits");
        memcpy(cbuf, ppa, (size_t)pa);
        cl = (size_t)pa;
    }
    CHECK(anws_deflate_ctx_compress_chunk(dc2, (const uint8_t *)cb,
                                          strlen(cb), true) == ANWS_RC_OK,
          "C chunk compress b finish");
    uint64_t pb = anws_deflate_ctx_output_len(dc2);
    const uint8_t *ppb = anws_deflate_ctx_output_ptr(dc2);
    if (pb) {
        CHECK(cl + pb <= sizeof(cbuf), "C chunk b fits");
        memcpy(cbuf + cl, ppb, (size_t)pb);
        cl += (size_t)pb;
    }
    CHECK(anws_inflate_ctx_decompress_chunk(ic2, cbuf, cl, 0, true) ==
                  ANWS_RC_OK,
          "C chunk inflate");
    CHECK(anws_inflate_ctx_output_len(ic2) == strlen(ca) + strlen(cb) &&
              memcmp(anws_inflate_ctx_output_ptr(ic2),
                     "chunk-one-chunk-two", strlen(ca) + strlen(cb)) == 0,
          "C chunk roundtrip");
    anws_deflate_ctx_free(dc2);
    anws_inflate_ctx_free(ic2);

    anws_conn_free(sconn);
    anws_conn_free(cconn);
    anws_hs_free(hreq);
    anws_hs_free(hsr2);
    anws_hs_free(hcl);

    printf("capi_c_smoke: %d checks PASS\n", checks);
    return 0;
}
