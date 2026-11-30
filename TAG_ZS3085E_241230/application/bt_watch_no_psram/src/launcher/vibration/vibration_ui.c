/* VIB_UI 通过 vibration_view_presenter 提供档位、启停和频率回调。当前板的 board_cfg.h 将 CONFIG_VIBRATOR 设为 0，把 GPIO57 留给 SPI2；界面仍可显示和更新缓存档位。 */
/*
 * Copyright (c) 2020 Actions Technology Co., Ltd
 *
 * SPDX-License-Identifier: Apache-2.0
 */

#include <os_common_api.h>
#include <app_ui.h>
#include "vibration_ui.h"

#ifndef CONFIG_SIMULATOR
#include "drivers/vibrator.h"
#endif

#define PWM_CHAN 1    /* 振动硬件调用使用的 PWM 通道号。 */

static uint8_t current_level = 0;    /* 当前档位从 LEVEL_1 的索引 0 开始。 */

/**
 * @brief    根据当前档位启动振动通道。
 * @param    无。
 * @retval   无。
 * @note     由 vibration_view_presenter.start 或 vibration_set_level 调用。
 */
static void vibration_start(void);

/**
 * @brief    停止界面控制的振动通道。
 * @param    无。
 * @retval   无。
 * @note     通过 vibration_view_presenter.stop 调用。
 */
static void vibration_stop(void);

/**
 * @brief         缓存新档位并立即尝试把强度应用到振动通道。
 * @param  level  vib_strength 的有效索引 LEVEL_1～LEVEL_3，调用方负责范围检查。
 * @retval        无。
 * @note          由 vibration_scene.c 经 presenter->set_level 分派。
 */
static void vibration_set_level(uint8_t level);

/**
 * @brief    提供界面回显所需的缓存档位。
 * @param    无。
 * @retval   返回软件档位索引；硬件驱动缺失时索引仍可更新。
 */
static uint8_t vibration_get_level(void);

/**
 * @brief        把场景给出的 PWM 频率交给振动驱动。
 * @param  freq  由 vibration_scene.c 通过 presenter->set_freq 提供的 PWM 频率，原值透传。
 * @retval       无。
 */
static void vibration_set_freq(uint32_t freq);

static uint8_t vib_strength[LEVEL_NUM] = {
        40,    /* 第一档占空比为 40%，索引 LEVEL_1。 */
        60,    /* 第二档占空比为 60%，索引 LEVEL_2。 */
        90,    /* 第三档占空比为 90%，索引 LEVEL_3。 */
};

const vibration_view_presenter_t vibration_view_presenter = {
    .start     = vibration_start,        /* 呈现层启动回调绑定到本文件硬件包装。 */
    .stop      = vibration_stop,         /* 呈现层停止回调绑定到本文件硬件包装。 */
    .set_level = vibration_set_level,    /* 设置档位时同步缓存并应用振动强度。 */
    .get_level = vibration_get_level,    /* 获取当前缓存档位。 */
    .set_freq  = vibration_set_freq      /* 频率设置转交本文件的可选硬件包装。 */
};

/**
 * @brief    根据当前档位启动振动通道。
 * @param    无。
 * @retval   无。
 * @note     由 vibration_view_presenter.start 或 vibration_set_level 调用。
 */
static void vibration_start(void)
{
#ifndef CONFIG_SIMULATOR

    /* dev：先按板级设备名查找驱动；绑定失败直接退出。
     * 仅在设备就绪时向 PWM_CHAN 提交 vib_strength 的百分比。
     */
    const struct device *dev = device_get_binding(CONFIG_VIBRATOR_DEV_NAME);
    if(!dev)    /* 绑定不到振动器时退出启动操作，避免向空设备发指令。 */
    {
        return;
    }

    vibrat_start(dev, PWM_CHAN, vib_strength[current_level]);
#endif

    return;
}

/**
 * @brief    停止界面控制的振动通道。
 * @param    无。
 * @retval   无。
 * @note     通过 vibration_view_presenter.stop 调用。
 */
static void vibration_stop(void)
{
#ifndef CONFIG_SIMULATOR

    /* dev：沿相同设备名与通道关闭 PWM。禁用振动驱动的板级配置无需停用外设。 */
    const struct device *dev = device_get_binding(CONFIG_VIBRATOR_DEV_NAME);
    if(!dev)    /* 绑定不到振动器时退出停止操作，无可用设备可调用。 */
    {
        return;
    }

    vibrat_stop(dev, PWM_CHAN);
#endif

    return;
}

/**
 * @brief         缓存新档位并立即尝试把强度应用到振动通道。
 * @param  level  vib_strength 的有效索引 LEVEL_1～LEVEL_3，调用方负责范围检查。
 * @retval        无。
 * @note          由 vibration_scene.c 经 presenter->set_level 分派。
 */
static void vibration_set_level(uint8_t level)
{
    /* 仅在档位改变时更新索引并重新启动对应占空比；该入口由界面保障 level 在 vib_strength 的范围内。 */
    if(current_level == level)
    {
        return;
    }

    current_level = level;
    vibration_start();
    return;
}

/**
 * @brief    提供界面回显所需的缓存档位。
 * @param    无。
 * @retval   返回软件档位索引；硬件驱动缺失时索引仍可更新。
 */
static uint8_t vibration_get_level(void)
{
    /* 呈现层读取 current_level 缓存以回显选中的档位；该查询不触发马达，也不重新读取持久化配置。 */
    return current_level;
}

/**
 * @brief        把场景给出的 PWM 频率交给振动驱动。
 * @param  freq  由 vibration_scene.c 通过 presenter->set_freq 提供的 PWM 频率，原值透传。
 * @retval       无。
 */
static void vibration_set_freq(unsigned int freq)
{
#ifndef CONFIG_SIMULATOR

    /* dev：从设备函数表分派频率设置，板上没有振动驱动时到此返回；UI 缓存档位不受影响。 */
    const struct device *dev = device_get_binding(CONFIG_VIBRATOR_DEV_NAME);
    if(!dev)    /* 没有绑定振动设备就跳过频率更新，避免访问空指针。 */
    {
        return;
    }

    vibrat_set_freq_param(dev, PWM_CHAN, freq);
#endif

    return;
}

/**
 * @brief             经 app_ui_stack_forward 打开使用 vibration_view_presenter 的 VIB_UI。
 * @param  anim_type  界面栈切换动画类型。
 * @retval            无。
 */
void vibration_ui_enter(int anim_type)
{
    /* 将 VIB_UI 和过渡动画交给应用视图栈；后续显示和视图生命周期由栈管理。 */
    app_ui_stack_forward(VIB_UI, anim_type);
}
