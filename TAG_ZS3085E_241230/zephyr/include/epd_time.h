#pragma once
#ifdef CONFIG_EPD_SPI3
#ifdef __cplusplus
extern "C" {
#endif
enum epd_time_bucket { EPD_TIME_OTHER, EPD_TIME_NOR, EPD_TIME_PARSE, EPD_TIME_LAYOUT, EPD_TIME_COUNT };
enum epd_time_bucket epd_time_switch(enum epd_time_bucket next);
#ifdef __cplusplus
}
class EpdTimedScope {
public:
    explicit EpdTimedScope(epd_time_bucket next) : previous(epd_time_switch(next)) {}
    ~EpdTimedScope() { epd_time_switch(previous); }
private:
    epd_time_bucket previous;
};
#endif
#endif
