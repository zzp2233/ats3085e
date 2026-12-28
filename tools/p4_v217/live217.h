/* P4_V2_0 V2.0.17 public pairing contract. Exact HTTPS PUT only.
 * ATS checks URL authority, SNI, CA chain, hostname and trusted UTC.
 * UMA resolves this name locally. Never send the authority on SPI.
 * Keep V217 wire, including remote=ip=port=0, and opt in explicitly. */
#ifndef P4_LIVE217_H
#define P4_LIVE217_H
#define P4_LIVE217_SLOT 1u
#define P4_LIVE217_HOST "life-card-prod.eos-chongqing-1.cmecloud.cn"
#define P4_LIVE217_PORT 443u
#endif
