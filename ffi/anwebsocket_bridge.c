/*
 * anwebsocket C bridge.
 *
 * AnLang's FFI has no raw pointer dereference for arbitrary buffers, so this
 * file provides the small native boundary needed for:
 *   1. SHA-1 via OpenSSL EVP (handshake Sec-WebSocket-Accept; no hand-written
 *      hash implementation lives in this repository);
 *   2. streaming raw DEFLATE/INFLATE via zlib for permessage-deflate (RFC 7692).
 *
 * Buffer handles passed from AnLang are `bytes` handles whose first three
 * words are { uint8_t *data; int64_t len; int64_t cap; }.  The bridge only
 * writes within a handle's documented capacity and never reallocates AnLang
 * memory.  No WebSocket framing, UTF-8, masking, parsing or policy logic lives
 * in C; everything else is in the AnLang sources under src/.
 */

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include <openssl/evp.h>
#include <openssl/rand.h>
#include <zlib.h>

typedef struct AnwsBufHdr {
  uint8_t *data;
  int64_t len;
  int64_t cap;
} AnwsBufHdr;

static AnwsBufHdr *anws_hdr(int64_t h) {
  if (h <= 0) return NULL;
  return (AnwsBufHdr *)(uintptr_t)h;
}

static int64_t anws_copy_out(const uint8_t *src, int64_t n, int64_t out_h) {
  AnwsBufHdr *o = anws_hdr(out_h);
  if (!o || !o->data || n < 0 || o->cap < n) return -3;
  if (n > 0 && src) memcpy(o->data, src, (size_t)n);
  o->len = n;
  return n;
}

/*
 * Return the number of bytes from `data + off` to the next 32-byte boundary.
 * Used by the AnLang masking path to split a range into an unaligned prefix,
 * an aligned SIMD middle span and a short tail so 32-byte vector loads do not
 * cross cache lines.  No buffer memory is modified or reallocated.
 */
int64_t anws_align_gap(int64_t h, int64_t off) {
  AnwsBufHdr *b = anws_hdr(h);
  if (!b || !b->data || off < 0) return 0;
  uintptr_t addr = (uintptr_t)b->data + (uintptr_t)off;
  return (int64_t)((32u - (unsigned)(addr & 31u)) & 31u);
}

int64_t anws_sha1(int64_t in_h, int64_t out_h) {
  AnwsBufHdr *in = anws_hdr(in_h);
  AnwsBufHdr *out = anws_hdr(out_h);
  if (!in || !in->data || in->len < 0 || !out || !out->data || out->cap < 20) {
    return 0;
  }
  unsigned int dlen = 0;
  unsigned char digest[EVP_MAX_MD_SIZE];
  if (EVP_Digest(in->data, (size_t)in->len, digest, &dlen, EVP_sha1(), NULL) != 1 ||
      dlen != 20) {
    return 0;
  }
  memcpy(out->data, digest, 20);
  out->len = 20;
  return 1;
}

/* ---- permessage-deflate raw zlib streams ---- */

typedef struct AnwsZDeflate {
  z_stream zs;
  int ok;
} AnwsZDeflate;

typedef struct AnwsZInflate {
  z_stream zs;
  int ok;
  uint8_t *out;
  int64_t out_len;
  int64_t out_cap;
  int64_t max_out;
  int overflow;
} AnwsZInflate;

int64_t anws_deflate_new(int64_t window_bits, int64_t level) {
  if (window_bits < 9) window_bits = 9;
  if (window_bits > 15) window_bits = 15;
  if (level < 0 || level > 9) level = 3;
  AnwsZDeflate *c = (AnwsZDeflate *)calloc(1, sizeof(*c));
  if (!c) return 0;
  /* memLevel 4 keeps the hash tables cache-resident for small WebSocket
     messages: it is ~10% faster than zlib's default 8 with nearly identical
     output sizes (only incompressible payloads grow by a few bytes).  The
     AnLang wrapper maps negative levels to its fast default (level 3). */
  if (deflateInit2(&c->zs, (int)level, Z_DEFLATED, -(int)window_bits, 4,
                   Z_DEFAULT_STRATEGY) != Z_OK) {
    free(c);
    return 0;
  }
  c->ok = 1;
  return (int64_t)(uintptr_t)c;
}

/*
 * Compress one message with Z_SYNC_FLUSH at the end.  The returned bytes
 * include the 00 00 ff ff sync-flush marker; the AnLang layer strips it on
 * send (RFC 7692 section 7.2.1) and appends it before inflate.
 * Returns byte count (>=0) or negative on error.
 */
int64_t anws_deflate_msg(int64_t ctx, int64_t in_h, int64_t out_h) {
  AnwsZDeflate *c = (AnwsZDeflate *)(uintptr_t)ctx;
  AnwsBufHdr *in = anws_hdr(in_h);
  AnwsBufHdr *out = anws_hdr(out_h);
  if (!c || !c->ok || !in || in->len < 0 || !out || !out->data) return -1;
  if (in->len > 0 && !in->data) return -1;
  c->zs.next_in = in->data;
  c->zs.avail_in = (uInt)in->len;
  c->zs.next_out = out->data;
  c->zs.avail_out = (uInt)out->cap;
  out->len = 0;
  uLong before = c->zs.total_out;
  /* zlib treats an empty Z_SYNC_FLUSH after a previous sync-flush as a
     no-op (Z_BUF_ERROR, no bytes).  A Z_NO_FLUSH call first makes it emit
     the required empty stored block 00 00 00 ff ff for empty messages. */
  if (c->zs.avail_in == 0) {
    int rc0 = deflate(&c->zs, Z_NO_FLUSH);
    if (rc0 != Z_OK && rc0 != Z_BUF_ERROR) return -2;
  }
  int rc = deflate(&c->zs, Z_SYNC_FLUSH);
  if (rc != Z_OK && rc != Z_BUF_ERROR) return -2;
  if (c->zs.avail_in != 0) return -3;
  int64_t produced = (int64_t)(c->zs.total_out - before);
  if (produced < 0 || produced > out->cap) return -2;
  out->len = produced;
  return produced;
}

int64_t anws_deflate_reset(int64_t ctx) {
  AnwsZDeflate *c = (AnwsZDeflate *)(uintptr_t)ctx;
  if (!c || !c->ok) return 0;
  return deflateReset(&c->zs) == Z_OK ? 1 : 0;
}

int64_t anws_deflate_free(int64_t ctx) {
  AnwsZDeflate *c = (AnwsZDeflate *)(uintptr_t)ctx;
  if (!c) return 0;
  if (c->ok) deflateEnd(&c->zs);
  free(c);
  return 1;
}

int64_t anws_inflate_new(int64_t window_bits) {
  if (window_bits < 9) window_bits = 9;
  if (window_bits > 15) window_bits = 15;
  AnwsZInflate *c = (AnwsZInflate *)calloc(1, sizeof(*c));
  if (!c) return 0;
  if (inflateInit2(&c->zs, -(int)window_bits) != Z_OK) {
    free(c);
    return 0;
  }
  c->ok = 1;
  return (int64_t)(uintptr_t)c;
}

static int anws_inflate_grow(AnwsZInflate *c, int64_t need) {
  if (need > c->max_out) {
    c->overflow = 1;
    return 0;
  }
  if (need <= c->out_cap) return 1;
  int64_t ncap = c->out_cap > 0 ? c->out_cap : 1024;
  while (ncap < need) {
    if (ncap > c->max_out / 2) {
      ncap = c->max_out;
      break;
    }
    ncap *= 2;
  }
  uint8_t *np = (uint8_t *)realloc(c->out, (size_t)ncap);
  if (!np) return 0;
  c->out = np;
  c->out_cap = ncap;
  return 1;
}

/*
 * Inflate one message.  `in_h` must contain the message payload followed by
 * the 00 00 ff ff tail appended by the AnLang layer.  Output is kept in the
 * context until anws_inflate_copy transfers it to an AnLang bytes handle.
 * Returns output length (>=0) or negative error.
 */
int64_t anws_inflate_msg(int64_t ctx, int64_t in_h, int64_t max_out) {
  AnwsZInflate *c = (AnwsZInflate *)(uintptr_t)ctx;
  AnwsBufHdr *in = anws_hdr(in_h);
  if (!c || !c->ok || !in || in->len < 0 || (in->len > 0 && !in->data)) return -1;
  if (max_out < 0) return -1;
  c->max_out = max_out;
  c->out_len = 0;
  c->overflow = 0;
  c->zs.next_in = in->data;
  c->zs.avail_in = (uInt)in->len;
  for (;;) {
    if (c->out_len > c->out_cap || !anws_inflate_grow(c, c->out_len + 1)) {
      return -2;
    }
    int64_t room = c->out_cap - c->out_len;
    c->zs.next_out = c->out + c->out_len;
    c->zs.avail_out = (uInt)(room > 0x7fffffffu ? 0x7fffffffu : room);
    int rc = inflate(&c->zs, Z_SYNC_FLUSH);
    int64_t produced = c->out_cap - c->out_len - (int64_t)c->zs.avail_out;
    c->out_len += produced;
    if (rc == Z_STREAM_END) {
      /* A peer that ends the raw stream (BFINAL=1) is unusual but bounded. */
      return c->out_len;
    }
    if (rc != Z_OK && rc != Z_BUF_ERROR) return -3;
    if (c->zs.avail_in == 0 && c->zs.avail_out > 0) return c->out_len;
    if (c->overflow) return -2;
    if (c->zs.avail_out == 0 && produced == 0) return -2;
    if (c->zs.avail_out == 0 && c->out_len >= c->max_out) return -2;
  }
}

static int64_t anws_inflate_continue(AnwsZInflate *c) {
  for (;;) {
    if (c->out_len > c->out_cap || !anws_inflate_grow(c, c->out_len + 1)) {
      return -2;
    }
    int64_t room = c->out_cap - c->out_len;
    uInt avail = (uInt)(room > 0x7fffffffu ? 0x7fffffffu : room);
    c->zs.next_out = c->out + c->out_len;
    c->zs.avail_out = avail;
    int rc = inflate(&c->zs, Z_SYNC_FLUSH);
    int64_t produced = (int64_t)avail - (int64_t)c->zs.avail_out;
    c->out_len += produced;
    if (rc == Z_STREAM_END) return -4;
    if (rc != Z_OK && rc != Z_BUF_ERROR) return -3;
    if (c->zs.avail_in == 0 && c->zs.avail_out > 0) return -4;
    if (c->overflow) return -2;
    if (c->zs.avail_out == 0 && produced == 0) return -2;
    if (c->zs.avail_out == 0 && c->out_len >= c->max_out) return -2;
    if (produced == 0 && rc == Z_BUF_ERROR) return -3;
  }
}

/*
 * Inflate one message directly into the caller's bytes handle capacity in a
 * single bridge call.  On success the handle length is updated and the output
 * length is returned (>= 0).  If the caller's capacity/max_out is too small,
 * the remaining output is placed in the context's reusable buffer and -4 is
 * returned; the caller can query anws_inflate_stored_len, reserve capacity
 * and call anws_inflate_copy.  Negative values other than -4 are errors.
 */
int64_t anws_inflate_to_buf(int64_t ctx, int64_t in_h, int64_t out_h,
                            int64_t max_out) {
  AnwsZInflate *c = (AnwsZInflate *)(uintptr_t)ctx;
  AnwsBufHdr *in = anws_hdr(in_h);
  AnwsBufHdr *out = anws_hdr(out_h);
  if (!c || !c->ok || !in || in->len < 0 || (in->len > 0 && !in->data) ||
      !out || !out->data || max_out < 0) {
    return -1;
  }
  c->max_out = max_out;
  c->out_len = 0;
  c->overflow = 0;
  c->zs.next_in = in->data;
  c->zs.avail_in = (uInt)in->len;
  out->len = 0;
  int64_t cap = out->cap;
  if (cap > max_out) cap = max_out;
  if (cap > 0) {
    int64_t avail64 = cap > 0x7fffffffu ? 0x7fffffffu : cap;
    uInt avail = (uInt)avail64;
    c->zs.next_out = out->data;
    c->zs.avail_out = avail;
    int64_t prev = 0;
    for (;;) {
      int rc = inflate(&c->zs, Z_SYNC_FLUSH);
      int64_t produced = avail64 - (int64_t)c->zs.avail_out;
      if (rc == Z_STREAM_END) {
        out->len = produced;
        return produced;
      }
      if (rc != Z_OK && rc != Z_BUF_ERROR) return -3;
      if (c->zs.avail_in == 0 && c->zs.avail_out > 0) {
        out->len = produced;
        return produced;
      }
      if (c->zs.avail_out > 0) {
        if (produced == prev && rc == Z_BUF_ERROR) return -3;
        prev = produced;
        continue;
      }
      if (produced > max_out) return -2;
      if (!anws_inflate_grow(c, produced + 1)) return -2;
      if (produced > 0) memcpy(c->out, out->data, (size_t)produced);
      c->out_len = produced;
      out->len = 0;
      return anws_inflate_continue(c);
    }
  }
  return anws_inflate_continue(c);
}

int64_t anws_inflate_reset(int64_t ctx) {
  AnwsZInflate *c = (AnwsZInflate *)(uintptr_t)ctx;
  if (!c || !c->ok) return 0;
  return inflateReset(&c->zs) == Z_OK ? 1 : 0;
}

int64_t anws_inflate_stored_len(int64_t ctx) {
  AnwsZInflate *c = (AnwsZInflate *)(uintptr_t)ctx;
  return c ? c->out_len : -1;
}

int64_t anws_inflate_copy(int64_t ctx, int64_t out_h) {
  AnwsZInflate *c = (AnwsZInflate *)(uintptr_t)ctx;
  if (!c) return -1;
  return anws_copy_out(c->out, c->out_len, out_h);
}

int64_t anws_inflate_free(int64_t ctx) {
  AnwsZInflate *c = (AnwsZInflate *)(uintptr_t)ctx;
  if (!c) return 0;
  if (c->ok) inflateEnd(&c->zs);
  free(c->out);
  free(c);
  return 1;
}


/* ---- CSPRNG (OpenSSL RAND_bytes) ---- */

int64_t anws_csprng_bytes(int64_t out_h, int64_t n) {
  AnwsBufHdr *out = anws_hdr(out_h);
  if (!out || !out->data || n < 0 || out->cap < n) return -1;
  if (n > 0 && RAND_bytes(out->data, (int)n) != 1) return -2;
  out->len = n;
  return n;
}

/* ---- streaming permessage-deflate chunks ---- */

/*
 * Compress one chunk with Z_NO_FLUSH (flush == 0) or Z_SYNC_FLUSH (flush != 0).
 * The output includes the raw 00 00 ff ff sync-flush marker on flush; callers
 * strip it for the final RFC 7692 frame.  Returns bytes written (>= 0) or a
 * negative error (-3 when out_h is too small).
 */
int64_t anws_deflate_stream(int64_t ctx, int64_t in_h, int64_t out_h,
                            int64_t flush) {
  AnwsZDeflate *c = (AnwsZDeflate *)(uintptr_t)ctx;
  AnwsBufHdr *in = anws_hdr(in_h);
  AnwsBufHdr *out = anws_hdr(out_h);
  if (!c || !c->ok || !in || in->len < 0 || !out || !out->data) return -1;
  if (in->len > 0 && !in->data) return -1;
  c->zs.next_in = in->data;
  c->zs.avail_in = (uInt)in->len;
  c->zs.next_out = out->data;
  c->zs.avail_out = (uInt)out->cap;
  out->len = 0;
  uLong before = c->zs.total_out;
  int rc = deflate(&c->zs, flush ? Z_SYNC_FLUSH : Z_NO_FLUSH);
  if (rc != Z_OK && rc != Z_BUF_ERROR) return -2;
  if (c->zs.avail_in != 0) return -3;
  int64_t produced = (int64_t)(c->zs.total_out - before);
  if (produced < 0 || produced > out->cap) return -2;
  out->len = produced;
  return produced;
}

/*
 * Inflate one compressed fragment.  `in_h` carries only the frame payload
 * bytes; when final != 0 the RFC 7692 00 00 ff ff tail is appended internally.
 * Output is accumulated in the context buffer (reused across calls) and copied
 * into out_h when it fits; otherwise out_h is emptied and -4 is returned so the
 * caller can query anws_inflate_stored_len and call anws_inflate_copy.  The
 * z_stream persists for context takeover and is bounded by max_out (the
 * remaining decompressed message budget).
 */
int64_t anws_inflate_stream(int64_t ctx, int64_t in_h, int64_t out_h,
                            int64_t max_out, int64_t final) {
  AnwsZInflate *c = (AnwsZInflate *)(uintptr_t)ctx;
  AnwsBufHdr *in = anws_hdr(in_h);
  AnwsBufHdr *out = anws_hdr(out_h);
  if (!c || !c->ok || !in || in->len < 0 || (in->len > 0 && !in->data) ||
      !out || max_out < 0)
    return -1;
  c->max_out = max_out;
  c->out_len = 0;
  c->overflow = 0;
  out->len = 0;
  static const uint8_t tail[4] = {0x00, 0x00, 0xff, 0xff};
  const uint8_t *src = in->len > 0 ? in->data : NULL;
  int64_t src_pos = 0;
  int64_t src_len = in->len;
  int tail_done = final ? 0 : 1;
  for (;;) {
    if (c->zs.avail_in == 0) {
      if (src_pos < src_len) {
        int64_t chunk = src_len - src_pos;
        if (chunk > 0x7fffffffLL) chunk = 0x7fffffffLL;
        c->zs.next_in = (Bytef *)(src + src_pos);
        c->zs.avail_in = (uInt)chunk;
        src_pos += chunk;
      } else if (!tail_done) {
        c->zs.next_in = (Bytef *)tail;
        c->zs.avail_in = 4;
        tail_done = 1;
      }
      /* If no input remains, still allow one draining call below when the
         previous call filled the output buffer. */
    }
    if (c->out_len >= c->max_out) {
      uint8_t probe = 0;
      c->zs.next_out = &probe;
      c->zs.avail_out = 1;
      int prc = inflate(&c->zs, Z_SYNC_FLUSH);
      if (prc == Z_STREAM_END) break;
      if (prc != Z_OK && prc != Z_BUF_ERROR) return -3;
      if (c->zs.avail_out == 0) return -2;
      break;
    }
    if (!anws_inflate_grow(c, c->out_len + 1)) return -2;
    int64_t room = c->out_cap - c->out_len;
    if (room <= 0) return -2;
    if (room > 0x7fffffffLL) room = 0x7fffffffLL;
    c->zs.next_out = c->out + c->out_len;
    c->zs.avail_out = (uInt)room;
    int rc = inflate(&c->zs, Z_SYNC_FLUSH);
    int64_t produced = room - (int64_t)c->zs.avail_out;
    c->out_len += produced;
    if (c->out_len > c->max_out) return -2;
    if (rc == Z_STREAM_END) break;
    if (rc != Z_OK && rc != Z_BUF_ERROR) return -3;
    int source_done = (src_pos >= src_len && tail_done &&
                       c->zs.avail_in == 0);
    if (source_done) {
      if (c->zs.avail_out > 0) break;
      /* The output buffer filled exactly; loop to grow and drain any
         inflater-buffered output.  The max_out probe is handled above. */
      continue;
    }
    if (rc == Z_BUF_ERROR && produced == 0 && c->zs.avail_out > 0 &&
        c->zs.avail_in > 0) {
      return -3;
    }
  }
  if (c->out_len == 0) return 0;
  if (out->data && out->cap >= c->out_len) {
    memcpy(out->data, c->out, (size_t)c->out_len);
    out->len = c->out_len;
    return c->out_len;
  }
  return -4;
}
