/*
 * Copyright (c) 2019 Actions Semiconductor Co., Ltd
 *
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * @file system app input
 */
#include <mem_manager.h>
#include <msg_manager.h>
#include <sys_monitor.h>
#include "sys_wakelock.h"
#include "system_app.h"
#ifdef CONFIG_EPD_SE0390NQZ02
#include "epd_se0390nqz02.h"    /* 声明 EPD UI 请求和入队入口。 */
#endif

#ifdef CONFIG_PLAYTTS
#include "tts_manager.h"
#endif

#ifdef CONFIG_INPUT_MANAGER
void _system_key_event_cb(uint32_t key_value, uint16_t type)
{
	if ((key_value & KEY_TYPE_DOUBLE_CLICK) == KEY_TYPE_DOUBLE_CLICK
		|| (key_value & KEY_TYPE_TRIPLE_CLICK) == KEY_TYPE_TRIPLE_CLICK
		|| (key_value & KEY_TYPE_SHORT_UP) == KEY_TYPE_SHORT_UP
		|| (key_value & KEY_TYPE_LONG_DOWN) == KEY_TYPE_LONG_DOWN) {
		/** need process key tone */
	#ifdef CONFIG_PLAY_KEYTONE
		//key_tone_play();
	#endif
	}

	/*filter onoff key for power on */
	if (((key_value & ~KEY_TYPE_ALL) == KEY_POWER)
		&& (os_uptime_get() < 1800))	{
		input_manager_filter_key_itself();
	}

}

void system_sr_input_event_handle(void *value)
{
	void *fg_app = app_manager_get_current_app();

	if (fg_app) {
		struct app_msg  msg = {0};

		msg.type = MSG_SR_INPUT;
		msg.value = *(int *)value;
		send_async_msg(fg_app, &msg);
	}
}

void system_input_event_handle(uint32_t key_event)
{

#ifdef CONFIG_SYS_WAKELOCK
	sys_wake_lock(FULL_WAKE_LOCK);
#endif

#ifdef CONFIG_PLAYTTS
	if ((key_event & KEY_TYPE_DOUBLE_CLICK) == KEY_TYPE_DOUBLE_CLICK
		|| (key_event & KEY_TYPE_TRIPLE_CLICK) == KEY_TYPE_TRIPLE_CLICK
		|| (key_event & KEY_TYPE_SHORT_UP) == KEY_TYPE_SHORT_UP
		|| (key_event & KEY_TYPE_LONG_DOWN) == KEY_TYPE_LONG_DOWN) {
//		tts_manager_stop(NULL);
	}
#endif

	SYS_LOG_INF(" 0x%x\n", key_event);
#ifdef CONFIG_EPD_SE0390NQZ02
    /* 优先处理阅读器按键。按键释放时只发异步请求，GPIO 与刷屏由 EPD worker 负责。 */
    if((key_event & ~KEY_TYPE_ALL) == KEY_TBD)                                               /* 去掉事件类型位后只拦截板上用于阅读器的 KEY_TBD。 */
    {
        uint32_t type = key_event & KEY_TYPE_ALL;                                            /* type 保留短按、长按等事件类型位。 */
        int err = 0;                                                                         /* err 初始为 0，只有释放事件提交请求时才改为接纳结果。 */
        if(type == KEY_TYPE_SHORT_UP || type == KEY_TYPE_LONG_UP)                            /* 仅短按释放或长按释放产生阅读动作，按下及持续阶段跳过。 */
        {
            err = epd_ui_submit(type == KEY_TYPE_SHORT_UP ? EPD_UI_MOVE : EPD_UI_SELECT);    /* 短按移动选项或翻页，长按确认或打开阅读菜单。 */
        }

        /* 输出原始事件、是否为可处理的释放以及排队返回码。 */
        printk("EPD key event=0x%08x release=%u enqueue=%d\n", key_event,
               type == KEY_TYPE_SHORT_UP || type == KEY_TYPE_LONG_UP, err);
        goto release_lock;                                                                   /* 阅读器已消费此按键，跳到本函数原有唤醒锁释放点。 */
    }
#endif

#ifdef CONFIG_SYS_STANDBY
	/**drop fisrt key event when resume*/
	if (system_wakeup_time() > 800 && system_is_screen_on()) {
#endif
	#ifdef CONFIG_UI_MANAGER
		ui_manager_dispatch_key_event(key_event);
	#else
		char * app_id = app_manager_get_current_app();
		struct app_msg msg = {
			.type = MSG_KEY_INPUT,
			.value = key_event,
		};
		if (app_id != NULL) {
			send_async_msg(app_id, &msg);
		}
	#endif
#ifdef CONFIG_SYS_STANDBY
	} else {
		SYS_LOG_INF("drop key workup %d \n",system_wakeup_time());
	}
#endif

#ifdef CONFIG_SYS_WAKELOCK
#ifdef CONFIG_EPD_SE0390NQZ02
release_lock:                                                                                /* KEY_TBD 分支和普通事件共用的 FULL_WAKE_LOCK 释放入口。 */
#endif
	sys_wake_unlock(FULL_WAKE_LOCK);
#endif
}
#endif

void system_input_handle_init(void)
{
#ifdef CONFIG_INPUT_MANAGER
	input_manager_init(_system_key_event_cb);
	/** input init is locked ,so we must unlock*/
	input_manager_unlock();
#endif
}
