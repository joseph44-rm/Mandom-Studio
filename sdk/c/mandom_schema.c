/**
 * @file mandom_schema.c
 * @brief Mandom V2.0 自描述自定义通道黑匣子实现（纯 C99、零 malloc）
 */

#include "mandom_schema.h"
#include <string.h>

typedef char mandom_v2_hdr_check[(sizeof(MandomV2Header_t) == MANDOM_HEADER_SIZE) ? 1 : -1];
typedef char mandom_v2_desc_check[(sizeof(MandomChannelDesc_t) == MANDOM_V2_DESC_SIZE) ? 1 : -1];

static void copy_str_trunc(char *dst, size_t dst_size, const char *src)
{
    if (!dst || dst_size == 0u) return;
    memset(dst, 0, dst_size);
    if (!src) return;
    size_t n = strlen(src);
    if (n >= dst_size) n = dst_size - 1u;
    memcpy(dst, src, n);
}

MandomChannelDesc_t MandomSchema_MakeChannel(const char *name,
                                             const char *unit,
                                             MandomChannelRole_t role,
                                             uint8_t color_idx)
{
    MandomChannelDesc_t d;
    memset(&d, 0, sizeof(d));
    copy_str_trunc(d.name, sizeof(d.name), name);
    copy_str_trunc(d.unit, sizeof(d.unit), unit);
    d.role = (uint8_t)role;
    d.color_idx = color_idx;
    return d;
}

#if !MANDOM_ENABLE

int MandomSchema_Init(MandomSchemaBox_t *sb,
                      const MandomChannelDesc_t *channels,
                      uint8_t channel_count,
                      uint8_t *backing_bytes,
                      size_t backing_size,
                      uint32_t capacity_frames,
                      uint32_t post_trigger_frames,
                      uint16_t sample_rate_hz,
                      MandomRobotType_t robot_type,
                      const char *scene_name)
{
    (void)sb; (void)channels; (void)channel_count; (void)backing_bytes;
    (void)backing_size; (void)capacity_frames; (void)post_trigger_frames;
    (void)sample_rate_hz; (void)robot_type; (void)scene_name;
    return 0;
}

int MandomSchema_PushSample(MandomSchemaBox_t *sb, uint32_t timestamp_us, const float *values, uint16_t fault_flags)
{
    (void)sb; (void)timestamp_us; (void)values; (void)fault_flags;
    return 0;
}

int MandomSchema_PushAndTrigger(MandomSchemaBox_t *sb,
                                uint32_t timestamp_us,
                                const float *values,
                                uint16_t fault_flags,
                                MandomTriggerReason_t reason)
{
    (void)sb; (void)timestamp_us; (void)values; (void)fault_flags; (void)reason;
    return 0;
}

void MandomSchema_Trigger(MandomSchemaBox_t *sb, MandomTriggerReason_t reason) { (void)sb; (void)reason; }
void MandomSchema_Reset(MandomSchemaBox_t *sb) { (void)sb; }
int32_t MandomSchema_ExportStream(const MandomSchemaBox_t *sb, MandomWriteFn_t write_fn, void *user_ctx)
{
    (void)sb; (void)write_fn; (void)user_ctx;
    return 0;
}

int MandomSchema_ResetFrozen(MandomSchemaBox_t *sb, uint32_t generation)
{ (void)sb; (void)generation; return -1; }

#else

static uint32_t generation_counter;

static uint16_t v2_crc16_update(uint16_t crc, const uint8_t *data, size_t len)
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

int MandomSchema_Init(MandomSchemaBox_t *sb,
                      const MandomChannelDesc_t *channels,
                      uint8_t channel_count,
                      uint8_t *backing_bytes,
                      size_t backing_size,
                      uint32_t capacity_frames,
                      uint32_t post_trigger_frames,
                      uint16_t sample_rate_hz,
                      MandomRobotType_t robot_type,
                      const char *scene_name)
{
    if (!sb || !channels || !backing_bytes || channel_count == 0u ||
        channel_count > MANDOM_V2_MAX_CHANNELS || capacity_frames == 0u || sample_rate_hz == 0u) {
        return -1;
    }

    uint16_t sample_bytes = MANDOM_V2_SAMPLE_BYTES(channel_count);
    size_t required = (size_t)capacity_frames * (size_t)sample_bytes;
    if (backing_size < required) {
        return -2;
    }
    if (post_trigger_frames >= capacity_frames) {
        post_trigger_frames = capacity_frames / 4u;
    }

    memset(sb, 0, sizeof(*sb));
    MANDOM_ENTER_CRITICAL();
    sb->generation = ++generation_counter;
    MANDOM_EXIT_CRITICAL();
    memcpy(sb->channels, channels, (size_t)channel_count * sizeof(MandomChannelDesc_t));
    sb->channel_count   = channel_count;
    sb->sample_bytes    = sample_bytes;
    sb->raw_buffer      = backing_bytes;
    sb->capacity        = capacity_frames;
    sb->post_frames_cfg = post_trigger_frames;
    sb->sample_rate_hz  = sample_rate_hz;
    sb->robot_type      = (uint8_t)robot_type;
    sb->state           = MANDOM_STATE_RECORDING;
    copy_str_trunc(sb->scene_name, sizeof(sb->scene_name), scene_name);
    return 0;
}

static int reset_box(MandomSchemaBox_t *sb, int guarded, uint32_t generation)
{
    if (!sb) return -1;
    MANDOM_ENTER_CRITICAL();
    if (guarded && (sb->state != MANDOM_STATE_FROZEN || sb->generation != generation)) {
        MANDOM_EXIT_CRITICAL();
        return -1;
    }
    sb->generation = ++generation_counter;
    sb->write_idx       = 0u;
    sb->count           = 0u;
    sb->post_remaining  = 0u;
    sb->trigger_abs_pos = 0u;
    sb->total_pushed    = 0u;
    sb->trigger_reason  = (uint8_t)MANDOM_TRIG_NONE;
    sb->state           = MANDOM_STATE_RECORDING;
    MANDOM_EXIT_CRITICAL();
    return 0;
}

void MandomSchema_Reset(MandomSchemaBox_t *sb)
{
    (void)reset_box(sb, 0, 0u);
}

int MandomSchema_ResetFrozen(MandomSchemaBox_t *sb, uint32_t generation)
{
    return reset_box(sb, 1, generation);
}

void MandomSchema_Trigger(MandomSchemaBox_t *sb, MandomTriggerReason_t reason)
{
    if (!sb) return;
    MANDOM_ENTER_CRITICAL();
    if (sb->state != MANDOM_STATE_RECORDING) {
        MANDOM_EXIT_CRITICAL();
        return;
    }
    sb->trigger_reason  = (uint8_t)reason;
    sb->trigger_abs_pos = (sb->total_pushed > 0u) ? (sb->total_pushed - 1u) : 0u;
    if (sb->post_frames_cfg == 0u) {
        sb->state = MANDOM_STATE_FROZEN;
    } else {
        sb->post_remaining = sb->post_frames_cfg;
        sb->state          = MANDOM_STATE_POST_CAPTURE;
    }
    MANDOM_EXIT_CRITICAL();
}

int MandomSchema_PushAndTrigger(MandomSchemaBox_t *sb,
                                uint32_t timestamp_us,
                                const float *values,
                                uint16_t fault_flags,
                                MandomTriggerReason_t reason)
{
    if (!sb || !values || !sb->raw_buffer) {
        return -1;
    }
    MANDOM_ENTER_CRITICAL();
    if (sb->state == MANDOM_STATE_FROZEN) {
        MANDOM_EXIT_CRITICAL();
        return -1;
    }

    /* 1. 先写入当前采样及全部故障标志 */
    uint8_t *slot = sb->raw_buffer + (size_t)sb->write_idx * (size_t)sb->sample_bytes;
    memcpy(slot, &timestamp_us, sizeof(uint32_t));
    memcpy(slot + 4u, values, (size_t)sb->channel_count * sizeof(float));
    memcpy(slot + 4u + (size_t)sb->channel_count * sizeof(float), &fault_flags, sizeof(uint16_t));

    sb->write_idx = (sb->write_idx + 1u) % sb->capacity;
    if (sb->count < sb->capacity) {
        sb->count++;
    }
    sb->total_pushed++;

    /* 2. 已在补录窗口时保留首次触发原因与位置，仅推进倒计时 */
    if (sb->state == MANDOM_STATE_POST_CAPTURE) {
        if (sb->post_remaining > 0u) {
            sb->post_remaining--;
        }
        if (sb->post_remaining == 0u) {
            sb->state = MANDOM_STATE_FROZEN;
            MANDOM_EXIT_CRITICAL();
            return 1;
        }
        MANDOM_EXIT_CRITICAL();
        return 0;
    }

    /* 3. 首次触发指向刚写入的本帧；零补录时本帧已落盘再冻结 */
    if (reason != MANDOM_TRIG_NONE) {
        sb->trigger_reason  = (uint8_t)reason;
        sb->trigger_abs_pos = sb->total_pushed - 1u;
        if (sb->post_frames_cfg == 0u) {
            sb->state = MANDOM_STATE_FROZEN;
            MANDOM_EXIT_CRITICAL();
            return 1;
        }
        sb->post_remaining = sb->post_frames_cfg;
        sb->state          = MANDOM_STATE_POST_CAPTURE;
    }
    MANDOM_EXIT_CRITICAL();
    return 0;
}

int MandomSchema_PushSample(MandomSchemaBox_t *sb,
                            uint32_t timestamp_us,
                            const float *values,
                            uint16_t fault_flags)
{
    return MandomSchema_PushAndTrigger(sb, timestamp_us, values, fault_flags, MANDOM_TRIG_NONE);
}

int32_t MandomSchema_ExportStream(const MandomSchemaBox_t *sb, MandomWriteFn_t write_fn, void *user_ctx)
{
    if (!sb || !write_fn || sb->count == 0u) {
        return -1;
    }

    MANDOM_ENTER_CRITICAL();
    uint32_t count_snap  = sb->count;
    uint32_t cap_snap    = sb->capacity;
    uint32_t write_snap  = sb->write_idx;
    uint32_t total_snap  = sb->total_pushed;
    uint32_t trig_abs    = sb->trigger_abs_pos;
    uint8_t  trig_reason = sb->trigger_reason;
    MANDOM_EXIT_CRITICAL();

    uint32_t oldest_idx = (count_snap < cap_snap) ? 0u : write_snap;
    uint32_t oldest_abs = (total_snap >= count_snap) ? (total_snap - count_snap) : 0u;
    uint32_t trig_idx   = 0u;
    if (trig_reason != (uint8_t)MANDOM_TRIG_NONE && trig_abs >= oldest_abs) {
        uint32_t rel = trig_abs - oldest_abs;
        trig_idx = (rel < count_snap) ? rel : (count_snap - 1u);
    }

    MandomV2Header_t hdr;
    memset(&hdr, 0, sizeof(hdr));
    hdr.magic[0]       = MANDOM_MAGIC_0;
    hdr.magic[1]       = MANDOM_MAGIC_1;
    hdr.magic[2]       = MANDOM_MAGIC_2;
    hdr.magic[3]       = MANDOM_MAGIC_3;
    hdr.version        = MANDOM_V2_VERSION;
    hdr.frame_size     = sb->sample_bytes;
    hdr.channel_count  = sb->channel_count;
    hdr.flags          = MANDOM_V2_FLAG_HAS_FAULT;
    hdr.sample_rate_hz = sb->sample_rate_hz;
    hdr.frame_count    = count_snap;
    hdr.trigger_index  = trig_idx;
    hdr.trigger_reason = trig_reason;
    hdr.robot_type     = sb->robot_type;
    memcpy(hdr.scene_name, sb->scene_name, sizeof(hdr.scene_name));

    uint16_t crc = 0xFFFFu;
    crc = v2_crc16_update(crc, (const uint8_t *)&hdr, sizeof(hdr));
    if (write_fn(&hdr, sizeof(hdr), user_ctx) != 0) return -1;
    int32_t total_bytes = (int32_t)sizeof(hdr);

    size_t desc_bytes = (size_t)sb->channel_count * sizeof(MandomChannelDesc_t);
    crc = v2_crc16_update(crc, (const uint8_t *)sb->channels, desc_bytes);
    if (write_fn(sb->channels, desc_bytes, user_ctx) != 0) return -1;
    total_bytes += (int32_t)desc_bytes;

    for (uint32_t i = 0; i < count_snap; ++i) {
        uint32_t idx = (oldest_idx + i) % cap_snap;
        const uint8_t *slot = sb->raw_buffer + (size_t)idx * (size_t)sb->sample_bytes;
        crc = v2_crc16_update(crc, slot, sb->sample_bytes);
        if (write_fn(slot, sb->sample_bytes, user_ctx) != 0) return -1;
        total_bytes += (int32_t)sb->sample_bytes;
    }

    uint8_t footer[4];
    footer[0] = (uint8_t)(crc & 0xFFu);
    footer[1] = (uint8_t)((crc >> 8) & 0xFFu);
    footer[2] = 0u;
    footer[3] = 0u;
    if (write_fn(footer, sizeof(footer), user_ctx) != 0) return -1;
    total_bytes += 4;
    return total_bytes;
}

#endif /* MANDOM_ENABLE */
