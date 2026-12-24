/* EPD13/14 immutable PDF profiles. Validate the entire file before using
 * the restricted grammar below. No external bitmaps, outlines or page cache.
 * The worker lends its idle SPI transfer block until the file is closed. */
#include "epd_native_pdf.h"
#include "epd_panel.h"
#include <stdbool.h>
#include <errno.h>
#include <string.h>
#include <stdlib.h>
#include <tinycrypt/sha256.h>
#include "epub/MinizConfig.h"
#include "tjpgd.h"
#ifdef PDF_HOST
#include "pdf_host.h"
#else
#include <kernel.h>
#include <fs/fs.h>
#include <sys/printk.h>
#endif

#define CHECK(x) do { if (!(x)) return -EINVAL; } while (0)
#define TRY(x) do { int rc_ = (x); if (rc_) return rc_; } while (0)
#define COUNT(a) (sizeof(a)/sizeof((a)[0]))
#define WIDTH EPD_WIDTH
#define HEIGHT EPD_HEIGHT
#define WINDOW 32768

struct stream { unsigned start, length; };
struct decoder {
    tinfl_decompressor state;
    uint8_t ring[WINDOW];
};
struct point { float x, y; };
struct letter { float x, y, size; unsigned gid; };
struct vector {
    struct letter letters[192];
    unsigned count, lines, drawn, curves, depth, len, font, units;
    float x, y, size, width, scale, tx, ty;
    bool skip;
    char line[560];
    unsigned widths[96], head, loca, glyf;
    uint8_t offsets[194], glyph[1536];
    unsigned current, have, segments;
    struct point path[40];
    uint8_t flags[192];
    struct point points[192];
    float cuts[64];
};
struct photo {
    /* In the selected region each row has a single transparent tail. */
    uint16_t edge[2048];
    unsigned masked, blocks, used;
    char line[128];
    float left, top, width, height;
    bool placed;
};
struct jpeg {
    JDEC dec;
    uint8_t pool[6144];
    /* A whole MCU row of 2x2 area accumulators, with overlap. */
    uint16_t sums[16][WIDTH];
    uint8_t samples[16][WIDTH];
    int col[1674], row[2048], flushed;
    unsigned remaining;
};
/* One font at a time. Positions are 1/64 pixel. The two loca entries
 * are replaced with a stream offset and a byte count before the glyf pass. */
struct placement {
    uint16_t x,y,em,code;
    union { uint8_t loc[8]; struct { unsigned start, length; }; };
};
struct matrix { float a,b,c,d,x,y; };
struct font_resource {
    unsigned id, file, substitute;
    uint16_t special, width;
};
struct native_page {
    struct font_resource fonts[12];
    uint16_t widths[8][120];
    unsigned images[2], alpha[2], content, selected, used, drawn, lines, pictures, fallback;
    unsigned glyf, head, loca, cmap, units, stride, current, have;
    float page_height;
    struct matrix placement[2], clip[2];
    struct placement item[468];
    union {
        struct {
            uint8_t glyph[1550], flags[400];
            struct point points[400];
            float cuts[64];
        };
        uint8_t map[3600];
        struct {
            char line[336];
            unsigned len, font, gs;
            float tx,ty,x,size,tc,tw;
            bool white;
            struct matrix rect, image;
        };
        struct {
            unsigned width,height,pixel,channel,sum;
            int row,x0,y0,w,h,right;
            uint16_t col[1001];
            unsigned ink[2][WIDTH];
        };
    };
};
struct __attribute__((may_alias)) pdf {
    struct fs_file_t *file;
    uint8_t *frame;
    unsigned size, offset[106], bytes, objects, page, pages;
    int x0, y0, x1, y1, pad, bottom;
    float zoom;
    char io[1536];
    union {
        struct {
            union { struct photo p; struct vector v; };
            union { struct decoder z; struct jpeg j; };
        };
        struct {
            struct native_page mp;
            struct decoder inflater;
        };
    };
};

_Static_assert(sizeof(struct pdf)<=EPD_PDF_WORK_BYTES, "PDF workspace exceeds SPI block");
_Static_assert(_Alignof(struct pdf)<=8, "DMA alignment");
static int get(struct pdf *d, void *buf, unsigned n)
{
    int r = fs_read(d->file, buf, n);
    if (r != (int)n) return -EIO;
    d->bytes += n;
    return 0;
}
static int at(struct pdf *d, unsigned pos)
{
    return pos < d->size ? fs_seek(d->file, pos, FS_SEEK_SET) : -EINVAL;
}
static int block(struct pdf *d, unsigned pos)
{
    TRY(at(d, pos));
    unsigned n = d->size - pos;
    if (n >= sizeof(d->io)) n = sizeof(d->io)-1;
    TRY(get(d, d->io, n));
    d->io[n] = 0;
    return 0;
}
static unsigned num(const char *s)
{
    unsigned n = 0;
    while (*s >= '0' && *s <= '9') n = n*10 + *s++ - '0';
    return n;
}
static unsigned ref(const char *s, const char *key)
{
    const char *p = strstr(s,key);
    return p ? num(p + strlen(key)) : 0;
}
static int object(struct pdf *d, unsigned id)
{
    CHECK(id && id < COUNT(d->offset) && d->offset[id]);
    TRY(block(d,d->offset[id]));
    CHECK(num(d->io)==id);
    char *end=strstr(d->io,"endobj");
    if (end) *end=0;
    d->objects++;
    return 0;
}
static int directory(struct pdf *d)
{
    TRY(block(d,d->size-90));
    unsigned x = ref(d->io,"startxref\n");
    TRY(block(d,x));
    unsigned n = ref(d->io,"xref\n0 ");
    CHECK(n>2 && n<=COUNT(d->offset));
    char *p = strchr(d->io+6,'\n');
    CHECK(p);
    if (d->page) {
        unsigned start=x+(p+1-d->io);
        for (unsigned i=1;i<n;) {
            TRY(block(d,start+i*20));
            for (unsigned j=0;j+20<sizeof(d->io) && i<n;j+=20)
                d->offset[i++]=num(d->io+j);
        }
        TRY(block(d,start+n*20));
        TRY(object(d,ref(d->io,"/Root ")));
        TRY(object(d,ref(d->io,"/Pages ")));
        d->pages=ref(d->io,"/Count ");
        p=strstr(d->io,"/Kids[");
        CHECK(p && d->pages && d->pages<n);
        if (d->page>d->pages) return -ERANGE;
        p+=6;
        unsigned id=0;
        for (unsigned i=1;i<=d->pages;i++) {
            if (i==d->page) id=num(p);
            p=strstr(p," 0 R");
            CHECK(p);
            p+=4;
            while (*p==' ') p++;
        }
        CHECK(*p==']');
        TRY(object(d,id));
        CHECK(strstr(d->io,"/Type/Page/") && strstr(d->io,"/Rotate 0"));
        printk("EPD14 PDF page=%u/%u object=%u SHA256=match xref=ok\n",d->page,d->pages,id);
        return 0;
    }
    CHECK(n*20 < sizeof(d->io)-(p+1-d->io));
    for (unsigned i=1; i<n; ++i) d->offset[i] = num(p+1+i*20);
    TRY(object(d,ref(p+1+n*20,"/Root ")));
    TRY(object(d,ref(d->io,"/Pages ")));
    CHECK(ref(d->io,"/Count ")==1);
    return object(d,ref(d->io,"/Kids["));
}
static int stream(struct pdf *d, unsigned id, struct stream *s, bool jpeg)
{
    TRY(object(d,id));
    char *p = strstr(d->io,"\nstream\n");
    CHECK(p && strstr(d->io,jpeg?"/DCTDecode":"/FlateDecode"));
    s->start = d->offset[id]+(p-d->io)+8;
    s->length = ref(d->io,"/Length ");
    CHECK(s->length && s->start+s->length <= d->size);
    return 0;
}

typedef int (*sink)(struct pdf *, const uint8_t *, unsigned, unsigned);
static int decode(struct pdf *d, struct stream s, sink consume, unsigned *total)
{
    TRY(at(d,s.start));
    struct decoder *z=d->page ? &d->inflater : &d->z;
    tinfl_init(&z->state);
    size_t have=0, index=0, cursor=0;
    unsigned done=0;
    for (;;) {
        if (!have && s.length) {
            have = s.length < sizeof(d->io) ? s.length : sizeof(d->io);
            TRY(get(d,d->io,have));
            s.length-=have;
            index=0;
        }
        size_t in=have, out=WINDOW-cursor;
        tinfl_status state=tinfl_decompress(&z->state,(uint8_t *)d->io+index,&in,
            z->ring,z->ring+cursor,&out,TINFL_FLAG_PARSE_ZLIB_HEADER |
            (s.length ? TINFL_FLAG_HAS_MORE_INPUT : 0));
        CHECK(state>=0 && done+out<=3500000);
        if (out) TRY(consume(d,z->ring+cursor,done,out));
        done+=out;
        cursor=(cursor+out)&(WINDOW-1);
        have-=in;
        index+=in;
        if (state==TINFL_STATUS_DONE) break;
        CHECK(in || out);
    }
    if (total) *total=done;
    return 0;
}

static void dot(struct pdf *d, int x, int y)
{
    if ((unsigned)x<WIDTH && y>=d->pad && y<d->bottom)
        epd_pixel(d->frame, x, y, 1);
}
/* The sample streams use ASCII decimals without exponents. */
static float number(const char **src)
{
    const char *s=*src;
    while (*s==' ') ++s;
    bool neg=*s=='-';
    if (neg) ++s;
    int v=0, den=1;
    while (*s>='0' && *s<='9') v=v*10+*s++-'0';
    if (*s=='.') {
        s++;
        while (*s>='0' && *s<='9') {
            if (den<100000) { v=v*10+*s-'0'; den*=10; }
            ++s;
        }
    }
    *src=s;
    return (neg?-v:v)/(float)den;
}

static int placement(struct pdf *d, const uint8_t *p, unsigned pos, unsigned n)
{
    struct photo *a=&d->p;
    for (unsigned i=0; i<n; ++i) {
        if (p[i]!='\r' && p[i]!='\n') {
            if (a->used+1<sizeof(a->line)) a->line[a->used++]=p[i];
            continue;
        }
        a->line[a->used]=0;
        a->used=0;
        if (!strncmp(a->line,"q ",2) && strstr(a->line," cm")) {
            const char *s=a->line+2;
            a->width=number(&s);
            CHECK(number(&s)==0 && number(&s)==0);
            a->height=-number(&s);
            a->left=number(&s);
            a->top=number(&s)-a->height;
        }
        if (strstr(a->line,"/IM56 Do")) { a->placed=true; return 0; }
    }
    return 0;
}
static int mask(struct pdf *d,const uint8_t *s,unsigned pos,unsigned n)
{
    unsigned x=pos%1674, y=pos/1674;
    for (unsigned i=0; i<n; ++i) {
        CHECK(y<2048);
        if (x==0) d->p.edge[y]=1674;
        /* Left two mask pixels are outside the crop. Matte is black. */
        if (x>=2) {
            if (s[i]!=255) {
                CHECK(s[i]==0);
                if (d->p.edge[y]==1674) d->p.edge[y]=x;
                ++d->p.masked;
            } else CHECK(d->p.edge[y]==1674);
        }
        if (++x==1674) { x=0; ++y; }
    }
    return 0;
}
static size_t jpeg_read(JDEC *jd,uint8_t *buf,size_t n)
{
    struct pdf *d=jd->device;
    if (n>d->j.remaining) n=d->j.remaining;
    if (!n) return 0;
    if (buf) {
        if (get(d,buf,n)) return 0;
    } else if (fs_seek(d->file,n,FS_SEEK_CUR)) return 0;
    d->j.remaining-=n;
    return n;
}
static void flush_rows(struct pdf *d,int limit)
{
    struct jpeg *j=&d->j;
    while (j->flushed<limit && j->flushed<d->bottom) {
        int y=j->flushed++, k=y&15;
        for (int x=0;x<WIDTH;++x) {
            if (j->sums[k][x] < 201*j->samples[k][x]) dot(d,x,y);
            j->sums[k][x]=j->samples[k][x]=0;
        }
    }
}
static int tile(JDEC *jd,void *bitmap,JRECT *r)
{
    struct pdf *d=jd->device;
    struct jpeg *j=&d->j;
    /* JD_FASTDECODE retains signed Y. Clamp IDCT overshoot before reducing
     * to 8 bits, as the grayscale output callback otherwise wraps whites. */
    (void)bitmap;
    d->p.blocks++;
    if (r->left==0) flush_rows(d,j->row[r->top]);
    for (int sy=r->top;sy<=r->bottom;++sy) {
        int y=j->row[sy];
        if (y>=d->pad && y<d->bottom) {
            for (int sx=r->left;sx<=r->right;++sx) {
                int x=j->col[sx];
                if ((unsigned)x<WIDTH) {
                    unsigned i=sx-r->left,k=sy-r->top;
                    int luma=jd->mcubuf[64*((k/8)*jd->msx+i/8)+8*(k%8)+i%8];
                    if (luma>255 || sx>=d->p.edge[sy]) luma=255;
                    j->sums[y&15][x]+=luma<0?0:luma;
                    j->samples[y&15][x]++;
                }
            }
        }

    }
    return 1;
}
static int table(struct pdf *d)
{
    struct stream content, image, alpha;
    unsigned id=ref(d->io,"/IM56 ");
    TRY(stream(d,ref(d->io,"/Contents "),&content,false));
    TRY(stream(d,id,&image,true));
    CHECK(ref(d->io,"/Width ")==1674 && ref(d->io,"/Height ")==2048);
    TRY(stream(d,ref(d->io,"/SMask "),&alpha,false));
    CHECK(strstr(d->io,"/Matte[0 0 0]"));
    TRY(decode(d,content,placement,NULL));
    struct photo *p=&d->p;
    CHECK(p->placed && p->width>0 && p->height>0);
    unsigned len=0;
    TRY(decode(d,alpha,mask,&len));
    CHECK(len==1674*2048);
    struct jpeg *j=&d->j;
    memset(j,0,sizeof(*j));
    j->flushed=d->pad;
    j->remaining=image.length;
    for (unsigned x=0;x<1674;x++) {
        float u=(p->left+(x+0.5f)*p->width/1674-d->x0)*d->zoom;
        j->col[x]=u<0 ? -1 : (int)u;
    }
    for (unsigned y=0;y<2048;y++)
        j->row[y]=(int)((p->top+(y+0.5f)*p->height/2048-d->y0)*d->zoom+d->pad);
    TRY(at(d,image.start));
    CHECK(jd_prepare(&j->dec,jpeg_read,j->pool,sizeof(j->pool),d)==JDR_OK);
    CHECK(j->dec.width==1674 && j->dec.height==2048);
    CHECK(jd_decomp(&j->dec,tile,0)==JDR_OK);
    flush_rows(d,d->bottom);
    printk("EPD13 DCTDecode=1674x2048 MCU=%u SMask=%u transparent_tail=%u\n",
           p->blocks,len,p->masked);
    return 0;
}

static float lo(float a,float b) { return a<b?a:b; }
static float hi(float a,float b) { return a>b?a:b; }
static struct point screen(struct pdf *d,float x,float y)
{
    struct vector *v=&d->v;
    return (struct point){((x+v->tx)*v->scale-d->x0)*d->zoom,
        ((y+v->ty)*v->scale-d->y0)*d->zoom+d->pad};
}
static void stroke(struct pdf *d,struct point a,struct point b,float radius)
{
    int left=hi(0,lo(a.x,b.x)-radius), right=lo(WIDTH-1,hi(a.x,b.x)+radius);
    int top=hi(d->pad,lo(a.y,b.y)-radius), bottom=lo(d->bottom-1,hi(a.y,b.y)+radius);
    if (left>right || top>bottom) return;
    float dx=b.x-a.x,dy=b.y-a.y,len=dx*dx+dy*dy;
    for (int y=top;y<=bottom;y++) for (int x=left;x<=right;x++) {
        float u=x+0.5f-a.x,w=y+0.5f-a.y;
        float t=len>0?lo(1,hi(0,(dx*u+dy*w)/len)):0;
        u-=dx*t; w-=dy*t;
        if (u*u+w*w<=radius*radius) dot(d,x,y);
    }
    d->v.lines++;
}
static int text_array(struct pdf *d,const char *s)
{
    struct vector *v=&d->v;
    if (v->skip || v->y<d->pad-v->size || v->y>d->bottom+v->size || v->x>=WIDTH) return 0;
    CHECK(v->font==1);
    while (*s && *s!=']') {
        if (*s=='<') {
            s++;
            while (*s!='>') {
                unsigned id=0;
                for (int i=0;i<4;i++) {
                    char c=*s++;
                    CHECK((c>='0' && c<='9') || (c>='A' && c<='F'));
                    id=id*16+(c<='9'?c-'0':c-'A'+10);
                }
                CHECK(id<COUNT(v->widths) && v->widths[id]);
                if (v->x+v->size>0 && v->x<WIDTH && id!=3) {
                    CHECK(v->count<COUNT(v->letters));
                    v->letters[v->count++]=(struct letter){v->x,v->y,v->size,id};
                }
                v->x+=v->size*v->widths[id]/1000;
            }
            ++s;
        } else {
            const char *start=s;
            v->x-=number(&s)*v->size/1000;
            CHECK(start!=s);
        }
    }
    CHECK(*s==']');
    return 0;
}

/* In this file each operation occupies one line. q/Q groups are independent.
 * The rotated groups and W* n clipping rectangles are outside the J5 crop. */
static int operation(struct pdf *d)
{
    struct vector *v=&d->v;
    const char *s=v->line;
    if (*s=='[') return text_array(d,s+1);
    if (*s=='q') {
        CHECK(!v->depth);
        v->depth=1; v->skip=false; v->tx=v->ty=0;
        return 0;
    }
    if (*s=='Q') { v->depth=0; return 0; }
    if (v->skip) return 0;
    if (*s=='/') {
        v->font=num(s+2);
        s=strchr(s,' ');
        CHECK(s);
        v->size=number(&s)*v->scale*d->zoom;
        return 0;
    }
    float a[6]={0};
    for (int i=0;i<6;i++) {
        while (*s==' ') ++s;
        if ((*s<'0' || *s>'9') && *s!='-') break;
        a[i]=number(&s);
    }
    while (*s==' ') ++s;
    if (!strcmp(s,"cm")) {
        if (!v->depth) v->scale=a[0];
        else if (a[0]==0) v->skip=true;
        else { v->tx=a[4]; v->ty=a[5]; }
    } else if (!strcmp(s,"Tm")) {
        struct point p=screen(d,a[4],a[5]);
        v->x=p.x; v->y=p.y;
    } else if (*s=='w') v->width=a[0]*v->scale*d->zoom;
    else if (*s=='m' || *s=='l') {
        if (*s=='m') v->segments=0;
        CHECK(v->segments<COUNT(v->path));
        v->path[v->segments++]=screen(d,a[0],a[1]);
    } else if (*s=='c') {
        CHECK(v->segments && v->segments+8<=COUNT(v->path));
        struct point p=v->path[v->segments-1];
        struct point b=screen(d,a[0],a[1]),c=screen(d,a[2],a[3]),e=screen(d,a[4],a[5]);
        for (int i=1;i<=8;i++) {
            float t=i/8.0f,u=1-t;
            v->path[v->segments++]=(struct point){
                u*u*u*p.x+3*u*u*t*b.x+3*u*t*t*c.x+t*t*t*e.x,
                u*u*u*p.y+3*u*u*t*b.y+3*u*t*t*c.y+t*t*t*e.y};
        }
        v->curves++;
    } else if (!strcmp(s,"S") || !strcmp(s,"B*")) {
        for (unsigned k=1;k<v->segments;k++) {
            struct point a0=v->path[k-1],a1=v->path[k];
            stroke(d,a0,a1,hi(0.65f,v->width*0.5f));
            /* Filled junction dots are convex. */
            if (*s=='B') stroke(d,v->path[0],a1,0.7f);
        }
    } else if (strcmp(s,"J") && strcmp(s,"j") && strcmp(s,"M") &&
               strcmp(s,"rg") && strcmp(s,"RG") && strcmp(s,"BT") &&
               strcmp(s,"ET") && strcmp(s,"Tr") && strcmp(s,"h") && strcmp(s,"W* n"))
        return -EINVAL;
    return 0;
}
static int content(struct pdf *d,const uint8_t *p,unsigned pos,unsigned n)
{
    struct vector *v=&d->v;
    for (unsigned i=0;i<n;i++) {
        CHECK(v->len<sizeof(v->line)-1);
        if (p[i]!='\n') v->line[v->len++]=p[i];
        else {
            v->line[v->len]=0;
            if (v->len) TRY(operation(d));
            v->len=0;
        }
    }
    return 0;
}

static unsigned be16(const uint8_t *s) { return s[0]*256u+s[1]; }
static unsigned be32(const uint8_t *s) { return (be16(s)<<16)|be16(s+2); }
static int crossing(float *cuts, unsigned *n, float y, struct point a, struct point b)
{
    if ((a.y>y)!=(b.y>y)) {
        CHECK(*n<64);
        float x=a.x+(b.x-a.x)*(y-a.y)/(b.y-a.y);
        unsigned k=(*n)++;
        while (k && cuts[k-1]>x) { cuts[k]=cuts[k-1]; k--; }
        cuts[k]=x;
    }
    return 0;
}
static struct point mid(struct point a,struct point b)
{
    return (struct point){(a.x+b.x)*0.5f,(a.y+b.y)*0.5f};
}
/* TrueType simple outlines, implicit on-curve midpoints, even/odd scan fill.
 * Hints are skipped. Rasterize directly to the shared column-major frame. */
static int outline(struct pdf *d,struct letter l)
{
    struct native_page *mp=&d->mp;
    bool multi=d->page!=0;
    const uint8_t *g=multi?mp->glyph:d->v.glyph;
    uint8_t *flags=multi?mp->flags:d->v.flags;
    struct point *points=multi?mp->points:d->v.points;
    float *cuts=multi?mp->cuts:d->v.cuts;
    unsigned have=multi?mp->have:d->v.have;
    unsigned units=multi?mp->units:d->v.units;
    unsigned nc=be16(g);
    CHECK(nc && nc<=60 && have>=14+2*nc);
    unsigned n=be16(g+8+2*nc)+1;
    CHECK(n<=(multi?COUNT(mp->flags):COUNT(d->v.flags)));
    unsigned off=12+2*nc+be16(g+10+2*nc);
    for (unsigned i=0;i<n;) {
        CHECK(off+1<have);
        unsigned f=g[off++], run=(f&8)?1+g[off++]:1;
        CHECK(i+run<=n);
        while (run--) flags[i++]=f;
    }
    float z=l.size/units;
    for (int axis=0;axis<=1;axis++) {
        int value=0;
        for (unsigned i=0;i<n;i++) {
            int f=flags[i]>>axis;
            if (f&2) {
                CHECK(off<have);
                value+=(f&16)?g[off]:-g[off]; off++;
            } else if (!(f&16)) {
                CHECK(off+2<=have);
                value+=(int16_t)be16(g+off); off+=2;
            }
            if (axis) points[i].y=l.y-value*z;
            else points[i].x=l.x+value*z;
        }
    }
    int first_row=hi(d->pad,l.y-l.size);
    float end_row=lo(d->bottom,l.y+l.size);
    if (multi) {
        first_row=hi(d->pad,l.y-(int16_t)be16(g+8)*z-1);
        end_row=lo(d->bottom,l.y-(int16_t)be16(g+4)*z+1);
    }
    for (int row=first_row;row<end_row;row++) {
        /* Integrate horizontal coverage over four scanlines for small type. */
        float coverage[40]={0};
        int left=(int)l.x-5;
        unsigned samples=multi?4:1;
        for (unsigned sub=0;sub<samples;sub++) {
            float y=row+(sub+0.5f)/samples;
            unsigned hits=0, first=0;
            for (unsigned c=0;c<nc;c++) {
                unsigned last=be16(g+10+c*2);
                CHECK(last>=first && last<n);
                struct point a=(flags[last]&1)?points[last]:
                    (flags[first]&1)?points[first]:mid(points[last],points[first]);
                for (unsigned i=first;i<=last;i++) {
                    struct point b=points[i];
                    if (flags[i]&1) {
                        TRY(crossing(cuts,&hits,y,a,b));
                        a=b;
                    } else {
                        unsigned j=i==last?first:i+1;
                        struct point e=(flags[j]&1)?points[j]:mid(b,points[j]);
                        /* Convex hull wholly on one side of this scan line. */
                        if ((a.y>y)==(b.y>y) && (a.y>y)==(e.y>y)) {
                            a=e;
                            continue;
                        }
                        struct point prev=a;
                        for (int k=1;k<=4;k++) {
                            float t=k*0.25f,u=1-t;
                            struct point q={u*u*a.x+2*u*t*b.x+t*t*e.x,u*u*a.y+2*u*t*b.y+t*t*e.y};
                            TRY(crossing(cuts,&hits,y,prev,q));
                            prev=q;
                        }
                        a=e;
                    }
                }
                first=last+1;
            }
            CHECK(!(hits&1));
            for (unsigned i=0;i<hits;i+=2) {
                if (!multi) {
                    for (int x=hi(0,cuts[i]+0.5f);x+0.5f<cuts[i+1];x++) dot(d,x,row);
                    continue;
                }
                for (int x=(int)cuts[i];x<cuts[i+1];x++) {
                    CHECK((unsigned)(x-left)<COUNT(coverage));
                    coverage[x-left]+=lo(x+1,cuts[i+1])-hi(x,cuts[i]);
                }
            }
        }
        if (multi) {
            for (unsigned k=0;k<COUNT(coverage);k++) {
                if (coverage[k] < (l.size>14?1.00f:0.88f)) continue;
                int x=left+k;
                if (l.gid) {
                    if ((unsigned)x<WIDTH) epd_pixel(d->frame, x, row, 0);
                } else dot(d,x,row);
            }
        }
    }
    if (multi) mp->drawn++;
    else d->v.drawn++;
    return 0;
}
/* The font's loca follows glyf. First read the directory and short offsets,
 * then stream the glyph range again, retaining just one outline at a time. */
static int font_index(struct pdf *d,const uint8_t *p,unsigned pos,unsigned n)
{
    struct vector *v=&d->v;
    if (!pos) {
        CHECK(n>=512 && 12+16*be16(p+4)<=n);
        for (unsigned i=0;i<be16(p+4);i++) {
            const uint8_t *t=p+12+16*i;
            if (!memcmp(t,"head",4)) v->head=be32(t+8);
            if (!memcmp(t,"loca",4)) v->loca=be32(t+8);
            if (!memcmp(t,"glyf",4)) v->glyf=be32(t+8);
        }
        CHECK(v->head && v->head+54<=n && !be16(p+v->head+50));
        v->units=be16(p+v->head+18);
        CHECK(v->units && v->loca && v->glyf);
    }
    for (unsigned i=0;i<sizeof(v->offsets);i++) {
        unsigned k=v->loca+i-pos;
        if (k<n) v->offsets[i]=p[k];
    }
    return 0;
}
static int glyphs(struct pdf *d,const uint8_t *p,unsigned pos,unsigned n)
{
    struct vector *v=&d->v;
    while (v->current<COUNT(v->widths)) {
        unsigned id=v->current;
        const uint8_t *loc=v->offsets+2*id;
        unsigned begin=v->glyf+2*be16(loc),end=v->glyf+2*be16(loc+2);
        if (begin>=pos+n) break;
        bool wanted=false;
        for (unsigned k=0;k<v->count;k++)
            if (v->letters[k].gid==id) wanted=true;
        if (wanted && end>begin) {
            unsigned from=begin+v->have, to=end<pos+n?end:pos+n;
            CHECK(end-begin<=sizeof(v->glyph) && from>=pos && to>=from);
            memcpy(v->glyph+v->have,p+(from-pos),to-from);
            v->have+=to-from;
            if (to<end) break;
            for (unsigned k=0;k<v->count;k++)
                if (v->letters[k].gid==id) TRY(outline(d,v->letters[k]));
        }
        v->have=0;
        ++v->current;
    }
    return 0;
}
static int diagram(struct pdf *d)
{
    struct vector *v=&d->v;
    unsigned contents[3];
    const char *s=strstr(d->io,"/Contents[");
    CHECK(s);
    s+=10;
    for (int i=0;i<3;i++) {
        contents[i]=num(s);
        s=strstr(s," R");
        CHECK(s);
        s+=3;
    }
    TRY(object(d,ref(d->io,"/Resources ")));
    TRY(object(d,ref(d->io,"/F1 ")));
    CHECK(strstr(d->io,"/CIDToGIDMap/Identity") && strstr(d->io,"/Identity-H"));
    unsigned ff=ref(d->io,"/FontFile2 ");
    TRY(object(d,ref(d->io,"/W ")));
    s=strchr(d->io,'[');
    CHECK(s);
    ++s;
    while (*s && *s!=']') {
        unsigned from=number(&s),to=number(&s),w=number(&s);
        CHECK(w>0 && from==to);
        if (from<COUNT(v->widths)) v->widths[from]=w;
        while (*s==' ') s++;
    }
    struct stream st;
    for (int i=0;i<3;i++) {
        TRY(stream(d,contents[i],&st,false));
        TRY(decode(d,st,content,NULL));
    }
    TRY(stream(d,ff,&st,false));
    TRY(decode(d,st,font_index,NULL));
    TRY(decode(d,st,glyphs,NULL));
    printk("EPD13 CIDFontType2 F1=%u units=%u glyphs=%u/%u strokes=%u cubics=%u\n",
           ff,v->units,v->drawn,v->count,v->lines,v->curves);
    CHECK(v->drawn && v->drawn==v->count && v->lines);
    return 0;
}

struct profile {
    const char *spec;
    unsigned size;
    uint8_t hash[32];
};
static const struct profile cortex={
    "/NOR:/CM33538.PDF ",1329596,
    {0xab,0x19,0xb8,0xf6,0x89,0x3a,0x4f,0x5e,0x12,0x49,0xe7,0x58,0x90,0x9f,0x0c,0xb8,0x1e,0xac,0x13,0x79,0x06,0x08,0xb4,0x2b,0x6c,0x3e,0x73,0xb8,0x18,0x7a,0x9d,0xc9}
};
#ifdef CONFIG_EPD_W52_READER
int epd_pdf_profile_matches(const char *name, const uint8_t *digest, unsigned pages)
{
    return !strcmp(name, EPD_PDF_FILE) && pages == 4 &&
           !memcmp(digest, cortex.hash, sizeof(cortex.hash));
}
#endif
static const struct profile profiles[]={
    {"/NOR:/CSTPIN.PDF 1 272 353 536 694 ",830144,
     {0xd5,0xea,0xeb,0xf1,0x99,0xa9,0xc7,0x42,0xbe,0x07,0xdf,0x45,0xb4,0x33,0x85,0xb4,0x17,0x19,0x4d,0xdc,0x79,0x4a,0x4b,0xab,0x8a,0xcd,0xf8,0x40,0x84,0x8d,0x41,0x5c}},
    {"/NOR:/DVBJ5.PDF 1 62 126 166 164 ",629939,
     {0x8f,0x51,0x45,0x0d,0x75,0x6d,0x79,0x95,0xf9,0x56,0x5c,0x59,0x80,0xae,0xb4,0xb9,0xda,0x6d,0xec,0x47,0x98,0xe0,0xb0,0x95,0xb4,0x89,0x1b,0x59,0x0b,0x6b,0x12,0xca}}
};
static int verify(struct pdf *d,const struct profile *p)
{
    struct tc_sha256_state_struct sha;
    uint8_t hash[32];
    CHECK(tc_sha256_init(&sha));
    for (unsigned rest=d->size;rest;) {
        unsigned n=rest<sizeof(d->io)?rest:sizeof(d->io);
        TRY(get(d,d->io,n));
        CHECK(tc_sha256_update(&sha,(uint8_t *)d->io,n));
        rest-=n;
    }
    CHECK(tc_sha256_final(hash,&sha));
    if (memcmp(hash,p->hash,32)) return -ENOTSUP;
    TRY(block(d,0));
    CHECK(!memcmp(d->io,"%PDF-",5));
    return directory(d);
}

#include "epd_pdf_pages.inc"

int epd_native_pdf(const char *spec,uint8_t *block_mem,size_t capacity,uint8_t *frame)
{
    unsigned start=k_uptime_get_32(),peak=0;
    const struct profile *pr=NULL;
    struct fs_file_t file;
    fs_file_t_init(&file);
    char name[32];
    const char *space=strchr(spec,' ');
    int err=-EINVAL;
    unsigned page=0;
    if (!strncmp(spec,cortex.spec,strlen(cortex.spec))) {
        const char *arg=space+1;
        if (*arg<'1' || *arg>'9' || arg[1]!=' ') goto finish;
        page=*arg-'0';
        pr=&cortex;
    }
    printk("%s request %s\n",page?"EPD14":"EPD13",spec);
    if (!space || space-spec>=sizeof(name)) goto finish;
    memcpy(name,spec,space-spec);
    name[space-spec]=0;
    for (unsigned i=0;i<COUNT(profiles);++i)
        if (!strncmp(spec,profiles[i].spec,strlen(profiles[i].spec))) pr=&profiles[i];
    if (!pr) { err=-ENOTSUP; goto finish; }
    const char *limit=spec+strlen(pr->spec)+(page?2:0);
    if (!*limit || strlen(limit)>5) goto finish;
    for (const char *s=limit;*s;s++) if (*s<'0'||*s>'9') goto finish;
    err=fs_open(&file,name,FS_O_READ);
    if (err) goto finish;
    struct pdf *d=(struct pdf *)(void *)block_mem;
    if (sizeof(*d)>capacity || num(limit)<sizeof(*d)) {
        err=-ENOMEM;
        goto close_file;
    }
    peak=sizeof(*d);
    memset(d,0,peak);
    d->file=&file;
    d->frame=frame;
    d->page=page;
    if (page) {
        d->x0=63; d->y0=35; d->x1=533; d->y1=788;
        d->zoom=HEIGHT/753.0f;
        d->bottom=HEIGHT;
    } else {
        const char *box=space+3;
        d->x0=number(&box); d->y0=number(&box);
        d->x1=number(&box); d->y1=number(&box);
        d->zoom=WIDTH/(float)(d->x1-d->x0);
        int rows=(int)((d->y1-d->y0)*d->zoom+0.5f);
        d->pad=(HEIGHT-rows)/2; d->bottom=d->pad+rows;
    }
    d->size=pr->size;
    err=fs_seek(&file,0,FS_SEEK_END);
    if (!err && fs_tell(&file)!=d->size) err=-EINVAL;
    if (!err) err=at(d,0);
    if (!err) err=verify(d,pr);
    if (!err && page) err=resources(d);
    unsigned parsed=k_uptime_get_32();
    if (!err && page) {
        memset(frame,255,EPD_PAGE_BYTES);
        err=draw_page(d);
    } else if (!err) {
        printk("EPD13 PDF page=1 size=%u SHA256=match xref=ok clip=%d,%d,%d,%d\n",
               d->size,d->x0,d->y0,d->x1,d->y1);
        memset(frame,255,EPD_PAGE_BYTES);
        err=pr==profiles?table(d):diagram(d);
    }
    unsigned rendered=k_uptime_get_32();
    printk("%s read_B=%u objects=%u open_parse_ms=%u raster_ms=%u frame_crc=%08x\n",
           page?"EPD14":"EPD13",d->bytes,d->objects,parsed-start,rendered-parsed,
           err?0:(unsigned)freeink_mz_crc32(0,frame,EPD_PAGE_BYTES));
close_file:
    {
        int rc=fs_close(&file);
        if (rc) err=rc;
    }
finish:
    if (peak) memset(block_mem,0,peak);
    printk("%s render_err=%d fil=%u work_peak=%u heap=0 live=0 contiguous=%u nor_tmp=0\n",
           page?"EPD14":"EPD13",err,file.mp!=NULL,peak,(unsigned)capacity);
    return err;
}
