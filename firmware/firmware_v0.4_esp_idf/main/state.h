#pragma once

/*
 * state.h — a single mutex-protected snapshot of every runtime signal the
 * UI, indicator LED, or any other observer might care about. Producers
 * (segmentation, WiFi handler, MQTT handler, NFC task, expander poller)
 * call setters; consumers copy the whole struct atomically via state_get().
 */

#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>

/* 10-byte UID = 20 hex chars + NUL. */
#define OPERATOR_UID_MAX  21

typedef enum {
    DEV_ST_BOOT,           /* just powered on */
    DEV_ST_WIFI_WAIT,      /* WiFi connecting */
    DEV_ST_NOT_ACTIVATED,  /* WiFi up, waiting to POST /activate */
    DEV_ST_ACTIVATING,     /* POST in flight */
    DEV_ST_MQTT_WAIT,      /* activated, waiting for MQTT CONNACK */
    DEV_ST_IDLE,           /* ready, no piece in progress */
    DEV_ST_SEWING,         /* stitches arriving */
    DEV_ST_ADJUSTING,      /* mid-piece pause */
    DEV_ST_FINALIZING,     /* trim seen; waiting for wipe */
    DEV_ST_ERROR,          /* something wedged */
} device_state_t;

typedef struct {
    device_state_t state;
    /* live piece */
    uint32_t current_stitch_count;
    /* last completed piece */
    uint32_t last_piece_seq;
    uint32_t last_cycle_time_ms;
    double   last_stitching_ratio;   /* 0.0..1.0 */
    uint32_t last_adjustment_count;
    /* aggregates */
    uint32_t pieces_today;
    /* connectivity */
    bool     wifi_connected;
    bool     mqtt_connected;
    /* peripherals */
    char     nfc_uid[32];            /* card on the reader right now, "" if none (debug) */
    uint8_t  switch_mask;            /* TCA9534 lower 4 bits */
    /* operator (Phase 3.4) */
    char     operator_uid[OPERATOR_UID_MAX];  /* logged-in badge, uppercase hex; "" = nobody */
    uint32_t operator_since_ms;      /* ms since boot when this operator logged in */
    uint32_t badge_tap_seq;          /* +1 on every badge tap (LED/LCD feedback) */
} device_snapshot_t;

void        state_init(void);
void        state_get(device_snapshot_t *out);
const char *state_name(device_state_t s);

void state_set_device(device_state_t s);
void state_set_current_stitches(uint32_t n);
void state_note_piece_complete(uint32_t seq, uint32_t cycle_ms,
                               uint32_t stitching_ms, uint32_t adjustment_count);
void state_set_wifi(bool connected);
void state_set_mqtt(bool connected);
void state_set_nfc(const char *uid);
void state_set_switches(uint8_t mask);

/*
 * Operator login (Phase 3.4).
 *   - A badge tap logs that badge in, replacing whoever was logged in.
 *   - Tapping the badge that is already logged in changes nothing, so repeated
 *     taps can never log an operator out.
 *   - Logout is the LCD "LOG OUT" button, or the idle auto-logout below.
 * Producers: NFC task (core 0), LVGL button (core 1), segmentation loop (core 0).
 */
void state_badge_tap(const char *uid, uint32_t now_ms);
void state_operator_logout(void);
/* Copy the logged-in badge into out (size n). Returns false (out = "") if nobody. */
bool state_get_operator(char *out, size_t n);
/* Log out if nobody has stitched for idle_limit_ms since max(last_stitch_ms, login).
 * Returns true if it logged someone out. */
bool state_operator_idle_logout(uint32_t last_stitch_ms, uint32_t now_ms, uint32_t idle_limit_ms);
