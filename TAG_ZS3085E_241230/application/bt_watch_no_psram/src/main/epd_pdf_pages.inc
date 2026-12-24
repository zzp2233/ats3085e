/* Only entered after file size and SHA-256 validation. The excerpt has a
 * flat page tree, inline resources, axis-aligned matrices and one stream per
 * page. Keep the font names local to that page, never cache object numbers. */
static int resources(struct pdf *d)
{
    struct native_page *p=&d->mp;
    const char *box=strstr(d->io,"/CropBox[");
    CHECK(box && strstr(d->io,"/Resources<<"));
    box+=9;
    CHECK(number(&box)==0 && number(&box)==0 && number(&box)>d->x1);
    p->page_height=number(&box);
    CHECK(p->page_height>d->y1);
    p->content=ref(d->io,"/Contents ");
    for (unsigned i=0;i<COUNT(p->fonts);i++) {
        char key[]="/C2_0 ";
        if (i<4) key[4]+=i;
        else { key[1]='T'; key[2]='T'; key[3]='0'+i-4; key[4]=' '; key[5]=0; }
        p->fonts[i].id=ref(d->io,key);
    }
    p->images[0]=ref(d->io,"/Im0 ");
    p->images[1]=ref(d->io,"/Im1 ");
    unsigned gs[]={ref(d->io,"/GS0 "),ref(d->io,"/GS1 ")};
    for (unsigned i=0;i<2;i++) {
        if (!gs[i]) continue;
        TRY(object(d,gs[i]));
        const char *a=strstr(d->io,"/ca ");
        CHECK(a);
        a+=4;
        p->alpha[i]=(unsigned)(number(&a)*255+0.5f);
    }
    unsigned mono=0, latin=0;
    for (unsigned i=0;i<COUNT(p->fonts);i++) {
        struct font_resource *f=&p->fonts[i];
        if (!f->id) continue;
        TRY(object(d,f->id));
        if (i<4) {
            CHECK(strstr(d->io,"/Identity-H"));
            TRY(object(d,ref(d->io,"/DescendantFonts ")));
            TRY(object(d,ref(d->io,"[")));
            CHECK(strstr(d->io,"/CIDToGIDMap/Identity") && ref(d->io,"/DW ")==1000);
            const char *w=strstr(d->io,"/W[");
            if (w) {
                w+=3;
                f->special=number(&w);
                CHECK(*w++=='[');
                f->width=number(&w);
            }
        } else {
            CHECK(strstr(d->io,"/WinAnsiEncoding"));
            if (strstr(d->io,"+Consolas/")) mono=i;
            if (strstr(d->io,"+Calibri/")) latin=i;
            unsigned first=ref(d->io,"/FirstChar "), last=ref(d->io,"/LastChar ");
            const char *w=strstr(d->io,"/Widths[");
            CHECK(w && last<=255);
            w+=8;
            for (unsigned k=first;k<=last && k<=151;k++) {
                unsigned width=number(&w);
                if (k>=32) p->widths[i-4][k-32]=width;
            }
        }
        TRY(object(d,ref(d->io,"/FontDescriptor ")));
        f->file=ref(d->io,"/FontFile2 ");
        if (i<4) CHECK(f->file);
    }
    /* Courier New and Times are not embedded. Retain the requested
     * advances, borrow outlines only from another font on this page. */
    for (unsigned i=4;i<COUNT(p->fonts);i++) {
        struct font_resource *f=&p->fonts[i];
        if (f->id && !f->file) {
            f->substitute=mono;
            CHECK(mono && p->fonts[mono].file);
        }
    }
    /* Calibri also covers braces, absent from the Consolas subset. */
    if (mono && latin) p->fonts[mono].substitute=latin;
    printk("EPD14 content=%u images=%u,%u clip=63,35,533,788 rot=0\n",
           p->content,p->images[0],p->images[1]);
    return 0;
}

static float px(struct pdf *d,float x) { return WIDTH*0.5f+(x-(d->x0+d->x1)*0.5f)*d->zoom; }
static float py(struct pdf *d,float y) { return (d->mp.page_height-y-d->y0)*d->zoom; }

static int put_char(struct pdf *d,unsigned c)
{
    struct native_page *p=&d->mp;
    unsigned i=p->font;
    CHECK(i<COUNT(p->fonts) && p->fonts[i].id);
    struct font_resource *f=&p->fonts[i];
    bool cid=i<4;
    CHECK(cid || (c>=32 && c<=151));
    unsigned width=cid?(f->special==c?f->width:1000):p->widths[i-4][c-32];
    CHECK(width);
    if (cid || c!=32) {
        bool substitute=!f->file;
        if (substitute) {
            i=f->substitute;
            if (c=='{' || c=='}') i=p->fonts[i].substitute;
        }
        CHECK(p->fonts[i].file);
        if (p->selected==i) {
            float x=px(d,p->x), y=py(d,p->ty);
            CHECK(x>=0 && x<WIDTH && y>=0 && y<HEIGHT && p->used<COUNT(p->item));
            struct placement *l=&p->item[p->used++];
            l->x=(uint16_t)(x*64+0.5f);
            l->y=(uint16_t)(y*64+0.5f);
            l->em=(uint16_t)(p->size*d->zoom*64+0.5f) | (p->white?0x8000:0);
            l->code=c;
            p->fallback+=substitute;
        }
    }
    p->x+=p->size*(width*0.001f+p->tc+(!cid && c==32?p->tw:0));
    return 0;
}

static int show_text(struct pdf *d,const char *s)
{
    bool array=*s=='[';
    if (array) s++;
    do {
        if (*s=='<') {
            s++;
            while (*s!='>') {
                unsigned id=0;
                for (int k=0;k<4;k++) {
                    char c=*s++;
                    CHECK((c>='0' && c<='9') || (c>='A' && c<='F'));
                    id=id*16+(c<='9'?c-'0':c-'A'+10);
                }
                TRY(put_char(d,id));
            }
            s++;
        } else if (*s=='(') {
            s++;
            while (*s!=')') {
                unsigned c=(uint8_t)*s++;
                CHECK(c);
                if (c=='\\') {
                    c=*s++;
                    if (c>='0' && c<='7') {
                        c=(c-'0')*64+(s[0]-'0')*8+s[1]-'0';
                        s+=2;
                    } else CHECK(c=='(' || c==')');
                }
                TRY(put_char(d,c));
            }
            s++;
        } else {
            const char *prev=s;
            d->mp.x-=number(&s)*d->mp.size*0.001f;
            CHECK(s!=prev);
        }
    } while (array && *s!=']');
    return !strcmp(s,array?"]TJ":"Tj")?0:-EINVAL;
}

static void rectangle(struct pdf *d,bool border)
{
    struct native_page *p=&d->mp;
    struct matrix r=p->rect;
    int x0=px(d,r.a)+0.5f, x1=px(d,r.a+r.c)+0.5f;
    int y0=py(d,r.b+r.d)+0.5f, y1=py(d,r.b)+0.5f;
    if (y1==y0) y1++;
    for (int y=y0;y<y1;y++)
        for (int x=x0;x<x1;x++)
            if (!border || x==x0 || x==x1-1 || y==y0 || y==y1-1) dot(d,x,y);
    p->lines++;
}

static int page_op(struct pdf *d)
{
    struct native_page *p=&d->mp;
    const char *s=p->line;
    if (!strncmp(s,"/C2_",4)) { p->font=s[4]-'0'; return 0; }
    if (!strncmp(s,"/TT",3)) { p->font=4+s[3]-'0'; return 0; }
    if (!strncmp(s,"/GS",3)) { p->gs=s[3]-'0'+1; return 0; }
    if (!strncmp(s,"/Im",3)) {
        unsigned i=s[3]-'0';
        CHECK(i<2 && p->images[i] && !strcmp(s+4," Do"));
        if (!p->selected) {
            p->placement[i]=p->image;
            p->clip[i]=p->rect;
        }
        return 0;
    }
    if (!strncmp(s,"/CS",3)) {
        if (strstr(s," cs ")) p->white=false;
        return 0;
    }
    if (*s=='/' || !strcmp(s,"BT") || !strcmp(s,"ET") || !strcmp(s,"EMC") ||
        !strcmp(s,"q") || !strcmp(s,"Q") || !strcmp(s,"W n")) return 0;
    if (!strcmp(s,"f*") || !strcmp(s,"B*")) {
        CHECK(p->gs<=2);
        if (!p->selected && (!p->gs || p->alpha[p->gs-1]>=64)) rectangle(d,*s=='B');
        return 0;
    }
    float a[6];
    while (*s) {
        while (*s==' ') s++;
        if (*s=='(' || *s=='[' || *s=='<') return show_text(d,s);
        unsigned n=0;
        while ((*s>='0' && *s<='9') || *s=='-' || *s=='.') {
            CHECK(n<6);
            a[n++]=number(&s);
            while (*s==' ') s++;
        }
        CHECK(n);
        if (n==6) {
            CHECK(!a[1] && !a[2]);
            if (!strcmp(s,"cm")) p->image=(struct matrix){a[0],0,0,a[3],a[4],a[5]};
            else {
                CHECK(!strcmp(s,"Tm") && a[0]==a[3]);
                p->size=a[0]; p->tx=p->x=a[4]; p->ty=a[5];
            }
            return 0;
        }
        if (n==4 && !strcmp(s,"re")) {
            p->rect=(struct matrix){a[0],a[1],a[2],a[3],0,0};
            return 0;
        }
        if (n==2 && (!strcmp(s,"Td") || !strcmp(s,"TD"))) {
            p->tx+=a[0]*p->size;
            p->ty+=a[1]*p->size;
            p->x=p->tx;
            return 0;
        }
        CHECK(n==1);
        if (!strcmp(s,"scn")) { p->white=a[0]==1; return 0; }
        if (*s=='w') return 0;
        if (!strncmp(s,"Tc",2)) p->tc=a[0];
        else if (!strncmp(s,"Tw",2)) p->tw=a[0];
        else CHECK(!strncmp(s,"Tr",2));
        s+=2;
    }
    return 0;
}

static int page_content(struct pdf *d,const uint8_t *data,unsigned pos,unsigned n)
{
    struct native_page *p=&d->mp;
    for (unsigned i=0;i<n;i++) {
        if (data[i]=='\r') continue;
        if (data[i]=='\n') {
            while (p->len && p->line[p->len-1]==' ') p->len--;
            p->line[p->len]=0;
            if (p->len) TRY(page_op(d));
            p->len=0;
        } else {
            CHECK(p->len+1<sizeof(p->line));
            p->line[p->len++]=data[i];
        }
    }
    return 0;
}

/* Integrate darkness over the output pixel footprint in 1/32 pixel
 * units. At reduction scale a source sample overlaps at most two rows. */
static void flush_row(struct pdf *d)
{
    struct native_page *p=&d->mp;
    unsigned *ink=p->ink[p->row&1];
    for (int i=0;i<p->w;i++) {
        if (p->x0+i<p->right && ink[i]>=32*32*(255-195)) dot(d,p->x0+i,p->y0+p->row);
        ink[i]=0;
    }
    p->row++;
}

static int rgb_pixels(struct pdf *d,const uint8_t *data,unsigned pos,unsigned n)
{
    struct native_page *p=&d->mp;
    unsigned x=p->pixel%p->width, y=p->pixel/p->width;
    while (n--) {
        p->sum+=*data++;
        if (++p->channel!=3) continue;
        unsigned dark=255-p->sum/3;
        p->channel=p->sum=0;
        if (dark) {
            unsigned a=p->col[x], b=p->col[x+1];
            unsigned top=y*p->h*32/p->height, bottom=(y+1)*p->h*32/p->height;
            for (unsigned v=top;v<bottom;) {
                unsigned t=(v|31)+1;
                if (t>bottom) t=bottom;
                unsigned *ink=p->ink[(v/32)&1];
                for (unsigned u=a;u<b;) {
                    unsigned r=(u|31)+1;
                    if (r>b) r=b;
                    ink[u/32]+=dark*(r-u)*(t-v);
                    u=r;
                }
                v=t;
            }
        }
        p->pixel++;
        if (++x==p->width) {
            x=0;
            y++;
            while (p->row<(int)(y*p->h/p->height)) flush_row(d);
        }
    }
    return 0;
}

static int draw_images(struct pdf *d)
{
    struct native_page *p=&d->mp;
    for (unsigned i=0;i<COUNT(p->images);i++) {
        if (!p->images[i]) continue;
        struct stream im;
        TRY(stream(d,p->images[i],&im,false));
        CHECK(strstr(d->io,"/Subtype/Image") && ref(d->io,"/BitsPerComponent ")==8 &&
              ref(d->io,"/Colors ")==3 && !strstr(d->io,"/Predictor"));
        memset(p->ink,0,sizeof(p->ink));
        p->pixel=p->sum=p->channel=p->row=0;
        p->width=ref(d->io,"/Width ");
        p->height=ref(d->io,"/Height ");
        struct matrix r=p->placement[i];
        struct matrix clip=p->clip[i];
        /* All three rectangles align at the upper left. One image
         * extends beyond its W n clip on the right. */
        CHECK(hi(clip.a-r.x,r.x-clip.a)<0.02f &&
              hi(clip.b-r.y-r.d,r.y+r.d-clip.b)<0.02f &&
              hi(clip.d+r.d,-clip.d-r.d)<0.02f);
        p->right=px(d,clip.a+clip.c)+0.5f;
        p->x0=px(d,r.x)+0.5f;
        p->y0=py(d,r.y+r.d)+0.5f;
        p->w=r.a*d->zoom+0.5f;
        p->h=r.d*d->zoom+0.5f;
        CHECK(p->w>0 && p->h>0 && p->w<=WIDTH && p->width<COUNT(p->col) &&
              p->width>=p->w && p->height>=p->h && p->height<=1000);
        for (unsigned x=0;x<=p->width;x++) p->col[x]=x*p->w*32/p->width;
        unsigned total;
        TRY(decode(d,im,rgb_pixels,&total));
        CHECK(total==3*p->width*p->height && p->row==p->h);
        printk("EPD14 image=%u rgb=%ux%u dst=%d,%d,%d,%d right=%d bytes=%u\n",
               p->images[i],p->width,p->height,p->x0,p->y0,p->w,p->h,p->right,total);
        p->pictures++;
    }
    return 0;
}

/* Read only the relevant portions of large tables. loca precedes cmap
 * and head in these subsets, so resolve mapped IDs on a separate pass. */
static void slice(uint8_t *out,unsigned offset,unsigned length,
                  const uint8_t *data,unsigned pos,unsigned n)
{
    unsigned start=offset>pos?offset:pos;
    unsigned end=offset+length<pos+n?offset+length:pos+n;
    if (start<end) memcpy(out+(start-offset),data+(start-pos),end-start);
}
static int font_tables(struct pdf *d,const uint8_t *data,unsigned pos,unsigned n)
{
    struct native_page *p=&d->mp;
    if (!pos) {
        p->glyf=p->head=p->loca=p->cmap=p->units=0;
        CHECK(n>=12 && 12+16*be16(data+4)<=n);
        for (unsigned k=0;k<be16(data+4);k++) {
            const uint8_t *t=data+12+16*k;
            unsigned off=be32(t+8);
            if (!memcmp(t,"head",4)) p->head=off;
            if (!memcmp(t,"loca",4)) p->loca=off;
            if (!memcmp(t,"glyf",4)) p->glyf=off;
            if (!memcmp(t,"cmap",4)) p->cmap=off;
        }
        CHECK(p->head && p->loca && p->glyf && (p->selected<4 || p->cmap));
    }
    slice(p->map+sizeof(p->map)-54,p->head,54,data,pos,n);
    if (p->cmap) slice(p->map,p->cmap,sizeof(p->map)-54,data,pos,n);
    return 0;
}
static int map_chars(struct native_page *p)
{
    const uint8_t *m=p->map;
    unsigned off=0;
    CHECK(be16(m+2)<=8);
    for (unsigned i=0;i<be16(m+2);i++) {
        const uint8_t *rec=m+4+8*i;
        if (be16(rec)==3 && be16(rec+2)==1) off=be32(rec+4);
    }
    CHECK(off && off<sizeof(p->map)-54-16);
    m+=off;
    unsigned count=be16(m+6)/2;
    CHECK(be16(m)==4 && off+16+8*count<=sizeof(p->map)-54);
    for (unsigned i=0;i<p->used;i++) {
        unsigned c=p->item[i].code;
        if (c==133) c=0x2026;
        if (c==151) c=0x2014;
        unsigned j=0;
        while (j<count && c>be16(m+14+2*j)) j++;
        CHECK(j<count);
        unsigned first=be16(m+16+2*count+2*j);
        CHECK(c>=first);
        unsigned delta=be16(m+16+4*count+2*j);
        unsigned k=16+6*count+2*j;
        unsigned r=be16(m+k);
        if (r) {
            unsigned at=k+r+2*(c-first);
            CHECK(off+at+2<=sizeof(p->map)-54);
            c=be16(m+at);
            CHECK(c);
        }
        p->item[i].code=(uint16_t)(c+delta);
        CHECK(p->item[i].code);
    }
    return 0;
}
static int collect_loca(struct pdf *d,const uint8_t *data,unsigned pos,unsigned n)
{
    struct native_page *p=&d->mp;
    for (unsigned i=0;i<p->used;i++)
        slice(p->item[i].loc,p->loca+p->item[i].code*p->stride,2*p->stride,data,pos,n);
    return 0;
}
static int place_glyphs(struct native_page *p)
{
    for (unsigned i=0;i<p->used;i++) {
        struct placement l=p->item[i];
        unsigned a=p->stride==4?be32(l.loc):2*be16(l.loc);
        unsigned b=p->stride==4?be32(l.loc+4):2*be16(l.loc+2);
        CHECK(b>a && b-a<=sizeof(p->glyph));
        l.start=p->glyf+a;
        l.length=b-a;
        unsigned j=i;
        while (j && p->item[j-1].start>l.start) { p->item[j]=p->item[j-1]; j--; }
        p->item[j]=l;
    }
    p->current=p->have=0;
    return 0;
}
static int paint_glyphs(struct pdf *d,const uint8_t *data,unsigned pos,unsigned n)
{
    struct native_page *p=&d->mp;
    while (p->current<p->used) {
        struct placement *l=p->item+p->current;
        unsigned start=l->start;
        if (start>=pos+n) break;
        CHECK(start+p->have>=pos);
        slice(p->glyph,start,l->length,data,pos,n);
        p->have=pos+n-start;
        if (p->have<l->length) break;
        p->have=l->length;
        do {
            l=p->item+p->current++;
            if (be16(p->glyph)==65535) {
                /* Single translated component, no scaling. Resolve the
                 * component via loca on a second pass, bounded to one level. */
                unsigned flags=be16(p->glyph+10);
                CHECK(p->have>=16 && (flags==0x206 || flags==7));
                if (flags&1) {
                    CHECK(p->have>=18);
                    l->x+=(int16_t)be16(p->glyph+14)*(l->em&32767)/(int)p->units;
                    l->y-=(int16_t)be16(p->glyph+16)*(l->em&32767)/(int)p->units;
                } else CHECK(!be16(p->glyph+14));
                l->code=be16(p->glyph+12);
                l->start=0;
                continue;
            }
            TRY(outline(d,(struct letter){l->x/64.0f,l->y/64.0f,(l->em&32767)/64.0f,l->em>>15}));
        } while (p->current<p->used && p->item[p->current].start==start);
        p->have=0;
    }
    return 0;
}

static int draw_page(struct pdf *d)
{
    struct native_page *p=&d->mp;
    struct stream content;
    TRY(stream(d,p->content,&content,false));
    unsigned total=0;
    for (unsigned i=0;i<COUNT(p->fonts);i++) {
        struct font_resource *font=&p->fonts[i];
        if (!font->file) continue;
        /* Replay the short content stream per font instead of retaining
         * a full display list or decompressing an entire font into RAM. */
        memset(p->map,0,sizeof(p->map));
        p->selected=i;
        p->used=0;
        TRY(decode(d,content,page_content,NULL));
        CHECK(!p->len);
        if (!p->used) continue;
        struct stream font_data;
        TRY(stream(d,font->file,&font_data,false));
        TRY(decode(d,font_data,font_tables,NULL));
        const uint8_t *h=p->map+sizeof(p->map)-54;
        p->units=be16(h+18);
        p->stride=be16(h+50)?4:2;
        CHECK(p->units);
        if (i>=4) TRY(map_chars(p));
        unsigned count=p->used;
        for (unsigned pass=0;p->used;pass++) {
            CHECK(pass<2);
            TRY(decode(d,font_data,collect_loca,NULL));
            TRY(place_glyphs(p));
            TRY(decode(d,font_data,paint_glyphs,NULL));
            CHECK(p->current==p->used);
            unsigned pending=0;
            for (unsigned k=0;k<p->used;k++)
                if (!p->item[k].start) p->item[pending++]=p->item[k];
            p->used=pending;
        }
        total+=count;
        printk("EPD14 font=%u file=%u glyphs=%u\n",font->id,font->file,count);
    }
    CHECK(total && p->drawn==total && p->lines);
    TRY(draw_images(d));
    printk("EPD14 page=%u glyphs=%u/%u fallback=%u rects=%u images=%u\n",
           d->page,p->drawn,total,p->fallback,p->lines,p->pictures);
    return 0;
}
