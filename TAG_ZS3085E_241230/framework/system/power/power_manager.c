/*
 * Copyright (c) 2019 Actions Semiconductor Co., Ltd
 *
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * @file power_manager.c
 * @brief power_manager_init 绑定电池设备。驱动通知由 power_supply_report 缓存并转给主线程，系统监测任务负责电量上报和低电通知。
 */
#if defined(CONFIG_SYS_LOG)
#define SYS_LOG_NO_NEWLINE
#ifdef SYS_LOG_DOMAIN
#undef SYS_LOG_DOMAIN
#endif
#define SYS_LOG_DOMAIN "power"
#endif

#include <os_common_api.h>
#include <mem_manager.h>
#include <msg_manager.h>
#include <sys_event.h>
#include <sys_monitor.h>
#include <property_manager.h>

#ifndef CONFIG_SIMULATOR
#include <drivers/power_supply.h>
#endif

#ifdef CONFIG_BLUETOOTH
#include <bt_manager.h>
#endif

#ifdef CONFIG_SYS_WAKELOCK
#include <sys_wakelock.h>
#endif

#include <stdlib.h>
#include <stdio.h>

/* 三个电压阈值以微伏为单位；BOOTPOWER 仅用于下方已停用的启动检查。默认低电提醒间隔 DEFAULT_REPORT_PERIODS 以毫秒计。 */
#define DEFAULT_BOOTPOWER_LEVEL	3100000
#define DEFAULT_NOPOWER_LEVEL	    3400000
#define DEFAULT_LOWPOWER_LEVEL	3600000

#define DEFAULT_REPORT_PERIODS	(60*1000)

struct power_manager_info {
    struct device *dev;
    bat_charge_callback_t cb;
    bat_charge_event_t event;
    bat_charge_event_para_t *para;
    int nopower_level;
    int lowpower_level;
    int current_vol;
    int current_cap;
    int slave_vol;
    int slave_cap;
    int battary_changed;
    uint32_t charge_full_flag;
    uint32_t report_timestamp;
    uint32_t wakelock_flag;
};

struct power_manager_info *power_manager = NULL;

/**
 * @brief         将驱动回调中的电池读数缓存，并向主线程投递事件号。
 * @param  event  电池驱动报告的事件类型，决定本次读取 para 的哪个字段。
 * @param  para   电压、电量变化事件要求相应载荷有效；其他分支不解引用此指针。
 * @retval        无。
 * @note          power_manager_init 经 power_supply_register_notify 登记此回调；MSG_BAT_CHARGE_EVENT 传递事件号，不借用 para。
 * @note          阶段 1 检查通知接收端 → 2 记录电池变化 → 3 投递充电消息。
 */
void power_supply_report(bat_charge_event_t event, bat_charge_event_para_t *para)
{
    /* msg 是投给主线程的电池事件，先清零再填类型和事件号。 */
    struct app_msg msg = {0};

    /* 阶段 1｜检查通知接收端。power_manager 尚未建立时不能缓存电池事件，直接结束回调。 */
    if(!power_manager)
    {
        return;
    }

    SYS_LOG_INF("event %d\n", event);

    /* 阶段 2｜记录电池变化。按事件分别更新充满、电压与容量状态，供后续监测读取。 */
    switch(event)
    {
        case BAT_CHG_EVENT_DC5V_IN:
            break;
        case BAT_CHG_EVENT_DC5V_OUT:
            break;
        case BAT_CHG_EVENT_CHARGE_START:
            break;
        case BAT_CHG_EVENT_CHARGE_FULL:
            power_manager->charge_full_flag = 1;    /* 记录满电通知，周期处理读取并清除此标志。 */
            break;

        case BAT_CHG_EVENT_VOLTAGE_CHANGE:
            SYS_LOG_INF("voltage change %u uV\n", para->voltage_val);

            /* 保存驱动最新上报的电压值（µV），供后续低电阈值比较。 */
            power_manager->current_vol = para->voltage_val;
            break;

        case BAT_CHG_EVENT_CAP_CHANGE:
            SYS_LOG_INF("cap change %u\n", para->cap);

            /* 本机容量缓存接收驱动上报值，供下一轮电量比较。 */
            power_manager->current_cap     = para->cap;
            power_manager->battary_changed = 1;     /* 置位后电源管理任务才会处理这次电量变化。 */
            break;

        case BAT_CHG_EVENT_EXIT_MINI_CHARGE:
            break;

        default:
            break;
    }

    /* 阶段 3｜投递充电消息。MSG_BAT_CHARGE_EVENT 将需分派的事件送入应用线程，驱动回调不在这里处理界面。 */
    msg.type = MSG_BAT_CHARGE_EVENT;                /* 消息类型把事件分派给电池充电处理分支。 */

    /* 命令字段保留具体的电源事件，接收方用它区分充电状态。 */
    msg.cmd  = event;
    send_async_msg("main", &msg);
}

/**
 * @brief            从已绑定电池设备读取一个整型属性。
 * @param  property  power_supply_property 中适用于读取的属性号。
 * @retval           成功返回属性值；设备未绑定或读取失败均返回 -ENODEV。
 */
static int get_system_bat_info(int property)
{
    /* val 接收电源驱动读回的属性，成功后取其整数成员。 */
    union power_supply_propval val;

    /* ret 保存驱动读取状态，失败时不能使用 val。 */
    int ret;

    /* 管理器未建立或电池设备未绑定时，属性操作没有接收方，返回 -ENODEV。 */
    if(!power_manager || !power_manager->dev)
    {
        SYS_LOG_ERR("dev not found\n");
        return -ENODEV;
    }

    /* 只在驱动读成功后取 val.intval，负错误在这里统一映射为 -ENODEV。 */
    ret = power_supply_get_property(power_manager->dev, property, &val);

    /* 驱动读取属性返回负值时，val 没有可用读数，向上层报告 -ENODEV。 */
    if(ret < 0)
    {
        SYS_LOG_ERR("get property err %d\n", ret);
        return -ENODEV;
    }

    return val.intval;
}

/**
 * @brief            借助电池设备接口提交一个控制请求。
 * @param  property  需设置的属性或执行的控制命令。
 * @param  val       按命令约定输入或接收参数，无载荷命令可传 NULL。
 * @retval           设备未绑定返回 -ENODEV，完成调用返回 0。
 */
static int set_system_bat_info(int property, union power_supply_propval *val)
{
    /* 管理器未建立或电池设备未绑定时，属性操作没有接收方，返回 -ENODEV。 */
    if(!power_manager || !power_manager->dev)
    {
        SYS_LOG_ERR("dev not found\n");
        return -ENODEV;
    }

    /* 设置回调没有状态返回；本层的 0 表示已分派，不能用来确认硬件状态已变化。 */
    power_supply_set_property(power_manager->dev, property, val);

    return 0;
}

/**
 * @brief    取得向上层报告的容量。
 * @param    无。
 * @retval   通常为百分比；TWS 主机取本地读数与从机缓存的较大值，其他分支透传本地属性结果。
 */
int power_manager_get_battery_capacity(void)
{
#ifdef CONFIG_TWS
    /* report_cap 从本机容量起算，TWS 主机还要与从机值比较。 */
    int report_cap = get_system_bat_info(POWER_SUPPLY_PROP_CAPACITY);

    /* TWS 主机在两端电量间取较大值；返回给上层的报告可能与本机容量不同。 */
    if(bt_manager_tws_get_dev_role() == BTSRV_TWS_MASTER)
    {
        /* 对端的电量百分比更高时选用对端值，否则沿用本机百分比。 */
        if(report_cap < power_manager->slave_cap)
        {
            report_cap = power_manager->slave_cap;
        }
    }

    return report_cap;
#else
    return get_system_bat_info(POWER_SUPPLY_PROP_CAPACITY);
#endif
}

/**
 * @brief    读取本机电池容量。
 * @param    无。
 * @retval   成功返回百分比，失败返回 -ENODEV。
 */
int power_manager_get_battery_capacity_local(void)
{
    /* 以 POWER_SUPPLY_PROP_CAPACITY 选择驱动属性；get_system_bat_info 将读取失败映射为 -ENODEV，调用者应先区分状态码与实际读数。 */
    return get_system_bat_info(POWER_SUPPLY_PROP_CAPACITY);
}

/**
 * @brief    读取电池驱动的充电状态枚举。
 * @param    无。
 * @retval   返回 POWER_SUPPLY_PROP_STATUS 对应的状态，失败返回 -ENODEV。
 */
int power_manager_get_charge_status(void)
{
    /* 以 POWER_SUPPLY_PROP_STATUS 选择驱动属性；get_system_bat_info 将读取失败映射为 -ENODEV，调用者应先区分状态码与实际读数。 */
    return get_system_bat_info(POWER_SUPPLY_PROP_STATUS);
}

/**
 * @brief    读取当前电池端电压。
 * @param    无。
 * @retval   成功返回微伏值，失败返回 -ENODEV。
 */
int power_manager_get_battery_vol(void)
{
    /* 以 POWER_SUPPLY_PROP_VOLTAGE_NOW 选择驱动属性；get_system_bat_info 将读取失败映射为 -ENODEV，调用者应先区分状态码与实际读数。 */
    return get_system_bat_info(POWER_SUPPLY_PROP_VOLTAGE_NOW);
}

/**
 * @brief    查询外部直流电源是否接入。
 * @param    无。
 * @retval   返回 POWER_SUPPLY_PROP_DC5V 的在线状态，失败返回 -ENODEV。
 */
int power_manager_get_dc5v_status(void)
{
    /* 以 POWER_SUPPLY_PROP_DC5V 选择驱动属性；get_system_bat_info 将读取失败映射为 -ENODEV，调用者应先区分状态码与实际读数。 */
    return get_system_bat_info(POWER_SUPPLY_PROP_DC5V);
}

/**
 * @brief    查询充电盒使用的直流供电状态属性。
 * @param    无。
 * @retval   返回驱动报告的状态；设备缺失或属性未实现时为 -ENODEV。
 */
int power_manager_get_dc5v_status_chargebox(void)
{
    /* 以 POWER_SUPPLY_PROP_DC5V_STATUS 选择驱动属性；get_system_bat_info 将读取失败映射为 -ENODEV，调用者应先区分状态码与实际读数。 */
    return get_system_bat_info(POWER_SUPPLY_PROP_DC5V_STATUS);
}

/**
 * @brief    读取外部直流输入电压。
 * @param    无。
 * @retval   Leopard 内置电池驱动返回毫伏值；属性读取失败返回 -ENODEV。
 */
int power_manager_get_dc5v_voltage(void)
{
    /* 以 POWER_SUPPLY_PROP_DC5V_VOLTAGE 选择驱动属性；get_system_bat_info 将读取失败映射为 -ENODEV，调用者应先区分状态码与实际读数。 */
    return get_system_bat_info(POWER_SUPPLY_PROP_DC5V_VOLTAGE);
}

/**
 * @brief    提交充电盒直流输入下拉命令。
 * @param    无。
 * @retval   设备缺失返回 -ENODEV，完成命令分派返回 0。
 */
int power_manger_set_dc5v_pulldown(void)
{
    /* 向电源设备发送无参数的下拉命令；set_system_bat_info 返回 0 表示已分派，未绑定设备时返回 -ENODEV。 */
    return set_system_bat_info(POWER_SUPPLY_SET_DC5V_PULLDOWM, NULL);
}

/**
 * @brief           向充电驱动提供系统消耗电流估计值。
 * @param  consume  系统消耗电流，单位为毫安。
 * @retval          设备未绑定返回 -ENODEV，提交设置后返回 0。
 */
int power_manger_set_init_charge_consume_ma(int consume)
{
    /* 把系统消耗的毫安数装入 val.intval，随 POWER_SUPPLY_SET_CONSUME_MA 同步交给电源驱动；设备未就绪时上层收到负值。 */
    union power_supply_propval val;

    val.intval = consume;    /* 以整数属性传递估计的系统耗电流（mA），供充电驱动使用。 */
    SYS_LOG_INF("setting init charge consume ma %d\n", consume);
    return set_system_bat_info(POWER_SUPPLY_SET_CONSUME_MA, &val);
}

/**
 * @brief    发出唤醒充电盒请求并读取驱动填回的结果。
 * @param    无。
 * @retval   设备缺失返回 -ENODEV；其余情况依赖驱动为 POWER_SUPPLY_WAKE_CHARGER_BOX 填写 val.intval。
 */
int power_manger_wake_charger_box(void)
{
    /* ret：以同一个 val 接收驱动填回的唤醒结果；分派出错时直接交还错误，避免读取无效结果。 */
    int ret;

    /* val 交给充电盒驱动填写唤醒结果，分派成功后才读取。 */
    union power_supply_propval val;

    ret = set_system_bat_info(POWER_SUPPLY_WAKE_CHARGER_BOX, &val);

    /* 唤醒命令分派失败即交回负值，避免把未填的 val 当作充电盒回执。 */
    if(ret < 0)
    {
        return ret;
    }

    return val.intval;
}

/**
 * @brief            接收对端电池状态并请求下一轮刷新上报。
 * @param  capacity  从机报告的电量百分比。
 * @param  vol       从机上报报文携带的电压字段，按收到的数值保存。
 * @retval           写入缓存后返回 0。
 */
int power_manager_set_slave_battery_state(int capacity, int vol)
{
    /* 更新从机电压、容量后置位 battary_changed，使下一轮电量处理能看到这一组缓存；此处没有重新采样本机电池。
     * 保存对端上报的电压，和本机的 current_vol 分开记录。 */
    power_manager->slave_vol       = vol;
    power_manager->slave_cap       = capacity;    /* 保存对端的容量；TWS 主机汇总电量时会读此值。 */
    power_manager->battary_changed = 1;           /* 标记有尚未处理的电池变化，交给后续周期任务。 */
    SYS_LOG_INF("vol %dmv cap %d\n", vol, capacity);
    return 0;
}

/**
 * @brief    按外部供电和电池电压判定是否达到关机阈值。
 * @param    无。
 * @retval   只有直流状态值为零且读取的电压不高于 nopower_level 时为 true；函数没有单独区分属性错误。
 */
bool power_manager_check_is_no_power(void)
{
    /* 外部供电状态非零时跳过关机阈值检查；否则用本机电压和 nopower_level 比较，结果交给上层决定是否关机。 */
    if(power_manager_get_dc5v_status())
    {
        return false;
    }

    /* 未接外部电源且本机电压降到 nopower_level 或以下时，报告达到关机阈值。 */
    if(power_manager_get_battery_vol() <= power_manager->nopower_level)
    {
        SYS_LOG_INF("%d %d too low", power_manager_get_battery_vol(), power_manager_get_battery_capacity_local());
        return true;
    }

    return false;
}

/**
 * @brief    判断驱动状态是否指示低电。
 * @param    无。
 * @retval   仅 POWER_SUPPLY_STATUS_BAT_LOWPOWER 返回 true，读取失败也返回 false。
 */
bool power_manager_check_bat_is_lowpower(void)
{
    /* state：只有状态值等于 POWER_SUPPLY_STATUS_BAT_LOWPOWER 才报告低电；读属性失败也会落入 false。 */
    int state = get_system_bat_info(POWER_SUPPLY_PROP_STATUS);

    /* 驱动明确报告 BAT_LOWPOWER 才判低电，其他状态返回 false。 */
    if(state == POWER_SUPPLY_STATUS_BAT_LOWPOWER)
    {
        return true;
    }

    return false;
}

/**
 * @brief    判断驱动状态是否指示已充满。
 * @param    无。
 * @retval   仅 POWER_SUPPLY_STATUS_FULL 返回 true，读取失败也返回 false。
 */
bool power_manager_check_bat_is_full(void)
{
    /* state：用电源驱动的 POWER_SUPPLY_STATUS_FULL 判定充满；读取失败不会报告满电。 */
    int state = get_system_bat_info(POWER_SUPPLY_PROP_STATUS);

    /* 只有驱动状态为 FULL 才报告已充满。 */
    if(state == POWER_SUPPLY_STATUS_FULL)
    {
        return true;
    }

    return false;
}

/**
 * @brief    根据驱动状态判断是否存在电池。
 * @param    无。
 * @retval   仅 POWER_SUPPLY_STATUS_BAT_NOTEXIST 返回 false，读取失败也进入 true 分支。
 */
bool power_manager_check_bat_exit(void)
{
    /* state：仅 POWER_SUPPLY_STATUS_BAT_NOTEXIST 表示无电池；其他值（包括读取失败的负值）都会报告存在。 */
    int state = get_system_bat_info(POWER_SUPPLY_PROP_STATUS);

    /* BAT_NOTEXIST 表示电池缺失；本接口对其他状态返回存在。 */
    if(state == POWER_SUPPLY_STATUS_BAT_NOTEXIST)
    {
        return false;
    }

    return true;
}

/**
 * @brief    在进入 S4 前向电源设备发出预关机命令。
 * @param    无。
 * @retval   设备缺失返回 -ENODEV，命令交给驱动后返回 0。
 */
int power_manager_set_before_poweroff(void)
{
    /* 进入 S4 前先检查设备绑定，再向电源驱动提交预关机属性；未绑定时返回 -ENODEV，成功分派后返回 0。 */
    if(!power_manager || !power_manager->dev)
    {
        SYS_LOG_ERR("dev not found\n");
        return -ENODEV;
    }

    power_supply_set_property(power_manager->dev, POWER_SUPPLY_SET_BEFORE_ENTER_S4, NULL);

    return 0;
}

/**
 * @brief    按 TWS 构建配置打包本机电量信息并通知对端。
 * @param    无。
 * @retval   固定返回 0；未编入 TWS 时不发送事件。
 */
int power_manager_sync_slave_battery_state(void)
{
    /* send_value 保存发给 TWS 对端的电池事件载荷，布局取决于协议配置。 */
    uint32_t send_value;

#ifdef CONFIG_BT_TWS_US281B
    send_value = power_manager->current_cap / 10;
#else
    /* TWS_BATTERY_EVENT 的常规格式使用高八位存容量，其余位用于电压；对端 bt_manager_tws.c 用相同布局拆包。 */
    send_value = (power_manager->current_cap << 24) | power_manager->current_vol;
#endif

#ifdef CONFIG_TWS
    bt_manager_tws_send_event(TWS_BATTERY_EVENT, send_value);
#endif

    return 0;
}

/**
 * @brief    由系统监测任务处理待上报电量、充电唤醒锁及低电阈值。
 * @param    无。
 * @retval   管理器尚未就绪返回 -ESRCH，完成本轮检查返回 0。
 * @note     阶段 1 检查电源状态 → 2 分发电量变化 → 3 调整充电唤醒锁 → 4 判断低电与充满。
 */
static int _power_manager_work_handle(void)
{
    /* 阶段 1｜检查电源状态。没有 power_manager 时本轮监测直接结束。 */
    if(!power_manager)
    {
        return -ESRCH;
    }

    /* 阶段 2｜分发电量变化。USB 读卡可能先于 bt_manager_init。启用 HFP 时将待上报标记保留到蓝牙就绪；本轮仍继续检查唤醒锁和低电。 */
    if(power_manager->battary_changed
#ifdef CONFIG_BT_HFP_HF
       && bt_manager_is_inited()
#endif
    )
    {
        power_manager->battary_changed = 0;    /* 领取本轮电量变化标记，等待下次属性变化再处理。 */

#ifdef CONFIG_BT_HFP_HF
#ifdef CONFIG_TWS
        /* 本机是 TWS 从机时，把更新后的电量同步给主机汇总。 */
        if(bt_manager_tws_get_dev_role() == BTSRV_TWS_SLAVE)
        {
            power_manager_sync_slave_battery_state();
        }

        /* 本机是 TWS 主机时，比较两端容量并上报；单机走后续独立路径。 */
        else if(bt_manager_tws_get_dev_role() == BTSRV_TWS_MASTER)
        {
            int report_cap = power_manager->current_cap;

            /* 对端的电量百分比更高时选用对端值，否则沿用本机百分比。 */
            if(report_cap < power_manager->slave_cap)
            {
                report_cap = power_manager->slave_cap;
            }

            bt_manager_hfp_battery_report(BT_BATTERY_REPORT_VAL, report_cap);
        }
        else
        {
            bt_manager_hfp_battery_report(BT_BATTERY_REPORT_VAL, power_manager->current_cap);
        }
#else
        bt_manager_hfp_battery_report(BT_BATTERY_REPORT_VAL, power_manager->current_cap);
#endif
#endif
    }

    /* 阶段 3｜调整充电唤醒锁。以外部供电状态和 wakelock_flag 配对加锁与解锁，避免重复持锁。 */
    if(power_manager_get_dc5v_status())
    {
        /* 尚无本模块的持锁记录时才申请唤醒锁，防止每轮轮询重复计数。 */
        if(power_manager->wakelock_flag == 0)
        {
#ifdef CONFIG_SYS_WAKELOCK
            sys_wake_lock_ext(PARTIAL_WAKE_LOCK, POWER_WAKE_LOCK_USER);
#endif

            /* 记住本模块已获取唤醒锁，后续轮询可避免重复加锁。 */
            power_manager->wakelock_flag = 1;
            SYS_LOG_INF("dc5v in, wake lock!");
        }

        return 0;
    }
    else
    {
        /* 有持锁记录才释放唤醒锁，未持有时跳过释放。 */
        if(power_manager->wakelock_flag != 0)
        {
#ifdef CONFIG_SYS_WAKELOCK
            sys_wake_unlock_ext(PARTIAL_WAKE_LOCK, POWER_WAKE_LOCK_USER);
#endif

            /* 清除本模块的持锁记录，使下一次需要时能重新申请。 */
            power_manager->wakelock_flag = 0;
            SYS_LOG_INF("dc5v out, wake unlock!");
        }
    }

    /* 阶段 4｜判断低电与充满。电压阈值和 report_timestamp 决定通知时机，实际关机动作由事件接收者处理。 */
    if(power_manager->charge_full_flag)
    {
        /* 消费一次满电事件，后续周期不再重复处理这次通知。 */
        power_manager->charge_full_flag = 0;
        sys_event_notify(SYS_EVENT_CHARGE_FULL);
    }

    /* 电压须在告警阈值或以下，且上次提醒已过重报间隔或从未提醒，才发低电通知。 */
    if((power_manager->current_vol <= power_manager->lowpower_level) &&
       ((os_uptime_get_32() - power_manager->report_timestamp) >= DEFAULT_REPORT_PERIODS ||
        !power_manager->report_timestamp))
    {
        SYS_LOG_INF("%d %d low", power_manager->current_vol, power_manager->lowpower_level);

#ifdef CONFIG_TWS
        /* TWS 从机跳过本地低电通知，由主机负责报告；其他角色在此通知系统。 */
        if(bt_manager_tws_get_dev_role() != BTSRV_TWS_SLAVE)
        {
            sys_event_notify(SYS_EVENT_BATTERY_LOW);
        }
#else
        sys_event_notify(SYS_EVENT_BATTERY_LOW);
#endif

        /* 记录本次提醒的运行时间（ms），下轮据此限制提醒频率。 */
        power_manager->report_timestamp = os_uptime_get_32();
    }

    /* 电压降到关机阈值或以下时发送无电事件，由系统处理关机。 */
    if(power_manager->current_vol <= power_manager->nopower_level)
    {
        SYS_LOG_INF("%d %d too low", power_manager->current_vol, power_manager->nopower_level);
        sys_event_notify(SYS_EVENT_BATTERY_TOO_LOW);
        return 0;
    }

    return 0;
}

/**
 * @brief            把即时电池电压换算为毫伏并保存为下次启动的初值。
 * @param  is_clear  为真时保存 0，标记此前的启动参考值已经消费。
 * @retval           固定返回 0；仅在启用 CONFIG_PROPERTY 时实际写回属性。
 */
int power_manager_save_last_voltage(bool is_clear)
{
    /* temp 存放准备写入属性的十进制电压文本及结尾零。 */
    char temp[6];

    /* bat_vol_saved 把驱动给出的微伏换为毫伏，作为持久化读数。 */
    uint16_t bat_vol_saved = power_manager_get_battery_vol() / 1000;

    /* is_clear 表示撤销已保存的读数；写零后下次开机不会采用它。 */
    if(is_clear)
    {
        bat_vol_saved = 0;
    }

    snprintf(temp, sizeof(temp), "%d", bat_vol_saved);

    SYS_LOG_INF("last vol_s: %s", temp);

#ifdef CONFIG_PROPERTY
    /* 属性按十进制字符串保存毫伏值并立即刷新；读取方 power_supply_set_init_vol 只接受指定区间内的非零值。 */
    property_set(CFG_BAT_LAST_VOLTAGE, temp, strlen(temp) + 1);
    property_flush(CFG_BAT_LAST_VOLTAGE);
    return 0;
#else
    return 0;
#endif
}

/**
 * @brief    向电源驱动提交持久化的启动电压参考值。
 * @param    无。
 * @retval   设备未绑定返回 -ENODEV；没有可用保存值也返回 0。
 * @note     阶段 1 检查驱动绑定 → 2 检查停用的掉电寄存器路径 → 3 读取属性保存值。
 */
static int power_supply_set_init_vol(void)
{
    //uint32_t bat_vol_saved_flag = 0;

    /* 阶段 1｜检查驱动绑定。电池设备缺失返回 -ENODEV，不向未绑定的设备写初值。 */
    if(!power_manager || !power_manager->dev)
    {
        SYS_LOG_ERR("dev not found\n");
        return -ENODEV;
    }

    SYS_LOG_INF("%s: %d", __func__, __LINE__);

#if 0
    soc_pstore_get(SOC_PSTORE_TAG_FLAG_CAP, &bat_vol_saved_flag);

    /* 阶段 2｜检查停用的掉电寄存器路径。此段由 #if 0 排除；保留实现先检查保存标志，再取得 SOC_PSTORE_TAG_CAPACITY 并清除标志。 */
    if(bat_vol_saved_flag != 0)
    {
        uint32_t bat_vol_saved = 0;

        union power_supply_propval val;

        soc_pstore_get(SOC_PSTORE_TAG_CAPACITY, &bat_vol_saved);

        /* 将保存的开机电压装入驱动约定的整数属性，供 SET_INIT_VOL 读取。 */
        val.intval = bat_vol_saved;
        power_supply_set_property(power_manager->dev, POWER_SUPPLY_SET_INIT_VOL, &val);

        SYS_LOG_INF("bat init vol from pstore: %dmv\n", bat_vol_saved);

        soc_pstore_set(SOC_PSTORE_TAG_FLAG_CAP, 0);
    }
#else

    /* 阶段 3｜读取属性保存值。启用 CONFIG_PROPERTY 时仅接受大于 1000 且小于 5000 mV 的记录；写入驱动后清除保存值，避免重复使用。 */
#ifdef CONFIG_PROPERTY
    {
        char temp[8];
        uint16_t bat_vol_saved = 0;
        union power_supply_propval val;

        memset(temp, 0, sizeof(temp));

        int ret = property_get(CFG_BAT_LAST_VOLTAGE, temp, sizeof(temp));

        /* 属性读取成功才把文本转换为电压，否则不会把失败结果传给电池驱动。 */
        if(ret >= 0)
        {
            bat_vol_saved = atoi(temp);
            SYS_LOG_INF("%s, bat_vol: %dmv\n", __func__, bat_vol_saved);
        }

        /* 保存电压必须大于 1000 且小于 5000 mV，任一边界不满足就跳过写入。 */
        if((bat_vol_saved > 1000) && (bat_vol_saved < 5000))
        {
            /* 将保存的开机电压装入驱动约定的整数属性，供 SET_INIT_VOL 读取。 */
            val.intval = bat_vol_saved;
            power_supply_set_property(power_manager->dev, POWER_SUPPLY_SET_INIT_VOL, &val);

            SYS_LOG_INF("bat init vol from nvram: %dmv\n", bat_vol_saved);

            power_manager_save_last_voltage(1);
        }
    }
#endif

#endif

    return 0;
}

static struct power_manager_info global_power_manager;

/**
 * @brief    由系统初始化入口绑定电池、注册通知并建立周期监测。
 * @param    无。
 * @retval   设备未绑定返回 -ENODEV，完成初始化和监测登记返回 0。
 * @note     阶段 1 绑定电池设备 → 2 注册电池事件 → 3 建立监测基线。
 */
int power_manager_init(void)
{
    /* 阶段 1｜绑定电池设备。清零 global_power_manager 后按板级名称查设备，绑定失败返回 -ENODEV。 */
    power_manager = &global_power_manager;

    memset(power_manager, 0, sizeof(struct power_manager_info));

    /* 保存板级电池设备的绑定结果；后续属性读写均通过此对象。 */
    power_manager->dev = (struct device *)device_get_binding(CONFIG_ACTS_BATTERY_DEV_NAME);

    /* 板级电池设备绑定失败时没有可调用的驱动，终止初始化并返回 -ENODEV。 */
    if(!power_manager->dev)
    {
        SYS_LOG_ERR("dev not found\n");
        return -ENODEV;
    }

#if 0
    /* 电压低于或等于开机阈值且没有外部 5 V 供电时直接关机；有外部供电则继续启动。 */
    if ((power_manager_get_battery_vol() <= DEFAULT_BOOTPOWER_LEVEL)
            && (!power_manager_get_dc5v_status())) {
        SYS_LOG_INF("no power ,shundown: %d\n", power_manager_get_battery_vol());
        sys_pm_poweroff();
        return 0;
    }
#endif

    /* 阶段 2｜注册电池事件。由 power_supply_report 接收驱动通知，启用后才能持续更新电池状态。 */
    power_supply_register_notify(power_manager->dev, power_supply_report);

    power_supply_set_init_vol();

    power_supply_enable(power_manager->dev);

    /* 阶段 3｜建立监测基线。配置或默认阈值与即时读数均以微伏作比较；最后经 sys_monitor_add_work 登记周期检查。 */
#ifdef CONFIG_PROPERTY

    /* 从属性读取低电提醒阈值，缺项时采用告警默认值。 */
    power_manager->lowpower_level = property_get_int(CFG_LOW_POWER_WARNING_LEVEL, DEFAULT_LOWPOWER_LEVEL);

    /* 单独读取关机阈值，供无外部供电时判断是否关机。 */
    power_manager->nopower_level  = property_get_int(CFG_SHUTDOWN_POWER_LEVEL, DEFAULT_NOPOWER_LEVEL);
#else

    /* 未启用属性读取时，用编译期默认值判断低电提醒。 */
    power_manager->lowpower_level = DEFAULT_LOWPOWER_LEVEL;

    /* 使用独立的默认关机阈值，供断电保护判断。 */
    power_manager->nopower_level  = DEFAULT_NOPOWER_LEVEL;
#endif

    /* 首次读取本机电压，作为后续电压比较的起点。 */
    power_manager->current_vol      = power_manager_get_battery_vol();

    /* 用本机驱动的实际容量初始化百分比缓存。 */
    power_manager->current_cap      = power_manager_get_battery_capacity_local();

    /* 对端首报之前以 4,200,000 µV 占位，随后由对端上报覆盖。 */
    power_manager->slave_vol        = 4200000;

    /* 对端容量先按 100% 占位，首次上报后改为实测值。 */
    power_manager->slave_cap        = 100;
    power_manager->report_timestamp = 0;    /* 零表示尚未发过低电提醒，首次告警无需等满重报间隔。 */

    sys_monitor_add_work(_power_manager_work_handle);

    return 0;
}
