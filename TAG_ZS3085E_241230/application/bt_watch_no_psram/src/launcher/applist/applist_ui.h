/*
 * Copyright (c) 2020 Actions Technology Co., Ltd
 *
 * SPDX-License-Identifier: Apache-2.0
 */

#ifndef SRC_LAUNCHER_APPLIST_UI_H_
#define SRC_LAUNCHER_APPLIST_UI_H_

/*********************
 *      INCLUDES
 *********************/
#include <app_ui.h>

/**********************
 *      TYPEDEFS
 **********************/
enum {
	APPLIST_MODE_GRID = 0,
	APPLIST_MODE_LIST,
	APPLIST_MODE_WATERWHEEL,
	APPLIST_MODE_CELLULAR,
	APPLIST_MODE_WONHOT,
	APPLIST_MODE_TURNTABLE,
	APPLIST_MODE_WATERFALL,
	NUM_APPLIST_MODES,
};

typedef struct applist_ui_presenter {
	uint8_t (*get_view_mode)(void);
	void (*set_view_mode)(uint8_t mode);

	void (*load_scroll_value)(int16_t *scrl_x, int16_t *scrl_y);
	void (*save_scroll_value)(int16_t scrl_x, int16_t scrl_y);

	bool (*phone_is_on)(void);
	void (*toggle_phone)(void);

	bool (*vibrator_is_on)(void);
	void (*toggle_vibrator)(void);

	bool (*aod_mode_is_on)(void);
	void (*toggle_aod_mode)(void);

	void (*open_stopwatch)(void);
	void (*open_alarmclock)(void);
#ifndef CONFIG_P4_R15_TRIM
	void (*open_compass)(void);
	void (*open_longview)(void);
#endif
	void (*open_alipay)(void);
	void (*open_wxpay)(void);
#ifndef CONFIG_P4_R15_TRIM
	void (*open_gps)(void);
#endif
	void (*open_vib_set)(void);
	void (*open_setting)(void);
	void (*set_scroll_anim_mode)(int mode);
	int (*get_scroll_anim_mode)(void);
} applist_ui_presenter_t;

extern const applist_ui_presenter_t g_applist_ui_presenter;

/**********************
 * GLOBAL PROTOTYPES
 **********************/
/**
 * Enter APPLIST_UI
*/
int applist_ui_proc(void * scr, uint8_t msg_id, void * msg_data);

#endif /* SRC_LAUNCHER_APPLIST_UI_H_ */
