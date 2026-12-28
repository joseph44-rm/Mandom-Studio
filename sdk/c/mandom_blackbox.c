/**
 * @file mandom_blackbox.c
 * @brief Mandom 车端嵌入式 C99 黑匣子实现
 */

#include "mandom_blackbox.h"
#include <string.h>

/* 编译期强校验，确保结构体在不同编译器下严格对齐为 64B、96B 和 128B */
typedef char mandom_check_hdr_size[(sizeof(MandomFileHeader_t) == MANDOM_HEADER_SIZE) ? 1 : -1];
typedef char mandom_check_frm_size[(sizeof(MandomFrame_t) == MANDOM_FRAME_SIZE) ? 1 : -1];
typedef char mandom_check_ckpt_size[(sizeof(MandomCheckpoint_t) == MANDOM_CHECKPOINT_SIZE) ? 1 : -1];

#if !MANDOM_ENABLE

int Mandom_Init(MandomBlackbox_t *bb,
                MandomFrame_t *backing_buffer,
                uint32_t capacity_frames,
                uint32_t post_trigger_frames,
                uint16_t sample_rate_hz,
                MandomRobotType_t robot_type,
                const char *scene_name)
{
    (void)bb; (void)backing_buffer; (void)capacity_frames;
    (void)post_trigger_frames; (void)sample_rate_hz;
    (void)robot_type; (void)scene_name;
    return 0;
}

void Mandom_Reset(MandomBlackbox_t *bb) { (void)bb; }
void Mandom_Trigger(MandomBlackbox_t *bb, MandomTriggerReason_t reason) { (void)bb; (void)reason; }
int Mandom_PushFrame(MandomBlackbox_t *bb, const MandomFrame_t *frame) { (void)bb; (void)frame; return 0; }
int Mandom_PushAndTrigger(MandomBlackbox_t *bb,
                          const MandomFrame_t *frame,
                          uint16_t extra_fault_flags,
                          MandomTriggerReason_t reason)
{
    (void)bb; (void)frame; (void)extra_fault_flags; (void)reason;
    return 0;
}
uint16_t Mandom_CRC16(const uint8_t *data, size_t len) { (void)data; (void)len; return 0u; }
int32_t Mandom_ExportStream(const MandomBlackbox_t *bb, MandomWriteFn_t write_fn, void *user_ctx)
{
    (void)bb; (void)write_fn; (void)user_ctx;
    return 0;
}

int32_t Mandom_ExportCheckpoints(const MandomCheckpoint_t *ckpts,
                                 uint32_t count,
                                 MandomWriteFn_t write_fn,
                                 void *user_ctx)
{
    (void)ckpts; (void)count; (void)write_fn; (void)user_ctx;
    return 0;
}

int Mandom_ResetFrozen(MandomBlackbox_t *bb, uint32_t generation)
{ (void)bb; (void)generation; return -1; }

#else

static uint32_t generation_counter;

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
    MANDOM_ENTER_CRITICAL();
    bb->generation = ++generation_counter;
    MANDOM_EXIT_CRITICAL();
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

static int reset_box(MandomBlackbox_t *bb, int guarded, uint32_t generation)
{
    if (!bb) return -1;
    MANDOM_ENTER_CRITICAL();
    if (guarded && (bb->state != MANDOM_STATE_FROZEN || bb->generation != generation)) {
        MANDOM_EXIT_CRITICAL();
        return -1;
    }
    bb->generation = ++generation_counter;
    bb->write_idx       = 0u;
    bb->count           = 0u;
    bb->post_remaining  = 0u;
    bb->trigger_abs_pos = 0u;
    bb->total_pushed    = 0u;
    bb->trigger_reason  = (uint8_t)MANDOM_TRIG_NONE;
    bb->state           = MANDOM_STATE_RECORDING;
    MANDOM_EXIT_CRITICAL();
    return 0;
}

void Mandom_Reset(MandomBlackbox_t *bb)
{
    (void)reset_box(bb, 0, 0u);
}

int Mandom_ResetFrozen(MandomBlackbox_t *bb, uint32_t generation)
{
    return reset_box(bb, 1, generation);
}

void Mandom_Trigger(MandomBlackbox_t *bb, MandomTriggerReason_t reason)
{
    if (!bb) {
        return;
    }
    MANDOM_ENTER_CRITICAL();
    if (bb->state != MANDOM_STATE_RECORDING) {
        MANDOM_EXIT_CRITICAL();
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
    MANDOM_EXIT_CRITICAL();
}

int Mandom_PushAndTrigger(MandomBlackbox_t *bb,
                          const MandomFrame_t *frame,
                          uint16_t extra_fault_flags,
                          MandomTriggerReason_t reason)
{
    if (!bb || !frame || !bb->buffer) {
        return -1;
    }
    MANDOM_ENTER_CRITICAL();
    if (bb->state == MANDOM_STATE_FROZEN) {
        MANDOM_EXIT_CRITICAL();
        return -1;
    }

    /* 1. 先保存当前帧，合并全部并发故障标志位 */
    MandomFrame_t copy = *frame;
    copy.fault_flags |= extra_fault_flags;
    bb->buffer[bb->write_idx] = copy;
    bb->write_idx = (bb->write_idx + 1u) % bb->capacity;
    if (bb->count < bb->capacity) {
        bb->count++;
    }
    bb->total_pushed++;

    /* 2. 若已在补录窗口，保留首次触发原因与位置，仅推进补录倒计时 */
    if (bb->state == MANDOM_STATE_POST_CAPTURE) {
        if (bb->post_remaining > 0u) {
            bb->post_remaining--;
        }
        if (bb->post_remaining == 0u) {
            bb->state = MANDOM_STATE_FROZEN;
            MANDOM_EXIT_CRITICAL();
            return 1;
        }
        MANDOM_EXIT_CRITICAL();
        return 0;
    }

    /* 3. 若本帧携带首次触发原因，则精确指向刚写入的本帧并启动冻结/补录 */
    if (reason != MANDOM_TRIG_NONE) {
        bb->trigger_reason  = (uint8_t)reason;
        bb->trigger_abs_pos = bb->total_pushed - 1u;
        if (bb->post_frames_cfg == 0u) {
            bb->state = MANDOM_STATE_FROZEN;
            MANDOM_EXIT_CRITICAL();
            return 1;
        }
        bb->post_remaining = bb->post_frames_cfg;
        bb->state          = MANDOM_STATE_POST_CAPTURE;
    }
    MANDOM_EXIT_CRITICAL();
    return 0;
}

int Mandom_PushFrame(MandomBlackbox_t *bb, const MandomFrame_t *frame)
{
    return Mandom_PushAndTrigger(bb, frame, 0u, MANDOM_TRIG_NONE);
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

    MANDOM_ENTER_CRITICAL();
    uint32_t count_snap   = bb->count;
    uint32_t cap_snap     = bb->capacity;
    uint32_t write_snap   = bb->write_idx;
    uint32_t total_snap   = bb->total_pushed;
    uint32_t trig_abs     = bb->trigger_abs_pos;
    uint8_t  trig_reason  = bb->trigger_reason;
    MANDOM_EXIT_CRITICAL();

    uint32_t oldest_idx = (count_snap < cap_snap) ? 0u : write_snap;
    uint32_t oldest_abs = (total_snap >= count_snap) ? (total_snap - count_snap) : 0u;
    uint32_t trig_idx   = 0u;
    if (trig_reason != (uint8_t)MANDOM_TRIG_NONE && trig_abs >= oldest_abs) {
        uint32_t rel = trig_abs - oldest_abs;
        trig_idx = (rel < count_snap) ? rel : (count_snap - 1u);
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
    hdr.trigger_reason = trig_reason;
    hdr.sample_rate_hz = bb->sample_rate_hz;
    hdr.frame_count    = count_snap;
    hdr.trigger_index  = trig_idx;
    memcpy(hdr.scene_name, bb->scene_name, sizeof(hdr.scene_name));

    uint16_t crc = 0xFFFFu;
    crc = crc16_update(crc, (const uint8_t *)&hdr, sizeof(hdr));
    if (write_fn(&hdr, sizeof(hdr), user_ctx) != 0) {
        return -1;
    }

    int32_t total_bytes = (int32_t)sizeof(hdr);
    for (uint32_t i = 0; i < count_snap; ++i) {
        uint32_t idx = (oldest_idx + i) % cap_snap;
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

int32_t Mandom_ExportCheckpoints(const MandomCheckpoint_t *ckpts,
                                 uint32_t count,
                                 MandomWriteFn_t write_fn,
                                 void *user_ctx)
{
    if (!ckpts || count == 0u || !write_fn) {
        return -1;
    }

    uint8_t blk_hdr[8];
    blk_hdr[0] = (uint8_t)MANDOM_CKPT_MAGIC_0;
    blk_hdr[1] = (uint8_t)MANDOM_CKPT_MAGIC_1;
    blk_hdr[2] = (uint8_t)MANDOM_CKPT_MAGIC_2;
    blk_hdr[3] = (uint8_t)MANDOM_CKPT_MAGIC_3;
    blk_hdr[4] = (uint8_t)(count & 0xFFu);
    blk_hdr[5] = (uint8_t)((count >> 8) & 0xFFu);
    blk_hdr[6] = (uint8_t)((count >> 16) & 0xFFu);
    blk_hdr[7] = (uint8_t)((count >> 24) & 0xFFu);

    uint16_t crc = 0xFFFFu;
    crc = crc16_update(crc, blk_hdr, sizeof(blk_hdr));
    if (write_fn(blk_hdr, sizeof(blk_hdr), user_ctx) != 0) {
        return -1;
    }
    int32_t total = (int32_t)sizeof(blk_hdr);

    for (uint32_t i = 0; i < count; ++i) {
        crc = crc16_update(crc, (const uint8_t *)&ckpts[i], sizeof(MandomCheckpoint_t));
        if (write_fn(&ckpts[i], sizeof(MandomCheckpoint_t), user_ctx) != 0) {
            return -1;
        }
        total += (int32_t)sizeof(MandomCheckpoint_t);
    }

    uint8_t tail[4];
    tail[0] = (uint8_t)(crc & 0xFFu);
    tail[1] = (uint8_t)((crc >> 8) & 0xFFu);
    tail[2] = 0u;
    tail[3] = 0u;
    if (write_fn(tail, sizeof(tail), user_ctx) != 0) {
        return -1;
    }
    return total + 4;
}

#endif /* MANDOM_ENABLE */
