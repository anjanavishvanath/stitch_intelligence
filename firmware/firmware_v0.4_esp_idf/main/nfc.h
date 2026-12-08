#pragma once

#include "driver/i2c_master.h"

/*
 * PN532 NFC reader on the shared I2C bus + interrupt pin NFC_IOX_GPIO.
 * The task polls for Type-A targets every ~400 ms. When a card appears it calls
 * state_badge_tap() with the UID as uppercase hex ("04A1B2C3"), which logs that
 * operator in (see state.h). state_set_nfc() mirrors the card on the reader.
 */

esp_err_t nfc_init(i2c_master_bus_handle_t bus);
void      nfc_start_task(void);
