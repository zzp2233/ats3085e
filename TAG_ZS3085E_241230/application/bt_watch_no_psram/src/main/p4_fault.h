/* P4 诊断请求的故障选择与一次性触发记录，仅影响当前命令的业务 I/O。
 * shell_p4upload 解析故障名，p4_spi_test_request 在真实请求前后调用 p4_fault_apply。 */
#ifndef P4_FAULT_H
#define P4_FAULT_H
#include "p4_upload.h"    /* 使用业务层错误分类和两个签名 POST 路径来识别请求。 */
#include <string.h>

/* 诊断用一次性故障注入。每次 Shell 调用独立保存允许位和已触发位。BEFORE 模拟请求未发出；LOST 在真实事务成功后屏蔽响应，供业务引擎验证同 ID 对账路径。 */
enum p4_fault_mode {
    /* 同一 PUT 阶段分别模拟请求未发送和真实成功后丢响应。 */
    P4_FAULT_PUT_BEFORE = 1u, P4_FAULT_PUT_LOST = 2u,

    /* complete 阶段同样支持发送前及成功后的两种场景。 */
    P4_FAULT_COMPLETE_BEFORE = 4u, P4_FAULT_COMPLETE_LOST = 8u,

    /* 指定 PUT 授权错误和 init 服务暂不可用的测试位。 */
    P4_FAULT_PUT_403 = 16u, P4_FAULT_INIT_503 = 32u
};

/* mode 记录本次允许的测试，fired 记录已消耗的单次事件。 */
struct p4_fault { unsigned int mode, fired; };
/**
 * @brief        解析一次验证命令选择的故障类型。
 * @param  name  [输入]以零结束的测试模式名称。
 * @retval       正数为模式标记，-1 为未识别的名称。
 * @note         组合丢包模式可分别触发 PUT 和 complete；射频选项仅在对应测试构建开启。
 * @note         阶段 1 解析传输故障 → 2 解析模拟状态码 → 3 识别射频场景。
 */
static int p4_fault_mode(const char *name)
{
    /* 阶段 1｜解析传输故障。区分发送前阻断与对端已处理后丢失应答，两种情形决定重试时是否需要查询服务器。 */
    if(!strcmp(name, "put-before"))
    {
        return P4_FAULT_PUT_BEFORE;         /* PUT 即将发出时模拟本次完全未发送。 */
    }

    if(!strcmp(name, "put-lost"))           /* put-lost 选择真实 PUT 成功后向上层隐藏结果。 */
    {
        return P4_FAULT_PUT_LOST;
    }

    if(!strcmp(name, "complete-before"))    /* complete-before 模拟完成请求尚未发出就失败。 */
    {
        return P4_FAULT_COMPLETE_BEFORE;
    }

    if(!strcmp(name, "complete-lost"))      /* complete-lost 在完成请求成功后模拟应答丢失。 */
    {
        return P4_FAULT_COMPLETE_LOST;
    }

    /* both-lost 同时启用两个结果丢失位，以便分别核对 PUT 和 complete 的恢复。 */
    if(!strcmp(name, "both-lost"))
    {
        /* 同时测试两个结果丢失时，两位分别在各自请求后触发。 */
        return P4_FAULT_PUT_LOST | P4_FAULT_COMPLETE_LOST;
    }

    /* 阶段 2｜解析模拟状态码。将 PUT 403 或 init 503 转为各自的单次故障位，供请求钩子匹配。 */
    if(!strcmp(name, "put-403"))
    {
        /* 只把第一次匹配的 PUT 改成 HTTP 403。 */
        return P4_FAULT_PUT_403;
    }

    /* init-503 选择模拟 init 返回 HTTP 503，其余名称继续校验。 */
    if(!strcmp(name, "init-503"))
    {
        /* 只把第一次匹配的 init 改成 HTTP 503。 */
        return P4_FAULT_INIT_503;
    }

    /* 阶段 3｜识别射频场景。射频构建的两个特殊选择交由平台适配层实际下发，从机负责恢复。 */
#ifdef P4_RADIO_TEST
    /* radio-before 选择在 init 前测试真实射频中断，仅试验构建可用。 */
    if(!strcmp(name, "radio-before"))
    {
        /* 返回射频诊断专用值，由适配器识别 init 前场景。 */
        return 64;
    }

    /* radio-mid 选择传 PUT 时测试射频中断，未识别名称最终报错。 */
    if(!strcmp(name, "radio-mid"))
    {
        return 128;
    }
#endif

    return -1;                              /* 未识别的选择在发请求前即由命令行拒绝。 */
}

/**
 * @brief            在请求前后各自允许的位置触发一次指定故障。
 * @param  f         [输入输出]当前命令的配置和已触发位图。
 * @param  spec      [输入]以零结束的方法、URL 和头字段规格。
 * @param  after     [输入]true 表示真实调用完成后，false 表示调用前。
 * @param  ret       [输入]本次真实调用结果或发送前的初值。
 * @param  response  [输入输出]可写的响应区，至少可容纳已接收数据及首字节。
 * @param  received  [输入输出]响应字节数，注入后清零。
 * @param  http      [输入输出]HTTP 状态，注入时重置或设为指定错误码。
 * @retval           未命中沿用 ret，命中返回 P4_ERR_HTTP 或 P4_ERR_NETWORK。
 * @note             LOST 只丢弃真实成功的 2xx 结果；BEFORE 路径不调用底层请求。
 * @note             阶段 1 区分注入时机 → 2 匹配单次故障 → 3 清除可见回执。
 */
static int p4_fault_apply(struct p4_fault *f, const char *spec, bool after, int ret, char *response,
                          unsigned int *received, unsigned int *http)
{
    unsigned int bit = 0;               /* bit：保持零表示本次请求与任何注入阶段都不匹配。 */

    /* put：从规格首行区分 PUT 与 POST。 */
    bool put         = !strncmp(spec, "PUT\n", 4);
    bool complete = !strncmp(spec, "POST\n" P4_ORIGIN P4_COMPLETE_PATH "\n",
                             sizeof("POST\n" P4_ORIGIN P4_COMPLETE_PATH "\n") -
                                 1);    /* 同为 POST 时还需核对完整的 complete 路径。 */

    /* 阶段 1｜区分注入时机。真实 I/O 已返回，此时只能模拟已成功请求的结果丢失。 */
    if(after)
    {
        /* 已发生的真实失败必须透传；只有收到完整 2xx 的请求才可能模拟丢失结果。 */
        if(ret || *http < 200 || *http >= 300)
        {
            return ret;
        }

        if(put)                         /* 完成的是 PUT 才考虑 PUT_LOST，其他方法在后续分类。 */
        {
            bit = P4_FAULT_PUT_LOST;    /* 将成功 PUT 映射到丢响应配置位。 */
        }
        else if(complete)
        {
            /* 完成的是 complete 时选择该步骤的结果丢失位，不干扰 init。
             * 独立选择成功 complete 的配置位。 */
            bit = P4_FAULT_COMPLETE_LOST;
        }
    }
    else
    {
        if(put)                         /* 发前阶段若是 PUT，按所选模式模拟 403 或提前中止。 */
        {
            /* PUT 发送前可选择模拟 HTTP 403 或模拟请求根本未发出。 */
            bit = (f->mode & P4_FAULT_PUT_403) ? P4_FAULT_PUT_403 : P4_FAULT_PUT_BEFORE;
        }
        else if(complete)               /* 发前阶段若为 complete，选择提前终止完成请求的注入位。 */
        {
            /* complete 请求只接受相应的发送前注入。 */
            bit = P4_FAULT_COMPLETE_BEFORE;
        }
        else if(!strncmp(spec, "POST\n" P4_ORIGIN P4_INIT_PATH "\n",
                         sizeof("POST\n" P4_ORIGIN P4_INIT_PATH "\n") - 1))
        {
            /* 规格以 init 的 POST 路径开头才匹配 INIT_503，其他 POST 不受影响。 */
            bit = P4_FAULT_INIT_503;    /* init 只有完整路径匹配才允许模拟服务不可用。 */
        }
    }

    /* 阶段 2｜匹配单次故障。用 mode 和 fired 筛选当前请求；未选中或已经触发时透传原结果。 */
    if(!(f->mode & bit) || (f->fired & bit))
    {
        return ret;                     /* 未选中的位或已经触发的位保留真实返回。 */
    }

    f->fired |= bit;                    /* 给当前任务的位图打标记，避免对账循环反复注入。 */

    /* 阶段 3｜清除可见回执。清除业务可见的响应及长度，并按配置生成 HTTP 状态或网络错误。 */
    memset(response, 0, *received);     /* 擦除真实响应曾经包含的全部有效字节。 */
    response[0] = 0;
    *received = 0;                      /* 首字节和有效长度同时清零，避免业务读取前一响应。 */

    /* 只有指定 HTTP 场景提供状态码，丢包或未发送场景返回零状态。 */
    *http = bit == P4_FAULT_PUT_403 ? 403u : bit == P4_FAULT_INIT_503 ? 503u : 0u;

    /* 有明确模拟 HTTP 码时交给 HTTP 分类器，否则报告网络不可用。 */
    return *http ? P4_ERR_HTTP : P4_ERR_NETWORK;
}
#endif
