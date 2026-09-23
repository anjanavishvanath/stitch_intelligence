/*
 * pulse_test — PCNT-based stitch counter.
 *
 * Uses the ESP32-S3 hardware Pulse Counter (PCNT) peripheral with its
 * built-in nanosecond glitch filter. No ISR in the counting path — the
 * PCNT unit increments a hardware register on every accepted falling
 * edge, and we just read it every second.
 *
 * At 6500 RPM = ~108 pulses/sec, one pulse is ~9.2 ms wide (at 50%
 * duty). A 1 µs glitch filter rejects EMI/bounce without touching
 * legitimate stitches.
 */

#include <inttypes.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/pulse_cnt.h"
#include "esp_log.h"
#include "esp_err.h"


/* =====================================================================
 * CONFIG
 * ===================================================================== */

/* Set to your actual PULSEOUT pin (e.g. GPIO_NUM_14 for the sewing
 * machine, GPIO_NUM_8 for the button test). */
#define PIN_STITCH_PULSE       8

/* Ignore any pulse whose width is shorter than this many nanoseconds.
 * 1 µs is a good default: kills EMI/ringing, keeps every real stitch. */
#define GLITCH_FILTER_NS       1000

/* PCNT counter range. We only count up, so low_limit is a formality;
 * high_limit sets the wrap point — pick something larger than the
 * count you'll ever see between reads. At 6500 RPM and a 1 s log
 * interval, ~110 counts/interval, so 30 000 is huge headroom. */
#define PCNT_LOW_LIMIT         -1
#define PCNT_HIGH_LIMIT        30000

/* Log period. */
#define LOG_INTERVAL_MS        1000


/* =====================================================================
 * Internals
 * ===================================================================== */
static const char *TAG = "PULSE";


static void pcnt_setup(pcnt_unit_handle_t *out_unit)
{
    /* 1. Create the PCNT unit. */
    pcnt_unit_config_t unit_cfg = {
        .low_limit  = PCNT_LOW_LIMIT,
        .high_limit = PCNT_HIGH_LIMIT,
    };
    pcnt_unit_handle_t unit = NULL;
    ESP_ERROR_CHECK(pcnt_new_unit(&unit_cfg, &unit));

    /* 2. Attach the hardware glitch filter (nanoseconds). */
    pcnt_glitch_filter_config_t filter_cfg = {
        .max_glitch_ns = GLITCH_FILTER_NS,
    };
    ESP_ERROR_CHECK(pcnt_unit_set_glitch_filter(unit, &filter_cfg));

    /* 3. Create a channel on the input pin.
     *    level_gpio_num = -1 → no direction/control input, we just
     *    count edges on edge_gpio_num. */
    pcnt_chan_config_t chan_cfg = {
        .edge_gpio_num  = PIN_STITCH_PULSE,
        .level_gpio_num = -1,
    };
    pcnt_channel_handle_t chan = NULL;
    ESP_ERROR_CHECK(pcnt_new_channel(unit, &chan_cfg, &chan));

    /* 4. Count UP on FALLING edge, ignore RISING.
     *    Signature: (chan, pos_edge_action, neg_edge_action). */
    ESP_ERROR_CHECK(pcnt_channel_set_edge_action(
        chan,
        PCNT_CHANNEL_EDGE_ACTION_HOLD,       /* rising  → do nothing */
        PCNT_CHANNEL_EDGE_ACTION_INCREASE)); /* falling → +1         */

    /* 5. Enable, clear, start. */
    ESP_ERROR_CHECK(pcnt_unit_enable(unit));
    ESP_ERROR_CHECK(pcnt_unit_clear_count(unit));
    ESP_ERROR_CHECK(pcnt_unit_start(unit));

    *out_unit = unit;
}


static void log_task(void *pv)
{
    pcnt_unit_handle_t unit = (pcnt_unit_handle_t)pv;
    int prev = 0;
    int total = 0;

    while (1) {
        vTaskDelay(pdMS_TO_TICKS(LOG_INTERVAL_MS));

        int count = 0;
        ESP_ERROR_CHECK(pcnt_unit_get_count(unit, &count));

        int delta = count - prev;
        prev = count;
        total += delta;

        ESP_LOGI(TAG, "count=%6d  delta=%+5d  total=%6d",
                 count, delta, total);
    }
}


void app_main(void)
{
    ESP_LOGI(TAG, "===== PCNT PULSE TEST =====");
    ESP_LOGI(TAG, "pin=%d  glitch_filter=%d ns  high_limit=%d",
             PIN_STITCH_PULSE, GLITCH_FILTER_NS, PCNT_HIGH_LIMIT);

    pcnt_unit_handle_t unit = NULL;
    pcnt_setup(&unit);

    xTaskCreate(log_task, "log", 4096, unit, 5, NULL);

    ESP_LOGI(TAG, "ready — tap the pedal or spin the motor");
}
