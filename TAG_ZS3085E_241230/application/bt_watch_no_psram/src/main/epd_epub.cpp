/* EPUB sessions and scratch belong to the EPD worker. Publish only after BUSY. */
#include <epd_time.h>
#include <errno.h>
#include <string.h>
#include <zephyr.h>
#include <sys/crc.h>
#include "epd_epub.h"
extern "C" {
#include "epd_reflow.h"
#include "epd_shelf.h"
#include "epd_txt_page.h"
}

#include "FreeInkBook.h"
#include "epub/ImageProbe.h"
#include "layout/ChapterLayout.h"
#include "render/ImageRenderer.h"

namespace {
using namespace freeink::book;

constexpr uint32_t cover_chapter = UINT32_MAX;
constexpr uint32_t no_bookmark = UINT32_MAX - 1;
constexpr uint32_t last_page = UINT32_MAX;
constexpr uint32_t record_magic = 0x31425045; // EPB1
constexpr unsigned panel_width = EPD_WIDTH, panel_height = EPD_HEIGHT;
constexpr unsigned link_limit = 16, image_limit = 12, return_limit = 8;

alignas(max_align_t) uint8_t book_memory[56 * 1024];
alignas(max_align_t) uint8_t work_memory[152 * 1024];

struct Position {
    uint32_t chapter, anchor; // Manifest item ordinal within the verified archive.
};

struct Progress {
    uint32_t magic, version, sequence, id, bytes;
    uint8_t digest[32];
    Position position, bookmark;
    uint32_t px, crc;
};

struct Link {
    uint32_t chapter, fragment;
};

struct Session {
    epd_reader_status source;
    Progress progress;
    uint32_t page, pages, start;
    Link links[link_limit];
    unsigned link_count;
    Position returns[return_limit];
    unsigned return_count;
    int slot;
    bool dirty;
};

Session current, staged;
bool active, ready;

class NorBook final : public BookSource {
public:
    explicit NorBook(const epd_reader_status &source) : source_(source) { fs_file_t_init(&file); }
    ~NorBook() override { close(); }

    int open(bool verify)
    {
        int err = fs_open(&file, source_.path, FS_O_READ);
        if (!err && verify) err = shelf_verify_bytes(&file, &source_, source_.pages);
        return err;
    }

    int close()
    {
        return file.mp ? fs_close(&file) : 0;
    }

    uint64_t size() const override { return source_.pages; }
    int32_t readAt(uint64_t offset, void *dst, uint32_t len) override
    {
        if (offset > size()) return -EIO;
        int err = fs_seek(&file, static_cast<off_t>(offset), FS_SEEK_SET);
        return err ? err : fs_read(&file, dst, MIN(len, size() - offset));
    }
private:
    const epd_reader_status &source_;
    fs_file_t file;
};

int book_error(const char *phase, BookStatus status)
{
    if (status == BookStatus::Ok) return 0;
    printk("EPUB %s status=%s\n", phase, bookStatusName(status));
    switch (status) {
    case BookStatus::Unsupported:
    case BookStatus::Encrypted: return -ENOTSUP;
    case BookStatus::OutOfMemory: return -ENOMEM;
    case BookStatus::IoError: return -EIO;
    case BookStatus::NotFound: return -ENOENT;
    default: return -EBADMSG;
    }
}

class Publication {
public:
    explicit Publication(const epd_reader_status &source)
        : file(source), data(book_memory, sizeof(book_memory)), work(work_memory, sizeof(work_memory)) {}

    int open(bool verify)
    {
        int err = file.open(verify);
        if (!err) err = book_error("package", book.open(file, data, work));
        for (unsigned i = 0; !err && i < book.spineCount(); ++i) {
            const auto *item = book.spineItem(i);
            if (!isChapter(item)) err = book_error("spine format", BookStatus::Unsupported);
            else if (!book.zip().find(item->href)) err = book_error("spine item", BookStatus::NotFound);
        }
        return err;
    }

    unsigned chapter(const char *href) const
    {
        for (unsigned i = 0; href && i < book.manifestCount(); ++i) {
            const auto *item = book.manifestItem(i);
            if (isChapter(item) && !strcmp(item->href, href)) return i;
        }
        return no_bookmark;
    }

    unsigned spineChapter(unsigned spine) const
    {
        const auto *item = book.spineItem(spine);
        return item ? chapter(item->href) : no_bookmark;
    }

    unsigned spineIndex(unsigned chapter_index) const
    {
        const auto *item = book.manifestItem(chapter_index);
        for (unsigned i = 0; item && i < book.spineCount(); ++i)
            if (book.spineItem(i) == item) return i;
        return no_bookmark;
    }

    const ManifestItem *cover() const
    {
        for (unsigned i = 0; i < book.manifestCount(); ++i)
            if (book.manifestItem(i)->isCoverImage) return book.manifestItem(i);
        return nullptr;
    }

    bool valid(Position position) const
    {
        if (position.chapter == cover_chapter) return position.anchor == 0 && cover();
        return isChapter(book.manifestItem(position.chapter));
    }

    static bool isChapter(const ManifestItem *item)
    {
        return item && item->href && item->mediaType &&
               (!strcmp(item->mediaType, "application/xhtml+xml") ||
                !strcmp(item->mediaType, "text/html"));
    }

    NorBook file;
    Arena data, work;
    Book book;
};

class Font final : public BookFont {
public:
    explicit Font(unsigned px) : px_(px) { fs_file_t_init(&file); }

    int open()
    {
        return flow_font_index(&file, px_ == 24 ? "/NOR:/EPD8/F24.BIN" : "/NOR:/EPD8/F32.BIN");
    }

    int close()
    {
        return file.mp ? fs_close(&file) : 0;
    }

    int16_t advance(uint32_t cp, uint16_t size, uint8_t) override
    {
        int native = epd_glyph_advance(cp);
        if (native < 0) native = epd_glyph_advance('?');
        if (native < 0) native = px_ / 2;
        return MAX(1u, (unsigned(native) * size + px_ / 2) / px_);
    }

    int16_t lineHeight(uint16_t size) override { return size * 3 / 2; }
    int16_t ascent(uint16_t size) override { return size; }
    bool covers(uint32_t cp) override { return epd_glyph_advance(cp) >= 0; }

    int draw(const PageTextRun &run)
    {
        return epd_draw_text(&file, reinterpret_cast<const uint8_t *>(run.text),
                             run.len, run.x, run.baselineY - ascent(run.sizePx),
                             run.sizePx, px_, true);
    }
    fs_file_t file;
private:
    unsigned px_;
};

uint32_t checksum(const Progress &p)
{
    return crc32_ieee(reinterpret_cast<const uint8_t *>(&p), offsetof(Progress, crc));
}

void record_path(char (&path)[32], unsigned id, int slot)
{
#ifdef CONFIG_EPD_W52_READER
    snprintk(path, sizeof(path), EPD_READER_DIR "%08X.E%c", id, slot ? 'B' : 'A');
#else
    snprintk(path, sizeof(path), "/NOR:/EPD10/%08X.E%c", id, slot ? 'B' : 'A');
#endif
}

bool matches(const Progress &r, const epd_reader_status &source)
{
    return r.magic == record_magic && r.version == 1 && r.id == source.id &&
           r.bytes == source.pages && !memcmp(r.digest, source.digest, sizeof(r.digest)) &&
           (r.px == 24 || r.px == 32) && r.crc == checksum(r);
}

int restore(Publication &pub, Session &s)
{
    s.slot = -1;
    s.progress.magic = record_magic;
    s.progress.version = 1;
    s.progress.id = s.source.id;
    s.progress.bytes = s.source.pages;
    memcpy(s.progress.digest, s.source.digest, sizeof(s.progress.digest));
    s.progress.position = {pub.cover() ? cover_chapter : pub.spineChapter(0), 0};
    s.progress.bookmark = {no_bookmark, 0};
    s.progress.px = 32;
    for (int slot = 0; slot < 2; ++slot) {
        char path[32];
        record_path(path, s.source.id, slot);
        Progress old;
        int err = flow_read_record(path, &old, sizeof(old));
        if (err == -ENOENT || err == -EBADMSG) continue;
        if (err) return err;
        if (!matches(old, s.source) || !pub.valid(old.position) ||
            (old.bookmark.chapter != no_bookmark && !pub.valid(old.bookmark))) continue;
        if (s.slot < 0 || static_cast<int32_t>(old.sequence - s.progress.sequence) > 0) {
            s.progress = old;
            s.slot = slot;
        }
    }
    return 0;
}

int save_progress(const Progress &value)
{
    Progress next = value, check;
    int target = current.slot == 0 ? 1 : 0;
    char path[32];
    record_path(path, current.source.id, target);
    ++next.sequence;
    next.crc = checksum(next);
    int err = flow_write_record(path, &next, sizeof(next));
    if (!err) err = flow_read_record(path, &check, sizeof(check));
    if (!err && (!matches(check, current.source) || memcmp(&next, &check, sizeof(next)))) err = -EIO;
    if (!err) {
        current.progress = next;
        current.slot = target;
        current.dirty = false;
        printk("EPUB saved id=%u slot=E%c seq=%u chapter=%u anchor=%u px=%u\n",
               next.id, target ? 'B' : 'A', next.sequence, next.position.chapter,
               next.position.anchor, next.px);
    }
    return err;
}

struct PixelPlacement { int x, y; };

bool draw_row(void *cookie, uint16_t y, const uint8_t *gray, uint16_t width)
{
    const auto &where = *static_cast<const PixelPlacement *>(cookie);
    uint8_t bits[(panel_width + 7) / 8];
    if (width > panel_width) return false;
    ditherRowOrdered(gray, width, y, bits);
    int row = where.y + y;
    if (row < 0 || row >= int(panel_height)) return true;
    for (unsigned i = 0; i < width; ++i) {
        int x = where.x + int(i);
        if (x >= 0 && x < int(panel_width) && (bits[i / 8] & (0x80 >> (i % 8))))
            epd_pixel(epd_txt_frame, x, row, 1);
    }
    return true;
}

int draw_image(Publication &pub, const PageImage &image)
{
    PixelPlacement placement{image.x, image.y};
    int err = book_error("image", ImageRenderer::render(pub.file, pub.book.zip(), image,
                                                       pub.work, draw_row, &placement));
    if (!err) printk("EPUB image=%s w=%u h=%u\n", image.href, image.width, image.height);
    return err;
}

int show_cover(Publication &pub)
{
    const auto *item = pub.cover();
    if (!item) return -ENOENT;
    const auto *entry = pub.book.zip().find(item->href);
    if (!entry) return -ENOENT;
    ImageInfo info;
    int err = book_error("cover", probeImage(pub.file, *entry, pub.work, &info));
    if (err) return err;
    if (!info.width || !info.height || info.kind == ImageInfo::Kind::Unknown)
        return book_error("cover format", BookStatus::Unsupported);
    unsigned width = info.width, height = info.height;
    if (width > EPD_CONTENT_W) { height = MAX(1u, height * EPD_CONTENT_W / width); width = EPD_CONTENT_W; }
    if (height > EPD_CONTENT_H) { width = MAX(1u, width * EPD_CONTENT_H / height); height = EPD_CONTENT_H; }
    const PageImage image{item->href, int16_t((panel_width - width) / 2),
                          int16_t((panel_height - height) / 2), uint16_t(width), uint16_t(height)};
    staged.page = 0;
    staged.pages = 1;
    staged.start = 0;
    staged.link_count = 0;
    memset(epd_txt_frame, 0xff, sizeof(epd_txt_frame));
    return draw_image(pub, image);
}

class Locate final : public PageSink {
public:
    explicit Locate(uint32_t wanted, uint32_t fragment) : wanted(wanted), fragment(fragment) {}

    void onAnchor(uint32_t hash, uint32_t anchor) override
    {
        if (fragment && hash == fragment && !found) {
            wanted = anchor;
            found = true;
        }
    }

    bool onPage(const Page &page) override
    {
        if (page.charStart <= wanted) index = page.pageIndex;
        return true;
    }

    uint32_t wanted, fragment, index = 0;
    bool found = false;
};

class DrawPage final : public PageSink {
public:
    DrawPage(Publication &pub, Font &font, unsigned chapter, unsigned index)
        : pub(pub), font(font), chapter(chapter), index(index) {}

    bool onPage(const Page &page) override
    {
        if (page.pageIndex != index) return true;
        seen = true;
        staged.start = page.charStart;
        staged.link_count = 0;
        memset(epd_txt_frame, 0xff, sizeof(epd_txt_frame));
        for (unsigned i = 0; !error && i < page.runCount; ++i) error = font.draw(page.runs[i]);
        if (!error && page.imageCount > image_limit) error = -E2BIG;
        for (unsigned i = 0; !error && i < page.imageCount; ++i) {
            const auto *entry = pub.book.zip().find(page.images[i].href);
            if (!entry) { error = -ENOENT; break; }
            images[image_count] = page.images[i];
            images[image_count++].href = entry->name;
        }
        for (unsigned i = 0; i < page.linkCount && staged.link_count < link_limit; ++i) {
            const PageLink &item = page.links[i];
            unsigned target = *item.target ? pub.chapter(item.target) : chapter;
            if (target == no_bookmark) continue;
            uint32_t frag = *item.fragment ? ZipCatalog::hashPath(item.fragment) : 0;
            bool repeat = false;
            for (unsigned j = 0; j < staged.link_count; ++j)
                repeat |= staged.links[j].chapter == target && staged.links[j].fragment == frag;
            if (!repeat) staged.links[staged.link_count++] = {target, frag};
        }
        return true;
    }
    Publication &pub;
    Font &font;
    const unsigned chapter, index;
    PageImage images[image_limit];
    unsigned image_count = 0;
    int error = 0;
    bool seen = false;
};

int render(Publication &pub, Position &position, uint32_t page, uint32_t fragment, bool locate)
{
    if (position.chapter == cover_chapter) return show_cover(pub);
    const auto *chapter = pub.book.manifestItem(position.chapter);
    if (!Publication::isChapter(chapter)) return -EINVAL;
    const auto *entry = pub.book.zip().find(chapter->href);
    if (!entry) return -ENOENT;

    Font font(staged.progress.px);
    int err = font.open();
    if (err) { font.close(); return err; }
    LayoutParams params;
    params.pageWidth = panel_width;
    params.pageHeight = panel_height;
    params.marginLeft = params.marginRight = EPD_MARGIN_X;
    params.marginTop = params.marginBottom = EPD_MARGIN_Y;
    params.baseSizePx = staged.progress.px;
    params.language = pub.book.metadata().language;
    params.font = &font;
    uint32_t count = 0, characters = 0;
    if (locate || page == last_page) {
        Locate find(position.anchor, fragment);
        err = book_error("locate", ChapterLayout::layout(pub.file, pub.book.zip(), *entry,
                         chapter->href, params, pub.work, find, &count, &characters));
        if (!err && (!count || (fragment && !find.found) || (locate && find.wanted > characters)))
            err = -ENOENT;
        if (!err) {
            page = page == last_page ? count - 1 : find.index;
            position.anchor = find.wanted;
        }
    }
    if (!err) {
        DrawPage draw(pub, font, position.chapter, page);
        err = book_error("XHTML layout", ChapterLayout::layout(pub.file, pub.book.zip(), *entry,
                         chapter->href, params, pub.work, draw, &count));
        if (!err) err = draw.error;
        if (!err && !draw.seen) err = -ERANGE;
        for (unsigned i = 0; !err && i < draw.image_count; ++i) err = draw_image(pub, draw.images[i]);
        if (!err) {
            staged.page = page;
            staged.pages = count;
            if (!locate) position.anchor = staged.start;
            printk("EPUB XHTML=%s page=%u/%u text_anchor=%u links=%u images=%u\n",
                   chapter->href, page + 1, count, position.anchor, staged.link_count, draw.image_count);
        }
    }
    int close_err = font.close();
    return err ? err : close_err;
}

int navigation(Publication &pub, enum epd_request op, unsigned value, Position &pos,
               uint32_t &page, uint32_t &fragment, bool &locate)
{
    unsigned spine = pub.spineIndex(pos.chapter);
    switch (op) {
    case EPD_FLOW_OPEN: return 0;
    case EPD_FLOW_RESUME: locate = true; return 0;
    case EPD_FLOW_SIZE:
        if (value != 24 && value != 32) return -EINVAL;
        staged.progress.px = value;
        locate = true;
        return 0;
    case EPD_FLOW_NEXT:
        if (pos.chapter == cover_chapter) pos = {pub.spineChapter(0), 0};
        else if (staged.page + 1 < staged.pages) page = staged.page + 1;
        else if (spine < pub.book.spineCount() - 1) pos = {pub.spineChapter(spine + 1), 0};
        else return -ERANGE;
        return 0;
    case EPD_FLOW_PREV:
        if (staged.page) page = staged.page - 1;
        else if (spine && spine < pub.book.spineCount()) {
            pos = {pub.spineChapter(spine - 1), 0};
            page = last_page;
        } else if (!spine && pub.cover()) pos = {cover_chapter, 0};
        else return -ERANGE;
        return 0;
    case EPD_FLOW_CHAPTER: {
        const auto *item = pub.book.tocEntry(value ? value - 1 : no_bookmark);
        if (!item) return -ERANGE;
        pos = {pub.chapter(item->href), 0};
        fragment = item->fragment && *item->fragment ? ZipCatalog::hashPath(item->fragment) : 0;
        locate = fragment != 0;
        return 0;
    }
    case EPD_FLOW_BACK:
        if (staged.progress.bookmark.chapter == no_bookmark) return -ENOENT;
        pos = staged.progress.bookmark;
        locate = true;
        return 0;
    case EPD_FLOW_LINK: {
        if (value < 1 || value > staged.link_count) return -ERANGE;
        if (staged.return_count == return_limit) return -ENOSPC;
        const Link link = staged.links[value - 1];
        staged.returns[staged.return_count++] = pos;
        pos = {link.chapter, 0};
        fragment = link.fragment;
        locate = fragment != 0;
        return 0;
    }
    case EPD_FLOW_RETURN:
        if (!staged.return_count) return -ENOENT;
        pos = staged.returns[--staged.return_count];
        locate = true;
        return 0;
    case EPD_FLOW_COVER: pos = {cover_chapter, 0}; return 0;
    default: return -ENOTSUP;
    }
}
} // namespace

bool epub_active(void) { return active; }
bool epub_dirty(void) { return active && current.dirty; }
unsigned epub_size(void) { return current.progress.px; }
void epub_close(void) { active = ready = false; }
void epub_abort(void) { ready = false; }
int epub_save(void) { return epub_dirty() ? save_progress(current.progress) : 0; }

int epub_prepare(enum epd_request op, unsigned value, const epd_reader_status *selection)
{
    ready = false;
    if (!selection && !active) return -EBADF;
    if (selection) {
        staged = Session{};
        staged.source = *selection;
    } else {
        staged = current;
    }
    uint32_t start_ms = k_uptime_get_32();
    Publication pub(staged.source);
#ifdef CONFIG_EPD_SPI3
    EpdTimedScope publication_timing(EPD_TIME_PARSE);
#endif
    int err = pub.open(selection != nullptr);
    if (!err && selection) err = restore(pub, staged);
    Position pos = staged.progress.position;
    if (!err && op == EPD_FLOW_OPEN) pos = {pub.cover() ? cover_chapter : pub.spineChapter(0), 0};
    uint32_t page = 0, fragment = 0;
    bool locate = false;
    if (!err) err = navigation(pub, op, value, pos, page, fragment, locate);
    if (!err) {
#ifdef CONFIG_EPD_SPI3
        EpdTimedScope page_timing(EPD_TIME_LAYOUT);
#endif
        err = render(pub, pos, page, fragment, locate);
    }
    int closed = pub.file.close();
    if (!err) err = closed;
    printk("EPUB prepare id=%u err=%d book_B=%u/%u work_B=%u/%u layout_ms=%u\n",
           staged.source.id, err, unsigned(pub.data.highWater()), unsigned(pub.data.capacity()),
           unsigned(pub.work.highWater()), unsigned(pub.work.capacity()), k_uptime_get_32() - start_ms);
    if (!err) {
        staged.progress.position = pos;
        ready = true;
    }
    return err;
}

bool epub_commit(void)
{
    if (!ready) return false;
    current = staged;
    ready = false;
    active = current.dirty = true;
    printk("EPUB committed id=%u chapter=%u anchor=%u page=%u/%u px=%u\n",
           current.source.id, current.progress.position.chapter, current.progress.position.anchor,
           current.page + 1, current.pages, current.progress.px);
    return true;
}

int epub_title(bool links, unsigned index, unsigned *count, char *title, size_t capacity)
{
    if (!active) return -EBADF;
    if (links) {
        *count = current.link_count;
        if (index >= *count) return *count ? -ERANGE : 0;
        snprintk(title, capacity, "链接 %u", index + 1);
        return 0;
    }
    Publication pub(current.source);
    int err = pub.open(false);
    if (err) return err;
    *count = pub.book.tocCount();
    if (!*count) return 0;
    const auto *item = pub.book.tocEntry(index);
    if (!item) return -ERANGE;
    size_t length = MIN(strlen(item->title), capacity - 1);
    while (length && (static_cast<uint8_t>(item->title[length]) & 0xc0) == 0x80) --length;
    memcpy(title, item->title, length);
    title[length] = '\0';
    return pub.file.close();
}

int epub_control(enum epd_request op)
{
    if (!active) return -EBADF;
    if (op == EPD_FLOW_MARK) {
        Progress next = current.progress;
        next.bookmark = next.position;
        return save_progress(next);
    }
    if (op == EPD_FLOW_LINKS) {
        for (unsigned i = 0; i < current.link_count; ++i)
            printk("EPUB link=%u chapter=%u fragment=%08x\n", i+1, current.links[i].chapter,
                   current.links[i].fragment);
        printk("EPUB links count=%u\n", current.link_count);
        return 0;
    }
    Publication pub(current.source);
    int err = pub.open(false);
    if (err) return err;
    for (unsigned i = 0; i < pub.book.tocCount(); ++i) {
        const auto *item = pub.book.tocEntry(i);
        printk("EPUB toc=%u %s %s#%s\n", i+1, item->title, item->href,
               item->fragment ? item->fragment : "");
    }
    printk("EPUB toc count=%u\n", unsigned(pub.book.tocCount()));
    return pub.file.close();
}
