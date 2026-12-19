#pragma once

/*
 * piece_outbox.h - RAM queue of piece JSON waiting for the broker's PUBACK.
 *
 * The segmentation loop pushes every finished piece here and never touches the network.
 * The MQTT publisher task (main.c) sends the oldest piece, and pops it only once the broker
 * has acknowledged it (QoS 1 PUBACK). So pieces survive MQTT/WiFi outages for as long as
 * the queue has room, and are sent in order on reconnect. A resend after a lost PUBACK is
 * harmless: the ingestor ignores repeats of (device_mac, boot_id, piece_seq).
 *
 * RAM only: a reboot or power cut loses what is still queued. When the queue is full the
 * OLDEST piece is dropped (counted in piece_outbox_dropped()).
 *
 * Phase 4.0: an entry is either a piece or an operator session event (kind below), so both
 * share one FIFO and reach the broker in the order they happened. The publisher picks the
 * topic from the kind. Session events are ~200 bytes and use the same caps.
 *
 * Thread-safe (one mutex). Push may be called from any task, never from an ISR.
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"

#define PIECE_OUTBOX_MAX_PIECES  64            /* ~10 min of a fast operator */
#define PIECE_OUTBOX_MAX_BYTES   (48 * 1024)   /* no PSRAM on this board: keep it modest */
#define PIECE_OUTBOX_MAX_PIECE   4000          /* fits the 4096-byte MQTT buffer with sent_at_ms */

typedef enum {
    OUTBOX_KIND_PIECE   = 0,   /* stitch/device/<MAC>/pieces */
    OUTBOX_KIND_SESSION = 1,   /* stitch/device/<MAC>/sessions */
} outbox_kind_t;

esp_err_t piece_outbox_init(void);

/* Takes ownership of `json` (malloc'd, NUL-terminated, one JSON object ending in '}').
 * Frees it if it can't be queued. Never blocks for long. */
void piece_outbox_push_kind(outbox_kind_t kind, char *json);
static inline void piece_outbox_push(char *json) { piece_outbox_push_kind(OUTBOX_KIND_PIECE, json); }

/* Copies the oldest entry into `buf` (NUL-terminated) and returns its id and kind, so the
 * caller can publish without holding the lock. False if the queue is empty. An entry that
 * doesn't fit in `buf` is dropped (and counted) and the next one is tried. */
bool piece_outbox_peek_copy(char *buf, size_t buf_size, size_t *len, uint32_t *id,
                            outbox_kind_t *kind);

/* Removes the oldest piece if it is still `id` (it may already have been dropped by a
 * push into a full queue, in which case nothing happens). */
void piece_outbox_pop(uint32_t id);

size_t   piece_outbox_count(void);
uint32_t piece_outbox_dropped(void);
