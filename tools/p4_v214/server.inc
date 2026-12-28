/* Runtime only, the issuer key is freed before the first handshake. */
static struct {
    uint8_t der[2][1024],key[256];
    unsigned len[2],keylen;
} keys;

static int issue214(mbedtls_pk_context *issuer,mbedtls_pk_context *subject,int leaf)
{
    mbedtls_x509write_cert w;
    mbedtls_mpi serial;
    mbedtls_x509write_crt_init(&w);
    mbedtls_mpi_init(&serial);
    mbedtls_x509write_crt_set_md_alg(&w,MBEDTLS_MD_SHA256);
    mbedtls_x509write_crt_set_subject_key(&w,subject);
    mbedtls_x509write_crt_set_issuer_key(&w,issuer);
    const char *root="CN=L30-test-root";
    int rc=mbedtls_mpi_lset(&serial,leaf+1);
    if(!rc)rc=mbedtls_x509write_crt_set_serial(&w,&serial);
    if(!rc)rc=mbedtls_x509write_crt_set_subject_name(&w,leaf?"CN=echo.invalid":root);
    if(!rc)rc=mbedtls_x509write_crt_set_issuer_name(&w,root);
    if(!rc)rc=mbedtls_x509write_crt_set_validity(&w,"20261201000000","20270201000000");
    if(!rc)rc=mbedtls_x509write_crt_set_basic_constraints(&w,!leaf,-1);
    if(!rc)rc=mbedtls_x509write_crt_set_key_usage(&w,leaf?MBEDTLS_X509_KU_DIGITAL_SIGNATURE:MBEDTLS_X509_KU_KEY_CERT_SIGN);
    if(!rc){
        uint8_t *der=keys.der[leaf];
        rc=mbedtls_x509write_crt_der(&w,der,1024,p4_tls_seed,NULL);
        if(rc>0){
            keys.len[leaf]=rc;
            memmove(der,der+1024-rc,rc);
            rc=0;
        }
    }
    mbedtls_mpi_free(&serial);
    mbedtls_x509write_crt_free(&w);
    return rc;
}
static int key214(mbedtls_pk_context *key)
{
    CHECK(mbedtls_pk_setup(key,mbedtls_pk_info_from_type(MBEDTLS_PK_ECKEY)));
    return mbedtls_ecp_gen_key(MBEDTLS_ECP_DP_SECP256R1,mbedtls_pk_ec(*key),p4_tls_seed,NULL);
}

static int issue_chain(void){
    mbedtls_pk_context ca,leaf;
    mbedtls_pk_init(&ca);mbedtls_pk_init(&leaf);
    int rc=key214(&ca);
    if(!rc)rc=issue214(&ca,&ca,0);
    if(!rc)rc=key214(&leaf);
    if(!rc)rc=issue214(&ca,&leaf,1);
    if(!rc){
        rc=mbedtls_pk_write_key_der(&leaf,keys.key,sizeof keys.key);
        if(rc>0){keys.keylen=rc;rc=0;}
    }
    mbedtls_pk_free(&ca);mbedtls_pk_free(&leaf);
    return rc;
}

static struct {
    mbedtls_ssl_context ssl;
    mbedtls_ssl_config config;
    mbedtls_x509_crt cert;
    mbedtls_pk_context key;
    mbedtls_ctr_drbg_context rng;
    uint8_t up[LIMIT214],down[2048],plain[512];
    unsigned avail,queued,connected,notified;
} peer;
static struct {
    unsigned length,header,verified,complete,reply,dropped,failread,opens,closes,aborts;
    int error;
} req;
static struct p4_tls_client client;
static struct p4_tls_session session;
static unsigned opens,closes;

static int push214(void *ctx,const unsigned char *src,size_t n){
    if(n>sizeof peer.down-peer.queued || roundtrip(src,n,peer.down+peer.queued))
        return MBEDTLS_ERR_SSL_INTERNAL_ERROR;
    peer.queued+=n;b.server_bytes+=n;
    return n;
}
static int pull214(void *ctx,unsigned char *dst,size_t n){
    if(!peer.avail)return MBEDTLS_ERR_SSL_WANT_READ;
    n=MIN(n,peer.avail);
    memcpy(dst,peer.up,n);
    peer.avail-=n;
    memmove(peer.up,peer.up+n,peer.avail);
    return n;
}

static int open214(void *ctx,const char *host,unsigned port){
    static const int suites[]={MBEDTLS_TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256,0};
    if(port!=443 || strcmp(host,"echo.invalid") || opens!=closes)return -EINVAL;
    opens++;req.opens++;
    mbedtls_ssl_init(&peer.ssl);
    mbedtls_ssl_config_init(&peer.config);
    mbedtls_x509_crt_init(&peer.cert);
    mbedtls_pk_init(&peer.key);
    mbedtls_ctr_drbg_init(&peer.rng);
    CHECK(mbedtls_ctr_drbg_seed(&peer.rng,p4_tls_seed,NULL,NULL,0));
    CHECK(mbedtls_x509_crt_parse_der(&peer.cert,keys.der[1],keys.len[1]));
    CHECK(mbedtls_pk_parse_key(&peer.key,keys.key+sizeof keys.key-keys.keylen,keys.keylen,NULL,0));
    CHECK(mbedtls_ssl_config_defaults(&peer.config,MBEDTLS_SSL_IS_SERVER,
                                      MBEDTLS_SSL_TRANSPORT_STREAM,MBEDTLS_SSL_PRESET_DEFAULT));
    mbedtls_ssl_conf_rng(&peer.config,mbedtls_ctr_drbg_random,&peer.rng);
    mbedtls_ssl_conf_ciphersuites(&peer.config,suites);
    CHECK(mbedtls_ssl_conf_own_cert(&peer.config,&peer.cert,&peer.key));
    CHECK(mbedtls_ssl_setup(&peer.ssl,&peer.config));
    mbedtls_ssl_set_bio(&peer.ssl,NULL,push214,pull214,NULL);
    return 0;
}

static int close214(void *ctx,int abort){
    int bad=opens!=closes+1 || (!abort && (!peer.notified || peer.avail || peer.queued));
    req.aborts+=!!abort;req.closes++;closes++;
    mbedtls_ssl_free(&peer.ssl);
    mbedtls_ssl_config_free(&peer.config);
    mbedtls_pk_free(&peer.key);
    mbedtls_x509_crt_free(&peer.cert);
    mbedtls_ctr_drbg_free(&peer.rng);
    mbedtls_platform_zeroize(&peer,sizeof peer);
    return bad?-EIO:0;
}

/* Verify against a separately constructed HTTP request and byte sequence. */
static int consume214(const uint8_t *p,unsigned n){
    if(req.complete)return -EPROTO;
    if(!req.header){
        char head[192];
        int size=snprintk(head,sizeof head,"PUT /block/%u HTTP/1.1\r\nHost: echo.invalid\r\nContent-Length: %u\r\nConnection: keep-alive\r\n\r\n",id,req.length);
        if(size<=0 || size!=n || memcmp(head,p,n))return -EBADMSG;
        req.header=1;b.first_put=nowms();
        return 0;
    }
    if(n>req.length-req.verified)return -EOVERFLOW;
    unsigned k=req.verified%48000;
    for(unsigned j=0;j<n;j++){
        if(p[j]!=(uint8_t)(k+id-1))return -EBADMSG;
        if(++k==48000)k=0;
    }
    req.verified+=n;
    if(req.verified==req.length){
        b.end_put=nowms();req.complete++;
        if(id==9){req.dropped++;return 0;}
        char reply[96];
        int len=snprintk(reply,sizeof reply,"HTTP/1.1 201 Created\r\nContent-Length: 3\r\n\r\nX%02u",id);
        if(len<=0 || len>=sizeof reply || mbedtls_ssl_write(&peer.ssl,(const uint8_t *)reply,len)!=len)
            return -EPROTO;
        req.reply++;b.reply=nowms()-b.end_put;
    }
    return 0;
}

static int pump214(void){
    if(!peer.connected){
        int rc=mbedtls_ssl_handshake(&peer.ssl);
        if(rc==MBEDTLS_ERR_SSL_WANT_READ)return 0;
        if(rc)return rc;
        peer.connected=1;
    }
    for(;;){
        int n=mbedtls_ssl_read(&peer.ssl,peer.plain,sizeof peer.plain);
        if(n==MBEDTLS_ERR_SSL_WANT_READ)return 0;
        if(n==MBEDTLS_ERR_SSL_PEER_CLOSE_NOTIFY){peer.notified++;return 0;}
        if(n<=0)return n?n:-EPROTO;
        CHECK(consume214(peer.plain,n));
    }
}

static int send214(void *ctx,const unsigned char *src,size_t n){
    if(peer.avail || n>sizeof peer.up || peer.notified || roundtrip(src,n,peer.up))return -EIO;
    peer.avail=n;b.client_bytes+=n;
    req.error=pump214();
    if(req.error || peer.avail)return -EIO;
    return n;
}
static int recv214(void *ctx,unsigned char *dst,size_t n){
    if(!peer.queued)return -EIO; /* includes the deliberate lost reply */
    n=MIN(n,peer.queued);
    memcpy(dst,peer.down,n);
    peer.queued-=n;
    memmove(peer.down,peer.down+n,peer.queued);
    return n;
}
static int pending214(void *ctx){return !!peer.queued;}
static const struct p4_tls_transport tunnel={
    open214,send214,recv214,pending214,close214,pending214
};
static uint32_t utc214(void *ctx){return 1797811200u+(nowms()-base)/1000;}
static int read214(void *ctx,uint32_t off,uint8_t *dst,unsigned n){
    if(off>req.length || n>req.length-off)return -EINVAL;
    if(id==17 && off){req.failread++;return -EIO;}
    for(unsigned j=0;j<n;j++)dst[j]=(uint8_t)((off+j)%48000u+id-1);
    return 0;
}
static void wipe214(void){
    mbedtls_platform_zeroize(&keys,sizeof keys);
    mbedtls_platform_zeroize(&peer,sizeof peer);
    mbedtls_platform_zeroize(&client,sizeof client);
    mbedtls_platform_zeroize(&session,sizeof session);
}
