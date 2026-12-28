/* Only the L27 worker calls this, before either SSL context starts.
 * Issue the in-memory chain with the SoC RNG. No signing key in flash. */
static int issue210(mbedtls_pk_context *issuer,mbedtls_pk_context *subject,int leaf)
{
    mbedtls_x509write_cert w;
    mbedtls_mpi serial;
    mbedtls_x509write_crt_init(&w);
    mbedtls_mpi_init(&serial);
    mbedtls_x509write_crt_set_md_alg(&w,MBEDTLS_MD_SHA256);
    mbedtls_x509write_crt_set_subject_key(&w,subject);
    mbedtls_x509write_crt_set_issuer_key(&w,issuer);
    const char *root="CN=L27-test-root";
    int rc=mbedtls_mpi_lset(&serial,leaf+1);
    if(!rc)rc=mbedtls_x509write_crt_set_serial(&w,&serial);
    if(!rc)rc=mbedtls_x509write_crt_set_subject_name(&w,leaf?"CN=l24.invalid":root);
    if(!rc)rc=mbedtls_x509write_crt_set_issuer_name(&w,root);
    if(!rc)rc=mbedtls_x509write_crt_set_validity(&w,"20261201000000","20270201000000");
    if(!rc)rc=mbedtls_x509write_crt_set_basic_constraints(&w,!leaf,-1);
    if(!rc)rc=mbedtls_x509write_crt_set_key_usage(&w,leaf?MBEDTLS_X509_KU_DIGITAL_SIGNATURE:MBEDTLS_X509_KU_KEY_CERT_SIGN);
    if(!rc){
        rc=mbedtls_x509write_crt_der(&w,source,2048,p208_seed,NULL);
        if(rc>0)rc=mbedtls_x509_crt_parse_der(&side[leaf].cert,source+2048-rc,rc);
    }
    mbedtls_mpi_free(&serial);
    mbedtls_x509write_crt_free(&w);
    mbedtls_platform_zeroize(source,2048);
    return rc;
}
static int key210(mbedtls_pk_context *key)
{
    CHECK(mbedtls_pk_setup(key,mbedtls_pk_info_from_type(MBEDTLS_PK_ECKEY)));
    return mbedtls_ecp_gen_key(MBEDTLS_ECP_DP_SECP256R1,mbedtls_pk_ec(*key),p208_seed,NULL);
}
static int identity210(void)
{
    mbedtls_pk_context root;
    mbedtls_pk_init(&root);
    p208_peer=0;
    int rc=key210(&root);
    if(!rc)rc=issue210(&root,&root,0);
    p208_peer=1;
    if(!rc)rc=key210(&signing);
    if(!rc)rc=issue210(&root,&signing,1);
    mbedtls_pk_free(&root);
    p208_peer=0;
    return rc;
}
