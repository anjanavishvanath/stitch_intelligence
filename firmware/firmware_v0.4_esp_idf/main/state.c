#include "state.h"

#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/queue.h"
#include "esp_log.h"
#include "esp_timer.h"

static const char *TAG = "OPERATOR";

static device_snapshot_t g;
static SemaphoreHandle_t g_mtx = NULL;
static QueueHandle_t     g_session_q = NULL;   /* session_event_t, drained by the main loop */

#define LOCK()   xSemaphoreTake(g_mtx, portMAX_DELAY)
#define UNLOCK() xSemaphoreGive(g_mtx)

void state_init(void)
{
    g_mtx = xSemaphoreCreateMutex();
    g_session_q = xQueueCreate(SESSION_EVENT_QUEUE_LEN, sizeof(session_event_t));
    if (g_session_q == NULL) ESP_LOGE(TAG, "session event queue alloc failed; no session events");
    memset(&g, 0, sizeof(g));
    g.state = DEV_ST_BOOT;
    /* nfc_uid and operator_uid start empty: nobody is logged in after a boot. */
}

void state_get(device_snapshot_t *out)
{
    LOCK();
    memcpy(out, &g, sizeof(g));
    UNLOCK();
}

const char *state_name(device_state_t s)
{
    switch (s) {
    case DEV_ST_BOOT:          return "BOOTING";
    case DEV_ST_WIFI_WAIT:     return "WIFI...";
    case DEV_ST_NOT_ACTIVATED: return "NEED SLPT";
    case DEV_ST_ACTIVATING:    return "ACTIVATING";
    case DEV_ST_MQTT_WAIT:     return "MQTT...";
    case DEV_ST_IDLE:          return "READY";
    case DEV_ST_SEWING:        return "SEWING";
    case DEV_ST_ADJUSTING:     return "ADJUSTING";
    case DEV_ST_FINALIZING:    return "FINISHING";
    case DEV_ST_ERROR:         return "ERROR";
    default:                   return "?";
    }
}

void state_set_device(device_state_t s)             { LOCK(); g.state = s; UNLOCK(); }
void state_set_current_stitches(uint32_t n)         { LOCK(); g.current_stitch_count = n; UNLOCK(); }
void state_set_wifi(bool c)                         { LOCK(); g.wifi_connected = c; UNLOCK(); }
void state_set_mqtt(bool c)                         { LOCK(); g.mqtt_connected = c; UNLOCK(); }
void state_set_switches(uint8_t mask)               { LOCK(); g.switch_mask = mask; UNLOCK(); }

void state_set_nfc(const char *uid)
{
    LOCK();
    strncpy(g.nfc_uid, uid, sizeof(g.nfc_uid) - 1);
    g.nfc_uid[sizeof(g.nfc_uid) - 1] = '\0';
    UNLOCK();
}

/* Caller holds the lock (keeps queue order == state order). Never blocks. */
static void queue_session_event_locked(session_event_type_t type, session_end_reason_t reason,
                                       const char *uid, uint32_t t_ms, uint32_t last_activity_ms)
{
    if (g_session_q == NULL) return;
    session_event_t ev = {
        .type = type, .reason = reason, .t_ms = t_ms, .last_activity_ms = last_activity_ms,
    };
    strncpy(ev.uid, uid, sizeof(ev.uid) - 1);
    ev.uid[sizeof(ev.uid) - 1] = '\0';
    if (xQueueSend(g_session_q, &ev, 0) != pdTRUE) {
        ESP_LOGW(TAG, "session event queue full: %s %s dropped",
                 type == SESSION_EV_LOGIN ? "login" : "logout", uid);
    }
}

bool state_session_event_receive(session_event_t *out)
{
    if (g_session_q == NULL || out == NULL) return false;
    return xQueueReceive(g_session_q, out, 0) == pdTRUE;
}

const char *session_end_reason_name(session_end_reason_t r)
{
    switch (r) {
    case SESSION_END_BUTTON:   return "button";
    case SESSION_END_IDLE:     return "idle";
    case SESSION_END_REPLACED: return "replaced";
    default:                   return "";
    }
}

void state_badge_tap(const char *uid, uint32_t now_ms)
{
    if (uid == NULL || uid[0] == '\0') return;
    bool changed = false;
    LOCK();
    g.badge_tap_seq++;
    if (strncmp(g.operator_uid, uid, sizeof(g.operator_uid)) != 0) {
        if (g.operator_uid[0] != '\0') {
            queue_session_event_locked(SESSION_EV_LOGOUT, SESSION_END_REPLACED,
                                       g.operator_uid, now_ms, now_ms);
        }
        strncpy(g.operator_uid, uid, sizeof(g.operator_uid) - 1);
        g.operator_uid[sizeof(g.operator_uid) - 1] = '\0';
        g.operator_since_ms = now_ms;
        queue_session_event_locked(SESSION_EV_LOGIN, SESSION_END_NONE, g.operator_uid, now_ms, now_ms);
        changed = true;
    }
    UNLOCK();
    if (changed) ESP_LOGI(TAG, "logged in: %s", uid);
}

void state_operator_logout(void)
{
    uint32_t now_ms = (uint32_t)(esp_timer_get_time() / 1000);
    LOCK();
    bool had = g.operator_uid[0] != '\0';
    if (had) {
        queue_session_event_locked(SESSION_EV_LOGOUT, SESSION_END_BUTTON, g.operator_uid, now_ms, now_ms);
    }
    g.operator_uid[0]   = '\0';
    g.operator_since_ms = 0;
    UNLOCK();
    if (had) ESP_LOGI(TAG, "logged out");
}

bool state_get_operator(char *out, size_t n)
{
    if (out == NULL || n == 0) return false;
    LOCK();
    strncpy(out, g.operator_uid, n - 1);
    out[n - 1] = '\0';
    UNLOCK();
    return out[0] != '\0';
}

bool state_operator_idle_logout(uint32_t last_stitch_ms, uint32_t now_ms, uint32_t idle_limit_ms)
{
    bool logged_out = false;
    LOCK();
    if (g.operator_uid[0] != '\0') {
        uint32_t since = (last_stitch_ms > g.operator_since_ms) ? last_stitch_ms : g.operator_since_ms;
        if ((now_ms - since) > idle_limit_ms) {
            /* The session ends at `since` (last stitch or login), not now: the idle wait
             * isn't attended time. */
            queue_session_event_locked(SESSION_EV_LOGOUT, SESSION_END_IDLE, g.operator_uid, now_ms, since);
            g.operator_uid[0]   = '\0';
            g.operator_since_ms = 0;
            logged_out = true;
        }
    }
    UNLOCK();
    if (logged_out) ESP_LOGI(TAG, "auto-logout after %lu ms without stitching", (unsigned long)idle_limit_ms);
    return logged_out;
}

void state_note_piece_complete(uint32_t seq, uint32_t cycle_ms,
                               uint32_t stitching_ms, uint32_t adjustment_count)
{
    LOCK();
    g.last_piece_seq         = seq;
    g.last_cycle_time_ms     = cycle_ms;
    g.last_stitching_ratio   = cycle_ms > 0 ? (double)stitching_ms / cycle_ms : 0.0;
    g.last_adjustment_count  = adjustment_count;
    g.pieces_today          += 1;
    g.current_stitch_count   = 0;
    UNLOCK();
}
