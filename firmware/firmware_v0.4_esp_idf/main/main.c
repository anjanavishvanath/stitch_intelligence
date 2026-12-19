/*
 * firmware_v0.4 — activation + MQTT publish + piece segmentation
 * --------------------------------------------------------------
 * Boot sequence:
 *   1. NVS + WiFi station; block until we have an IP.
 *   2. Load NVS: is this device activated?
 *      - No  → POST hardcoded SLPT + MAC to /api/devices/activate,
 *              save mqtt_pass, restart. Next boot takes the "yes" path.
 *      - Yes → init MQTT with (username=MAC, password=nvs.mqtt_pass).
 *   3. Arm the PCNT peripheral for the stitch pulse, set up ISRs for the
 *      foot/trim/wiper buttons, run the segmentation state machine, and
 *      queue each completed piece; a publisher task sends it as JSON on
 *      `stitch/device/<MAC>/pieces` (QoS 1) and keeps it until the broker acks it.
 *
 * Operator sessions (Phase 4.0): every badge login/logout (and one "boot" event per boot)
 * is queued in the same outbox and published on `stitch/device/<MAC>/sessions`, so the
 * backend knows logged-in time, not only who sewed each piece.
 *
 * Data integrity: every piece carries `boot_id` (random per boot) + `piece_seq`, so the
 * ingestor can ignore repeats, and `sent_at_ms` (uptime at the moment of sending), so a
 * piece held back during an outage is still placed at the time it was sewn. Pieces wait
 * in a RAM outbox (piece_outbox.c) while MQTT is down; a reboot loses what is queued.
 *
 * Stitch counting uses the ESP32-S3 PCNT peripheral with its built-in
 * nanosecond glitch filter — no ISR, no software debounce, no NEGEDGE-
 * fires-on-rising-edge quirk. The main loop polls the PCNT counter every
 * PCNT_POLL_INTERVAL_MS and hands the delta to the state machine.
 *
 * To force re-activation: put a fresh SLPT in secrets.h, set DEBUG_FORCE_REACTIVATION
 * to 1 and flash. The wipe runs ONCE per firmware build (keyed on the app's ELF
 * SHA-256), so after a successful activation and restart the device keeps its new
 * credentials even if the flag is left at 1. Set it back to 0 when convenient.
 *
 * Dependencies (main/CMakeLists.txt REQUIRES):
 *   esp_driver_gpio esp_driver_pcnt esp_timer cjson esp_wifi nvs_flash
 *   esp_netif esp_event esp_http_client esp-tls mqtt esp_app_format
 */

#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <stdlib.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "freertos/event_groups.h"

#include "driver/gpio.h"
#include "driver/pulse_cnt.h"     /* ESP32-S3 PCNT peripheral for stitch counting */
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "esp_random.h"           /* esp_random: boot_id (true RNG once the radio is on) */
#include "esp_mac.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "esp_app_desc.h"         /* esp_app_get_elf_sha256: one-shot reactivation */
#include "esp_http_client.h"
#include "esp_crt_bundle.h"
#include "mqtt_client.h"
#include "cJSON.h"
#include "driver/i2c_master.h"

#include "hardware_config.h"   /* PCB pinout — single source of truth */
#include "state.h"             /* shared runtime snapshot */
#include "expander.h"          /* TCA9534 (buttons + LEDs) */
#include "nfc.h"               /* PN532 reader */
#include "indicator.h"         /* NeoPixel status LED */
#include "lcd_ui.h"            /* LCD + LVGL + touch */
#include "piece_outbox.h"      /* RAM queue of pieces awaiting PUBACK */


/* ============================================================
 * DEBUG
 * ============================================================ */
#define DEBUG_FORCE_REACTIVATION  0   /* 1 → wipe our NVS namespace once per build */


/* ============================================================
 * 1. Pin roles — map firmware roles to hardware nets.
 *    Actual pin numbers live in hardware_config.h.
 * ============================================================ */
#define PIN_STITCH_PULSE  PULSE_OUT_GPIO       /* GPIO14 — every falling edge = 1 stitch */
#define PIN_FOOT          FOOT_SIGNAL_GPIO     /* GPIO15 — foot lifter (informational) */
#define PIN_TRIM          TRIMMER_SIGNAL_GPIO  /* GPIO16 — trim → piece finalising */
#define PIN_WIPER         WIPER_SIGNAL_GPIO    /* GPIO17 — wipe → piece complete */


/* ============================================================
 * 2. Segmentation tunables
 * ============================================================ */
#define DEBOUNCE_US               20000   /* 20 ms — foot/trim/wiper buttons */
#define STITCH_IDLE_MS_TO_ADJUST  300     /* no stitch pulse this long → adjust */
#define PIECE_ABANDON_MS          60000   /* adjust this long → emit ABANDONED */
#define MAX_SEGMENTS              32
#define EVENT_QUEUE_LEN           128

/* Operator auto-logout: nobody logged in after this long without a stitch, so the
 * next shift's pieces don't go to whoever tapped last. Never fires mid-piece. */
#define OPERATOR_IDLE_LOGOUT_MS   (30u * 60u * 1000u)   /* 30 min */

/* PCNT tunables for the stitch pulse.
 *   GLITCH_NS: any pulse shorter than this is dropped in hardware.
 *              1 µs kills EMI/ringing but keeps every real stitch (a stitch
 *              at 6500 RPM is ~9.2 ms wide).
 *   HIGH_LIMIT: hardware counter range. INT16_MAX gives ~5 min at max RPM
 *              before wrap, and we poll every 50 ms so wrap-around never
 *              happens in practice; the wrap fixup is defensive. */
#define PCNT_STITCH_GLITCH_NS     1000
#define PCNT_STITCH_HIGH_LIMIT    32767
#define PCNT_STITCH_LOW_LIMIT     -1
#define PCNT_POLL_INTERVAL_MS     50      /* main-loop poll cadence */


/* ============================================================
 * 3. WiFi credentials + SLPT
 *    WIFI_SSID, WIFI_PASS and SLPT live in secrets.h (git-ignored).
 *    Copy secrets.example.h to secrets.h and fill it in.
 * ============================================================ */
#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "main/secrets.h missing: copy main/secrets.example.h to main/secrets.h and fill it in"
#endif
#if !defined(WIFI_SSID) || !defined(WIFI_PASS) || !defined(SLPT)
#error "secrets.h must define WIFI_SSID, WIFI_PASS and SLPT"
#endif

#define WIFI_MAX_RETRY       5        /* quick retries; at boot, failing all of them restarts */
#define WIFI_BACKOFF_MIN_MS  1000     /* then keep retrying forever: 1 s, 2 s, 4 s ... */
#define WIFI_BACKOFF_MAX_MS  30000    /* ... capped at 30 s between attempts */


/* ============================================================
 * 4. Cloud endpoints + provisioning
 * ============================================================ */
#define ACTIVATION_URL   "https://stitch-backend.fly.dev/api/devices/activate"
#define MQTT_BROKER_URI  "mqtt://213.188.218.253:1883"

/* SLPT (12-char single-use provisioning token) is defined in secrets.h. */


/* ============================================================
 * 5. NVS layout (our namespace, separate from the WiFi/system one)
 * ============================================================ */
#define NVS_NS              "stitch_dev"
#define NVS_K_ACTIVATED     "activated"    /* u8: 0/1 */
#define NVS_K_MQTT_PASS     "mqtt_pass"    /* string */
#define NVS_K_RESET_BUILD   "reset_build"  /* string: ELF SHA prefix of the build that last wiped */


/* ============================================================
 * 6. Globals set at boot
 * ============================================================ */
static const char *TAG      = "PIECE";
static const char *TAG_WIFI = "WIFI";
static const char *TAG_ACT  = "ACTIVATE";
static const char *TAG_MQTT = "MQTT";

/* Device identity (formatted once in app_main) */
static char mac_str[18];         /* "AA:BB:CC:DD:EE:FF" */
static char mqtt_topic[64];      /* "stitch/device/<MAC>/pieces" */
static char mqtt_sessions_topic[64];  /* "stitch/device/<MAC>/sessions" (Phase 4.0) */
static char mqtt_client_id[32];  /* "stitch-<MAC>" */

/* Activation credentials (loaded from NVS or set by try_activate) */
static bool activated_g   = false;
static char mqtt_pass_g[64] = {0};

/* WiFi + MQTT bookkeeping */
static EventGroupHandle_t   wifi_event_group;
static EventGroupHandle_t   mqtt_event_group;
#define WIFI_CONNECTED_BIT  BIT0
#define WIFI_FAIL_BIT       BIT1
#define MQTT_CONNECTED_BIT  BIT0

static int                       s_wifi_retry_num = 0;
/* After the quick retries, reconnect attempts are spaced by this one-shot timer (the event
 * handler must not block). Without it the device stayed offline after any AP outage. */
static esp_timer_handle_t        s_wifi_retry_timer = NULL;
static uint32_t                  s_wifi_backoff_ms  = WIFI_BACKOFF_MIN_MS;
static esp_mqtt_client_handle_t  mqtt_client      = NULL;

/* Random per boot (drawn after WiFi is up). With piece_seq it identifies a piece, so the
 * ingestor can drop repeats; piece_seq alone restarts at 1 every boot. */
static uint32_t                  boot_id_g        = 0;

/* Publisher task: sends the outbox's oldest piece, waits for its PUBACK. */
#define PUBACK_TIMEOUT_MS        10000
#define PUBACK_ABORT             (-1)     /* sent on disconnect: stop waiting */
static QueueHandle_t             puback_queue     = NULL;   /* int msg_id, from the MQTT handler */
static TaskHandle_t              publisher_task_h = NULL;

/* PCNT handle + last-read snapshot. Populated by pcnt_stitch_init(),
 * consumed by the main loop's poll block. */
static pcnt_unit_handle_t   stitch_pcnt      = NULL;
static int                  last_pcnt_count  = 0;


/* ============================================================
 * 7. WiFi
 * ============================================================ */
static void wifi_retry_timer_cb(void *arg)
{
    ESP_LOGI(TAG_WIFI, "reconnecting to AP...");
    esp_wifi_connect();   /* failure comes back as another STA_DISCONNECTED event */
}

static void wifi_event_handler(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
        ESP_LOGI(TAG_WIFI, "connecting to AP...");

    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        state_set_wifi(false);
        if (s_wifi_retry_num < WIFI_MAX_RETRY) {
            esp_wifi_connect();
            s_wifi_retry_num++;
            ESP_LOGW(TAG_WIFI, "connect failed, retrying (%d/%d)", s_wifi_retry_num, WIFI_MAX_RETRY);
        } else {
            /* Only app_main's boot wait reads this bit (it restarts the device). After boot
             * nobody waits on it, so the backoff timer below is what brings WiFi back. */
            xEventGroupSetBits(wifi_event_group, WIFI_FAIL_BIT);
            if (s_wifi_retry_timer && !esp_timer_is_active(s_wifi_retry_timer)) {
                ESP_LOGW(TAG_WIFI, "AP unreachable; next attempt in %lu ms",
                         (unsigned long)s_wifi_backoff_ms);
                esp_timer_start_once(s_wifi_retry_timer, (uint64_t)s_wifi_backoff_ms * 1000ULL);
                s_wifi_backoff_ms = (s_wifi_backoff_ms * 2 > WIFI_BACKOFF_MAX_MS)
                                        ? WIFI_BACKOFF_MAX_MS : s_wifi_backoff_ms * 2;
            }
        }

    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = (ip_event_got_ip_t *) data;
        ESP_LOGI(TAG_WIFI, "got IP: " IPSTR, IP2STR(&event->ip_info.ip));
        s_wifi_retry_num  = 0;
        s_wifi_backoff_ms = WIFI_BACKOFF_MIN_MS;
        if (s_wifi_retry_timer) esp_timer_stop(s_wifi_retry_timer);   /* not running: harmless error */
        state_set_wifi(true);
        xEventGroupClearBits(wifi_event_group, WIFI_FAIL_BIT);
        xEventGroupSetBits(wifi_event_group, WIFI_CONNECTED_BIT);
    }
}

static void wifi_init_sta(void)
{
    wifi_event_group = xEventGroupCreate();

    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();

    const esp_timer_create_args_t retry_args = {
        .callback = wifi_retry_timer_cb,
        .name     = "wifi_retry",
    };
    ESP_ERROR_CHECK(esp_timer_create(&retry_args, &s_wifi_retry_timer));

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    esp_event_handler_instance_t inst_any, inst_ip;
    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL, &inst_any));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        IP_EVENT, IP_EVENT_STA_GOT_IP, &wifi_event_handler, NULL, &inst_ip));

    wifi_config_t wifi_config = {
        .sta = {
            .ssid = WIFI_SSID,
            .password = WIFI_PASS,
            .threshold.authmode = WIFI_AUTH_WPA2_PSK,
        },
    };
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi_config));
    ESP_ERROR_CHECK(esp_wifi_start());
}

/* Block until connected or hard-failed */
static bool wifi_wait_for_ip(TickType_t timeout_ticks)
{
    EventBits_t bits = xEventGroupWaitBits(
        wifi_event_group,
        WIFI_CONNECTED_BIT | WIFI_FAIL_BIT,
        pdFALSE, pdFALSE, timeout_ticks);
    return (bits & WIFI_CONNECTED_BIT) != 0;
}


/* ============================================================
 * 8. NVS: our activation state
 * ============================================================ */
/* DEBUG_FORCE_REACTIVATION: wipe our namespace, but only the first time THIS build
 * boots. The wiping build's ELF SHA prefix is written back after the erase, so the
 * restart that follows a successful activation finds it and keeps the new credentials.
 * (Before this, every boot wiped NVS and re-sent the already-used SLPT → 403 loop.) */
static void nvs_factory_reset_stitch_once(void)
{
    char build_id[17] = {0};
    esp_app_get_elf_sha256(build_id, sizeof(build_id));   /* 16 hex chars + NUL */

    nvs_handle_t h;
    if (nvs_open(NVS_NS, NVS_READWRITE, &h) != ESP_OK) return;

    char   done_id[17] = {0};
    size_t len         = sizeof(done_id);
    if (nvs_get_str(h, NVS_K_RESET_BUILD, done_id, &len) == ESP_OK &&
        strcmp(done_id, build_id) == 0) {
        nvs_close(h);
        ESP_LOGI(TAG, "forced reactivation already done for build %s; keeping NVS", build_id);
        return;
    }

    nvs_erase_all(h);
    nvs_set_str(h, NVS_K_RESET_BUILD, build_id);
    nvs_commit(h);
    nvs_close(h);
    ESP_LOGW(TAG, "NVS namespace '%s' wiped (once, build %s)", NVS_NS, build_id);
}

static void nvs_load_activation(void)
{
    nvs_handle_t h;
    if (nvs_open(NVS_NS, NVS_READONLY, &h) != ESP_OK) {
        activated_g = false;
        mqtt_pass_g[0] = '\0';
        return;
    }
    uint8_t flag = 0;
    nvs_get_u8(h, NVS_K_ACTIVATED, &flag);
    activated_g = (flag == 1);

    size_t len = sizeof(mqtt_pass_g);
    if (nvs_get_str(h, NVS_K_MQTT_PASS, mqtt_pass_g, &len) != ESP_OK) {
        mqtt_pass_g[0] = '\0';
    }
    nvs_close(h);

    /* Defensive: flag set but no password → treat as not activated */
    if (activated_g && mqtt_pass_g[0] == '\0') {
        ESP_LOGW(TAG, "NVS activated=true but mqtt_pass empty; forcing re-activation");
        activated_g = false;
    }
    ESP_LOGI(TAG, "NVS activated=%s", activated_g ? "true" : "false");
}

static void nvs_save_activation(const char *mqtt_pass)
{
    nvs_handle_t h;
    ESP_ERROR_CHECK(nvs_open(NVS_NS, NVS_READWRITE, &h));
    ESP_ERROR_CHECK(nvs_set_u8 (h, NVS_K_ACTIVATED, 1));
    ESP_ERROR_CHECK(nvs_set_str(h, NVS_K_MQTT_PASS, mqtt_pass));
    ESP_ERROR_CHECK(nvs_commit(h));
    nvs_close(h);
    ESP_LOGI(TAG, "NVS: activated=1, mqtt_pass stored");
}


/* ============================================================
 * 9. HTTP activation
 * ============================================================ */
typedef struct {
    char   buf[1024];
    size_t len;
} http_resp_t;

static esp_err_t http_event_handler(esp_http_client_event_t *evt)
{
    if (evt->event_id == HTTP_EVENT_ON_DATA && evt->user_data != NULL) {
        http_resp_t *r = (http_resp_t *) evt->user_data;
        int copy = evt->data_len;
        if (r->len + copy >= sizeof(r->buf)) {
            copy = sizeof(r->buf) - r->len - 1;
        }
        if (copy > 0) {
            memcpy(r->buf + r->len, evt->data, copy);
            r->len += copy;
            r->buf[r->len] = '\0';
        }
    }
    return ESP_OK;
}

static bool try_activate(void)
{
    if (strcmp(SLPT, "PASTE_SLPT_HERE") == 0 || SLPT[0] == '\0') {
        ESP_LOGE(TAG_ACT, "SLPT not set in firmware. Paste a fresh token and re-flash.");
        return false;
    }

    /* Build request body */
    cJSON *req = cJSON_CreateObject();
    cJSON_AddStringToObject(req, "slpt", SLPT);
    cJSON_AddStringToObject(req, "mac",  mac_str);
    char *body = cJSON_PrintUnformatted(req);
    cJSON_Delete(req);
    if (!body) {
        ESP_LOGE(TAG_ACT, "req JSON alloc failed");
        return false;
    }

    http_resp_t resp = {0};

    esp_http_client_config_t config = {
        .url               = ACTIVATION_URL,
        .method            = HTTP_METHOD_POST,
        .transport_type    = HTTP_TRANSPORT_OVER_SSL,
        .crt_bundle_attach = esp_crt_bundle_attach,
        .timeout_ms        = 10000,
        .event_handler     = http_event_handler,
        .user_data         = &resp,
    };
    esp_http_client_handle_t client = esp_http_client_init(&config);
    esp_http_client_set_header(client, "Content-Type", "application/json");
    esp_http_client_set_post_field(client, body, strlen(body));

    ESP_LOGI(TAG_ACT, "POST %s", ACTIVATION_URL);
    ESP_LOGI(TAG_ACT, "body: %s", body);

    esp_err_t err = esp_http_client_perform(client);
    int status    = esp_http_client_get_status_code(client);

    ESP_LOGI(TAG_ACT, "HTTP status=%d, body=%s", status, resp.buf);

    esp_http_client_cleanup(client);
    free(body);

    if (err != ESP_OK) {
        ESP_LOGE(TAG_ACT, "HTTP perform failed: %s", esp_err_to_name(err));
        return false;
    }
    if (status != 200) {
        if (status == 403 || status == 404 || status == 400) {
            ESP_LOGE(TAG_ACT, "non-recoverable (token used/expired/MAC mismatch). Fresh SLPT + re-flash.");
        }
        return false;
    }

    /* Parse response, extract mqtt_pass */
    cJSON *doc = cJSON_Parse(resp.buf);
    if (!doc) {
        ESP_LOGE(TAG_ACT, "response JSON parse failed");
        return false;
    }
    cJSON *pass_node = cJSON_GetObjectItem(doc, "mqtt_pass");
    if (!cJSON_IsString(pass_node) || pass_node->valuestring[0] == '\0') {
        ESP_LOGE(TAG_ACT, "response missing mqtt_pass");
        cJSON_Delete(doc);
        return false;
    }
    nvs_save_activation(pass_node->valuestring);
    cJSON_Delete(doc);
    return true;
}


/* ============================================================
 * 10. MQTT
 * ============================================================ */
static void mqtt_event_handler(void *arg, esp_event_base_t base, int32_t event_id, void *event_data)
{
    esp_mqtt_event_handle_t event = (esp_mqtt_event_handle_t) event_data;
    switch ((esp_mqtt_event_id_t) event_id) {
    case MQTT_EVENT_CONNECTED:
        ESP_LOGI(TAG_MQTT, "connected as %s", mac_str);
        state_set_mqtt(true);
        xEventGroupSetBits(mqtt_event_group, MQTT_CONNECTED_BIT);
        break;
    case MQTT_EVENT_DISCONNECTED: {
        ESP_LOGW(TAG_MQTT, "disconnected");
        state_set_mqtt(false);
        xEventGroupClearBits(mqtt_event_group, MQTT_CONNECTED_BIT);
        int abort_id = PUBACK_ABORT;   /* a PUBACK for the piece in flight won't come now */
        if (puback_queue) xQueueSend(puback_queue, &abort_id, 0);
        break;
    }
    case MQTT_EVENT_PUBLISHED:
        /* QoS 1 PUBACK: the broker has the piece. Hand the id to the publisher task. */
        ESP_LOGD(TAG_MQTT, "publish ack (msg_id=%d)", event->msg_id);
        if (puback_queue) xQueueSend(puback_queue, &event->msg_id, 0);
        break;
    case MQTT_EVENT_ERROR:
        ESP_LOGE(TAG_MQTT, "error: type=%d", event->error_handle->error_type);
        break;
    default:
        break;
    }
}

static void mqtt_start(void)
{
    mqtt_event_group = xEventGroupCreate();

    const esp_mqtt_client_config_t mqtt_cfg = {
        .broker.address.uri            = MQTT_BROKER_URI,
        .credentials.username          = mac_str,
        .credentials.authentication.password = mqtt_pass_g,
        .credentials.client_id         = mqtt_client_id,
        .session.keepalive             = 30,
        .buffer.size                   = 4096,   /* piece JSON can be ~1–2 KB with many segments */
        .network.disable_auto_reconnect = false,
    };

    mqtt_client = esp_mqtt_client_init(&mqtt_cfg);
    if (mqtt_client == NULL) {
        ESP_LOGE(TAG_MQTT, "init failed");
        return;
    }
    esp_mqtt_client_register_event(mqtt_client, ESP_EVENT_ANY_ID, mqtt_event_handler, NULL);
    esp_mqtt_client_start(mqtt_client);

    /* Wait briefly for first CONNACK; proceed regardless (esp-mqtt auto-reconnects). */
    EventBits_t bits = xEventGroupWaitBits(
        mqtt_event_group, MQTT_CONNECTED_BIT, pdFALSE, pdFALSE, pdMS_TO_TICKS(15000));
    if (bits & MQTT_CONNECTED_BIT) {
        ESP_LOGI(TAG_MQTT, "initial CONNACK received");
    } else {
        ESP_LOGW(TAG_MQTT, "no CONNACK in 15s — will keep retrying in background");
    }
}

static inline uint32_t millis(void);

/* Sends queued pieces and session events one at a time, oldest first, and removes each
 * only after the broker's PUBACK. On a timeout or disconnect the same entry is sent again
 * later; the ingestor ignores the repeat (same boot_id + piece_seq / event_seq).
 * Runs on core 0; LVGL is on core 1. */
static void publisher_task(void *arg)
{
    static char buf[PIECE_OUTBOX_MAX_PIECE + 40];   /* piece + ,"sent_at_ms":4294967295} */

    for (;;) {
        xEventGroupWaitBits(mqtt_event_group, MQTT_CONNECTED_BIT, pdFALSE, pdFALSE, portMAX_DELAY);

        size_t        len  = 0;
        uint32_t      id   = 0;
        outbox_kind_t kind = OUTBOX_KIND_PIECE;
        if (!piece_outbox_peek_copy(buf, PIECE_OUTBOX_MAX_PIECE + 1, &len, &id, &kind)) {
            ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(1000));   /* woken by emit_piece */
            continue;
        }

        /* Stamp the send time: replace the closing '}' with ,"sent_at_ms":N} */
        len--;
        len += snprintf(buf + len, sizeof(buf) - len, ",\"sent_at_ms\":%lu}",
                        (unsigned long)millis());

        xQueueReset(puback_queue);   /* forget acks/aborts from earlier attempts */
        const char *topic = (kind == OUTBOX_KIND_SESSION) ? mqtt_sessions_topic : mqtt_topic;
        int msg_id = esp_mqtt_client_publish(mqtt_client, topic, buf, (int)len, 1, 0);
        if (msg_id < 0) {
            ESP_LOGW(TAG_MQTT, "publish failed; retrying in 1 s");
            vTaskDelay(pdMS_TO_TICKS(1000));
            continue;
        }

        bool       acked    = false;
        TickType_t deadline = xTaskGetTickCount() + pdMS_TO_TICKS(PUBACK_TIMEOUT_MS);
        for (;;) {
            TickType_t now = xTaskGetTickCount();
            if ((int32_t)(deadline - now) <= 0) break;
            int got;
            if (xQueueReceive(puback_queue, &got, deadline - now) != pdTRUE) break;
            if (got == msg_id)       { acked = true; break; }
            if (got == PUBACK_ABORT) break;
        }

        if (acked) {
            piece_outbox_pop(id);
            ESP_LOGI(TAG_MQTT, "%s acked (msg_id=%d, %u bytes, %u still queued)",
                     kind == OUTBOX_KIND_SESSION ? "session event" : "piece",
                     msg_id, (unsigned)len, (unsigned)piece_outbox_count());
        } else {
            ESP_LOGW(TAG_MQTT, "no PUBACK for msg_id=%d; will resend", msg_id);
        }
    }
}

static void publisher_start(void)
{
    if (mqtt_client == NULL) {
        ESP_LOGE(TAG_MQTT, "no MQTT client; pieces will only be queued");
        return;
    }
    puback_queue = xQueueCreate(8, sizeof(int));
    if (puback_queue == NULL ||
        xTaskCreatePinnedToCore(publisher_task, "mqtt_pub", 4096, NULL, 2,
                                &publisher_task_h, 0) != pdPASS) {
        ESP_LOGE(TAG_MQTT, "publisher task start failed; pieces will only be queued");
        publisher_task_h = NULL;
    }
}


/* ============================================================
 * 11. Event pipeline (ISRs → task)
 * ============================================================ */
typedef enum {
    EVT_STITCH = 0,   /* one encoder pulse (any direction) = one stitch */
    EVT_FOOT   = 1,
    EVT_TRIM   = 2,
    EVT_WIPER  = 3,
} event_type_t;

typedef struct {
    event_type_t type;
    uint8_t      value;
    uint32_t     t_ms;
} gpio_event_t;

static QueueHandle_t event_queue = NULL;

typedef struct {
    gpio_num_t   pin;
    event_type_t type;
    int64_t      last_isr_time_us;
} button_ctx_t;

static button_ctx_t btn_foot  = { .pin = PIN_FOOT,  .type = EVT_FOOT,  .last_isr_time_us = 0 };
static button_ctx_t btn_trim  = { .pin = PIN_TRIM,  .type = EVT_TRIM,  .last_isr_time_us = 0 };
static button_ctx_t btn_wiper = { .pin = PIN_WIPER, .type = EVT_WIPER, .last_isr_time_us = 0 };

static inline uint32_t millis(void)
{
    return (uint32_t)(esp_timer_get_time() / 1000);
}


/* ============================================================
 * 12. ISRs (buttons only — stitches are counted by PCNT below)
 * ============================================================ */
static void IRAM_ATTR button_isr_handler(void *arg)
{
    button_ctx_t *btn = (button_ctx_t *) arg;
    int64_t now_us    = esp_timer_get_time();
    if (now_us - btn->last_isr_time_us > DEBOUNCE_US) {
        gpio_event_t evt = {
            .type  = btn->type,
            .value = (uint8_t) gpio_get_level(btn->pin),
            .t_ms  = (uint32_t)(now_us / 1000),
        };
        BaseType_t woken = pdFALSE;
        xQueueSendFromISR(event_queue, &evt, &woken);
        portYIELD_FROM_ISR(woken);
    }
    btn->last_isr_time_us = now_us;
}


/* ============================================================
 * 13. Segmentation state
 * ============================================================ */
typedef enum { ST_IDLE, ST_SEWING, ST_ADJUSTING, ST_FINALIZING } piece_state_t;
typedef enum { SEG_STITCH = 0, SEG_ADJUST = 1 }                 segment_type_t;

typedef struct {
    segment_type_t type;
    uint32_t       start_ms;
    uint32_t       end_ms;
    uint32_t       stitch_count;
} segment_t;

static piece_state_t state                 = ST_IDLE;
static segment_t     segments[MAX_SEGMENTS];
static size_t        seg_count             = 0;

static uint32_t piece_start_ms             = 0;
static uint32_t last_stitch_ms             = 0;
static uint32_t last_activity_ms           = 0;
static uint32_t trim_start_ms              = 0;
static uint32_t last_piece_completed_at_ms = 0;
static uint32_t piece_seq                  = 0;
static uint32_t total_stitch_count         = 0;
/* Operator latched when the piece STARTS: a badge swap or logout mid-piece doesn't
 * move the piece to someone else. "" = nobody logged in at piece start. */
static char     piece_operator[OPERATOR_UID_MAX] = {0};


/* ============================================================
 * 14. Segment helpers
 * ============================================================ */
static void open_segment(segment_type_t type, uint32_t t_ms)
{
    if (seg_count >= MAX_SEGMENTS) return;
    segments[seg_count].type         = type;
    segments[seg_count].start_ms     = t_ms;
    segments[seg_count].end_ms       = t_ms;
    segments[seg_count].stitch_count = 0;
    seg_count++;
}

static void close_current_segment(uint32_t t_ms)
{
    if (seg_count > 0) segments[seg_count - 1].end_ms = t_ms;
}


/* ============================================================
 * 15. Emit one piece — log to Serial AND publish to MQTT
 * ============================================================ */
static void emit_piece(uint32_t complete_ms, bool completed)
{
    cJSON *doc = cJSON_CreateObject();

    piece_seq++;
    char boot_id_str[11];
    snprintf(boot_id_str, sizeof(boot_id_str), "%lu", (unsigned long)boot_id_g);
    cJSON_AddStringToObject(doc, "device_mac",            mac_str);
    /* Raw so it is always printed as a plain integer (cJSON numbers are doubles). */
    cJSON_AddRawToObject(doc,    "boot_id",               boot_id_str);
    cJSON_AddNumberToObject(doc, "piece_seq",             piece_seq);
    cJSON_AddNumberToObject(doc, "piece_started_at_ms",   piece_start_ms);
    cJSON_AddNumberToObject(doc, "piece_completed_at_ms", complete_ms);
    cJSON_AddNumberToObject(doc, "idle_before_ms",
        (last_piece_completed_at_ms > 0) ? (piece_start_ms - last_piece_completed_at_ms) : 0);
    cJSON_AddNumberToObject(doc, "total_cycle_time_ms",   complete_ms - piece_start_ms);

    uint32_t total_stitching_ms = 0;
    uint32_t total_adjust_ms    = 0;
    uint32_t adjust_count       = 0;
    for (size_t i = 0; i < seg_count; i++) {
        uint32_t dur = segments[i].end_ms - segments[i].start_ms;
        if (segments[i].type == SEG_STITCH) total_stitching_ms += dur;
        else                                 { total_adjust_ms += dur; adjust_count++; }
    }

    cJSON_AddNumberToObject(doc, "total_stitching_ms",    total_stitching_ms);
    cJSON_AddNumberToObject(doc, "total_adjustment_ms",   total_adjust_ms);
    cJSON_AddNumberToObject(doc, "total_stitches",        total_stitch_count);
    cJSON_AddNumberToObject(doc, "avg_stitch_hz",
        (total_stitching_ms > 0)
            ? ((double)total_stitch_count * 1000.0 / total_stitching_ms) : 0.0);
    cJSON_AddNumberToObject(doc, "adjustment_count",      adjust_count);
    cJSON_AddNumberToObject(doc, "trim_and_wipe_time_ms",
        (trim_start_ms > 0) ? (complete_ms - trim_start_ms) : 0);
    cJSON_AddStringToObject(doc, "status",                completed ? "COMPLETED" : "ABANDONED");
    /* Optional key (Phase 3.4): omitted when nobody was logged in, so the JSON is
     * then identical to what pre-3.4 firmware sends. */
    if (piece_operator[0] != '\0') {
        cJSON_AddStringToObject(doc, "operator_uid",      piece_operator);
    }

    /* Publish to shared state for the UI/LED to pick up. */
    state_note_piece_complete(piece_seq,
                              complete_ms - piece_start_ms,
                              total_stitching_ms,
                              adjust_count);

    cJSON *seg_array = cJSON_CreateArray();
    int    seg_idx   = 1;
    for (size_t i = 0; i < seg_count; i++) {
        uint32_t dur = segments[i].end_ms - segments[i].start_ms;
        if (dur == 0 && i < seg_count - 1) continue;

        cJSON *seg = cJSON_CreateObject();
        cJSON_AddNumberToObject(seg, "segment_index", seg_idx++);
        if (segments[i].type == SEG_STITCH) {
            cJSON_AddStringToObject(seg, "type",         "stitch");
            cJSON_AddNumberToObject(seg, "stitch_count", segments[i].stitch_count);
            cJSON_AddNumberToObject(seg, "duration_ms",  dur);
            cJSON_AddNumberToObject(seg, "avg_hz",
                (dur > 0) ? ((double)segments[i].stitch_count * 1000.0 / dur) : 0.0);
        } else {
            cJSON_AddStringToObject(seg, "type",        "adjust");
            cJSON_AddNumberToObject(seg, "duration_ms", dur);
        }
        cJSON_AddItemToArray(seg_array, seg);
    }
    cJSON_AddItemToObject(doc, "segments", seg_array);

    char *json_str = cJSON_PrintUnformatted(doc);
    if (json_str) {
        printf("\n=== PIECE %lu ===\n%s\n===============\n\n",
               (unsigned long)piece_seq, json_str);
        /* The outbox takes ownership of json_str; the publisher task sends it (and stamps
         * sent_at_ms) when MQTT is up. Never blocks on the network here. */
        piece_outbox_push(json_str);
        if (publisher_task_h) xTaskNotifyGive(publisher_task_h);
    } else {
        ESP_LOGE(TAG, "piece #%lu: JSON alloc failed, piece lost", (unsigned long)piece_seq);
    }
    cJSON_Delete(doc);

    last_piece_completed_at_ms = complete_ms;
    trim_start_ms              = 0;
    seg_count                  = 0;
    total_stitch_count         = 0;
    piece_operator[0]          = '\0';
}


/* ============================================================
 * 15b. Operator session events (Phase 4.0) - stitch/device/<MAC>/sessions
 * ============================================================
 * {"device_mac","boot_id","event_seq","type":"boot"|"login"|"logout",
 *  "operator_uid","reason","event_at_ms","last_activity_ms"} + "sent_at_ms" stamped by the
 * publisher task. event_seq restarts at 1 every boot (own counter, not piece_seq), so
 * (device_mac, boot_id, event_seq) identifies an event. Queued in the same outbox as pieces,
 * so the order on the wire is the order things happened. The ingestor turns logins and
 * logouts into operator_sessions rows; "boot" tells it every older session on this device
 * is over (a reboot logs everyone out). */
static uint32_t event_seq_g = 0;

static void publish_session_json(cJSON *doc)
{
    char *json_str = cJSON_PrintUnformatted(doc);
    if (json_str) {
        ESP_LOGI(TAG, "session event: %s", json_str);
        piece_outbox_push_kind(OUTBOX_KIND_SESSION, json_str);   /* outbox owns json_str */
        if (publisher_task_h) xTaskNotifyGive(publisher_task_h);
    } else {
        ESP_LOGE(TAG, "session event: JSON alloc failed, event lost");
    }
    cJSON_Delete(doc);
}

static cJSON *session_doc(const char *type, uint32_t t_ms)
{
    cJSON *doc = cJSON_CreateObject();
    if (!doc) return NULL;
    char boot_id_str[11];
    snprintf(boot_id_str, sizeof(boot_id_str), "%lu", (unsigned long)boot_id_g);
    cJSON_AddStringToObject(doc, "device_mac",  mac_str);
    cJSON_AddRawToObject(doc,    "boot_id",     boot_id_str);
    cJSON_AddNumberToObject(doc, "event_seq",   ++event_seq_g);
    cJSON_AddStringToObject(doc, "type",        type);
    cJSON_AddNumberToObject(doc, "event_at_ms", t_ms);
    return doc;
}

static void emit_boot_event(void)
{
    cJSON *doc = session_doc("boot", millis());
    if (doc) publish_session_json(doc);
}

static void emit_session_event(const session_event_t *e)
{
    bool   login = (e->type == SESSION_EV_LOGIN);
    cJSON *doc   = session_doc(login ? "login" : "logout", e->t_ms);
    if (!doc) {
        ESP_LOGE(TAG, "session event: JSON alloc failed, event lost");
        return;
    }
    cJSON_AddStringToObject(doc, "operator_uid", e->uid);
    cJSON_AddStringToObject(doc, "reason", login ? "badge" : session_end_reason_name(e->reason));
    if (!login) cJSON_AddNumberToObject(doc, "last_activity_ms", e->last_activity_ms);
    publish_session_json(doc);
}

/* Called from the segmentation loop: publish every login/logout state.c has queued. */
static void drain_session_events(void)
{
    session_event_t e;
    while (state_session_event_receive(&e)) emit_session_event(&e);
}


/* ============================================================
 * 16. Stitch batch (called by PCNT poll block in main loop)
 * ============================================================ */
static void handle_stitch_batch(uint32_t delta, uint32_t t)
{
    if (delta == 0) return;
    last_activity_ms = t;

    if (state == ST_IDLE) {
        state              = ST_SEWING;
        piece_start_ms     = t;
        seg_count          = 0;
        total_stitch_count = 0;
        state_get_operator(piece_operator, sizeof(piece_operator));
        open_segment(SEG_STITCH, t);
        state_set_device(DEV_ST_SEWING);
        ESP_LOGI(TAG, "piece #%lu started", (unsigned long)(piece_seq + 1));
    } else if (state == ST_ADJUSTING) {
        close_current_segment(t);
        state = ST_SEWING;
        open_segment(SEG_STITCH, t);
        state_set_device(DEV_ST_SEWING);
    }

    if (state == ST_SEWING && seg_count > 0) {
        segments[seg_count - 1].stitch_count += delta;
        segments[seg_count - 1].end_ms       = t;
        total_stitch_count                  += delta;
        last_stitch_ms                       = t;
        state_set_current_stitches(total_stitch_count);
    }
}

/* ============================================================
 * 16b. State-machine step (button events only)
 * ============================================================ */
static void handle_event(const gpio_event_t *e)
{
    uint32_t t = e->t_ms;
    last_activity_ms = t;

    switch (e->type) {
    case EVT_STITCH:
        /* Stitches no longer come through the event queue; PCNT + poll. */
        break;

    case EVT_FOOT:
        break;

    case EVT_TRIM:
        if (e->value == 0 && state != ST_IDLE && state != ST_FINALIZING) {
            close_current_segment(t);
            trim_start_ms = t;
            state         = ST_FINALIZING;
            state_set_device(DEV_ST_FINALIZING);
            ESP_LOGI(TAG, "trim detected → finalizing piece");
        }
        break;

    case EVT_WIPER:
        if (e->value == 1 && state == ST_FINALIZING) {
            emit_piece(t, /*completed=*/true);
            state = ST_IDLE;
            state_set_device(DEV_ST_IDLE);
        }
        break;
    }
}


/* ============================================================
 * 17. Timeouts
 * ============================================================ */
static void check_timeouts(uint32_t now)
{
    if (state == ST_SEWING && (now - last_stitch_ms) > STITCH_IDLE_MS_TO_ADJUST) {
        close_current_segment(last_stitch_ms);
        open_segment(SEG_ADJUST, last_stitch_ms);
        state = ST_ADJUSTING;
        state_set_device(DEV_ST_ADJUSTING);
    }
    if (state == ST_ADJUSTING && (now - last_activity_ms) > PIECE_ABANDON_MS) {
        close_current_segment(now);
        ESP_LOGW(TAG, "piece abandoned after %lu ms of adjust silence",
                 (unsigned long)(now - last_activity_ms));
        emit_piece(now, /*completed=*/false);
        state = ST_IDLE;
        state_set_device(DEV_ST_IDLE);
    }
    if (state == ST_IDLE) {
        state_operator_idle_logout(last_stitch_ms, now, OPERATOR_IDLE_LOGOUT_MS);
    }
}


/* ============================================================
 * 18a. PCNT setup for the stitch pulse
 * ============================================================
 * The PCNT peripheral increments a hardware register on every accepted
 * falling edge, with a built-in nanosecond glitch filter. No ISR, no
 * software debounce, no NEGEDGE-fires-on-rising-edge quirk. We just
 * poll pcnt_unit_get_count() from the main loop and compute the delta
 * since the previous read. */
static void pcnt_stitch_init(void)
{
    pcnt_unit_config_t unit_cfg = {
        .low_limit  = PCNT_STITCH_LOW_LIMIT,
        .high_limit = PCNT_STITCH_HIGH_LIMIT,
    };
    ESP_ERROR_CHECK(pcnt_new_unit(&unit_cfg, &stitch_pcnt));

    pcnt_glitch_filter_config_t filter_cfg = {
        .max_glitch_ns = PCNT_STITCH_GLITCH_NS,
    };
    ESP_ERROR_CHECK(pcnt_unit_set_glitch_filter(stitch_pcnt, &filter_cfg));

    pcnt_chan_config_t chan_cfg = {
        .edge_gpio_num  = PIN_STITCH_PULSE,
        .level_gpio_num = -1,
    };
    pcnt_channel_handle_t chan = NULL;
    ESP_ERROR_CHECK(pcnt_new_channel(stitch_pcnt, &chan_cfg, &chan));

    /* (pos_edge_action, neg_edge_action). Count on falling edge only. */
    ESP_ERROR_CHECK(pcnt_channel_set_edge_action(
        chan,
        PCNT_CHANNEL_EDGE_ACTION_HOLD,       /* rising  → ignore  */
        PCNT_CHANNEL_EDGE_ACTION_INCREASE)); /* falling → +1      */

    ESP_ERROR_CHECK(pcnt_unit_enable(stitch_pcnt));
    ESP_ERROR_CHECK(pcnt_unit_clear_count(stitch_pcnt));
    ESP_ERROR_CHECK(pcnt_unit_start(stitch_pcnt));

    last_pcnt_count = 0;
    ESP_LOGI(TAG, "PCNT stitch counter armed on GPIO %d (glitch_ns=%d, high_limit=%d)",
             PIN_STITCH_PULSE, PCNT_STITCH_GLITCH_NS, PCNT_STITCH_HIGH_LIMIT);
}

/* ============================================================
 * 18b. GPIO setup for foot / trim / wiper (ISR-driven)
 * ============================================================ */
static void gpio_setup(void)
{
    /* Foot / trim / wiper: NEGEDGE with per-button debounce in the ISR. */
    uint64_t button_mask = (1ULL << PIN_FOOT) | (1ULL << PIN_TRIM) | (1ULL << PIN_WIPER);
    gpio_config_t btn_conf = {
        .intr_type    = GPIO_INTR_NEGEDGE,
        .pin_bit_mask = button_mask,
        .mode         = GPIO_MODE_INPUT,
        .pull_up_en   = GPIO_PULLUP_ENABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
    };
    gpio_config(&btn_conf);

    gpio_install_isr_service(0);
    gpio_isr_handler_add(PIN_FOOT,  button_isr_handler, &btn_foot);
    gpio_isr_handler_add(PIN_TRIM,  button_isr_handler, &btn_trim);
    gpio_isr_handler_add(PIN_WIPER, button_isr_handler, &btn_wiper);

    /* Stitch counting: dedicated PCNT peripheral, no ISR. */
    pcnt_stitch_init();
}


/* ============================================================
 * 19. app_main
 * ============================================================ */
void app_main(void)
{
    /* Bring up shared state + status LED before anything else, so the whole
     * boot sequence is visible on the NeoPixel from the first breath onward. */
    state_init();
    state_set_device(DEV_ST_BOOT);
    indicator_init();
    indicator_start_task();

    /* Shared I2C bus is used by TSC2007 touch, TCA9534 expander, PN532 NFC.
     * Init the bus once here; each driver attaches its own device handle. */
    i2c_master_bus_config_t bus_cfg = {
        .i2c_port                     = I2C_NUM_0,
        .sda_io_num                   = I2C_MASTER_SDA_GPIO,
        .scl_io_num                   = I2C_MASTER_SCL_GPIO,
        .clk_source                   = I2C_CLK_SRC_DEFAULT,
        .glitch_ignore_cnt            = 0,
        .flags.enable_internal_pullup = true,
    };
    i2c_master_bus_handle_t i2c_bus = NULL;
    ESP_ERROR_CHECK(i2c_new_master_bus(&bus_cfg, &i2c_bus));

    /* Quick I²C scan — shows which addresses ACK, so a dead TCA9534 / PN532 /
     * TSC2007 is visible in the log instead of just aborting activation. */
    ESP_LOGI(TAG, "I2C scan:");
    bool any_found = false;
    for (uint8_t addr = 0x08; addr < 0x78; addr++) {
        if (i2c_master_probe(i2c_bus, addr, 50) == ESP_OK) {
            ESP_LOGI(TAG, "  found device at 0x%02X", addr);
            any_found = true;
        }
    }
    if (!any_found) {
        ESP_LOGW(TAG, "  NO devices answered — check SDA/SCL wiring, pull-ups, VCC");
    }

    /* Peripherals that don't need network up. These must NOT be fatal — a
     * missing expander / NFC / LCD must not block the activation + MQTT path.
     * The device still produces stitch counts without any of them. */
    esp_err_t pe;
    pe = expander_init(i2c_bus);
    if (pe != ESP_OK) ESP_LOGW(TAG, "expander disabled (%s)", esp_err_to_name(pe));
    pe = nfc_init(i2c_bus);
    if (pe != ESP_OK) ESP_LOGW(TAG, "NFC disabled (%s)",      esp_err_to_name(pe));
    else nfc_start_task();
    lcd_ui_start(i2c_bus);   /* spawns GUI task on core 1; itself non-fatal */

    /* Format MAC-derived strings early — esp_read_mac works before wifi start. */
    uint8_t mac[6];
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    snprintf(mac_str,        sizeof(mac_str),        "%02X:%02X:%02X:%02X:%02X:%02X",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
    snprintf(mqtt_topic,     sizeof(mqtt_topic),     "stitch/device/%s/pieces",     mac_str);
    snprintf(mqtt_sessions_topic, sizeof(mqtt_sessions_topic), "stitch/device/%s/sessions", mac_str);
    snprintf(mqtt_client_id, sizeof(mqtt_client_id), "stitch-%s",                   mac_str);
    ESP_LOGI(TAG, "MAC:   %s", mac_str);
    ESP_LOGI(TAG, "topic: %s", mqtt_topic);

    /* WiFi + wait for IP */
    state_set_device(DEV_ST_WIFI_WAIT);
    wifi_init_sta();
    if (!wifi_wait_for_ip(portMAX_DELAY)) {
        ESP_LOGE(TAG, "WiFi failed — restarting");
        state_set_device(DEV_ST_ERROR);
        vTaskDelay(pdMS_TO_TICKS(3000));
        esp_restart();
    }

    /* RF is on now, so esp_random() is a true RNG. */
    boot_id_g = esp_random();
    ESP_LOGI(TAG, "boot_id: %lu", (unsigned long)boot_id_g);

#if DEBUG_FORCE_REACTIVATION
    nvs_factory_reset_stitch_once();
#endif

    /* Activation branch */
    nvs_load_activation();
    if (!activated_g) state_set_device(DEV_ST_NOT_ACTIVATED);
    while (!activated_g) {
        ESP_LOGI(TAG_ACT, "not activated; attempting activation...");
        state_set_device(DEV_ST_ACTIVATING);
        if (try_activate()) {
            ESP_LOGI(TAG_ACT, "success — restarting in 2s");
            vTaskDelay(pdMS_TO_TICKS(2000));
            esp_restart();   /* next boot takes the "already activated" path */
        }
        ESP_LOGW(TAG_ACT, "activation failed; retrying in 10s");
        state_set_device(DEV_ST_NOT_ACTIVATED);
        vTaskDelay(pdMS_TO_TICKS(10000));
    }

    /* Activated → bring up MQTT */
    state_set_device(DEV_ST_MQTT_WAIT);
    ESP_ERROR_CHECK(piece_outbox_init());
    mqtt_start();
    publisher_start();
    /* First entry of this boot's session stream, ahead of any login queued while WiFi or
     * MQTT came up: tells the ingestor every older session on this device is over. */
    emit_boot_event();

    /* Set up GPIO + event queue */
    event_queue = xQueueCreate(EVENT_QUEUE_LEN, sizeof(gpio_event_t));
    if (event_queue == NULL) {
        ESP_LOGE(TAG, "event_queue alloc failed");
        state_set_device(DEV_ST_ERROR);
        return;
    }
    gpio_setup();
    state_set_device(DEV_ST_IDLE);
    ESP_LOGI(TAG, "segmentation ready. sew a piece.");

    /* Main event loop.
     *
     * On every wake we:
     *   1. Drain any button events (foot/trim/wiper) from the ISR queue.
     *   2. Read the PCNT counter and hand any delta to the segmentation
     *      state machine as a stitch batch.
     *   3. Check idle-adjust / abandon timeouts (and the operator idle logout).
     *   4. Publish operator login/logout events queued by state.c.
     *
     * xQueueReceive with timeout_period gives us ≤50 ms latency between
     * a real stitch arriving in the PCNT register and it being counted
     * in the current segment, which is well below STITCH_IDLE_MS_TO_ADJUST. */
    gpio_event_t evt;
    TickType_t   last_timeout_check = xTaskGetTickCount();
    const TickType_t timeout_period = pdMS_TO_TICKS(PCNT_POLL_INTERVAL_MS);

    while (1) {
        if (xQueueReceive(event_queue, &evt, timeout_period) == pdTRUE) {
            handle_event(&evt);
            while (xQueueReceive(event_queue, &evt, 0) == pdTRUE) {
                handle_event(&evt);
            }
        }

        /* PCNT poll — every wake, cheap. */
        uint32_t now_ms = millis();
        int      cur    = 0;
        pcnt_unit_get_count(stitch_pcnt, &cur);
        int32_t delta = cur - last_pcnt_count;
        if (delta < 0) {
            /* Counter wrapped past HIGH_LIMIT back to 0. Fold in the range. */
            delta += (PCNT_STITCH_HIGH_LIMIT + 1);
        }
        if (delta > 0) {
            handle_stitch_batch((uint32_t)delta, now_ms);
            last_pcnt_count = cur;
        }

        TickType_t now_ticks = xTaskGetTickCount();
        if ((now_ticks - last_timeout_check) >= timeout_period) {
            check_timeouts(now_ms);
            last_timeout_check = now_ticks;
        }

        drain_session_events();
    }
}
