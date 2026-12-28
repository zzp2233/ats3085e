#include "http.h"
#include <string.h>

static int digit(char c) { return c >= '0' && c <= '9'; }
static int alpha(char c) { return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z'); }
static char lower(char c) { return c >= 'A' && c <= 'Z' ? c + 32 : c; }
static int same(const char *a, const char *b, size_t n)
{
    while (n--) if (lower(*a++) != lower(*b++)) return 0;
    return 1;
}

static int number(const char *p, const char *end, unsigned base, unsigned max, unsigned *out)
{
    unsigned v = 0;
    if (p == end) return -1;
    while (p < end) {
        char c = lower(*p++);
        unsigned d = digit(c) ? c - '0' : (c >= 'a' && c <= 'f' ? c - 'a' + 10 : 16);
        if (d >= base || d > max || v > (max - d) / base) return -1;
        v = v * base + d;
    }
    *out = v;
    return 0;
}

/* Same request grammar as put_spec / p4_json_headers. Keep bytes unchanged. */
static int headers(const char *s)
{
    static const char *const reserved[] = {
        "host", "content-length", "connection", "transfer-encoding", "expect",
        "upgrade", "te", "trailer", "proxy-connection"
    };
    for (const char *p = s; *p;) {
        const char *name = p;
        while (alpha(*p) || digit(*p) || *p == '-') p++;
        size_t n = p - name;
        if (!n || n >= 80 || *p++ != ':' || (n >= 9 && same(name, "x-device-", 9))) return -1;
        for (unsigned i = 0; i < sizeof reserved / sizeof *reserved; i++)
            if (n == strlen(reserved[i]) && same(name, reserved[i], n)) return -1;
        for (const char *q = s; q < name; q = strchr(q, '\n') + 1)
            if ((size_t)(strchr(q, ':') - q) == n && same(q, name, n)) return -1;
        while (*p >= 32 && *p <= 126) p++;
        if (*p++ != '\r' || *p++ != '\n') return -1;
    }
    return 0;
}

int p4_make_put(struct p4_target *t, const char *spec, uint32_t length)
{
    return p4_build_put(t, spec, length, false);
}

int p4_build_put(struct p4_target *t, const char *spec, uint32_t length, bool keep)
{
    unsigned size = 0;
    if (!spec) return -1;
    while (size <= P4_SPEC_MAX && spec[size]) size++;
    if (size > P4_SPEC_MAX ||
        strncmp(spec, "PUT\nhttps://", 12)) return -1;
    const char *host = spec + 12, *p = host;
    unsigned label = 0;
    bool named = false;
    while (*p != ':' && *p != '/') {
        if (*p == '.') {
            if (!label || p[-1] == '-') return -1;
            label = 0;
        } else {
            if (!alpha(*p) && !digit(*p) && (*p != '-' || !label)) return -1;
            named |= alpha(*p);
            if (++label > 63) return -1;
        }
        p++;
    }
    if (!named || !label || p[-1] == '-' || p - host >= sizeof t->host) return -1;
    memcpy(t->host, host, p - host);
    t->host[p - host] = 0;
    t->port = 443;
    if (*p == ':') {
        const char *port = ++p;
        while (digit(*p)) p++;
        if (*port == '0' || number(port, p, 10, 65535, &t->port)) return -1;
    }
    if (*p != '/') return -1;
    const char *path = p;
    while (*p != '\n') {
        if (*p <= 32 || *p >= 127 || *p == '#' || *p == '\\') return -1;
        p++;
    }
    if (headers(p + 1)) return -1;
    char digits[10], *end = digits + sizeof digits, *value = end;
    do { *--value = '0' + length % 10; length /= 10; } while (length);
    t->size = 0;
#define ADD(src, count) do { size_t n_ = (count); \
    if (n_ > sizeof t->head - t->size) return -1; \
    memcpy(t->head + t->size, (src), n_); t->size += n_; } while (0)
#define LIT(s) ADD(s, sizeof(s) - 1)
    LIT("PUT ");
    ADD(path, p - path);
    LIT(" HTTP/1.1\r\nHost: ");
    ADD(host, path - host);
    LIT("\r\nContent-Length: ");
    ADD(value, end - value);
    if (keep) LIT("\r\nConnection: keep-alive\r\n");
    else LIT("\r\nConnection: close\r\n");
    ADD(p + 1, strlen(p + 1));
    LIT("\r\n");
#undef LIT
#undef ADD
    return 0;
}

enum phase { STATUS, FIELDS, DATA, CHUNK_SIZE, CHUNK_DATA, CHUNK_END, TRAILER, UNTIL_CLOSE, DONE };

static int line(struct p4_reply *r)
{
    char *s = r->line, *end = s + r->length;
    *end = 0;
    switch (r->phase) {
    case STATUS:
        if (r->length < 13 || strncmp(s, "HTTP/1.1 ", 9) || s[12] != ' ' ||
            number(s + 9, s + 12, 10, 599, &r->status) || r->status < 200) return -1;
        r->phase = FIELDS;
        break;
    case FIELDS: {
        if (!*s) {
            if (r->status == 204) {
                if (r->chunked || r->fixed) return -1;
                r->phase = DONE;
            } else if (r->chunked) r->phase = CHUNK_SIZE;
            else if (r->fixed) r->phase = r->remaining ? DATA : DONE;
            else r->phase = UNTIL_CLOSE;
            break;
        }
        char *p = s;
        while (alpha(*p) || digit(*p) || *p == '-' || *p == '_') p++;
        size_t n = p - s;
        if (!n || *p++ != ':') return -1;
        while (*p == ' ' || *p == '\t') p++;
        while (end > p && (end[-1] == ' ' || end[-1] == '\t')) end--;
        if (n == 10 && same(s, "connection", n)) {
            /* Any unknown option, list (including close), or empty field
             * disables reuse. A later header must never override this. */
            if (end - p != 10 || !same(p, "keep-alive", 10)) r->close = true;
        } else if (n == 14 && same(s, "content-length", n)) {
            if (r->fixed || r->chunked || number(p, end, 10, r->capacity, &r->remaining)) return -1;
            r->fixed = true;
        } else if (n == 17 && same(s, "transfer-encoding", n)) {
            if (r->fixed || r->chunked || end - p != 7 || !same(p, "chunked", 7)) return -1;
            r->chunked = true;
        } else if (n == 16 && same(s, "content-encoding", n)) {
            if (end - p != 8 || !same(p, "identity", 8)) return -1;
        }
        break;
    }
    case CHUNK_SIZE:
        if (number(s, end, 16, r->capacity - r->used, &r->remaining)) return -1;
        r->phase = r->remaining ? CHUNK_DATA : TRAILER;
        break;
    case CHUNK_END:
    case TRAILER:
        if (*s) return -1;
        r->phase = r->phase == TRAILER ? DONE : CHUNK_SIZE;
        break;
    default: return -1;
    }
    return 0;
}

/* Return 1 only on complete framing. No pipelining, folding, extensions or trailers. */
int p4_parse_reply(struct p4_reply *r, const unsigned char *p, unsigned n)
{
    while (n--) {
        unsigned char c = *p++;
        if (r->phase == DONE) return -1;
        if (r->phase == DATA || r->phase == CHUNK_DATA || r->phase == UNTIL_CLOSE) {
            if (r->used >= r->capacity) return -1;
            r->body[r->used++] = c;
            if (r->phase != UNTIL_CLOSE && !--r->remaining)
                r->phase = r->phase == DATA ? DONE : CHUNK_END;
            continue;
        }
        if (++r->metadata > 8192) return -1;
        if (r->cr) {
            if (c != '\n' || line(r)) return -1;
            r->length = 0;
            r->cr = false;
        } else if (c == '\r') r->cr = true;
        else {
            if (r->length >= sizeof r->line - 1 || (c < 32 && c != '\t') || c >= 127) return -1;
            r->line[r->length++] = c;
        }
    }
    return r->phase == DONE;
}

int p4_reply_eof(struct p4_reply *r)
{
    return r->phase == UNTIL_CLOSE ? 1 : -1;
}
