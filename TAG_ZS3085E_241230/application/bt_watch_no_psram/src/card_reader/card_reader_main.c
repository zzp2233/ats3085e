/*
 * Copyright (c) 2019 Actions Semiconductor Co., Ltd
 *
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * @file card_reader_main.c
 * @brief 主线程在启动蓝牙前可进入 USB 读卡模式。card_reader_mode_check 暂将本机 FAT 盘交给 USB 大容量存储，退出时恢复本地文件系统。
 */
#include <mem_manager.h>
#include <msg_manager.h>
#include <fw_version.h>
#include <sys_event.h>
#include <sys_manager.h>    /* 系统关机接口声明。 */
#ifndef CONFIG_SIMULATOR
#include <drivers/power_supply.h>    /* 电池事件枚举及电源设备接口。 */
#endif
#include "app_switch.h"
#include "app_ui.h"
#include <hotplug_manager.h>
#include <input_manager.h>
#include <thread_timer.h>
#include <stream.h>
#include <property_manager.h>
#include <fs_manager.h>
#include <usb/usb_device.h>
#include <usb/class/usb_msc.h>
#include <soc.h>
#ifdef CONFIG_UI_MANAGER
#include <ui_manager.h>
#include <ui_mem.h>
#endif
#include <sys_wakelock.h>
#include <drivers/usb/usb_phy.h>

#ifdef CONFIG_DVFS
#include <dvfs.h>
#endif

#ifdef CONFIG_PLAYTTS
#include "tts_manager.h"
#endif

#ifdef CONFIG_TOOL
#include "tool_app.h"
#endif

#ifdef CONFIG_BLUETOOTH
#include <bt_manager.h>
#endif

#include "card_reader.h"

struct cardreader_app_t {
    struct thread_timer monitor_timer;
    u32_t card_plugin:1;
    u32_t card_write_flag:1;
    u32_t card_state_change_cnt:8;    /* 连续空闲监测轮数，活动时清零。 */
};
static bool card_read_init_ok;

/**
 * @brief                 由读卡器的周期定时器检测 USB 状态与介质忙闲。
 * @param  ttimer         线程定时器传入的句柄，本回调不修改。
 * @param  expiry_fn_arg  指向创建定时器时登记的 cardreader_app_t，在定时器有效期间保持可用。
 * @retval                无。
 * @note                  监测周期由 thread_timer_start 设置为 400 毫秒。
 * @note                  阶段 1 检测工具切换 → 2 检查介质连接 → 3 更新写入活动。
 */
static void card_reader_moditor_handle(struct thread_timer *ttimer, void *expiry_fn_arg)
{
    /* card_reader 从定时器用户参数取得读卡上下文，以此对象跟踪写入保护及卡状态。 */
    struct cardreader_app_t *card_reader = (struct cardreader_app_t *)expiry_fn_arg;

    /* 阶段 1｜检测工具切换。检测到工具端切换到 STUB 时，把热插拔事件投给主线程；在消息循环中退出读卡模式。 */
    if(usb_mass_storage_stub_mode())
    {
        struct app_msg msg = {0};

        msg.type  = MSG_HOTPLUG_EVENT;             /* 交给主线程的热插拔消息分支处理。 */
        msg.cmd   = HOTPLUG_USB_STUB;              /* 标识切换目标为 USB 调试用的 STUB 接口。 */
        msg.value = HOTPLUG_IN;                    /* 通知 STUB 已接入，主循环据此退出读卡模式。 */
        send_async_msg("main", &msg);
    }

    /* 阶段 2｜检查介质连接。USB 已离开设备模式或主机弹出介质时发送移除事件。监测回调仅发消息，释放存储和视图由主循环负责。 */
    if(!usb_hotplug_device_mode() || usb_mass_storage_ejected())
    {
        struct app_msg msg = {0};

        msg.type  = MSG_HOTPLUG_EVENT;             /* 让主循环按设备热插拔事件处理本次退出。 */
        msg.cmd   = HOTPLUG_USB_DEVICE;            /* 被移除的是读卡模式使用的 USB 设备。 */
        msg.value = HOTPLUG_OUT;                   /* 报告拔出，主循环收到后结束读卡服务。 */
        send_async_msg("main", &msg);
    }

    /* 阶段 3｜更新写入活动。记录介质活动。连续五轮检测到空闲才清除写入标记，此标记会影响按键退出，短暂间隙不会被当作已结束写入。 */
    if(usb_mass_storage_working())
    {
        card_reader->card_write_flag       = 1;    /* 介质仍有访问，按键退出时须先检查写入标志。 */

        /* 刚检测到活动，从下一轮重新累计连续空闲次数。 */
        card_reader->card_state_change_cnt = 0;

#ifdef CONFIG_UI_MANAGER
        card_reader_show_storage_working();
#endif
    }
    else
    {
        card_reader->card_state_change_cnt++;

        /* 达到五轮空闲计数才解除写入保护并复位计数，未到门槛继续观察。 */
        if(card_reader->card_state_change_cnt >= 5)
        {
            /* 已达到五轮空闲门槛，重新开始计数。 */
            card_reader->card_state_change_cnt = 0;

            /* 撤销写入保护标志，允许按键路径退出读卡模式。 */
            card_reader->card_write_flag       = 0;

            /* 卡仍插入才恢复已插卡界面，拔卡状态走对应的界面路径。 */
            if(card_reader->card_plugin)
            {
#ifdef CONFIG_UI_MANAGER
                card_reader_show_card_plugin();
#endif
            }
        }
    }
}

/**
 * @brief    让 USB 主机通过大容量存储访问原由本地 FAT 管理的介质。
 * @param    无。
 * @retval   本实现固定返回 0，未转交各初始化操作的状态。
 * @note     由 card_reader_mode_check 或等待 OTG 就绪的定时器调用；成功路径的对应撤销入口是 card_reader_deinit。
 */
int card_reader_init(void);
struct cardreader_app_t *card_reader_monitor = NULL;

/**
 * @brief                 OTG 等待期结束时复查角色，具备外设角色后启用读卡监测。
 * @param  ttimer         由一次性线程定时器传入，本回调不使用。
 * @param  expiry_fn_arg  登记定时器时传入的上下文，此入口另行取得监测对象。
 * @retval                无。
 */
static void card_reader_init_handle(struct thread_timer *ttimer, void *expiry_fn_arg)
{
    /* USB 已进入 B 外设状态才开始初始化读卡器，仍在等待连线时由定时器再试。 */
    if(usb_hotplug_get_otgstate() == OTG_STATE_B_PERIPHERAL)
    {
#ifdef CONFIG_UI_MANAGER
        card_reader_view_init();
#endif

        /* 读卡初始化成功才为后续监控申请状态对象，失败时跳过成功登记。 */
        if(!card_reader_init())
        {
            /* MSC 已初始化后再申请周期监测对象；分配失败直接返回，这一分支未撤销此前的存储初始化。 */
            card_reader_monitor = app_mem_malloc(sizeof(struct cardreader_app_t));
            if(!card_reader_monitor)       /* 监控对象分配失败时退出回调，不继续解引用。 */
            {
                return;
            }

            card_read_init_ok = true;

#ifdef CONFIG_THREAD_TIMER
            thread_timer_init(&card_reader_monitor->monitor_timer, card_reader_moditor_handle,
                              card_reader_monitor);
            thread_timer_start(&card_reader_monitor->monitor_timer, 400, 400);
#endif
        }
    }
    else
    {
        struct app_msg msg = {0};

        msg.type  = MSG_HOTPLUG_EVENT;     /* 唤醒主循环，由事件分支结束仍在等待的读卡会话。 */
        msg.cmd   = HOTPLUG_USB_DEVICE;    /* 指明此次退出对应 USB 设备。 */
        msg.value = HOTPLUG_OUT;           /* 把等待后仍未就绪的状态报告为设备拔出。 */
        send_async_msg("main", &msg);
    }
}

#ifndef CONFIG_UI_MANAGER
#ifdef CONFIG_USB_MASS_STORAGE
#define PAGE_SIZE	CONFIG_MASS_STORAGE_BUF_SIZE
    static u8_t data_buf[PAGE_SIZE*2] __aligned(4) ;
#endif
#else
    static void *data_buf = NULL;
#endif

/**
 * @brief    让 USB 主机通过大容量存储访问原由本地 FAT 管理的介质。
 * @param    无。
 * @retval   本实现固定返回 0，未转交各初始化操作的状态。
 * @note     由 card_reader_mode_check 或等待 OTG 就绪的定时器调用；成功路径的对应撤销入口是 card_reader_deinit。
 */
int card_reader_init(void)
{
    /* 交接磁盘前，按配置提高性能档并卸载本地 FAT，避免主机和本机文件系统同时持有该卷。 */
#ifdef CONFIG_ACTS_DVFS_DYNAMIC_LEVEL
    dvfs_set_level(DVFS_LEVEL_HIGH_PERFORMANCE, "card_reader");
#endif

#ifdef CONFIG_FS_MANAGER
    fs_manager_disk_uninit(CONFIG_APP_FAT_DISK);
#endif

#ifdef CONFIG_HOTPLUG
#ifdef CONFIG_USB_MASS_STORAGE
    /* 从 USB 空闲态重新建立 PHY 并启动 MSC；传入的缓冲必须在 usb_mass_storage_exit 之前保持有效。 */
    usb_disable();
    usb_phy_enter_b_idle();
    usb_phy_init();

#ifdef CONFIG_UI_MANAGER
    data_buf = ui_mem_gui_alloc(CONFIG_MASS_STORAGE_BUF_SIZE * 2);
#endif

    usb_mass_storage_init(NULL, data_buf, CONFIG_MASS_STORAGE_BUF_SIZE * 2);
#endif

#ifdef CONFIG_FS_MANAGER
    fs_manager_sdcard_enter_high_speed();
#endif
#endif

    return 0;
}

/**
 * @brief    退出 USB 读卡模式，按构建配置恢复本地 FAT 访问及性能档。
 * @param    无。
 * @retval   本实现固定返回 0。
 */
int card_reader_deinit(void)
{
#ifdef CONFIG_USB_MASS_STORAGE
    /* 先撤销主机侧 MSC，再归还从 UI 分配的缓冲；否则驱动可能继续访问已回收的空间。 */
    usb_mass_storage_exit();

#ifdef CONFIG_UI_MANAGER
    if(data_buf)    /* 界面数据缓冲确实已分配才归还，跳过空指针。 */
    {
        ui_mem_gui_free(data_buf);
    }
#endif
#endif

#ifdef CONFIG_FS_MANAGER
    /* 重新挂载本机磁盘后退出 SD 高速状态，对应进入读卡模式时的所有权交接。 */
    fs_manager_disk_init(CONFIG_APP_FAT_DISK);
#endif

#ifdef CONFIG_FS_MANAGER
    fs_manager_sdcard_exit_high_speed();
#endif

#ifdef CONFIG_ACTS_DVFS_DYNAMIC_LEVEL
    dvfs_unset_level(DVFS_LEVEL_HIGH_PERFORMANCE, "card_reader");
#endif

    return 0;
}

/**
 * @brief    由 main 在启动蓝牙前检查 USB 角色，必要时暂时进入读卡器消息循环。
 * @param    无。
 * @retval   0 表示继续普通启动，NO_NEED_INIT_BT 表示由 ATT 工具接管，-ENOMEM 表示无法分配本次读卡状态。
 * @note     阶段 1 检查 USB 角色 → 2 等待 OTG 就绪 → 3 分派读卡器消息 → 4 撤销读卡器资源。
 */
int card_reader_mode_check(void)
{
    /* msg 接收应用消息，类型和值决定热插拔、按键或退出的分派。 */
    struct app_msg msg                   = {0};

    /* result 传给消息完成回调，和函数最终返回的 res 分开。 */
    int result                           = 0;

    /* res 保存模式退出时的函数结果，不覆盖通知回调使用的 result。 */
    int res                              = 0;

    /* terminaltion 控制模式事件循环，收到允许退出的事件后置真。 */
    bool terminaltion                    = false;

    /* exit_by_stub 标记此次因 USB 调试模式切换而退出，供清理后分派。 */
    bool exit_by_stub                    = false;

    /* card_reader 保存本次分配的读卡应用状态，交给监控定时器使用。 */
    struct cardreader_app_t *card_reader = NULL;

    if(!usb_hotplug_device_mode())      /* 当前不是 USB 设备模式就直接返回，避免启动读卡会话。 */
    {
        return 0;
    }

    card_reader = app_mem_malloc(sizeof(struct cardreader_app_t));
    if(!card_reader)                    /* 应用状态分配失败时返回 -ENOMEM，尚未建立监控定时器。 */
    {
        return -ENOMEM;
    }

    /* 阶段 1｜检查 USB 角色。OTG 处于外设模式才接手存储设备，避免与主机模式争用。 */
    if(usb_hotplug_get_otgstate() == OTG_STATE_B_PERIPHERAL)
    {
#ifdef CONFIG_UI_MANAGER
        card_reader_view_init();
#endif

        if(!card_reader_init())         /* 读卡器初始化成功才登记可用状态，失败时不宣告介质可读。 */
        {
            card_read_init_ok = true;
        }
#ifdef CONFIG_THREAD_TIMER
        thread_timer_init(&card_reader->monitor_timer, card_reader_moditor_handle, card_reader);
        thread_timer_start(&card_reader->monitor_timer, 400, 400);
#endif
    }
    else if(usb_hotplug_get_otgstate() == OTG_STATE_B_WAIT_ACON)
    {
        /* 阶段 2｜等待 OTG 就绪。USB 外设仍在等连接，先用定时器延迟初始化。
         * B_WAIT_ACON 下延迟 1000 毫秒复查；定时器回调决定进入周期监测还是发送移除事件。
         */
#ifdef CONFIG_THREAD_TIMER
        thread_timer_init(&card_reader->monitor_timer, card_reader_init_handle, card_reader);
        thread_timer_start(&card_reader->monitor_timer, 1000, 0);
#endif
    }

#ifdef CONFIG_SYS_WAKELOCK
    sys_wake_lock(FULL_WAKE_LOCK);
#endif

#ifdef CONFIG_HOTPLUG
    /* 热插拔初始状态已插卡时设置 card_plugin，与后续插拔消息保持一致。 */
    if(hotplug_manager_get_state(HOTPLUG_SDCARD) == HOTPLUG_IN)
    {
        /* 缓存入场时的 SD 卡插入状态，空闲监测据此决定是否更新指示。 */
        card_reader->card_plugin = 1;
    }
#endif

    /* 阶段 3｜分派读卡器消息。热插拔、电源和退出事件决定卡是否可访问，消息处理后通知发送方。 */
    while(!terminaltion)
    {
        /* 只有实际取得消息才按类型分派；等待超时留给定时器处理。 */
        if(receive_msg(&msg, thread_timer_next_timeout()))
        {
            switch(msg.type)
            {
                case MSG_KEY_INPUT:

                    /* 电源键或菜单键短按抬起时请求退出；是否允许还要检查写保护状态。 */
                    if(msg.value == (KEY_POWER | KEY_TYPE_SHORT_UP) ||
                       msg.value == (KEY_MENU | KEY_TYPE_SHORT_UP))
                    {
                        /* 按键退出读取全局监测对象；它只在延迟初始化成功后分配，直接进入读卡模式或分配失败时，这里可能解引用空指针。 */
                        if(!card_reader_monitor->card_write_flag)
                        {
                            terminaltion = true;
                        }
                    }
                    break;

#ifdef CONFIG_UI_MANAGER
                case MSG_UI_EVENT:
                    //ui_message_dispatch(msg.sender, msg.cmd, msg.value);
                    break;
#endif

#ifdef CONFIG_PLAYTTS
                case MSG_TTS_EVENT:

                    /* 只有 TTS 的开始播放事件才驱动播放器，其他 TTS 事件略过。 */
                    if(msg.cmd == TTS_EVENT_START_PLAY)
                    {
                        tts_manager_play_process();
                    }
                    break;
#endif

                case MSG_HOTPLUG_EVENT:

                    /* 移除事件按 USB 与 SD 卡分别处理，前者退出、后者更新介质状态。 */
                    if(msg.value == HOTPLUG_OUT)
                    {
                        switch(msg.cmd)
                        {
                            case HOTPLUG_USB_DEVICE:
                                terminaltion = true;
                                break;
                            case HOTPLUG_SDCARD:
#ifdef CONFIG_USB_MASS_STORAGE
                                usb_mass_storage_remove_lun();
#endif

#ifdef CONFIG_SEG_LED_MANAGER
                                /* 读卡器初始化成功才在退卡时熄灭 SD 指示，避免展示未启用介质。 */
                                if(card_read_init_ok)
                                {
                                    seg_led_display_icon(SLED_SD, false);
                                }
#endif

                                /* 清除插卡标志，监测线程后续不会再按有卡状态显示。 */
                                card_reader->card_plugin = 0;
                                break;
                        }
                    }
                    else if(msg.value == HOTPLUG_IN)
                    {
                        /* 插入事件按实际设备种类登记，非插入消息不进入此分支。 插入的是 SD 卡才
                         * 更新卡标志并通知存储与显示。
                         */
                        if(msg.cmd == HOTPLUG_SDCARD)
                        {
#ifdef CONFIG_SEG_LED_MANAGER
                            /* 初始化成功才点亮插卡指示，其余状态仍等待可用。 */
                            if(card_read_init_ok)
                            {
                                seg_led_display_icon(SLED_SD, true);
                            }
#endif

#ifdef CONFIG_USB_MASS_STORAGE
                            usb_mass_storage_add_lun(MSC_DISK_SD);
#endif

                            /* 记住重新插入的 SD 卡，供读卡模式的监测使用。 */
                            card_reader->card_plugin = 1;
                        }
                        else if(msg.cmd == HOTPLUG_USB_STUB)
                        {
                            /* USB 调试设备插入时结束读卡模式并登记 stub 退出原因。 */
                            terminaltion = true;
                            app_switch_remove_app(APP_ID_USOUND);
                            exit_by_stub = true;
                        }
                    }
                    break;

#ifndef CONFIG_SIMULATOR
                case MSG_BAT_CHARGE_EVENT:
                    /* power_supply_report 已更新电压及电量。此循环在蓝牙初始化前占用主线程，仍需处理严重低电关机；USB 拔出由热插拔分支处理。 */
                    if(msg.cmd == BAT_CHG_EVENT_BATTERY_TOO_LOW)
                    {
                        system_power_off();
                    }
                    break;
#endif

                case MSG_EARLY_SUSPEND_APP:
                case MSG_LATE_RESUME_APP:
                    break;
                default:
                    SYS_LOG_ERR("error type: 0x%x! \n", msg.type);
                    continue;
            }
            if(msg.callback != NULL)    /* 消息提供完成回调才回报处理结果，空回调跳过。 */
            {
                msg.callback(&msg, result, NULL);
            }
        }

        thread_timer_handle_expired();
    }

    /* 阶段 4｜撤销读卡器资源。仅对已启用的存储执行 deinit，随后停定时器、释放本次上下文，并归还进入时取得的唤醒锁。 */
    if(card_read_init_ok)
    {
        card_reader_deinit();
    }

    thread_timer_stop(&card_reader->monitor_timer);

#ifdef CONFIG_UI_MANAGER

    card_reader_view_deinit();
#endif

    app_mem_free(card_reader);

#if defined(CONFIG_TOOL) && defined(CONFIG_STUB_USB)
    /* 工具端接管且确认进入 ATT 模式时，把 NO_NEED_INIT_BT 交给 main，跳过普通蓝牙初始化。 */
    if(exit_by_stub && tool_init() == STUB_PC_TOOL_ATT_MODE)
    {
        res = NO_NEED_INIT_BT;
    }
#endif

#ifdef CONFIG_SYS_WAKELOCK
    sys_wake_unlock(FULL_WAKE_LOCK);
#endif

    return res;
}
