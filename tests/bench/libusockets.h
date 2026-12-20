/* Minimal stand-in for libusockets.h, needed only to compile uWebSockets'
 * WebSocketProtocol.h standalone in this benchmark harness.  No networking
 * code from uSockets is used or distributed. */
#ifndef ANWS_BENCH_LIBUSOCKETS_H
#define ANWS_BENCH_LIBUSOCKETS_H
#define LIBUS_RECV_BUFFER_LENGTH 65536
#endif
