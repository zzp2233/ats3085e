/*
 * Copyright (c) 2019 Actions Semiconductor Co., Ltd
 *
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * @file system_app_main.c
 * @brief 手表主线程的启动与消息分派。Zephyr 在内核和板级设备初始化后进入 main()，模拟器使用 bt_watch_main()。
 */
#include <app_manager.h>     /* 声明应用登记、查询前台应用及退出接口。 */
#include <mem_manager.h>     /* 声明启动时使用的内存管理器接口。 */
#include <msg_manager.h>     /* 提供 app_msg、消息收取和异步投递接口。 */
#include <thread_timer.h>    /* 提供当前线程的下一次定时器期限和到期处理入口。 */
#include <sys_event.h>       /* 定义系统事件编号及通知接口。 */
#include "app_switch.h"      /* 声明按目标名称与切换模式选择应用的接口。 */
#include "system_app.h"      /* 声明本应用的启动模式、输入处理和电源管理等入口。 */
#ifdef CONFIG_EPD_SE0390NQZ02
#include "epd_se0390nqz02.h"    /* 提供系统就绪后异步请求显示书架的接口。 */
#endif    /* 结束 EPD 启动入口所需的包含分支。 */
#include "app_ui.h"              /* 声明应用界面和界面栈操作。 */
#include <stream.h>              /* 引入框架的流对象接口。 */
#include <property_manager.h>    /* 引入系统属性访问接口。 */
#ifdef CONFIG_PLAYTTS
#include "tts_manager.h"    /* 启用语音提示时提供播放、处理和加锁接口。 */
#endif

#ifdef CONFIG_BLUETOOTH
#include "mem_manager.h"    /* 蓝牙配置下也引用公共内存接口，头文件保护负责重复包含。 */
#include "bt_manager.h"     /* 提供蓝牙管理器的初始化、服务消息及设备恢复接口。 */
#endif

#ifdef CONFIG_TOOL
#include "tool_app.h"    /* 工具模式用它查询调试设备类型。 */
#endif

#ifdef CONFIG_SENSOR_MANAGER
#include <sensor_manager.h>    /* 提供活动识别、抬手等算法的使能接口。 */
#endif
#ifdef CONFIG_P4_W52_TRIM
#include <soc.h>
#if P4_READER
void p4_w52_report(void);
#endif
#endif
#ifdef CONFIG_P4_R15_TRIM
#include <board.h>
#include <drivers/gpio.h>
#include <linker/linker-defs.h>
#endif

#ifndef CONFIG_SIMULATOR
#include <drivers/power_supply.h>    /* 实板的充电消息使用电源驱动定义的事件码。 */
#endif

#ifdef CONFIG_ACTLOG
#include <logging/act_log.h>    /* 提供炬芯日志子系统初始化入口。 */
#endif

#ifdef CONFIG_BT_LOG_SERVICE
#include <bt_log/log_service.h>    /* 蓝牙引擎就绪后可启动该日志服务。 */
#endif

#ifdef CONFIG_UI_MANAGER
#include "alipay/alipay_ui.h"    /* 支付功能与界面管理同时启用时初始化支付界面。 */
#endif

#ifdef CONFIG_DVFS
#include <dvfs.h>    /* 动态电压频率调节配置打开时引入调频接口。 */
#endif

/* 前台应用线程共用这块按架构栈指针对齐的存储区；本文件末尾登记的常驻 main 使用另一块 z_main_stack。 */
char __aligned(ARCH_STACK_PTR_ALIGN) share_stack_area[CONFIG_APP_STACKSIZE];

#ifdef CONFIG_P4_R15_TRIM
/* The sensor service used to own GPIO wake. Only acknowledge the touch bit
 * on this shared W1C register, even if another source is pending too. */
__sleepfunc static enum WK_CB_RC reader_gpio_wake(enum S_WK_SRC_TYPE src)
{
    const uint32_t reg = GPION_IRQ_PD(CONFIG_TPKEY_GPIO_ISR_NUM);
    const uint32_t mask = GPIO_BIT(CONFIG_TPKEY_GPIO_ISR_NUM);

    if (src != SLEEP_WK_SRC_GPIO || !(sys_read32(reg) & mask))
        return WK_CB_CARELESS;

    sys_write32(mask, reg);
    return WK_CB_RUN_SYSTEM;
}

__sleepfunc static enum WK_RUN_TYPE reader_wake_prepare(enum S_WK_SRC_TYPE src)
{
    return WK_RUN_IN_NOR;
}

static __act_s2_sleep_data struct sleep_wk_fun_data reader_wake = {
    .wk_cb = reader_gpio_wake,
    .wk_prep = reader_wake_prepare,
};

/* Called once from main, never from BT ready, focus or resume. */
static void reader_board_init(void)
{
    /* Preserve the output formerly asserted by sensor_io_init before ID
     * probing. Do not power down an unverified board rail. */
    const unsigned pin = CONFIG_SENSOR_HR_POWER_GPIO;
    const struct device *port = device_get_binding(CONFIG_GPIO_PIN2NAME(pin));
    int power_rc = port ? gpio_pin_configure(port, pin % 32, GPIO_OUTPUT_HIGH) : -ENODEV;
    int wake_rc = sleep_register_wk_callback(SLEEP_WK_SRC_GPIO, &reader_wake);

    sys_s3_wksrc_set(SLEEP_WK_SRC_GPIO);
    printk("P4 BUILD R15 TRIM gpio22_rc=%d tp_wake_rc=%d\n", power_rc, wake_rc);
    if (power_rc || wake_rc)
        SYS_LOG_ERR("Reader GPIO initialization failed");
}
#endif

/**
 * @brief    按编译配置输出系统库版本，供启动串口核对库信息。
 * @param    无。
 * @retval   无。
 */
extern void system_library_version_dump(void);

/**
 * @brief    初始化 Actions 跟踪输出。
 * @param    无。
 * @retval   无。
 * @note     工具与跟踪共用 UART0 时，调用方先调整 DMA 输出方式。
 */
extern void trace_init(void);

/**
 * @brief              选择跟踪打印是否使用 DMA。
 * @param  dma_enable  [输入]本文件传 0 以关闭 DMA 打印。
 * @retval             实现返回的整型结果，本入口不依据它分支。
 */
extern int trace_dma_print_set(unsigned int dma_enable);

/**
 * @brief    检查 USB 设备模式并按需运行读卡器应用。
 * @param    无。
 * @retval   0 为普通退出或无需进入，NO_NEED_INIT_BT 表示跳过常规蓝牙初始化，-ENOMEM 表示分配失败。
 * @note     读卡器模式可在本调用中处理消息直到退出。
 */
extern int card_reader_mode_check(void);

/**
 * @brief    查询本次启动的唤醒来源是否为闹钟。
 * @param    无。
 * @retval   true 为闹钟唤醒，false 为其他来源。
 */
extern bool alarm_wakeup_source_check(void);

/**
 * @brief    建立 SD 卡 OTA 升级后端。
 * @param    无。
 * @retval   0 表示初始化完成，-ENODEV 表示无法建立后端。
 */
extern int ota_app_init_sdcard(void);

/**
 * @brief    建立蓝牙 OTA 升级后端。
 * @param    无。
 * @retval   0 表示初始化完成，-ENODEV 表示无法建立后端。
 * @note     收到蓝牙引擎就绪事件后调用。
 */
extern int ota_app_init_bluetooth(void);

/**
 * @brief    检查 OTA 完成标志，以决定是否请求播放欢迎音。
 * @param    无。
 * @retval   true 为属性标记已完成，false 表示未读到完成标记。
 */
extern bool ota_is_already_done(void);

/**
 * @brief    初始化厂商定制蓝牙应用。
 * @param    无。
 * @retval   0 为成功，-ENOMEM 表示无法分配应用上下文。
 */
extern int vendor_app_init(void);

/**
 * @brief    初始化工具的 SysRq 调试入口。
 * @param    无，本文件以无实参形式调用。
 * @retval   无。
 * @note     此处沿用工程中的旧式声明。
 */
extern void tool_sysrq_init();

/**
 * @brief    检查并按需运行低电量充电流程。
 * @param    无。
 * @retval   正常返回时为 0。
 * @note     在支持内部电池供电驱动的配置中，可能在充电消息循环等待或因供电条件触发关机。
 */
extern int charger_mode_check(void);

#ifdef CONFIG_BT_MANAGER

    /* 初始为普通启动；特定 ATT 测试重启原因会置位，待蓝牙就绪时读取。 */
    static bool att_enter_bqb_flag      = false;

    /* 零表示未指定测试，特定重启原因会选择 LE_TEST 或 DUT_TEST。 */
    static uint8_t super_enter_bqb_mode = 0;
#endif

/* 暂存启动阶段投递失败的低电量事件，初始无待发事件。 */
static uint8_t boot_sys_event = SYS_EVENT_NONE;

#ifdef CONFIG_SPP_TEST_SUPPORT

    /**
     * @brief    初始化可选的蓝牙串口协议（SPP）测试。
     * @param    无。
     * @retval   成功返回 0，初始化失败返回 -ENODEV。
     */
    extern int spp_test_app_init(void);
#endif

#ifdef CONFIG_NSM_APP

    /**
     * @brief    初始化可选的 NSM 测试应用。
     * @param    无。
     * @retval   成功返回 0，初始化失败返回 -ENODEV。
     */
    extern int nsm_test_app_init(void);
#endif

/**
 * @brief           在主线程取一条消息并分派，随后运行本线程到期的定时器。
 * @param  parama1  [输入]兼容线程入口的保留参数，未读取，可为空。
 * @param  parama2  [输入]保留参数，未读取，可为空。
 * @param  parama3  [输入]保留参数，未读取，可为空。
 * @retval          无。
 * @note            接收等待以最近的定时器期限为上限。消息处理及可选回调均在调用线程中进行。
 * @note            由 main 的常驻循环调用。依据 A：receive_msg、MSG_BT_ENGINE_READY、thread_timer_handle_expired。
 * @note            阶段 1 等待消息或定时器 → 2 分派系统事件 → 3 启动已就绪的蓝牙服务 → 4 分派应用和诊断消息
 *                  → 5 完成消息并处理定时器。
 */
void main_msg_proc(void *parama1, void *parama2, void *parama3)
{

    /* msg：清零单次接收使用的消息对象，待接收接口填入类型、参数及回调。 */
    struct app_msg msg = {0};

    /* result：默认向完成回调传 0；低电量转发路径会用异步投递结果覆盖它。 */
    int result         = 0;

    /* 阶段 1｜等待消息或定时器。receive_msg 的超时使用 thread_timer_next_timeout，等待结束时仍须推进本线程定时器，避免纯定时事件被阻塞。 */
    if(receive_msg(&msg, thread_timer_next_timeout()))
    {
        /* 阶段 2｜分派系统事件。按 msg.type 选择电量、按键、热插拔、关机等路径，部分消息转给当前前台应用。分发结果留给消息完成回调。 */
        switch(msg.type)
        {
#ifndef CONFIG_SIMULATOR
            case MSG_BAT_CHARGE_EVENT:             /* 实板电源驱动发来的充电或电池告警。 */

                /* 5 V 外部供电接入或拔出时，将原消息交给当前应用。 */
                if((msg.cmd == BAT_CHG_EVENT_DC5V_IN) || (msg.cmd == BAT_CHG_EVENT_DC5V_OUT))
                {
                    /* 保留驱动提供的事件类型和子命令异步转发。 */
                    send_async_msg(app_manager_get_current_app(), &msg);
                }
                else if(msg.cmd == BAT_CHG_EVENT_BATTERY_TOO_LOW)
                {
                    /* 电池已降到临界值时直接走系统关机路径。 */
                    system_power_off();            /* 请求关机以保护电池。 */
                }
                break;
#endif

            /* 根据系统事件的具体编号选择关机、延迟转发或通用处理。 */
            case MSG_SYS_EVENT:
                /* 系统层同样会报告必须关机的临界电量。 */
                if(msg.cmd == SYS_EVENT_BATTERY_TOO_LOW)
                {
                    system_power_off();            /* 临界低电量立即走关机流程。 */
                }
                else if(msg.cmd == SYS_EVENT_BATTERY_LOW)
                {
                    /* 一般低电量只通知应用，由它决定提示方式。
                     * 返回布尔投递结果，供下面的延迟补发判断及消息回调使用。 */
                    result = send_async_msg(app_manager_get_current_app(), &msg);
                    if(!result)                    /* 当前应用未收到这次异步投递时记下事件。 */
                    {
                        /* 待蓝牙引擎就绪、前台应用启动后再尝试发送。 */
                        boot_sys_event = SYS_EVENT_BATTERY_LOW;
                    }
                }
                else
                {
                    /* 把其他系统事件交给蓝牙相关策略检查。 */
                    system_bluetooth_event_handle(&msg);
                    sys_event_process(msg.cmd);    /* 继续按事件映射处理同一系统事件号。 */
                }
                break;

#ifdef CONFIG_INPUT_MANAGER

            /* 输入管理器提供的 SR 输入消息，载荷经指针传入。 */
            case MSG_SR_INPUT:

                /* SR 处理函数读取指针处的输入值，并在有前台应用时转发。 */
                system_sr_input_event_handle( msg.ptr);
                break;
#endif

#ifdef CONFIG_PLAYTTS
            case MSG_TTS_EVENT:                    /* 处理提示音管理器发给主线程的消息。 */

                /* 只有启动播放子命令才推进提示音播放处理。 */
                if(msg.cmd == TTS_EVENT_START_PLAY)
                {
                    tts_manager_play_process();    /* 在主线程处理已请求的语音播放。 */
                }
                break;
#endif

#ifdef CONFIG_INPUT_MANAGER
            case MSG_KEY_INPUT:                    /* 处理输入管理器送来的原始按键消息。 */

                /* 按原有事件约定，收到按键输入意味着 ESD 恢复阶段已结束。 按 value 中的键码与事
                 * 件标志处理本次输入。
                 */
                system_input_event_handle(msg.value);
                break;
#endif

            case MSG_INPUT_EVENT:                  /* 接收已经映射为系统动作的按键消息。 */
                system_key_event_handle(&msg);     /* 使用消息对象中的动作与参数处理按键事件。 */
                break;

            case MSG_HOTPLUG_EVENT:                /* 处理系统的设备插拔通知。 */

                /* 热插拔处理器读取消息中的设备类型与插拔状态。 */
                system_hotplug_event_handle(&msg);
                break;

            case MSG_VOLUME_CHANGED_EVENT:         /* 识别音量变化；下方界面显示调用目前被注释。 */
                //system_app_volume_show(&msg);
                break;

            /* 处理关机请求，允许启用的界面先显示告别画面。 */
            case MSG_POWER_OFF:
#ifdef CONFIG_UI_MANAGER

                /* 将界面栈切到关机画面，不播放切换动画。 */
                app_ui_stack_forward(GOODBYE_UI, APP_UI_LOAD_ANIM_NONE);
#endif

                /* 当前线程休眠 500 毫秒后继续关机，无 UI 配置也会等待。 */
                os_sleep(500);
                system_power_off();                /* 执行系统关机流程。 */
                break;
            case MSG_REBOOT:                       /* 消息中的子命令给出本次重启的原因。 */
                system_power_reboot(msg.cmd);      /* 将该原因传给电源管理重启接口。 */
                break;
            case MSG_NO_POWER:                     /* 电量耗尽时发布关机系统事件。 */

                /* 交给系统事件机制通知关机。 */
                sys_event_notify(SYS_EVENT_POWER_OFF);
                break;

            /* 阶段 3｜启动已就绪的蓝牙服务。MSG_BT_ENGINE_READY 到达才进入依赖蓝牙引擎的服务，并补投启动期间缓存的系统事件；未启用的功能由配置裁掉。 */
            case MSG_BT_ENGINE_READY:
#ifdef CONFIG_BT_LOG_SERVICE
                bt_log_service_start();            /* 蓝牙可用后启动可选日志服务。 */
#endif

#ifdef CONFOG_ALARM_MANAGER    /* 这里按源码中的 CONFOG_ALARM_MANAGER 拼写控制闹钟启动分支。 */
                if(alarm_wakeup_source_check())    /* 在该分支启用时检查实际唤醒源。 */
                {
                    /* 以闹钟模式启动应用。 */
                    system_app_launch(SYS_INIT_ALARM_MODE);
                }
                else
#endif
                {
                    /* 常规唤醒或未编入上述闹钟判断时走普通应用启动。 */
                    system_app_launch( SYS_INIT_NORMAL_MODE);
                }

#ifdef CONFIG_OTA_BACKEND_BLUETOOTH
                ota_app_init_bluetooth();          /* 蓝牙可用后建立 OTA 蓝牙升级后端。 */
#endif

#ifdef CONFIG_BT_VENDOR
                vendor_app_init();                 /* 若编入厂商蓝牙扩展，初始化其应用上下文。 */
#endif

#ifdef CONFIG_ALIPAY_LIB
#ifdef CONFIG_UI_MANAGER
                alipay_ui_init();                  /* 初始化支付宝界面。 */
                wxpay_ui_init();                   /* 初始化微信支付界面。 */
#endif
#endif

#ifdef CONFIG_SENSOR_MANAGER
                /* 向传感器服务请求启用活动算法输出。 */
                sensor_manager_enable(ALGO_ACTIVITY_OUTPUT, 0);

                /* 启用抬手算法，用于上层识别抬腕动作。 */
                sensor_manager_enable(ALGO_HANDUP, 0);
#endif

#ifdef CONFIG_BT_MANAGER
                if(att_enter_bqb_flag == true)     /* 只在启动时记录了 ATT 测试请求时进入该分支。 */
                {
                    /* 记录进入 ATT 蓝牙认证测试的原因。 */
                    SYS_LOG_INF("ATT Goto BQB TEST");

                    /* 将当前主线程的优先级设为 0。 */
                    os_thread_priority_set(os_current_get(), 0);
                }
#endif

                /* 当前台应用可用时，把启动阶段缓存的一条系统事件投递给它。 */
                if(boot_sys_event != SYS_EVENT_NONE)
                {
                    msg.type = MSG_SYS_EVENT;      /* 当前消息对象改作系统事件载体。 */
                    msg.cmd  = boot_sys_event;     /* 取出先前暂存的低电量事件号。 */

                    /* 向此时的前台应用补投一次。 */
                    send_async_msg(app_manager_get_current_app(), &msg);

                    /* 发出后清除缓存标记，本分支没有再次检查投递结果。 */
                    boot_sys_event = SYS_EVENT_NONE;
                }

#ifdef CONFIG_SPP_TEST_SUPPORT
                spp_test_app_init();               /* SPP 测试配置启用时启动测试应用。 */
#endif

#ifdef CONFIG_NSM_APP
                nsm_test_app_init();               /* NSM 测试配置启用时启动其应用。 */
#endif

                break;

            /* 阶段 4｜分派应用和诊断消息。由 MSG_START_APP、MSG_EXIT_APP 等事件触发应用切换、工具或蓝牙处理；未知消息进入 default 日志。 */
            case MSG_START_APP:                    /* 处理切换到指定应用的请求。 */

                /* 输出目标应用名称供串口诊断。 */
                SYS_LOG_INF("start %s\n", (char *)msg.ptr);

                /* 目标名来自 ptr，reserve 指定切换模式，true 表示强制切换。 */
                app_switch((char *)msg.ptr, msg.reserve, true);
                break;

            case MSG_EXIT_APP:
                /* 输出请求退出的应用名。 */
                SYS_LOG_DBG("exit %s\n", (char *)msg.ptr);

                /* 按消息中的名称请求应用退出。 */
                app_manager_exit_app((char *)msg.ptr, true);
                break;

#ifdef CONFIG_BT_ANCS_AMS
            case MSG_BLE_ANCS_AMS_SERVICE:         /* 处理蓝牙低功耗通知与媒体服务的消息。 */
#ifdef CONFIG_BT_BLE

                /* 将子命令和 value 承载的指针传给 ANCS/AMS 处理入口。 */
                bt_manager_ble_ancs_ams_handle( msg.cmd, (void *)msg.value);
#endif

                break;
#endif

#ifdef CONFIG_BT_ACTIONS_SUPER_SERVICE

            /* 处理超级服务 BQB 消息，恢复普通应用启动路径。 */
            case MSG_APP_BLE_SUPER_BQB:
                /* 按普通模式启动应用。 */
                system_app_launch(SYS_INIT_NORMAL_MODE);

                /* 若曾记录专用测试模式，清除它并更新线程优先级。 */
                if(super_enter_bqb_mode)
                {
                    super_enter_bqb_mode = 0;      /* 清掉先前的 LE 或 BR 测试模式。 */

                    /* 将当前线程优先级设为 0。 */
                    os_thread_priority_set(os_current_get(), 0);
                }
                break;
#endif

#ifdef CONFIG_TOOL
            case MSG_APP_TOOL_INIT:                /* 调试工具请求建立 SysRq 功能。 */
                tool_sysrq_init();                 /* 安装工具的系统请求入口。 */
                break;
#endif

            case MSG_BT_PAIRING_EVENT:             /* 处理蓝牙配对通知，当前分支仅记录相关信息。 */

                /* 将子命令和参数值写入现有日志。 */
                SYS_LOG_INF(" MSG_BT_PAIRING_EVENT: cmd:%d value:%d", msg.cmd, msg.value);
                break;

#ifdef CONFIG_BT_MANAGER
            case MSG_BT_DEVICE_ERROR:              /* 蓝牙管理器报告设备错误。 */
                bt_manager_reset_btdev();          /* 请求蓝牙管理器复位设备。 */
                break;
#endif

            default:                               /* 对未列入分派表的消息留下诊断信息。 */

                /* 记录无法识别的消息类型。 */
                SYS_LOG_ERR(" error: %d\n", msg.type);
                break;
        }

        /* 阶段 5｜完成消息并处理定时器。可选 callback 在本次 msg 仍有效时获得分派结果。无论是否取到消息，最后都运行 thread_timer_handle_expired。 */
        if(msg.callback)
        {
            /* 用本地消息、分派结果和空回复指针调用完成回调。 */
            msg.callback(&msg, result, NULL);
        }
    }

    /* 等待超时或处理完一条消息后，均检查当前线程的定时器。 */
    thread_timer_handle_expired();
}

#ifdef CONFIG_SIMULATOR

    /**
     * @brief    在模拟器中运行手表应用启动流程。
     * @param    无。
     * @retval   入口声明为 int，正常路径在永久消息循环内运行。
     * @note     模拟器和实板共用下方的初始化与消息循环。
     */
    int bt_watch_main(void)
#else

/**
 * @brief    依次启动框架、可选设备服务与应用，最后在主线程持续处理事件。
 * @param    无。
 * @retval   入口声明为 int，正常路径在永久消息循环内运行。
 * @note     由 Zephyr 主线程进入。Shell 的 app 子命令由命令表登记，其处理函数在 Shell 的命令执行上下文中运行。
 * @note     Zephyr 启动主线程后调用本入口，常驻循环交给 main_msg_proc。依据 A：system_ready、MSG_BT_ENGINE_READY。
 * @note     阶段 1 读取启动原因 → 2 建立系统与输入服务 → 3 配置系统提示 → 4 选择应用启动方式
 *           → 5 发布系统就绪 → 6 启动蓝牙或应用 → 7 泵送系统消息。
 */
int main(void)
#endif
{

    /* play_welcome：初始允许走欢迎提示策略，闹钟或 ATT 测试启动可清除此标志。 */
    bool play_welcome    = true;

    /* init_bt_manager：缺省初始化蓝牙管理器，读卡器或专用测试模式可取消。 */
    bool init_bt_manager = true;
    uint16_t reboot_type = 0;            /* reboot_type：用于接收硬件报告的重启类别。 */
    uint8_t reason       = 0;            /* reason：用于接收上次重启原因，供后续模式选择使用。 */

    /* 阶段 1｜读取启动原因。重启类型和 reason 决定是否走闹钟、测试或正常启动。优先读取它们再启动公共服务，避免在错误模式发出开机提示。 */
    system_power_get_reboot_reason(&reboot_type, &reason);

    /* 阶段 2｜建立系统与输入服务。mem_manager_init 在公共组件之前，随后登记输入和 UI。充电专用模式可以于此提前退出普通主应用路径。 */
    system_library_version_dump();

    mem_manager_init();                  /* 初始化供应用和后续服务使用的内存管理器。 */

#ifdef CONFIG_ACTLOG

    /* 启用 Actions 日志的构建在这里初始化日志系统。 */
    act_log_init();
#endif

    /* 先接入输入事件，再初始化可能消费这些事件的 UI 服务。 */
    system_input_handle_init();

    system_init();                       /* 执行系统管理框架的初始化。 */
#ifdef CONFIG_P4_R15_TRIM
    reader_board_init();
#elif defined(CONFIG_P4_W52_TRIM)
    /* No HX3605 rail assertion or TP on W52. Without a private callback
     * the SoC resumes the system and the GPIO driver owns all pending bits. */
    sys_s3_wksrc_set(SLEEP_WK_SRC_GPIO);
#if P4_PIPE_BENCH
    extern void p211_boot(void);
    p211_boot();
#elif P4_SPI_BENCH
    extern void p210_boot(void);
    p210_boot();
#elif P4_TCP_BENCH
    extern void p209_boot(void);
    p209_boot();
#elif defined(CONFIG_P4_TLS_BENCH)
    printk("P4V208 BOOT v=2.0.8 board=ats3085e_dev_watch_ext_nor headless=1 L24\n");
#elif P4_READER
    p4_w52_report();
#else
    printk("W52 trim only (comparison)\n");
#endif
#elif P4_R14_DIAG
    printk("P4 BUILD R14 DIAG sensors=on\n");
#endif

#if defined(CONFIG_UI_MANAGER)
    app_ui_init();                       /* 若启用 UI，在输入处理准备好后初始化应用界面。 */
#endif

#ifdef CONFIG_CHARGER_APP

    /* 检查低电量充电模式；检查本身可运行充电流程，返回后分支体为空。 */
    if(charger_mode_check())
    {
    }
#endif

#ifdef CONFIG_AUDIO
    system_audio_policy_init();          /* 装入本产品的音频策略。 */
#endif

    /* 阶段 3｜配置系统提示。配置 TTS 策略与事件映射，按 OTA 状态和测试开关选择开机提示音，避免恢复或认证模式播报。 */
    system_tts_policy_init();

    system_event_map_init();             /* 注册系统事件与处理动作的映射。 */

#ifdef CONFIG_PLAYTTS

    /* 根据 OTA 完成标志和认证测试开关决定是否提交开机提示音。 */
    if(!ota_is_already_done())
    {
/* FCC 或 SRRC 测试配置在此跳过欢迎音请求。 */
#if (CONFIG_BT_FCC_TEST == 1 || CONFIG_BT_SRRC_TEST == 1)
#else

        /* 非上述测试配置时立即请求播放现有的欢迎提示资源。 */
        tts_manager_play("welcome.act", PLAY_IMMEDIATELY);
#endif
    }
#endif

    /* 阶段 4｜选择应用启动方式。system_app_launch_init 准备切换表。闹钟、重启原因、读卡器共同决定是否启动欢迎音、蓝牙及前台应用。 */
    system_app_launch_init();

#ifdef CONFIG_ALARM_APP
    if(alarm_wakeup_source_check())      /* 查询是否因闹钟唤醒。 */
    {
        play_welcome = false;            /* 后续按静音启动策略处理。 */
    }
#endif

    /* 同时匹配软件复位与 ATT BQB 原因才进入该测试启动路径。 */
    if((reboot_type == REBOOT_TYPE_SF_RESET) && (reason == REBOOT_REASON_GOTO_BQB_ATT))
    {
        play_welcome = false;            /* 让后续启动逻辑进入锁定语音提示的分支。 */

#ifdef CONFIG_BT_MANAGER

        /* 记下 ATT 测试意图，供蓝牙引擎就绪消息处理时使用。 */
        att_enter_bqb_flag = true;
#endif
    }

    /* 应用闹钟和 ATT 测试模式的提示音策略，普通启动继续检查读卡器模式。 */
    if(!play_welcome)
    {
#ifdef CONFIG_PLAYTTS
        tts_manager_lock();              /* 锁住提示音管理器，限制后续语音提示的播放。 */
#endif
    }
    else if(!(reboot_type == REBOOT_TYPE_SF_RESET && reason == REBOOT_REASON_OTA_FINISHED))
    {
        /* 允许欢迎提示且本次并非升级完成软重启时，继续检查特殊启动设备。 当前实现初始为 false，
         * 本分支内没有改写该标志。
         */
        bool enter_stub_tool = false;
        if(enter_stub_tool == false)     /* 保留工具模式门控；当前初值使流程进入读卡器检查。 */
        {
#ifdef CONFIG_CARD_READER_APP

            /* 同时满足 USB 设备模式和非普通重启原因时才检查读卡器。 */
            if(usb_hotplug_device_mode() && !(reason == REBOOT_REASON_NORMAL))
            {
#if defined(CONFIG_OTA_PRODUCT_SUPPORT) || defined(CONFIG_OTA_BLE_MASTER_SUPPORT)

                /* OTA 产品或 BLE 主机配置对 HCI 超时、系统异常重启另行处理。 */
                if((reason == REBOOT_REASON_HCI_TIMEOUT) || (reason == REBOOT_REASON_SYSTEM_EXCEPTION))
                {
                    /* 输出 OTA 产品自动重启日志。 */
                    SYS_LOG_INF("ota product auto reboot.");
                    os_sleep(100);       /* 等待 100 毫秒，在该条件下跳过下面的读卡器检查。 */
                }
            else
#endif

                /* 只有读卡器明确要求跳过蓝牙时才调整常规初始化标志。 */
                if(card_reader_mode_check() == NO_NEED_INIT_BT)
                {
                    /* 后续普通启动路径跳过蓝牙管理器初始化。 */
                    init_bt_manager = false;
                }
            }
#endif
        }
    }

    /* 阶段 5｜发布系统就绪。system_ready 后再启动所选 OTA、trace 和射频诊断。工具与调试共享 UART0 时会关闭该口 trace DMA。 */
    system_ready();
#ifdef CONFIG_P4_TLS_BENCH
    extern void p208_ready(void);
    p208_ready();
#endif
#if defined(CONFIG_EPD_SE0390NQZ02) && (!defined(CONFIG_EPD_SPI3) || defined(CONFIG_EPD_PDF_SHELF_BOOT)) && !defined(CONFIG_EPD_SE0368NQW52_PREVIEW) && !defined(CONFIG_EPD_SE0368NQW52)
    /* USB 读卡器的阻塞流程已经返回，本地文件系统重新访问 NOR 后再显示书架。 */
    epd_ui_submit(EPD_UI_SHELF);    /* 将首个书架绘制请求交给 EPD worker，启动流程继续处理后续模块。 */
#endif

#ifdef CONFIG_OTA_BACKEND_SDCARD
    ota_app_init_sdcard();               /* SD 卡 OTA 构建在此建立本地升级后端。 */
#endif

#ifdef CONFIG_ACTIONS_TRACE
#ifdef CONFIG_TOOL

    /* 开启工具支持且工具使用 UART0 时处理串口争用。 */
    if(tool_get_dev_type() == TOOL_DEV_TYPE_UART0)
    {
        /* 工具串口和跟踪输出共用 UART0 时，关闭跟踪输出的 DMA 模式。 */
        trace_dma_print_set(false);      /* 在跟踪系统初始化前关闭其 DMA 打印。 */
    }
#endif

    trace_init();                        /* 按已选择的串口输出方式初始化跟踪。 */
#endif

#ifdef CONFIG_BT_CONTROLER_RF_FCC

    /* 本配置将 BQB 软件重启与常规 FCC 测试入口分开处理。 */
    if((reboot_type == REBOOT_TYPE_SF_RESET) && (reason == REBOOT_REASON_GOTO_BQB))
    {
        SYS_LOG_INF("Goto BQB TEST");    /* BQB 软件重启分支只在此处记录测试启动。 */
    }
    else
    {
        system_enter_FCC_mode();         /* 其他情况下转入射频 FCC 测试模式。 */
    }
#endif

#ifdef CONFIG_BT_ACTIONS_SUPER_SERVICE

    /* 将超级服务专用重启原因映射成控制器测试模式。 */
    if((reason == REBOOT_REASON_SUPER_BR_BQB) || (reason == REBOOT_REASON_SUPER_LE_BQB))
    {
        init_bt_manager = false;         /* 专用测试启动时禁用普通蓝牙初始化。 */

        /* 区分低功耗与经典蓝牙的认证测试。 */
        if(reason == REBOOT_REASON_SUPER_LE_BQB)
        {
            /* 记录低功耗蓝牙测试模式。 */
            super_enter_bqb_mode = LE_TEST;
        }
        else
        {
            /* 记录经典蓝牙的被测设备模式。 */
            super_enter_bqb_mode = DUT_TEST;
        }
    }
#endif

#ifdef CONFIG_BT_MANAGER

    /* 阶段 6｜启动蓝牙或应用。根据配置选择控制器测试或 bt_manager_init，普通蓝牙应用要等 MSG_BT_ENGINE_READY；无蓝牙构建可直接启动前台。 */
    if(super_enter_bqb_mode)
    {
#ifdef CONFIG_BT_ACTIONS_SUPER_SERVICE
        /* 按先前选择的模式进入超级服务 BQB 测试。 */
        bt_manager_ble_super_enter_bqb(super_enter_bqb_mode);
#endif
    }
    else
    {
        if(init_bt_manager)              /* 仅在启动策略允许时初始化普通蓝牙管理器。 */
        {
#if (CONFIG_BT_FCC_TEST == 1 || CONFIG_BT_SRRC_TEST == 1)

            /* FCC 或 SRRC 测试构建额外等待 1000 毫秒。 */
            os_sleep(1000);
#endif

            bt_manager_init();           /* 启动蓝牙管理器，后续由引擎就绪消息继续拉起业务。 */
        }
    }
#else

    /* 未启用蓝牙管理器时直接启动普通应用。 */
    system_app_launch(SYS_INIT_NORMAL_MODE);
#endif

    /* 阶段 7｜泵送系统消息。主线程在 main_msg_proc 中等待事件和定时器。Shell 由 Zephyr 后端独立分派，主循环并不逐条解析串口命令。 */
    while(1)
    {
        /* 处理一轮主线程消息和线程定时器；三个保留参数均传空。 */
        main_msg_proc(NULL, NULL, NULL);
    }
}

/* 引用 Zephyr 已提供的主线程栈，长度单位为字节。 */
extern char z_main_stack[CONFIG_MAIN_STACK_SIZE];

/* 在实板的 .app_entry 段登记常驻 main，沿用内核主线程栈；三个参数、独立线程循环和输入回调均为空。 */
APP_DEFINE(main, z_main_stack, CONFIG_MAIN_STACK_SIZE,\
            APP_PRIORITY, RESIDENT_APP,\
            NULL, NULL, NULL,\
            NULL, NULL);
