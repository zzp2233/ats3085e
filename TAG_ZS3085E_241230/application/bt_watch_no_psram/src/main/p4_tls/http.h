#pragma once
#include "client.h"

struct p4_target {
    char host[254];
    unsigned port, size;
    unsigned char head[4096];
};

/* Strict HTTP/1.1 subset. Limit metadata separately from decoded content. */
struct p4_reply {
    char *body;
    unsigned capacity, used, status, remaining, phase, metadata, length;
    bool chunked, fixed, cr, close;
    char line[1025];
};
int p4_build_put(struct p4_target *, const char *, uint32_t, bool);
int p4_make_put(struct p4_target *, const char *, uint32_t);
int p4_parse_reply(struct p4_reply *, const unsigned char *, unsigned);
int p4_reply_eof(struct p4_reply *);
