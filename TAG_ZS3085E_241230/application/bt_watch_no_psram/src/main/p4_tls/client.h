#pragma once
#include "p4_upload.h"

/* One caller owns the source, trust anchor and response until return.
 * All callbacks must be bounded. open authorizes the destination and starts
 * a fresh stream. close releases even a partially opened connection.
 * send/recv return a positive count <= n, -EAGAIN for no progress,
 * recv 0 for EOF, all other errors fatal. No retries below the stream.
 * pending reports buffered inbound bytes without consuming them. */
struct p4_tls_transport {
    int (*open)(void *, const char *dns, unsigned port);
    int (*send)(void *, const unsigned char *, size_t);
    int (*recv)(void *, unsigned char *, size_t);
    int (*pending)(void *);
    int (*close)(void *, int abort);
    /* Live poll and flush the final ACK. 0 only if TX drained, RX empty
     * and stream open. 1 for inbound, 2 for EOF, -EAGAIN or fatal. */
    int (*probe)(void *);
};

enum p4_tls_mode { P4_TLS_RESUME = 1, P4_TLS_KEEP = 2 };
enum p4_tls_path { P4_TLS_NONE, P4_TLS_FULL, P4_TLS_RESUMED, P4_TLS_REUSED };

/* Caller-owned batch handle. One exclusive client and bounded transport must
 * remain valid through release. Use nonzero, non-secret generation numbers.
 * Change them on principal, authorization/credential or trust policy changes.
 * If these boundaries cannot be guaranteed, leave client.session NULL. */
struct p4_tls_session {
    unsigned mode, identity, credentials, policy;
    unsigned path, offered, live, cached; /* outputs, never proof of delivery */
};

struct p4_tls_client {
    const struct p4_tls_transport *io;
    void *channel;
    const unsigned char *ca_der;
    unsigned ca_len;
    /* Trusted UTC seconds, zero if not synchronized. Never infer from uptime. */
    uint32_t (*utc)(void *);
    void *clock;
    unsigned timeout_ms; /* Total, including handshake. 1..180000. */
    /* Outputs for the owner. A complete 2xx still requires init reconciliation. */
    unsigned submitted, accepted, verify_flags, heap_peak, heap_headers, stack_spare;
    /* NULL preserves the L28 one-shot path. */
    struct p4_tls_session *session;
#if P4_V217
    unsigned body_started;
    unsigned reply_status, reply_bytes, read_idle_ms, read_elapsed_ms;
    int read_rc, read_io_rc, close_notify_rc, release_rc;
#endif
};

/* Synchronous p4_io.request callback for PUT only. Requires thread context.
 * Caller must never retry on an ambiguous result. No redirect or POST fallback. */
int p4_tls_request(void *, const char *, const uint8_t *, const struct p4_record *,
                   uint32_t, char *, unsigned, unsigned *, unsigned *);

/* End the batch on all exits, including cancellation, time loss and before
 * lending the channel to another owner. No background worker between PUTs.
 * Owner must release when idle (10 s) and at latest after 120 s. */
int p4_tls_release(struct p4_tls_client *);

/* Lower layer owns CAP/OPEN, READY, ARM/FETCH transport, timeout and CANCEL/CLOSE.
 * It must guarantee a fresh transparent stream (legacy L25 firmware cannot).
 * exchange receives L25 Request, zero or ten FILE10 slots and writes Answer.
 * -EAGAIN means nothing was submitted. An uncertain transfer is fatal.
 * begin fills run..port only after confirming transparent mode and a permitted
 * destination. seq is the last acknowledged control sequence. finish consumes
 * the final downstream ACK, drains on success, cancels on error and releases. */
struct p4_l25_port {
    void *ctx;
    int (*begin)(void *, const char *, unsigned, struct p4_l25_port *);
    int (*exchange)(void *, const void *request, const void *slots, void *answer);
    int (*finish)(void *, unsigned ack, int abort);
    unsigned run, gen, id, seq, win, remote, ip, port;
};
extern const struct p4_tls_transport p4_l25_transport;
