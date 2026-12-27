/**
 * @file mandom_blackbox.c
 * @brief Mandom 车端嵌入式 C99 黑匣子实现
 */

#include "mandom_blackbox.h"
#include <string.h>

/* 编译期强校验，确保结构体在不同编译器下严格对齐为 64B 和 96B */
typedef char mandom_check_hdr_size[(sizeof(MandomFileHeader_t) == MANDOM_HEADER_SIZE) ? 1 : -1];
typedef char mandom_check_frm_size[(sizeof(MandomFrame_t) == MANDOM_FRAME_SIZE) ? 1 : -1];

int Mandom_Init(MandomBlackbox_t *bb,
                MandomFrame_t *backing_buffer,
                uint32_t capacity_frames,
                uint32_t post_trigger_frames,
                uint16_t sample_rate_hz,
                MandomRobotType_t robot_type,
                const char *scene_name)
{
    if (!bb || !backing_buffer || capacity_frames == 0u || sample_rate_hz == 0u) {
        return -1;
    }
    if (post_trigger_frames >= capacity_frames) {
        post_trigger_frames = capacity_frames / 4u;
    }

    memset(bb, 0, sizeof(*bb));
    bb->buffer          = backing_buffer;
    bb->capacity        = capacity_frames;
    bb->post_frames_cfg = post_trigger_frames;
    bb->sample_rate_hz  = sample_rate_hz;
    bb->robot_type      = (uint8_t)robot_type;
    bb->state           = MANDOM_STATE_RECORDING;

    if (scene_name) {
        size_t len = strlen(scene_name);
        if (len >= sizeof(bb->scene_name)) {
            len = sizeof(bb->scene_name) - 1u;
        }
        memcpy(bb->scene_name, scene_name, len);
    }
    return 0;
}

void Mandom_Reset(MandomBlackbox_t *bb)
{
    if (!bb) {
        return;
    }
    bb->write_idx       = 0u;
    bb->count           = 0u;
    bb->post_remaining  = 0u;
    bb->trigger_abs_pos = 0u;
    bb->total_pushed    = 0u;
    bb->trigger_reason  = (uint8_t)MANDOM_TRIG_NONE;
    bb->state           = MANDOM_STATE_RECORDING;
}

void Mandom_Trigger(MandomBlackbox_t *bb, MandomTriggerReason_t reason)
{
    if (!bb || bb->state != MANDOM_STATE_RECORDING) {
        return;
    }
    bb->trigger_reason  = (uint8_t)reason;
    bb->trigger_abs_pos = (bb->total_pushed > 0u) ? (bb->total_pushed - 1u) : 0u;

    if (bb->post_frames_cfg == 0u) {
        bb->state = MANDOM_STATE_FROZEN;
    } else {
        bb->post_remaining = bb->post_frames_cfg;
        bb->state          = MANDOM_STATE_POST_CAPTURE;
    }
}

int Mandom_PushFrame(MandomBlackbox_t *bb, const MandomFrame_t *frame)
{
    if (!bb || !frame || !bb->buffer) {
        return -1;
    }
    if (bb->state == MANDOM_STATE_FROZEN) {
        return -1;
    }

    bb->buffer[bb->write_idx] = *frame;
    bb->write_idx = (bb->write_idx + 1u) % bb->capacity;
    if (bb->count < bb->capacity) {
        bb->count++;
    }
    bb->total_pushed++;

    if (bb->state == MANDOM_STATE_POST_CAPTURE) {
        if (bb->post_remaining > 0u) {
            bb->post_remaining--;
        }
        if (bb->post_remaining == 0u) {
            bb->state = MANDOM_STATE_FROZEN;
            return 1;
        }
    }
    return 0;
}

uint16_t Mandom_CRC16(const uint8_t *data, size_t len)
{
    uint16_t crc = 0xFFFFu;
    for (size_t i = 0; i < len; ++i) {
        crc ^= (uint16_t)data[i] << 8;
        for (int bit = 0; bit < 8; ++bit) {
            if (crc & 0x8000u) {
                crc = (uint16_t)((crc << 1) ^ 0x1021u);
            } else {
                crc = (uint16_t)(crc << 1);
            }
        }
    }
    return crc;
}

static uint16_t crc16_update(uint16_t crc, const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; ++i) {
        crc ^= (uint16_t)data[i] << 8;
        for (int bit = 0; bit < 8; ++bit) {
            if (crc & 0x8000u) {
                crc = (uint16_t)((crc << 1) ^ 0x1021u);
            } else {
                crc = (uint16_t)(crc << 1);
            }
        }
    }
    return crc;
}

int32_t Mandom_ExportStream(const MandomBlackbox_t *bb, MandomWriteFn_t write_fn, void *user_ctx)
{
    if (!bb || !write_fn || bb->count == 0u) {
        return -1;
    }

    uint32_t oldest_idx = (bb->count < bb->capacity) ? 0u : bb->write_idx;
    uint32_t oldest_abs = bb->total_pushed - bb->count;
    uint32_t trig_idx   = 0u;
    if (bb->trigger_reason != (uint8_t)MANDOM_TRIG_NONE && bb->trigger_abs_pos >= oldest_abs) {
        uint32_t rel = bb->trigger_abs_pos - oldest_abs;
        trig_idx = (rel < bb->count) ? rel : (bb->count - 1u);
    }

    MandomFileHeader_t hdr;
    memset(&hdr, 0, sizeof(hdr));
    hdr.magic[0]       = MANDOM_MAGIC_0;
    hdr.magic[1]       = MANDOM_MAGIC_1;
    hdr.magic[2]       = MANDOM_MAGIC_2;
    hdr.magic[3]       = MANDOM_MAGIC_3;
    hdr.version        = MANDOM_PROTOCOL_VERSION;
    hdr.frame_size     = MANDOM_FRAME_SIZE;
    hdr.robot_type     = bb->robot_type;
    hdr.trigger_reason = bb->trigger_reason;
    hdr.sample_rate_hz = bb->sample_rate_hz;
    hdr.frame_count    = bb->count;
    hdr.trigger_index  = trig_idx;
    memcpy(hdr.scene_name, bb->scene_name, sizeof(hdr.scene_name));

    uint16_t crc = 0xFFFFu;
    crc = crc16_update(crc, (const uint8_t *)&hdr, sizeof(hdr));
    if (write_fn(&hdr, sizeof(hdr), user_ctx) != 0) {
        return -1;
    }

    int32_t total_bytes = (int32_t)sizeof(hdr);
    for (uint32_t i = 0; i < bb->count; ++i) {
        uint32_t idx = (oldest_idx + i) % bb->capacity;
        const MandomFrame_t *frm = &bb->buffer[idx];
        crc = crc16_update(crc, (const uint8_t *)frm, sizeof(*frm));
        if (write_fn(frm, sizeof(*frm), user_ctx) != 0) {
            return -1;
        }
        total_bytes += (int32_t)sizeof(*frm);
    }

    uint8_t footer[4];
    footer[0] = (uint8_t)(crc & 0xFFu);
    footer[1] = (uint8_t)((crc >> 8) & 0xFFu);
    footer[2] = 0u;
    footer[3] = 0u;
    if (write_fn(footer, sizeof(footer), user_ctx) != 0) {
        return -1;
    }
    total_bytes += 4;
    return total_bytes;
}
