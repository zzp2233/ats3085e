/* 板端 P4 录音上传状态机。业务层用回调查设备时间与身份、取硬件随机数、发送 HTTPS 并回读源文件；用同一录音 ID 的 init 查询决定下一步。
 * shell_p4upload 绑定 io->request 后调用 p4_upload_run，实际 SPI 交付见 spi_link_p4.h。 */
#include "p4_upload.h"
#if P4_V218_MEASURE
#include "p4_v218/stamps.h"
#endif
#include <errno.h>
#include <stdio.h>
#include <string.h>
#if P4_V220_RESPONSE_LOSS
#if !P4_V220_RECOVERY || !P4_V217 || P4_V218_MEASURE || P4_V217_QUIET_TRACE || defined(P4_LOCAL_FAULT_TEST)
#error Response-loss diagnostics require the isolated V220 recovery profile
#endif
#if !defined(P4_V220_PUT_ID) || !defined(P4_V220_COMPLETE_ID) || P4_V220_PUT_ID == P4_V220_COMPLETE_ID
#error Select two independent diagnostic recording IDs
#endif
#define P4_LOSS_TEXT_(id) #id
#define P4_LOSS_TEXT(id) P4_LOSS_TEXT_(id)

/* One full-file legacy request per approved ID. The durable intent must have
 * been stored before the real request. Let the normal state machine reconcile. */
static int p4_loss_after_success(struct p4_work *w, const struct p4_record *r,
                                 const struct p4_io *io, int ret, bool put, bool *fired)
{
    const char *id = put ? P4_LOSS_TEXT(P4_V220_PUT_ID) : P4_LOSS_TEXT(P4_V220_COMPLETE_ID);
    if (*fired || ret || io->ats_tls || io->reconcile_only || w->http < 200 || w->http >= 300 ||
        strcmp(r->local_id, id) || (put && (w->part_offset || w->part.size != r->size)) ||
        w->durable.current.phase != (put ? P4_PUT_INTENT : P4_COMPLETE_INTENT))
        return ret;
    *fired = true;
    io->event(io->context, put ? "DROP_PUT_ACK" : "DROP_COMPLETE_ACK", (int)w->http, w->received);
    w->received = w->http = 0;
    w->response[0] = '\0';
    return P4_ERR_NETWORK;
}
#endif
#if P4_SOURCE_TIMING
#include <zephyr.h>

/**
 * @brief     测量连续读取硬件周期计数器的开销，供解释验源分段计时。
 * @param     无
 * @retval    无
 * @note      仅 P4_SOURCE_TIMING 构建使用。输出为周期数。
 */
static void source_clock_control(void)
{
    enum { SAMPLES = 256 };
    uint32_t pair_cycles = 0;
    const uint32_t wall_start = k_cycle_get_32();
    for(unsigned int i = 0; i < SAMPLES; ++i)
    {
        const uint32_t start = k_cycle_get_32();
        pair_cycles += k_cycle_get_32() - start;
    }
    const uint32_t wall = k_cycle_get_32() - wall_start;
    printk("P4VERIFY CLOCK pairs=%u wall=%u bracket=%u\n", SAMPLES, wall, pair_cycles);
}
#endif

/**
 * @brief        把二进制摘要或随机值编码为小写十六进制串。
 * @param  data  [输入]至少 n 字节的二进制数据。
 * @param  n     [输入]数据字节数。
 * @param  out   [输出]至少 2*n+1 字节的可写区域。
 * @retval       无。
 */
static void tohex(const uint8_t *data, size_t n, char *out)
{
    /* 每个字节先高半字节、后低半字节，末尾追加零。编码表固定为小写，与服务器期望的摘要和签名文本
     * 一致。 digits 是逐半字节编码使用的小写十六进制字母表，签名字符串依赖这一大小写。
     */
    static const char digits[] = "0123456789abcdef";
    size_t i;                                     /* i 是当前二进制源字节的位置。 */

    for(i = 0; i < n; ++i)                        /* 一个输入字节恰好产生两个输出字符。 */
    {
        out[i * 2]     = digits[data[i] >> 4];    /* 先取高半字节作为该字节的第一个字符。 */
        out[i * 2 + 1] = digits[data[i] & 15];    /* 低四位索引同一张表，完成一字节的编码。 */
    }
    out[n * 2] = 0;                               /* 两倍长度之后写零供后续字符串接口使用。 */
}

/* 按构建目标选在线诊断、精简发布或离线对照实现。共用上传状态机和同一验源返回约定。 */
#if P4_SHA_LIVE
#include "p4_sha_live_trace.h"
#include "p4_sha_verify.h"
#include "p4_sha_live_verify.h"
#elif P4_SHA_RELEASE
#include "p4_sha_verify.h"
#include "p4_sha_release.h"
#ifdef CONFIG_P4_W52_TRIM
BUILD_ASSERT(P4_SHA_RELEASE_HW);
int p4_w52_verify_local(struct p4_work *work, const struct p4_record *record)
{
    return verify_source(work, record, "local");
}
#endif
#elif P4_SHA_OFFLINE
#include "p4_sha_verify.h"
#endif

/**
 * @brief       取出对象内唯一且非空的 ASCII 字符串字段。
 * @param  o    [输入]已验证的 JSON 对象。
 * @param  key  [输入]字段名。
 * @param  out  [输出]接收字符串及结尾零的缓冲。
 * @param  cap  [输入]缓冲容量，单位字节。
 * @retval      0 成功，-1 为字段缺失、重复、空串或解码失败。
 */
static int field_string(struct p4_json o, const char *key, char *out, size_t cap)
{
    /* 用于读取服务端状态与会话标识。 */
    struct p4_json v;    /* v：字段视图借用对象内的响应文本。 */

    /* 必须恰有一个字段，且解出至少一个字符。 */
    return p4_json_get(o, key, &v) == 1 && p4_json_string(v, out, cap) > 0 ? 0 : -1;
}

/**
 * @brief       读取唯一的无符号整数字段。
 * @param  o    [输入]已验证的 JSON 对象。
 * @param  key  [输入]字段名。
 * @param  out  [输出]非空结果地址。
 * @retval      0 成功，-1 为缺失、重复、类型或数值错误。
 */
static int field_u32(struct p4_json o, const char *key, uint32_t *out)
{
    /* 先查字段，再校验纯数字格式及 32 位边界。 */
    struct p4_json v;    /* v：用局部视图暂存按键定位到的数值字段。 */

    /* 缺失或重复的整数字段都不能用默认零替代。 */
    return p4_json_get(o, key, &v) == 1 ? p4_json_u32(v, out) : -1;
}

/**
 * @brief     检查可直接插入 JSON 字符串的非空文本。
 * @param  s  [输入]以零结束的候选字符串，可为 NULL。
 * @retval    1 允许，0 为空或包含不可直接嵌入的字符。
 */
static int safe_text(const char *s)
{
    /* 构造请求体时直接使用这些文本，因此排除双引号、反斜杠及不可打印字符。 */
    if(!s || !*s)
    {
        return 0;    /* 构造身份或文件名字段时拒绝空指针和空文本。 */
    }

    for(; *s; ++s)
    {
        /* 只允许可打印 ASCII，额外排除引号和反斜线，避免未转义文本破坏 JSON。 */
        if((unsigned char)*s < 32 || (unsigned char)*s > 126 || *s == '"' || *s == '\\')
        {
            return 0;
        }
    }                /* 对双引号和反斜杠没有转义步骤，因此直接拒绝。 */
    return 1;        /* 全部字符都可原样插入请求体的双引号内。 */
}

/**
 * @brief            读取当前设备身份和时间，生成签名 POST 的元数据。
 * @param  w         [输入输出]本次录音上传独占的工作区，不可为空。
 * @param  key       [输入]至少 key_size 字节的设备签名密钥。
 * @param  key_size  [输入]密钥长度，单位字节。
 * @param  io        [输入]平台设备、随机数、传输、事件及定时回调表。
 * @param  path      [输入]服务端 init 或 complete 的请求路径。
 * @param  first     [输入]仅首次 init 允许选用带启动恢复的设备查询入口。
 * @retval           0 成功，设备失败返回网络或链路错误，其余构造或密码运算失败返回 -1。
 * @note             六个签名字段按顺序用 LF 分隔，不在最后追加 LF。工作区保存摘要和 HMAC 状态。
 * @note             阶段 1 取得设备身份与时间 → 2 摘要实际正文 → 3 签署六段原文 → 4 导出并清理规格。
 * @note             签名阶段单独调用，让其局部数组在进入更深的 SPI 驱动和日志调用前退栈。
 */
static __attribute__((noinline)) int prepare_post(struct p4_work *w, const uint8_t *key, size_t key_size,
                                                  const struct p4_io *io, const char *path, bool first,
                                                  bool reconcile)
{

    /* parts：六个指针依次引用方法、路径、IMEI、时间戳、nonce 和正文摘要。 */
    const char *parts[6];
    int n, ret;                      /* n 检查格式化长度，ret 保留设备查询错误。 */
    size_t i;                        /* i：同一索引先检查设备标识，后遍历待签名字段。 */

    /* 每一笔签名 POST 都重新向模组读 UTC 和设备身份。 */
    w->received = w->http = 0;       /* 设备查询失败时不要留用前一次请求的状态。 */

    /* 阶段 1｜取得设备身份与时间。通过 io->device 读取 IMEI 和 UTC，再取得随机 nonce。身份变更、时间未就绪或随机源失败时不生成请求。 */
    /* 首次 init 可选用带有限恢复的 DEVICE 查询。后续重试及 complete 沿用普通查询回调。 */
    ret = (first && io->first_device ? io->first_device : io->device)(io->context, w->sign.imei, &w->utc);
#if P4_V217
    w->utc_ms = io->now_ms(io->context);
#endif

    /* 取设备信息失败时保留网络错误，其余转换为链路错，避免签未知设备。 */
    if(ret)
    {
        return ret == P4_ERR_NETWORK ? ret : P4_ERR_LINK;
    }

    /* UTC 早于约定门槛、IMEI 长度非 15，或随机源失败时都不能构造此次签名。 */
    if(w->utc < 1735689600u || strlen(w->sign.imei) != 15)
    {
        /* 设备时间须至少为 2025 年起点，同时获取本次独立的随机数。 */
        return -1;
    }

    for(i = 0; i < 15; ++i)
    {
        /* IMEI 的 15 位都须为十进制数字，任一字符不符就结束签名准备。 */
        if(w->sign.imei[i] < '0' || w->sign.imei[i] > '9')
        {
            return -1;
        }
    }                                /* IMEI 必须由整整十五个十进制数字组成。 */

    /* 已锁定 IMEI 后本次读值若改变，拒绝跨设备沿用同一上传任务。 */
    if(w->imei[0] && strcmp(w->imei, w->sign.imei))
    {
        return -1;
    }

    ret = io->random(io->context, w->sign.random, sizeof(w->sign.random));
#if P4_V217
    if(reconcile && io->ats_tls && ret == -EBUSY)
    {
        /* Only a busy SE can be tried again, before any POST is sent. */
        io->event(io->context, "POST_RANDOM", ret, 1);
        io->sleep_ms(io->context, 10);
        ret = io->random(io->context, w->sign.random, sizeof(w->sign.random));
        io->event(io->context, "POST_RANDOM", ret, 2);
    }
    else if(io->ats_tls && ret)
    {
        io->event(io->context, "POST_RANDOM", ret, 1);
    }
#else
    (void)reconcile;
#endif
    if(ret)
    {
        return -1;
    }

    /* 保存已确认身份，供下一次 POST 比对及组装头字段。 */
    memcpy(w->imei, w->sign.imei, sizeof(w->imei));

    /* 十六个随机字节编码为三十二位十六进制文本。 */
    tohex(w->sign.random, sizeof(w->sign.random), w->sign.nonce);

    /* 板上 newlib-nano 格式化不支持 %llu。模组时间精度为整秒，十进制后附三个零生成协议要求的毫秒文本。
     * 秒值按十进制输出后补三个零，与服务器要求的毫秒单位一致。 */
    n = snprintf(w->sign.timestamp, sizeof(w->sign.timestamp), "%u000", (unsigned int)w->utc);

    /* 毫秒时间戳格式化失败或被截断就退出，不使用残缺签名输入。 */
    if(n <= 0 || (size_t)n >= sizeof(w->sign.timestamp))
    {
        return -1;
    }

    /* 阶段 2｜摘要实际正文。以传入的正文字节数计算 SHA-256，结尾零不参与摘要。失败时返回错误，避免客户端和服务端签名输入不同。 */
    if(!tc_sha256_init(&w->crypto.sha) ||
       !tc_sha256_update(&w->crypto.sha, (const uint8_t *)w->body, strlen(w->body)) ||
       !tc_sha256_final(w->sign.digest, &w->crypto.sha))
    {
        /* 将固定大小的正文摘要写入工作区，密码运算失败就放弃此次构造。 */
        return -1;
    }

    /* 将二进制摘要编码成 HMAC 输入的最后一项。 */
    tohex(w->sign.digest, 32, w->sign.hash);
    parts[0] = "POST";               /* 签名的第一项是大写 HTTP 方法，服务器按相同的文本验证。 */
    parts[1] = path;                 /* 第二项取当前业务路径，让 init 与 complete 的签名区分开。 */
    parts[2] = w->imei;              /* 第三项绑定从 UMA503 读取的 IMEI，签名随设备身份改变。 */
    parts[3] = w->sign.timestamp;    /* 第四项使用已经格式化的 UTC 时间戳，保持与请求头相同。 */
    parts[4] = w->sign.nonce;        /* 第五项加入本次 nonce，即使时间戳相同也能区分两次请求。 */
    parts[5] = w->sign.hash;         /* 最后一项绑定正文摘要，正文不同会改变 HMAC 输入。 */

    /* 阶段 3｜签署六段原文。依次将方法、路径、IMEI、时间戳、nonce 和摘要送入 HMAC，分隔符也是签名的一部分；任一步失败都不能发送 POST。 */
    if(!tc_hmac_set_key(&w->crypto.hmac, key, key_size) || !tc_hmac_init(&w->crypto.hmac))
    {
        /* 准备密钥或初始化 HMAC 失败时不能生成有效请求。 */
        return -1;
    }

    /* 签名原文依约定逐段输入，不创建拼接六个字段所需的大临时字符串。 */
    for(i = 0; i < 6; ++i)
    {
        /* 首字段以外都须成功把换行分隔符送入 HMAC，失败便终止。 */
        if(i && !tc_hmac_update(&w->crypto.hmac, (const uint8_t *)"\n", 1))
        {
            return -1;
        }

        /* 任一签名字段不能送入 HMAC 状态时，当前签名无效。 */
        if(!tc_hmac_update(&w->crypto.hmac, (const uint8_t *)parts[i], strlen(parts[i])))
        {
            /* 输入到 HMAC 的字段长度不包含 C 字符串结尾零。 */
            return -1;
        }
    }

    /* 摘要没有成功收尾就退出，不能构建授权首部。 */
    if(!tc_hmac_final(w->sign.digest, sizeof(w->sign.digest), &w->crypto.hmac))
    {
        return -1;
    }

    /* 将 HMAC 结果转换为请求头使用的小写十六进制文本。 */
    tohex(w->sign.digest, 32, w->sign.signature);

    /* 阶段 4｜导出并清理规格。按 HTTP_META 所需格式写入方法、URL 和请求头，擦除散列及签名暂存；格式化截断作为错误返回。 */
    n = snprintf(w->spec, P4_SPEC_MAX + 1u,
                 "POST\n%s%s\nContent-Type: application/json\r\n"
                 "X-Device-Imei: %s\r\nX-Device-Timestamp: %s\r\n"
                 "X-Device-Nonce: %s\r\nX-Device-Signature: %s\r\n",
                 P4_ORIGIN, path, w->imei, w->sign.timestamp, w->sign.nonce, w->sign.signature);

    /* 成功完成签名计算后清理密码上下文。 */
    memset(&w->crypto, 0, sizeof(w->crypto));

    /* 清除临时 nonce、摘要与签名文本。 */
    memset(&w->sign, 0, sizeof(w->sign));

    /* 请求规格格式化失败或被工作区截断时返回错误，不发送 POST。 */
    if(n <= 0 || (size_t)n > P4_SPEC_MAX)
    {
        return -1;
    }

    return 0;                        /* 元数据及签名准备完成，可进入传输层。 */
}

/**
 * @brief      判断已启动的网络恢复窗口是否耗尽。
 * @param  w   [输入]保存本次重试窗口起点和是否正在等待的工作区。
 * @param  io  [输入]平台设备、随机数、传输、事件及定时回调表。
 * @retval     true 为已到期，false 为尚未开始或仍有余量。
 */
static bool network_expired(const struct p4_work *w, const struct p4_io *io)
{
    /* 单调毫秒计数用无符号差值处理一次回绕。
     * 单调计时的无符号差值可跨过 32 位回绕点。 */
    return w->network_waiting && (uint32_t)(io->now_ms(io->context) - w->network_started) >= P4_NETWORK_WINDOW_MS;
}

/**
 * @brief            签名并经适配层同步提交一笔 JSON POST。
 * @param  w         [输入输出]本次录音上传独占的工作区，不可为空。
 * @param  key       [输入]至少 key_size 字节的设备签名密钥。
 * @param  key_size  [输入]密钥长度，单位字节。
 * @param  io        [输入]平台设备、随机数、传输、事件及定时回调表。
 * @param  path      [输入]要签名的服务端路径。
 * @param  first     [输入]本次签名是否属于此次上传的首次 init。
 * @retval           成功返回 0，构造与 I/O 错误透传，超出预算返回 P4_ERR_LIMIT。
 */
static int signed_post(struct p4_work *w, const uint8_t *key, size_t key_size, const struct p4_io *io,
                       const char *path, bool first, bool reconcile)
{
    /* prepare_post 填好 w->spec。io->request 同步发送 w->body 中的 JSON，回填本次 HTTP 状态和响
     * 应字节数；调用前先检查网络窗口和请求次数。签名之前先获得新设备时间及 nonce，重试不会复用旧
     * 签名。 ret 接收 prepare_post 的签名准备结果，只有成功才调用传输回调。
     */
    int ret = prepare_post(w, key, key_size, io, path, first, reconcile);
    if(ret)                          /* 若签名准备失败，原样返回，不占用一次 HTTP 传输。 */
    {
#if P4_V217
        if(io->ats_tls) io->event(io->context, "POST_PREP", ret, reconcile);
#endif
        return ret;
    }

    w->received = w->http = 0;       /* 不沿用上笔请求的响应长度和状态。 */

    /* 预算检查在交给传输层之前，压住网络恢复和总请求数两个上限。 */
    if(w->requests >= P4_REQUEST_LIMIT || network_expired(w, io))
    {
        return P4_ERR_LIMIT;
    }

    ++w->requests;                   /* 包括失败的实际发送尝试在内共同消耗请求额度。 */
    return io->request(io->context, w->spec, (const uint8_t *)w->body, NULL, strlen(w->body), w->response,
                       P4_RESPONSE_MAX, &w->received,
                       &w->http);    /* POST 以已准备好的内存正文发送，录音分片参数为空。 */
}

/**
 * @brief     按固定录音身份、尺寸与分片提示构造 init 请求体。
 * @param  w  [输入输出]本次录音上传独占的工作区，不可为空。
 * @param  r  [输入]已验证的不可变录音描述。
 * @retval    0 成功，-1 为编码失败或目标空间不足。
 * @note      重试沿用相同源记录和本地 ID，以查询服务器进度。
 */
static int init_body(struct p4_work *w, const struct p4_record *r)
{

    /* 云端先收到文件身份与元数据。录音正文另由 PUT 请求按后端指定的范围上传。 */
    /* n 保存 snprintf 所需的 JSON 字节数；负值或超过工作区均阻止提交 init。 */
    int n = snprintf(w->body, sizeof(w->body),
                     "{\"localFileId\":\"%s\",\"fileMd5\":\"%s\",\"fileSize\":%u,"
                     "\"durationMs\":%u,\"audioFormat\":\"m4a\",\"contentType\":\"audio/mp4\","
                     "\"originalFileName\":\"%s\",\"recordedAt\":\"%s\","
                     "\"partSize\":%u,\"uploadSignVersion\":\"V2\"}",
                     r->local_id, r->sample_md5, (unsigned int)r->size, (unsigned int)r->duration_ms,
                     r->filename, r->recorded_at, (unsigned int)w->part_size);

    /* snprintf 报告所需长度而非已写字节数，达到容量即为截断。 */
    return n <= 0 || (size_t)n >= sizeof(w->body) ? -1 : 0;
}

/**
 * @brief        验证 HTTP 及业务状态，取出服务端结果对象。
 * @param  w     [输入输出]本次录音上传独占的工作区，不可为空。
 * @param  out   [输出]指向 w->response 中 result 对象的视图，下一笔请求复用此缓冲前须用完。
 * @param  done  [输出]是否为 SYNC_SUCCESS。
 * @retval       0 为可识别的同步状态，-1 为 HTTP、JSON 或业务字段异常。
 * @note         先确认 HTTP 为 2xx，再要求业务字段 status 为字符串 "00000"。syncStatus 为 SYNCING 时继续对账，SYNC_SUCCESS 时进入完成校验。
 */
static int result(struct p4_work *w, struct p4_json *out, bool *done)
{

    struct p4_json root;    /* root：根视图借用 w->response，直到下一次请求覆盖它。 */
    char status[24];        /* status：限制业务结果及同步状态的临时文本长度。 */

    /* 先按实际收包长度验证完整文档，再校验根状态、唯一结果对象和同步状态。 */
    if(w->http < 200 || w->http >= 300 || w->received > P4_RESPONSE_MAX ||
       p4_json_document(w->response, w->received, &root) ||
       field_string(root, "status", status, sizeof(status)) || strcmp(status, "00000") ||
       p4_json_get(root, "result", out) != 1 || field_string(*out, "syncStatus", status, sizeof(status)))
    {
        return -1;          /* 顶级结果或嵌套状态缺一项都不接受。 */
    }

    /* 完成标志来自业务结果中的状态，而非 HTTP 状态码。 */
    *done = !strcmp(status, "SYNC_SUCCESS");

    /* 完成以外只接受明确的同步进行中状态。 */
    return *done || !strcmp(status, "SYNCING") ? 0 : -1;
}

/**
 * @brief             记录并交叉检查本次录音的服务端会话和分片上传标识。
 * @param  w          [输入输出]本次录音上传独占的工作区，不可为空。
 * @param  r          [输入]服务端 result 对象。
 * @param  completed  [输入]是否已报告完成。
 * @retval            0 身份一致，-1 为缺失、非法或与已记录值不一致。
 * @note              服务端已完成时允许省略 multipartUploadId，出现时仍须验证。
 * @note              阶段 1 核对同步会话号 → 2 核对分片上传号。
 */
static int identity(struct p4_work *w, struct p4_json r, bool completed)
{
    char value[192];             /* value：标识先解码到临时数组，再校验是否与工作区一致。 */
    struct p4_json upload;       /* upload：仅在响应包含上传标识时借用对应值。 */
    int present;                 /* present：区分字段缺失、找到以及对象读取错误三种结果。 */

    /* 阶段 1｜核对同步会话号。syncSessionId 要写回后续请求，先检查长度与字符，再与任务里已经保存的值比较；不一致即报错。 */
    if(field_string(r, "syncSessionId", value, sizeof(value)) || !safe_text(value))
    {
        return -1;
    }

    /* 已有 session 与服务器本次返回值不同，拒绝跨会话对账。 */
    if(w->session[0] && strcmp(w->session, value))
    {
        return -1;
    }

    /* 首次取得的会话号供随后重新 init 或提交时核实。 */
    strcpy(w->session, value);

    /* 阶段 2｜核对分片上传号。用 multipartUploadId 将分片关联到同一次上传；仅当服务端已报告完成时允许缺项。有效且与缓存一致才保存。 */
    present = p4_json_get(r, "multipartUploadId", &upload);

    /* 已完成的响应允许省略 multipartUploadId，其他情况仍须检查字段。 */
    if(!present && completed)
    {
        return 0;
    }

    /* 上传 ID 必须存在且唯一，能解出非空字符串并通过安全字符检查。 */
    if(present != 1 || p4_json_string(upload, value, sizeof(value)) <= 0 || !safe_text(value))
    {
        /* 字段重复、空串、过长或含不安全字符均不能用于后续提交。 */
        return -1;
    }

    /* 已保存的上传 ID 与回包不一致时终止，防止不同分片会话混用。 */
    if(w->upload[0] && strcmp(w->upload, value))
    {
        return -1;
    }

    strcpy(w->upload, value);    /* 会话与上传号相互配套，复制到同一任务工作区。 */
    return 0;                    /* 服务端回报的身份已满足当前阶段要求。 */
}

/**
 * @brief            检查服务端报告的已上传字节和连续区间边界。
 * @param  r         [输入]服务端 result 对象。
 * @param  size      [输入]源文件总字节数。
 * @param  complete  [输入]true 表示执行完成状态的全长检查。
 * @retval           0 合法，-1 为字段错误、边界越界或完成时长度不符。
 */
static int progress(struct p4_json r, uint32_t size, bool complete)
{
    /* 例如只收到文件尾部时，累计量可以非零而从文件头算起的连续量仍为零。 */
    /* uploadedBytes 是已上传总量，contiguousUploadedBytes 是从文件开头连续上传的字节数。complete
     * 为真时两者都须等于文件总长。 uploaded 是服务器累计接收量，contiguous 是从文件开头无缺口的
     * 已接收量，单位均为字节。
     */
    uint32_t uploaded, contiguous;

    /* 两种进度都须为有效数值，已传不能大于文件，连续已传不能大于已传。 */
    if(field_u32(r, "uploadedBytes", &uploaded) || field_u32(r, "contiguousUploadedBytes", &contiguous) ||
       uploaded > size || contiguous > uploaded)
    {
        /* 连续已传字节不能超过已传总量，总量不能超过源大小。 */
        return -1;
    }

    /* 完成后还要覆盖从首字节到末字节的整个连续区间。 */
    return complete && (uploaded != size || contiguous != size) ? -1 : 0;
}

/**
 * @brief           把分片局部偏移映射到同一份原始文件。
 * @param  context  [输入]持有原始记录和分片基址的 p4_work。
 * @param  offset   [输入]分片内字节偏移。
 * @param  data     [输出]可写 size 字节。
 * @param  size     [输入]请求读取字节数。
 * @retval          0 成功，越界返回 P4_ERR_SOURCE，其余错误来自原始读取回调。
 */
static int part_read(void *context, uint32_t offset, uint8_t *data, unsigned int size)
{
    /* 以减法检查 offset+size，避免无符号加法先溢出。 */
    /* 把服务器指定的片起点加到片内位置，得到原录音的绝对读取地址。 */
    struct p4_work *w = context;    /* w：读取回调的上下文指向产生该分片的工作区。 */

    /* 片内偏移越过片尾或请求长度超出剩余部分时返回源错误。 */
    if(offset > w->part.size || size > w->part.size - offset)
    {
        /* 先比较分片内偏移和剩余空间，避免偏移与长度相加时回绕。 */
        return P4_ERR_SOURCE;
    }

    /* 以服务端下发的分片起点映射到原文件的绝对偏移。 */
    return w->original->read(w->original->source, w->part_offset + offset, data, size);
}

/**
 * @brief          验证全部待传区间，从第一项生成 PUT 元数据及回读窗口。
 * @param  w       [输入输出]本次录音上传独占的工作区，不可为空。
 * @param  r       [输入]已验证的服务端结果视图。
 * @param  record  [输入]完整源记录。
 * @retval         0 可以开始传输，-1 为字段、范围、URL、头部或容量错误。
 * @note           验证所有待传区间后只取首项。将其原文件偏移交给 part_read，长度、预签名 URL 和请求头用于一次 PUT。PUT 成功后重新 init 查询进度。
 * @note           阶段 1 读取缺片列表 → 2 验证全部范围 → 3 借用本轮分片 → 4 生成上传头。
 * @note           区间与头部验证完毕即释放局部栈帧，再进入传输层。
 */
static __attribute__((noinline)) int put_spec(struct p4_work *w, struct p4_json r,
                                              const struct p4_record *record)
{

    /* pending 指向待传数组，part 指向本轮检查的分片，value 用来读取字段或先前分片。 */
    struct p4_json pending, part, value;

    /* number 是片号，offset、length 是本片的偏移与长度。
     * uploaded、contiguous 分别是累计与连续进度，missing 累计待传字节。
     */
    uint32_t number, offset, length, uploaded, contiguous, missing = 0;

    /* n 保存字符串解码结果，found 表示可选字段是否存在，count 为片数；j 遍历当前片，
     * k 回查之前的片。
     */
    int n, found, count, j, k;
    size_t used, i;                 /* used 是请求规格已写字节数，i 是逐字节检查 URL 的游标。 */

    /* 阶段 1｜读取缺片列表。pendingParts、已上传字节和连续边界都来自同一份 init 应答，字段缺失或类型不对立即拒绝。 */
    if(p4_json_get(r, "pendingParts", &pending) != 1 || (count = p4_json_array(pending, NULL)) <= 0 ||
       field_u32(r, "uploadedBytes", &uploaded) || field_u32(r, "contiguousUploadedBytes", &contiguous))
    {
        /* 未取得完整的待传列表和两种进度数据时禁止猜测范围。 */
        return -1;
    }

    /* 阶段 2｜验证全部范围。比较服务端给出的每一对区间，禁止越界、重复或重叠；本地 part_size 只是建议值，不可作为读取边界。 */
    for(j = 0; j < count; ++j)      /* 检查每个公告区间，即使本轮只实际发送第一项。 */
    {
        /* 每个待传项必须可读、片号 1～10000、起点在文件内且不回退到连续进度之前；
         * 首片与偏移零相互对应。
         * 长度须为正且不越文件末端，累计待传量也不能超过总文件长度。
         * 第一片当且仅当起始偏移为零。 */
        if(p4_json_at(pending, j, &part) || field_u32(part, "partNumber", &number) || !number ||
           number > 10000u || field_u32(part, "offset", &offset) || offset >= record->size ||
           ((number == 1u) != (offset == 0u)) ||
           offset < contiguous || field_u32(part, "length", &length) || !length ||
           length > record->size - offset || length > record->size - missing)
        {
            return -1;
        }

        missing += length;          /* 经过减法上限检查后才累计缺失字节。 */

        /* 将当前片与此前所有片逐对比较；所需 RAM 恒定，耗时随片数增长。 */
        for(k = 0; k < j; ++k)
        {
            /* 暂存前一待传片的编号、起点和长度。 */
            uint32_t previous, previous_offset, previous_length;

            /* 前一条目的片号、偏移和长度必须可读；
             * 片号重复或片号顺序对应的字节范围重叠时拒绝整个清单。
             */
            if(p4_json_at(pending, k, &value) || field_u32(value, "partNumber", &previous) ||
               field_u32(value, "offset", &previous_offset) || field_u32(value, "length", &previous_length) ||
               previous == number || (previous < number && previous_offset + previous_length > offset) ||
               (previous > number && offset + length > previous_offset))
            {
                /* 编号相同或顺序与区间不一致，以及重叠的范围都不接受。 */
                return -1;
            }
        }
    }

    /* 阶段 3｜借用本轮分片。总量核验通过才选首片，通过 part_read 将局部偏移映射回原录音，并核对 HTTPS URL；出错不会发出这次 PUT。 */
#if P4_V220_RECOVERY
    /* The guarded path accepts only a complete, unambiguous missing map. */
    if (uploaded > record->size || missing != record->size - uploaded) return -1;
#endif
    if(uploaded > record->size || missing > record->size - uploaded || p4_json_at(pending, 0, &part) ||
       field_u32(part, "offset", &w->part_offset) || field_u32(part, "length", &length) ||
       p4_json_get(part, "url", &value) != 1)
    {
        return -1;                  /* 当前第一片要同时提供长度和可用的 URL 字段。 */
    }

    w->original = record;           /* 保存真实源描述供 part_read 映射读取。 */
    w->part     = *record;          /* 复制元数据，再仅改变属于分片的数据源、读回调和范围。 */

    /* 把分片读操作改为带起点映射的局部窗口，元数据仍来自原记录。 */
    w->part.source = w;             /* 让读取回调取得本轮工作区，其中保存原录音描述和分片起点。 */
    w->part.read   = part_read;     /* 每次取块由 part_read 把片内偏移换算成原录音的绝对偏移。 */

    /* 此次 PUT 只读服务器指定的 length 字节，越过该范围不能进入本片。 */
    w->part.size   = length;
    memcpy(w->spec, "PUT\n", 4);    /* 元数据以方法行开始，URL 将紧随换行写入。 */

    /* URL 直接解到方法行之后，保留服务端签发的内容。 */
    n = p4_json_string(value, w->spec + 4, P4_SPEC_MAX + 1u - 4u);

    /* 预签地址须足够长且有 https:// 前缀，否则不下发 PUT。 */
    if(n < 10 || strncmp(w->spec + 4, "https://", 8))
    {
        return -1;
    }

    /* 已用字节为方法行四字节与已解码 URL 长度之和。 */
    used = 4u + (size_t)n;
    for(i = 4; i < used; ++i)
    {
        /* URL 出现空白、控制符或非可打印字节时拒绝，以免改变请求规格的行结构。 */
        if((unsigned char)w->spec[i] <= 32 || (unsigned char)w->spec[i] >= 127)
        {
            return -1;
        }
    }                               /* 排除空格、控制字节及非 ASCII，防止规格中插入额外行。 */

    /* 规格缓冲剩余空间不足以追加分隔符时退出，防止构造半截请求。 */
    if(used + 2u > P4_SPEC_MAX)
    {
        return -1;
    }

    w->spec[used++] = '\n';         /* 方法、URL 与后面的 HTTP 头以换行分隔。 */

    /* 阶段 4｜生成上传头。优先采用分片自身的 headers，其次兼容 uploadHeaders，均没有才用默认头。无效字段或缓冲截断交给引擎报协议错误。 */
    found = p4_json_get(part, "headers", &value);

    /* 分片未提供 headers 时读取该片的 uploadHeaders。 */
    if(!found)
    {
        found = p4_json_get(part, "uploadHeaders", &value);
    }

    /* 分片没有指定时才查结果对象上的公共 uploadHeaders。 */
    if(!found)
    {
        found = p4_json_get(r, "uploadHeaders", &value);
    }

    /* 附加头字段查找返回负值表示 JSON 数据有误，不能当作缺省首部。 */
    if(found < 0)
    {
        return -1;
    }

    /* 长度包含末尾空字符。URL 已写入 spec，剩余区域仅交给请求头，不再覆盖服务端响应缓冲。 */
    size_t available = P4_SPEC_MAX + 1u - used;
    if(found)                       /* 找到附加头对象才序列化，缺省时保留基础请求规格。 */
    {
        /* 找到头字段时逐个检查后下发，不存在则使用二进制默认类型。 */
        n = p4_json_headers(value, w->spec + used, available);
    }
    else
    {
        /* 无服务器附加头时提供二进制正文类型。 */
        n = snprintf(w->spec + used, available, "Content-Type: application/octet-stream\r\n");
    }

    /* 校验转换或格式化返回值，避免把部分头传给从机。 */
    return n < 0 || (size_t)n >= available ? -1 : 0;
}

/**
 * @brief     分块回读整份录音并核对预期 SHA-256。
 * @param  w  [输入输出]本次录音上传独占的工作区，不可为空。
 * @param  r  [输入]提供大小、预期摘要和随机位置回读的记录。
 * @retval    0 摘要一致，P4_ERR_SOURCE 表示读源、摘要运算或比对失败。
 * @note      复用请求体缓冲作读块，调用后须重建待发的 JSON。
 * @note      阶段 1 建立 → 2 分段读取并累计摘要 → 3 比对源内容与声明摘要。
 */
/* 普通构建用 TinyCrypt 从偏移零读取整份录音。诊断构建另选上方硬件或软件实现。 */
#if !P4_SHA_LIVE && !P4_SHA_RELEASE
static int verify_source(struct p4_work *w, const struct p4_record *r, const char *stage)
{
    uint32_t offset = 0;                       /* 只在整块读取和散列成功后推进。 */
    int ret = P4_ERR_SOURCE;
#if P4_SOURCE_TIMING
    uint32_t read_cycles = 0, sha_cycles = 0, reads = 0, updates = 0;
    const char *failure = "sha_init";
    const uint32_t wall_start = k_cycle_get_32();
    uint32_t start = k_cycle_get_32();
    bool ok = tc_sha256_init(&w->crypto.sha);
    sha_cycles = k_cycle_get_32() - start;
    if(!ok)
#else
    (void)stage;

    /* 阶段 1｜建立。SHA256 上下文 -SHA-256 状态无法初始化时不能证明录音内容，按源失败退出。 */
    if(!tc_sha256_init(&w->crypto.sha))
#endif
    {
        goto report;
    }

    /* 阶段 2｜分段读取并累计摘要。按照可重复定位的源接口从零读至文件末尾，整个遍历只复用一块固定长度缓存。 */
    for(offset = 0; offset < r->size;)
    {
        uint32_t length = r->size - offset;    /* 先计算距文件末尾尚余多少字节。 */

        /* 剩余文件长度超过工作缓冲容量时本轮只读一缓冲，末段按实际余量。 */
        if(length > sizeof(w->body))
        {
            length = sizeof(w->body);          /* 每次只读取工作区正文缓存可以容纳的一段。 */
        }

        /* 源回调读失败或散列更新失败均使摘要失去意义，停止校验源文件。 */
#if P4_SOURCE_TIMING
        ++reads;
        start = k_cycle_get_32();
        int read_ret = r->read(r->source, offset, (uint8_t *)w->body, length);
        const uint32_t after_read = k_cycle_get_32();
        read_cycles += after_read - start;
        if(read_ret)
        {
            failure = "read";
            goto report;
        }
        ++updates;
        start = k_cycle_get_32();
        ok = tc_sha256_update(&w->crypto.sha, (const uint8_t *)w->body, length);
        sha_cycles += k_cycle_get_32() - start;
        if(!ok)
        {
            failure = "sha_update";
            goto report;
        }
#else
        if(r->read(r->source, offset, (uint8_t *)w->body, length) ||
           !tc_sha256_update(&w->crypto.sha, (const uint8_t *)w->body, length))
        {
            goto report;
        }
#endif

        offset += length;                      /* 完整读出并参与哈希后再推进。 */
    }

    /* 阶段 3｜比对源内容与声明摘要。摘要收尾失败时不能比较录音哈希，返回源错误。 */
#if P4_SOURCE_TIMING
    start = k_cycle_get_32();
    ok = tc_sha256_final(w->sign.digest, &w->crypto.sha);
    sha_cycles += k_cycle_get_32() - start;
    failure = "sha_final";
    if(!ok)
#else
    if(!tc_sha256_final(w->sign.digest, &w->crypto.sha))
#endif
    {
        goto report;
    }

    /* 将摘要转为与元数据形式一致的小写十六进制。 */
    tohex(w->sign.digest, sizeof(w->sign.digest), w->sign.hash);

    /* 全文件哈希必须与录音描述中的预期值一致。 */
    ret = strcmp(w->sign.hash, r->sha256) ? P4_ERR_SOURCE : 0;
#if P4_SOURCE_TIMING
    failure = ret ? "digest" : "none";
#endif
report:
#if P4_SOURCE_TIMING
    {
        const uint32_t wall = k_cycle_get_32() - wall_start;
        printk("P4VERIFY id=%s stage=%s rc=%d at=%s bytes=%u block=%u reads=%u updates=%u "
               "hz=%u wall=%u nor=%u sha=%u other=%u\n",
               r->local_id, stage, ret, failure, (unsigned int)offset, (unsigned int)sizeof(w->body),
               reads, updates, (unsigned int)sys_clock_hw_cycles_per_sec(), wall, read_cycles,
               sha_cycles, wall - read_cycles - sha_cycles);
    }
#endif
    return ret;
}
#endif

/**
 * @brief        将适配层错误和 HTTP 状态映射到业务重试策略。
 * @param  ret   [输入]适配层返回值。
 * @param  http  [输入]HTTP 状态，0 表示未获得状态。
 * @param  put   [输入]是否为预签名 PUT。
 * @retval       0 为 2xx 成功，其余为 p4_error 分类。
 * @note         PUT 403 可通过重新 init 换取 URL；签名 POST 的 401/403 按鉴权失败处理。
 */
static int request_error(int ret, unsigned int http, bool put)
{
    /* 先处理源读取、CRC、DMA 和清理故障，HTTP 2xx 不能覆盖这些错误。 */
    if(ret && ret != P4_ERR_NETWORK && ret != P4_ERR_HTTP)
    {
        /* 已知 P4 错误按类别透传，其他接口返回归为本地错误。 */
        return ret <= P4_ERR_NETWORK && ret >= P4_ERR_HTTP ? ret : P4_ERR_LOCAL;
    }

    if(ret == P4_ERR_NETWORK)    /* 底层已给出网络错误时保持该分类，交给调用层的重试策略。 */
    {
        return ret;
    }

    /* 408、429、5xx 及 PUT 的 403 归入可重试网络类；其他 HTTP 错误保留自身分类。 */
    if(http == 408 || http == 429 || (http >= 500 && http <= 599) || (put && http == 403))
    {
        /* 这些服务状态可通过重新 init 查询下一步，PUT 403 也可据此取得新授权。 */
        return P4_ERR_NETWORK;
    }

    /* 未命中 PUT 可以刷新授权的特例时，401 和 403 按鉴权故障处理。 */
    if(http == 401 || http == 403)
    {
        return P4_ERR_AUTH;
    }

    /* 其他非 2xx 或传输返回非零都报告 HTTP 错误。 */
    return ret || http < 200 || http >= 300 ? P4_ERR_HTTP : 0;
}

/**
 * @brief            核对不可变录音，按服务端进度执行 init、分片 PUT 和 complete。
 * @param  w         [输入输出]本次录音上传独占的工作区，不可为空。
 * @param  spec      [输出暂存]本次调用独占的请求规格缓冲，至少 P4_SPEC_MAX + 1 字节。
 * @param  r         [输入]整个调用期间可重复按偏移读取的录音描述。
 * @param  key       [输入]至少 key_size 字节的设备签名密钥。
 * @param  key_size  [输入]密钥长度，单位字节。
 * @param  io        [输入]平台设备、随机数、传输、事件及定时回调表。
 * @retval           0 为服务端完成且源摘要再次校验通过，负 P4_ERR_* 表示失败类别。
 * @note             板间组 ACK 表示本组处理结果，HTTP 2xx 表示该 HTTP 请求被接受。这里用同一 localFileId 的 init 对账；业务确认完成且复核源摘要后才返回成功。
 * @note             由 shell_p4upload 交付已打开的源和同步回调。依据 A：P4_INIT_PATH、P4_COMPLETE_PATH、io->request、verify_source。
 * @note             阶段 1 核验源与平台接口 → 2 查询服务端会话 → 3 对比实际进度 → 4 上传一个缺失分片
 *                   → 5 提交完整录音 → 6 按错误类别退避 → 7 核实最终源摘要 → 8 上报失败阶段。
 */
int p4_upload_run(struct p4_work *w, char spec[P4_SPEC_MAX + 1], const struct p4_record *r,
                  const uint8_t *key, size_t key_size, const struct p4_io *io)
{

    /* 板端上传从可重复读取的录音源开始，经初次查询、发送缺片、再次对账和提交完成。 */
    /* res 引用 init 或 complete 的结果对象，pending 引用其中的待传分片数组。 */
    struct p4_json res, pending;

    /* done 表示云端完成，await_progress 表示前次 PUT 需要用 init 核验进展。 */
#if P4_V217
    uint32_t pending_end = 0;
#if P4_V220_RECOVERY
    bool retry_empty = false;
#endif
#endif
    bool done, await_progress = false;
#if P4_V220_RESPONSE_LOSS
    bool loss_fired = false;
#endif
    bool first_init            = true;   /* 仅本次上传的首次 init 可选用启动恢复入口。 */

    /* uploaded、contiguous 保存本次累计与连续进度；high、high_contiguous 保存两者的历史最高值，
     * 用于识别回退。
     */
    uint32_t uploaded = 0, contiguous = 0, high = 0, high_contiguous = 0;

    unsigned int retries = 0;           /* retries：计数无进展与明确可重试 HTTP 状态的恢复次数。 */

    /* ret 保留任务最终结果；count 是待传片数，n 是 JSON 字段查询或正文格式化的结果。 */
    int ret              = P4_ERR_SOURCE, count, n;
    const char *stage    = "SOURCE";    /* stage：在发任何请求前，失败事件归于源验证阶段。 */

    /* 阶段 1｜核验源与平台接口。先检查回调和不可变身份，再由 verify_source 校验全文件摘要，任何源错误都在发起 init 前上报。 */
    if(!w || !spec || !io || !io->device || !io->random || !io->request || !io->event || !io->sleep_ms || !io->now_ms)
    {
        return P4_ERR_LOCAL;            /* 核心回调不全时连事件上报也不一定可用。 */
    }

    /* 开始一个新业务任务，清除上一任务缓存的身份及重试计数。 */
    memset(w, 0, sizeof(*w));
    w->spec = spec;

    /* 源需非空且可重读，长度在有符号文件定位范围内；同时检查签名密钥、字符串与分片提示。 */
    if(!r || !r->read || !r->size || r->size > 0x7fffffffu || !key || !key_size || !safe_text(r->local_id) ||
       !safe_text(r->filename) || !safe_text(r->recorded_at) || !safe_text(r->sample_md5) ||
       strlen(r->sample_md5) != 32 || !r->sha256 || strlen(r->sha256) != 64 || r->part_size > P4_PART_SIZE)
    {
        goto fail;                      /* 本地元数据不能满足上传约定时，报告当前失败阶段。 */
    }

    /* 选定该录音的分片提示并校验完整源文件，成功后才进入网络阶段。 */
    w->part_size = r->part_size ? r->part_size : P4_PART_SIZE;

#if P4_SOURCE_TIMING && !P4_SHA_LIVE && !P4_SHA_RELEASE
    source_clock_control();
#endif
    if((ret = verify_source(w, r, stage)))     /* 首次读源或摘要校验失败时直接进 fail，不调用 init。 */
    {
        goto fail;                      /* 发起任何网络请求之前先校验源全文。 */
    }

    /* 源摘要已核实，通知上层录音实际长度。 */
    io->event(io->context, stage, 0, r->size);
#if P4_V220_RECOVERY
    stage = "SOURCE_BIND";
    if ((ret = p4_checkpoint_open(w, r))) goto fail;
#endif

    /* 阶段 2｜查询服务端会话。每轮签名 POST init 都用同一 localFileId。先验证返回会话、长度及进度，再决定服务器究竟还缺哪段；超出窗口则停止新请求。
     * 每轮 init 决定当前是查询完成、继续 PUT，还是提交。 */
    for(;;)
    {
        /* 已经进入传输的请求由其自身超时和清理处理；窗口到期后禁止启动新请求。 */
        if(network_expired(w, io))
        {
            stage = "NETWORK_LIMIT";
            ret   = P4_ERR_LIMIT;
            goto fail;                  /* 若此前启动的网络恢复窗口耗尽，直接以限额结束。 */
        }

        /* 每一轮从同 ID 的 init 开始，含首次上传和故障后对账。 */
        stage = "INIT";

        /* init 请求体构造失败转本地错误并结束，不能发送不完整的元数据。 */
        if(init_body(w, r))
        {
            ret = P4_ERR_LOCAL;

            /* init 请求体无法完整放入缓存时属于本地构造故障。 */
            goto fail;
        }

        /* 进入签名前消费首次标记。后续对账沿用常规查询，即使本次签名准备失败也不恢复标记。 */
        const bool first = first_init;
        first_init       = false;
        ret              = signed_post(w, key, key_size, io, P4_INIT_PATH, first,
#if P4_V217
                                       pending_end != 0
#else
                                       false
#endif
                                       );

        /* 签名 POST 的鉴权处理和预签名 PUT 不同。 */
#if P4_V220_DONE_RESYNC
        if(ret == P4_INIT_RESYNCED) {
            /* Only a previously committed DONE record can use the fresh link.
             * A second error is terminal, including ordinary network errors. */
            ret = P4_ERR_LINK;
            if(!first || w->requests != 1 || w->durable.current.phase != P4_DONE ||
               w->http || w->received)
                goto fail;
            io->event(io->context, "INIT_RESYNC", ret, 1);
            ret = signed_post(w, key, key_size, io, P4_INIT_PATH, false, false);
            if(ret == P4_INIT_RESYNCED) ret = P4_ERR_LINK;
            ret = request_error(ret, w->http, false);
            if(ret) goto fail;
        }
        else
#endif
        ret = request_error(ret, w->http, false);

        /* init 传输或 HTTP 分类出错时转 retry，由统一策略决定是否还有预算。 */
        if(ret)
        {
            goto retry;                 /* 只让下面的公共恢复入口处理已分类的错误。 */
        }

        ret = P4_ERR_PROTOCOL;          /* 下面的解析和一致性失败都报告协议错误。 */

        /* 先验证服务端会话、长度和进度，再读取其是否还需要上传分片。 */
        if(result(w, &res, &done) || identity(w, res, done) || progress(res, r->size, done) ||
           field_u32(res, "uploadedBytes", &uploaded) ||
           field_u32(res, "contiguousUploadedBytes", &contiguous) || uploaded < high ||
           contiguous < high_contiguous)
        {
            goto fail;                  /* 拒绝同会话累计或连续已传字节倒退。 */
        }

        /* 记录已经通过业务字段和单调进度检查的 init 响应。 */
        io->event(io->context, stage, (int)w->http, w->received);

        /* 是否仍有待传片决定下一阶段。 */
        n = p4_json_get(res, "pendingParts", &pending);

        /* pendingParts 查找出错，或未完成却没有该唯一字段时，按协议错误退出。 */
        if(n < 0 || (!done && n != 1))
        {
            goto fail;                  /* 仍在上传时必须存在待传数组，已完成时允许省略。 */
        }

        /* 已完成时允许不提供数组，否则按实际项数判断。 */
        count = n ? p4_json_array(pending, NULL) : 0;

        /* 待传数组无效，或服务端声称完成却仍列出待传项，均拒绝该状态。 */
        if(count < 0 || (done && count))
        {
            goto fail;                  /* 声称已完成的服务器不应再列出待传片。 */
        }

        /* 进度回调在本轮 init 数据通过检查后执行。回调拒绝时转统一失败收尾，避免继续送 PUT。 */
        if(io->init_progress)
        {
            int progress_ret = io->init_progress(io->context, uploaded, contiguous, r->size, count, done);
            if(progress_ret)
            {
                stage = "INIT_PROGRESS";
                ret = progress_ret;
                goto fail;
            }
        }

#if P4_V218_MEASURE
        if (!io->reconcile_only &&
            (done || (first ? (uploaded || contiguous || count != 1) :
                              (uploaded != r->size || contiguous != r->size || count)))) {
            stage = "V218_INIT";
            ret = P4_ERR_PROTOCOL;
            goto fail;
        }
#endif
#if P4_V217
#if P4_V220_RECOVERY
        struct p4_checkpoint *intent = &w->durable.current;
        stage = "INIT_BIND";
        if ((ret = p4_checkpoint_authority(w, done))) goto fail;
        stage = "PUT_UNCONFIRMED";
        ret = P4_ERR_RECONCILE;
        if (intent->phase == P4_BOUND && (uploaded || contiguous || done)) goto fail;
        if (intent->phase == P4_DONE && !done) goto fail;
        if (intent->phase == P4_COMPLETE_INTENT && !done) {
            stage = "COMPLETE_UNCONFIRMED";
            goto fail;
        }
        if (intent->phase == P4_PUT_INTENT && contiguous < intent->end &&
            !(retry_empty && contiguous == intent->start && uploaded == contiguous)) goto fail;
        ret = P4_ERR_PROTOCOL;
#endif
        if(io->reconcile_only && (count || uploaded != r->size || contiguous != r->size))
        {
            stage = "PUT_UNCONFIRMED";
            ret = P4_ERR_RECONCILE;
            goto fail;
        }
#endif
        /* 服务器已确认完成时直接作最终验源，避免重复 PUT 或 complete。 */
        if(done)
        {
            goto success;
        }

        /* 阶段 3｜对比实际进度。只用服务端返回的字节进度恢复重试预算，PUT 返回成功也不提前推进。无进展的下一轮按有界策略退避。 */
#if P4_V217
        /* Require positive coverage of the last transmitted interval. A
         * different pending URL or unrelated progress cannot authorize replay. */
        if(pending_end && contiguous < pending_end)
        {
            stage = "PUT_UNCONFIRMED";
            ret = P4_ERR_RECONCILE;
            goto fail;
        }
        pending_end = 0;
#endif
        if(uploaded > high || contiguous > high_contiguous)
        {
            retries            = 0;     /* 真实进展重新给予有限次数的重试预算。 */

            /* 结束此前由于无网络响应而启动的等待窗口。 */
            w->network_waiting = false;
            w->network_retries = 0;     /* 下次暂不可达时从最短退避间隔重新开始。 */
        }
        else if(await_progress)
        {
            /* 上次成功 PUT 后服务器仍无进展，消耗独立的有界重试次数。 */
            await_progress = false;     /* 同一个已成功 PUT 只记一次无进展事件。 */

            /* 使本次无进展进入允许重试类别。 */
            ret            = P4_ERR_NETWORK;

            /* 通过独立阶段名进入有界次数策略，避免启动无响应时限。 */
            stage          = "NO_PROGRESS";
            goto retry;                 /* 重试前仍按统一的请求总数及退避预算检查。 */
        }

        /* 保存上次确认的总上传字节数，与下一次 init 的 uploaded 比较。 */
        high            = uploaded;

        /* 单独保留从文件头连续确认的长度；中间有缺片时它可能小于总上传量。 */
        high_contiguous = contiguous;
        await_progress  = false;        /* 下次 PUT 成功后才重新要求进度必须增长。 */

        /* 阶段 4｜上传一个缺失分片。put_spec 先核对全部缺片区间，再把第一片映射回原始录音。完成一次 PUT 后重新 init；记录在本地的字节数不能代替服务端确认。 */
        if(count)
        {
            stage = "PUT_PREPARE";      /* 将范围或 URL 的错误归入分片准备阶段。 */

            /* 待传片号、范围、地址或附加头未通过 put_spec 时不发送本片。 */
            if(put_spec(w, res, r))
            {
                goto fail;              /* 先验证服务器返回的每个区间，再准备本次第一片。 */
            }

            /* 报告即将回读的真实文件偏移和分片长度。 */
            io->event(io->context, "PART_RANGE", (int)w->part_offset, w->part.size);
#if P4_V218_MEASURE
            if (!first || w->part_offset || w->part.size != r->size) {
                ret = P4_ERR_PROTOCOL;
                goto fail;
            }
#endif
            stage = "PUT";              /* 后面 I/O 失败将明确属于正文上传步骤。 */

            /* 已耗尽本轮网络时间预算时转 LIMIT 错误，不能继续占用 PUT 次数。 */
            if(network_expired(w, io))
            {
                stage = "NETWORK_LIMIT";
                ret   = P4_ERR_LIMIT;
                goto fail;              /* 长时间准备分片后，实际发送前须再次检查网络期限。 */
            }

            /* 已达请求次数上限时立即退出，不再启动本片 HTTP 请求。 */
            if(w->requests >= P4_REQUEST_LIMIT)
            {
                ret = P4_ERR_LIMIT;
                goto fail;              /* 达到请求总数限制时不再尝试一笔 PUT。 */
            }

#if P4_V220_RECOVERY
            if (w->part_offset != contiguous || uploaded != contiguous ||
                (retry_empty && w->part_offset == intent->start &&
                 w->part.size != intent->end - intent->start)) {
                stage = "PUT_UNCONFIRMED";
                ret = P4_ERR_RECONCILE;
                goto fail;
            }
            retry_empty = false;
            stage = "PUT_CHECKPOINT";
            if ((ret = p4_checkpoint_save(w, P4_PUT_INTENT, w->part_offset,
                                          w->part_offset + w->part.size))) goto fail;
            stage = "PUT";
#endif
            ++w->requests;              /* 此次 PUT 与其他业务请求共用总上限。 */

            /* 清除前一次 init 的响应元信息，以便判断本次是否真正收到 HTTP。 新请求先清已收正文长
             * 度和 HTTP 状态码，传输失败时不沿用上次的响应。
             */
            w->received = w->http = 0;

            /* 传输层按需回读所选分片，不将整片载入 RAM。 */
            ret = io->request(io->context, w->spec, NULL, &w->part, w->part.size, w->response, P4_RESPONSE_MAX,
                              &w->received, &w->http);
#if P4_V220_RESPONSE_LOSS
            ret = p4_loss_after_success(w, r, io, ret, true, &loss_fired);
#endif

            /* 记录本片结果和起点，便于对应服务端进度。 */
            io->event(io->context, stage, ret ? ret : (int)w->http, w->part_offset);
#if P4_V218_MEASURE
            if (ret) goto fail; /* Leave ambiguous delivery to the separate POST-only command. */
#endif

            /* 只有 PUT 的 403 可作为获取新的预签名 URL 的理由。 */
#if P4_V217
#if P4_V220_RECOVERY
            if (ret == P4_ERR_OPEN_TIMEOUT && io->ats_tls) {
                retry_empty = true;
                ret = P4_ERR_NETWORK;
                goto retry;
            }
            if (!io->ats_tls && ret != P4_ERR_QUARANTINE) {
                pending_end = intent->end;
                if (ret || w->http < 200 || w->http >= 300) {
                    io->event(io->context, "PUT_RECONCILE", ret, pending_end);
                    if (ret && ret != P4_ERR_NETWORK && ret != P4_ERR_HTTP) goto fail;
                    continue;
                }
            }
#endif
            if(ret == P4_ERR_QUARANTINE)
                goto fail;
            if(ret == P4_ERR_RECONCILE || (io->ats_tls && !ret && w->http >= 200 && w->http < 300))
            {
                pending_end = w->part_offset + w->part.size;
                if(ret)
                {
                    io->event(io->context, "PUT_RECONCILE", ret, pending_end);
                    continue;
                }
            }
#endif
            ret = request_error(ret, w->http, true);

            /* PUT 失败先经 request_error 分类，再转统一重试或终止分支。 */
            if(ret)
            {
                /* 通过公共恢复入口处理 PUT 处的网络或 HTTP 结果。 */
                goto retry;
            }

            /* 需要下一次 init 的进度确认才能接受这个 PUT 的业务结果。 */
            await_progress = true;
            continue;                   /* 返回 init；是否写到服务器只以新的对账为准。 */
        }

        /* 阶段 5｜提交完整录音。缺片列表为空还要验证连续覆盖和源摘要，再对本次会话签名 complete。响应丢失继续对账，不能直接报告成功。 */
        stage = "COMPLETE_PREFLIGHT";

        /* 完成前连续进度与总进度须覆盖整份录音，未满足即停止。 */
        if(progress(res, r->size, true))
        {
            /* 即使没有待传项，提交前也要确认服务端连续收到整份文件。 */
            goto fail;
        }

        /* complete 前再次核对录音来源和摘要，源发生变化时禁止最终提交。 */
        if((ret = verify_source(w, r, stage)))
        {
            goto fail;                  /* 再次计算全文摘要，防止校验后源内容发生变化。 */
        }

        /* 提交 body 使用已验证后固定下来的会话和上传标识。 */
        /* 本协议的 complete 请求以这两个标识关联已上传内容，正文在先前 PUT 阶段已发送。 */
        n = snprintf(w->body, sizeof(w->body), "{\"syncSessionId\":\"%s\",\"multipartUploadId\":\"%s\"}",
                     w->session, w->upload);

        /* 完成请求体格式化失败或被截断时返回本地错，不发送 complete。 */
        if(n <= 0 || (size_t)n >= sizeof(w->body))
        {
            ret = P4_ERR_LOCAL;
            goto fail;                  /* 标识组合后的 JSON 若截断，不能向云端提交。 */
        }

        stage = "COMPLETE";             /* 使提交失败和之前的本地校验失败可区分。 */

        /* complete 同样取新时间及 nonce，并对提交正文签名。 */
#if P4_V220_RECOVERY
        if ((ret = p4_checkpoint_save(w, P4_COMPLETE_INTENT, 0, r->size))) goto fail;
#endif
        ret = signed_post(w, key, key_size, io, P4_COMPLETE_PATH, false, false);
#if P4_V220_RESPONSE_LOSS
        ret = p4_loss_after_success(w, r, io, ret, false, &loss_fired);
#endif

        /* complete 的 401/403 按设备鉴权失败分类。 */
        ret = request_error(ret, w->http, false);

        /* complete 请求出错通过统一重试分支重新对账，避免盲目重复确认。 */
        if(ret)
        {
            goto retry;                 /* 请求结果不明确时仍先回到 init 对账。 */
        }

        ret = P4_ERR_PROTOCOL;          /* 对端发回的完成声明接下来要按实际字段再次验证。 */

        /* 回包须可解析、声明完成、身份与当前任务一致，并同时满足全量进度约束。 */
        if(result(w, &res, &done) || !done || identity(w, res, true) || progress(res, r->size, true))
        {
            goto fail;                  /* 完成回复必须确认成功，并与记忆的身份及全长相符。 */
        }

        /* 完成后可选的待传列表仍须排除重复或非法值。 */
        n = p4_json_get(res, "pendingParts", &pending);

        /* pendingParts 无法查询，或存在却不是空数组时，不能认定最终完成。 */
        if(n < 0 || (n && p4_json_array(pending, NULL) != 0))
        {
            goto fail;                  /* 如果回复包含待传列表，列表必须为空。 */
        }

        /* 记录已核对的服务端完成结果，随后还要验源。 */
#if P4_V218_MEASURE
        p218_confirm();
#endif
        io->event(io->context, stage, (int)w->http, w->received);
        goto success;                   /* 所有成功出口统一再计算源的最终摘要。 */
    retry:
#if P4_V218_MEASURE
        if (!io->reconcile_only) goto fail;
#endif

        /* 阶段 6｜按错误类别退避。只对可恢复网络状态退避。无 HTTP 状态受网络时间窗约束；有 HTTP 响应但无进度则受次数约束，耗尽后转失败出口。 */
        if(ret != P4_ERR_NETWORK)
        {
            goto fail;
        }

        /* 记录失败发生的阶段和最近 HTTP 状态。 */
        io->event(io->context, stage, ret, w->http);

        /* 准备重试时若请求总次数已达上限，直接返回 LIMIT。 */
        if(w->requests >= P4_REQUEST_LIMIT)
        {
            ret = P4_ERR_LIMIT;
            goto fail;                  /* 已耗尽总请求数时，不能以任何恢复政策继续。 */
        }

        /* 未得到 HTTP 状态时按首次失联起点计时。没有字节进展的 init 成功不能重置窗口，以免 PUT 或 complete 持续失败却一直续期。 */
        if(!w->http && strcmp(stage, "NO_PROGRESS"))
        {
            /* 单调毫秒时钟用于计算窗口内余量和本轮等待时间。 */
            uint32_t now = io->now_ms(io->context), elapsed, delay;

            if(!w->network_waiting)     /* 第一次进入网络等待才登记起点，后续重试沿用同一时间窗。 */
            {
                /* 开始一段无 HTTP 响应的恢复等待。 */
                w->network_waiting = true;

                /* 只在首个无 HTTP 结果的故障处记起点，无进展的 init 不续期。 */
                w->network_started = now;
            }

            /* 无符号差值计算本轮持续失联的时间，包括计数回绕。 */
            elapsed = (uint32_t)(now - w->network_started);

            /* 从首次等待起已到窗口上限，停止本轮重试并报告 LIMIT。 */
            if(elapsed >= P4_NETWORK_WINDOW_MS)
            {
                stage = "NETWORK_LIMIT";
                ret   = P4_ERR_LIMIT;
                goto fail;              /* 全部窗口已用完，返回单独的网络限额阶段。 */
            }

            /* 等待间隔依次为 1、2、4、8 秒，随后封顶 10 秒。 */
            delay = w->network_retries < 4u ? 1000u << w->network_retries : P4_NETWORK_BACKOFF_MAX_MS;

            /* 退避时间超过剩余窗口时只等待剩余毫秒，防止休眠跨过网络预算。 */
            if(delay > P4_NETWORK_WINDOW_MS - elapsed)
            {
                /* 临近窗口结束时缩短最后一次睡眠，避免超出剩余预算。 */
                delay = P4_NETWORK_WINDOW_MS - elapsed;
            }

            /* 无响应重试单独计次，不消耗 HTTP 类的次数额度。 */
            ++w->network_retries;

            /* 事件中同时报告失联重试次数和窗口剩余毫秒。 */
            io->event(io->context, "NETWORK_WAIT", w->network_retries, P4_NETWORK_WINDOW_MS - elapsed);

            /* 报告下次 init 前实际需要休眠多久。 */
            io->event(io->context, "RETRY_INIT", w->network_retries, delay);

            /* 平台休眠回调在任务线程让出 CPU。 */
            io->sleep_ms(io->context, delay);
            continue;                   /* 醒来先查询服务器状态，避免重复提交。 */
        }

        /* HTTP 408、429、5xx、PUT 403 及服务端进度未增长按有界次数回退；认证、协议、源或链路错误已在此前退出。 */
        if(retries >= P4_RETRY_LIMIT)
        {
            ret = P4_ERR_LIMIT;
            goto fail;                  /* 限制可重试 HTTP 状态及无进展重试的次数。 */
        }

        /* 把本次按 HTTP 结果或进度不足的重试计入额度。 */
        ++retries;

        /* 向 Shell 报告重试次数及计算出的毫秒间隔。 */
        io->event(io->context, "RETRY_INIT", retries, 1000u << (retries - 1));

        /* 按 1、2、4 秒退避后返回循环顶端重新查询。 */
        io->sleep_ms(io->context, 1000u << (retries - 1));

        /* 下一次循环先用 init 查询剩余工作，再决定是否发 PUT 或 complete。 */
    }
success:

    /* 阶段 7｜核实最终源摘要。服务器确认后再读一次原录音；文件被改写仍算失败。只有最终摘要一致才发布 SYNC_SUCCESS。 */
    stage = "SOURCE_FINAL";

    /* 即使曾在此前查到已完成，此处仍需证实本地源可回读且摘要一致。 */
    /* HTTP 成功后还要重新核对本地源摘要，只有同一份录音才能发布最终业务成功。 */
    if((ret = verify_source(w, r, stage)))
    {
        goto fail;
    }

    /* 只有源最终摘要也正确才发布 SYNC_SUCCESS。 */
#if P4_V220_RECOVERY
    stage = "COMPLETE_CHECKPOINT";
    if ((ret = p4_checkpoint_save(w, P4_DONE, 0, r->size))) goto fail;
#endif
    io->event(io->context, "SYNC_SUCCESS", 0, r->size);
    return 0;                           /* 业务和源校验都完成。 */
fail:
    /* 阶段 8｜上报失败阶段。保留业务分类和最后 HTTP 状态，经 event 返回定位信息。文件和任务工作区由调用者 shell_p4upload 释放。 */
    if(ret == P4_ERR_LIMIT && network_expired(w, io))
    {
        stage = "NETWORK_LIMIT";        /* 若总时限确已耗尽，将错误阶段归到网络恢复窗口。 */
    }

    /* 用最后确定的阶段、错误类和 HTTP 状态上报。 */
    io->event(io->context, stage, ret, w->http);
    return ret;                         /* 返回本次任务最终的业务错误类别。 */
}
