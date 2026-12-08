# SPDX-License-Identifier: Apache-2.0

target_sources(app PRIVATE charger_main.c)

# charging 主流程始终编译，视图文件仅在 UI 管理器启用时加入。
target_sources_ifdef(CONFIG_UI_MANAGER app PRIVATE charger_view.c)
