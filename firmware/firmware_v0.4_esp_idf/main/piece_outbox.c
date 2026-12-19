/*
 * piece_outbox.c - see piece_outbox.h.
 *
 * Fixed ring of PIECE_OUTBOX_MAX_PIECES slots, each owning one heap string, plus a running
 * byte total so the heap use is bounded by PIECE_OUTBOX_MAX_BYTES as well.
 */

#include "piece_outbox.h"

#include <stdlib.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "esp_log.h"

static const char *TAG = "OUTBOX";

typedef struct {
    char         *json;
    size_t        len;
    uint32_t      id;
    outbox_kind_t kind;
} slot_t;

static slot_t            ring[PIECE_OUTBOX_MAX_PIECES];
static size_t            head    = 0;   /* oldest */
static size_t            count   = 0;
static size_t            bytes   = 0;
static uint32_t          next_id = 1;
static uint32_t          dropped = 0;
static SemaphoreHandle_t lock    = NULL;

esp_err_t piece_outbox_init(void)
{
    if (lock != NULL) return ESP_OK;
    lock = xSemaphoreCreateMutex();
    return (lock != NULL) ? ESP_OK : ESP_ERR_NO_MEM;
}

/* Caller holds the lock. */
static void drop_head_locked(void)
{
    slot_t *s = &ring[head];
    bytes -= s->len;
    free(s->json);
    s->json = NULL;
    s->len  = 0;
    head    = (head + 1) % PIECE_OUTBOX_MAX_PIECES;
    count--;
}

void piece_outbox_push_kind(outbox_kind_t kind, char *json)
{
    if (json == NULL) return;
    size_t len = strlen(json);
    if (lock == NULL || len == 0 || len > PIECE_OUTBOX_MAX_PIECE || json[len - 1] != '}') {
        ESP_LOGE(TAG, "%s not queued (len=%u)", kind == OUTBOX_KIND_SESSION ? "session event" : "piece",
                 (unsigned)len);
        free(json);
        dropped++;
        return;
    }

    xSemaphoreTake(lock, portMAX_DELAY);
    while (count > 0 && (count == PIECE_OUTBOX_MAX_PIECES || bytes + len > PIECE_OUTBOX_MAX_BYTES)) {
        drop_head_locked();
        dropped++;
        ESP_LOGW(TAG, "queue full: dropped oldest entry (%lu dropped since boot)",
                 (unsigned long)dropped);
    }
    slot_t *s = &ring[(head + count) % PIECE_OUTBOX_MAX_PIECES];
    s->json = json;
    s->len  = len;
    s->id   = next_id++;
    s->kind = kind;
    count++;
    bytes += len;
    size_t c = count, b = bytes;
    xSemaphoreGive(lock);

    ESP_LOGI(TAG, "queued %s (%u waiting, %u bytes)",
             kind == OUTBOX_KIND_SESSION ? "session event" : "piece", (unsigned)c, (unsigned)b);
}

bool piece_outbox_peek_copy(char *buf, size_t buf_size, size_t *len, uint32_t *id,
                            outbox_kind_t *kind)
{
    if (lock == NULL) return false;
    bool found = false;
    xSemaphoreTake(lock, portMAX_DELAY);
    while (count > 0) {
        slot_t *s = &ring[head];
        if (s->len + 1 <= buf_size) {
            memcpy(buf, s->json, s->len + 1);
            *len  = s->len;
            *id   = s->id;
            if (kind) *kind = s->kind;
            found = true;
            break;
        }
        ESP_LOGE(TAG, "entry too large for send buffer (%u bytes): dropped", (unsigned)s->len);
        drop_head_locked();
        dropped++;
    }
    xSemaphoreGive(lock);
    return found;
}

void piece_outbox_pop(uint32_t id)
{
    if (lock == NULL) return;
    xSemaphoreTake(lock, portMAX_DELAY);
    if (count > 0 && ring[head].id == id) {
        drop_head_locked();
    }
    xSemaphoreGive(lock);
}

size_t piece_outbox_count(void)
{
    if (lock == NULL) return 0;
    xSemaphoreTake(lock, portMAX_DELAY);
    size_t c = count;
    xSemaphoreGive(lock);
    return c;
}

uint32_t piece_outbox_dropped(void)
{
    return dropped;   /* 32-bit read is atomic on Xtensa; a stale value is fine for logs */
}
