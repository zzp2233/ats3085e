#include "p4_upload.h"
#include <errno.h>
#include <fs/fs.h>
#include <drivers/nvram_config.h>
#include <string.h>

/* Independent erase regions. A missing/truncated/restored FAT directory must
 * never silently reset an ID. The NVRAM head commits the entire append log. */
#define JOURNAL "/NOR:/P4RECOV.LOG"
#define HEAD_KEY "P4_RECOVERY_HEAD"

struct head {
    uint32_t count;
    uint8_t hash[32];
};
struct entry {
    char version[4], id[16];
    uint8_t previous[32];
    struct p4_checkpoint checkpoint;
};

static int digest(struct p4_work *w, const void *a, size_t n, const void *b, size_t m, uint8_t out[32])
{
    struct tc_sha256_state_struct *s = &w->crypto.sha;
    return tc_sha256_init(s) && tc_sha256_update(s, a, n) &&
           (!m || tc_sha256_update(s, b, m)) && tc_sha256_final(out, s) ? 0 : P4_ERR_LOCAL;
}

static int read_head(struct head *head)
{
    uint8_t raw[sizeof(*head) + 1];
    int n = nvram_config_get(HEAD_KEY, raw, sizeof(raw));
    if (n == -ENOENT) return -ENOENT;
    if (n != sizeof(*head)) return P4_ERR_LOCAL;
    memcpy(head, raw, sizeof(*head));
    return 0;
}

static int load(struct p4_work *w, struct fs_file_t *f, const struct head *head)
{
    struct p4_durable *d = &w->durable;
    struct entry entry;
    if (head->count > INT32_MAX / sizeof(entry) || fs_seek(f, 0, FS_SEEK_END) ||
        fs_tell(f) != (off_t)(head->count * sizeof(entry)) || fs_seek(f, 0, FS_SEEK_SET))
        return P4_ERR_LOCAL;
    for (uint32_t i = 0; i < head->count; ++i) {
        if (fs_read(f, &entry, sizeof(entry)) != sizeof(entry) ||
            memcmp(entry.version, "P4R1", 4) || entry.id[14] || entry.id[15] ||
            memcmp(d->head, entry.previous, 32) || entry.checkpoint.phase > P4_DONE ||
            digest(w, &entry, sizeof(entry), NULL, 0, d->head)) return P4_ERR_LOCAL;
        if (!memcmp(entry.id, d->id, sizeof(d->id))) {
            d->current = entry.checkpoint;
            d->bound = true;
        }
    }
    d->entries = head->count;
    return memcmp(d->head, head->hash, 32) ? P4_ERR_LOCAL : 0;
}

/* No remote action until the log record has been synced, closed, read back
 * and its new independent head written and read back. Refuse either half of
 * a torn transaction, even if an older valid record would allow a PUT. */
static int commit(struct p4_work *w)
{
    struct p4_durable *d = &w->durable;
    struct entry entry = { .version = "P4R1", .checkpoint = d->current };
    struct head next = { .count = d->entries + 1 }, readback;
    struct fs_file_t f;
    fs_file_t_init(&f);
    memcpy(entry.id, d->id, sizeof(d->id));
    memcpy(entry.previous, d->head, sizeof(entry.previous));
    if (next.count > INT32_MAX / sizeof(entry) ||
        digest(w, &entry, sizeof(entry), NULL, 0, next.hash)) return P4_ERR_LOCAL;
    off_t offset = d->entries * sizeof(entry);
    if (fs_open(&f, JOURNAL, FS_O_RDWR | (d->entries ? 0 : FS_O_CREATE))) return P4_ERR_LOCAL;
    int rc = fs_seek(&f, 0, FS_SEEK_END) || fs_tell(&f) != offset ||
             fs_write(&f, &entry, sizeof(entry)) != sizeof(entry) || fs_sync(&f);
    if (fs_close(&f) || rc) return P4_ERR_LOCAL;
    fs_file_t_init(&f);
    if (fs_open(&f, JOURNAL, FS_O_READ)) return P4_ERR_LOCAL;
    rc = fs_seek(&f, offset, FS_SEEK_SET) || fs_read(&f, &entry, sizeof(entry)) != sizeof(entry) ||
         digest(w, &entry, sizeof(entry), NULL, 0, readback.hash) || memcmp(readback.hash, next.hash, 32);
    if (fs_close(&f) || rc || nvram_config_set(HEAD_KEY, &next, sizeof(next)) ||
        read_head(&readback) || memcmp(&readback, &next, sizeof(next))) return P4_ERR_LOCAL;
    d->entries = next.count;
    memcpy(d->head, next.hash, 32);
    return 0;
}

int p4_checkpoint_open(struct p4_work *w, const struct p4_record *r)
{
    struct p4_durable *d = &w->durable;
    struct head head;
    struct fs_file_t f;
    uint8_t source[32];
    /* Preserve the existing fourteen-digit recording ID contract. */
    if (strlen(r->local_id) != 14) return P4_ERR_SOURCE;
    for (unsigned i = 0; i < 14; ++i)
        if (r->local_id[i] < '0' || r->local_id[i] > '9') return P4_ERR_SOURCE;
    memcpy(d->id, r->local_id, sizeof(d->id));
    if (digest(w, d->id, sizeof(d->id), r->sha256, 64, source) ||
        digest(w, source, sizeof(source), &r->size, sizeof(r->size), source)) return P4_ERR_LOCAL;
    int anchor = read_head(&head);
    fs_file_t_init(&f);
    int rc = fs_open(&f, JOURNAL, FS_O_READ);
    if (!rc) {
        rc = anchor || !head.count ? P4_ERR_LOCAL : load(w, &f, &head);
        if (fs_close(&f)) rc = P4_ERR_LOCAL;
        if (rc) return rc;
    } else if (rc != -ENOENT || anchor != -ENOENT) return P4_ERR_LOCAL;

    if (d->bound)
        return memcmp(d->current.source, source, 32) ? P4_ERR_SOURCE : 0;
    memcpy(d->current.source, source, 32);
    return commit(w);
}

int p4_checkpoint_authority(struct p4_work *w, int done)
{
    struct p4_checkpoint *a = &w->durable.current;
    uint8_t session[32], upload[32];
    if (digest(w, w->imei, strlen(w->imei)+1, w->session, strlen(w->session), session) ||
        digest(w, w->session, strlen(w->session)+1, w->upload, strlen(w->upload), upload))
        return P4_ERR_LOCAL;
    if (a->phase == P4_BOUND) {
        memcpy(a->session, session, sizeof(session));
        memcpy(a->upload, upload, sizeof(upload));
        return 0;
    }
    if (memcmp(session, a->session, sizeof(session)) ||
        ((!done || w->upload[0]) && memcmp(upload, a->upload, sizeof(upload)))) return P4_ERR_PROTOCOL;
    return 0;
}

int p4_checkpoint_save(struct p4_work *w, enum p4_intent phase, uint32_t start, uint32_t end)
{
    struct p4_checkpoint *a = &w->durable.current;
    if (a->phase == phase && a->start == start && a->end == end) return 0;
    a->phase = phase;
    a->start = start;
    a->end = end;
    return commit(w);
}
