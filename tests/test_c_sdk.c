/**
 * @file test_c_sdk.c
 * @brief Mandom 车端 C99 黑匣子 SDK（V1.0）全面单元测试
 *
 * 覆盖场景：
 * 1. 环形缓冲区回绕触发（精确 trigger_index 指向故障帧，无一帧偏移）；
 * 2. 首帧触发（第 0 帧即触发）；
 * 3. 零补录触发（post_trigger_frames = 0，故障帧必须完整保存不被丢弃）；
 * 4. 多故障并发（保留全部故障标志位）与连续触发（严格保留首次故障原因与下标）；
 * 5. Push -> Trigger 分步调用与 PushAndTrigger 原子调用结果一致。
 */

#include "../sdk/c/mandom_blackbox.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void make_test_out_path(char *buf, size_t cap, const char *filename)
{
    const char *dir = getenv("MANDOM_TEST_OUT_DIR");
    if (!dir || !dir[0]) dir = "tests";
    snprintf(buf, cap, "%s/%s", dir, filename);
}

static int file_write_cb(const void *data, size_t len, void *user_ctx)
{
    FILE *fp = (FILE *)user_ctx;
    return (fwrite(data, 1, len, fp) == len) ? 0 : -1;
}

static void test_ring_wrap_and_export(void)
{
    static MandomFrame_t ring_buf[200];
    MandomBlackbox_t bb;
    assert(Mandom_Init(&bb, ring_buf, 200u, 40u, 1000u,
                       MANDOM_ROBOT_GIMBAL_1AXIS, "C-SDK环形触发自检") == 0);

    /* 写入 350 帧（超出 200 容量发生回绕），在第 300 帧原子触发，第 310 帧再并发触发次要故障 */
    for (uint32_t i = 0; i < 350u; ++i) {
        MandomFrame_t frm;
        memset(&frm, 0, sizeof(frm));
        frm.timestamp_us = i * 1000u;
        frm.target       = (i >= 300u) ? 45.0f : 5.0f;
        frm.measure      = (float)i * 0.1f;
        frm.rate         = (i == 300u) ? 180.0f : 10.0f;
        frm.cmd_out      = (i >= 300u) ? 16384.0f : 1200.0f;
        frm.ref_power_limit   = 80.0f;
        frm.ref_buffer_energy = 60.0f;
        frm.power_24v_mask    = 0x07u;
        frm.vision_valid      = 1u;

        uint16_t extra_fault = 0u;
        MandomTriggerReason_t reason = MANDOM_TRIG_NONE;
        if (i == 300u) {
            frm.fault_flags = MANDOM_FAULT_VISION_JUMP;
            extra_fault     = MANDOM_FAULT_OVERCURRENT | MANDOM_FAULT_BUFFER_LOW;
            reason          = MANDOM_TRIG_VISION_JUMP;
        } else if (i == 310u) {
            /* 连续触发：不得覆盖首次 trigger_reason 和 trigger_index，但本帧故障位仍须保留 */
            extra_fault = MANDOM_FAULT_24V_OFF;
            reason      = MANDOM_TRIG_POWER_CUTOFF;
        }

        int push_res = Mandom_PushAndTrigger(&bb, &frm, extra_fault, reason);
        if (i <= 340u) {
            assert(push_res == 0 || push_res == 1);
        } else {
            assert(push_res == -1);
        }
    }

    assert(Mandom_IsFrozen(&bb) == 1);
    assert(bb.count == 200u);

    char out_path[512];
    make_test_out_path(out_path, sizeof(out_path), "c_sdk_smoke.mandom");
    FILE *fp = fopen(out_path, "wb");
    assert(fp != NULL);
    int32_t written = Mandom_ExportStream(&bb, file_write_cb, fp);
    fclose(fp);
    assert(written == 64 + 200 * 96 + 4);

    fp = fopen(out_path, "rb");
    assert(fp != NULL);
    MandomFileHeader_t hdr;
    assert(fread(&hdr, 1, sizeof(hdr), fp) == sizeof(hdr));
    assert(hdr.frame_count == 200u);
    assert(hdr.trigger_reason == MANDOM_TRIG_VISION_JUMP);
    assert(hdr.trigger_index == 159u); /* 300 - (341 - 200) = 159 */

    MandomFrame_t first_frm;
    assert(fread(&first_frm, 1, sizeof(first_frm), fp) == sizeof(first_frm));
    assert(first_frm.timestamp_us == 141u * 1000u);

    fseek(fp, (long)(sizeof(hdr) + 159u * sizeof(MandomFrame_t)), SEEK_SET);
    MandomFrame_t trig_frm;
    assert(fread(&trig_frm, 1, sizeof(trig_frm), fp) == sizeof(trig_frm));
    assert(trig_frm.timestamp_us == 300u * 1000u);
    assert(trig_frm.fault_flags == (MANDOM_FAULT_VISION_JUMP | MANDOM_FAULT_OVERCURRENT | MANDOM_FAULT_BUFFER_LOW));
    fclose(fp);

    printf("[OK] Mandom C99 SDK 测试通过: 输出 %d 字节, trigger_index=%u, 首帧时间戳=%u us\n",
           (int)written, (unsigned)hdr.trigger_index, (unsigned)first_frm.timestamp_us);
}

static void test_first_frame_and_zero_post_and_multi_trigger(void)
{
    static MandomFrame_t buf[16];
    MandomBlackbox_t bb;

    /* A. 首帧触发（第 0 帧） */
    assert(Mandom_Init(&bb, buf, 16u, 3u, 1000u, MANDOM_ROBOT_GENERIC, "首帧触发") == 0);
    for (uint32_t i = 0; i < 6u; ++i) {
        MandomFrame_t f;
        memset(&f, 0, sizeof(f));
        f.timestamp_us = i * 1000u;
        int rc = Mandom_PushAndTrigger(&bb, &f,
                                       (i == 0u) ? MANDOM_FAULT_USER_MARK : 0u,
                                       (i == 0u) ? MANDOM_TRIG_MANUAL : MANDOM_TRIG_NONE);
        if (i == 3u) assert(rc == 1);
        else if (i > 3u) assert(rc == -1);
    }
    assert(bb.count == 4u && bb.trigger_abs_pos == 0u && bb.trigger_reason == MANDOM_TRIG_MANUAL);
    assert(buf[0].fault_flags == MANDOM_FAULT_USER_MARK);

    /* B. 零补录触发（下标 4 触发，绝不能偏移为 3，且下标 4 帧必须被完整保存） */
    assert(Mandom_Init(&bb, buf, 16u, 0u, 1000u, MANDOM_ROBOT_GENERIC, "零补录精确下标") == 0);
    for (uint32_t i = 0; i < 8u; ++i) {
        MandomFrame_t f;
        memset(&f, 0, sizeof(f));
        f.timestamp_us = i * 1000u;
        uint16_t flt = (i == 4u) ? (MANDOM_FAULT_OVERCURRENT | MANDOM_FAULT_OSC_DETECTED) : 0u;
        MandomTriggerReason_t r = (i == 4u) ? MANDOM_TRIG_OVERCURRENT : MANDOM_TRIG_NONE;
        int rc = Mandom_PushAndTrigger(&bb, &f, flt, r);
        if (i < 4u) assert(rc == 0);
        else if (i == 4u) assert(rc == 1);
        else assert(rc == -1);
    }
    assert(Mandom_IsFrozen(&bb) == 1);
    assert(bb.count == 5u);
    assert(bb.trigger_abs_pos == 4u);
    assert(bb.buffer[4].timestamp_us == 4000u);
    assert(bb.buffer[4].fault_flags == (MANDOM_FAULT_OVERCURRENT | MANDOM_FAULT_OSC_DETECTED));

    /* C. 分步调用 Push -> Trigger 验证同样精确指向下标 4 且不覆盖首次原因 */
    assert(Mandom_Init(&bb, buf, 16u, 2u, 1000u, MANDOM_ROBOT_GENERIC, "分步触发") == 0);
    for (uint32_t i = 0; i < 7u; ++i) {
        MandomFrame_t f;
        memset(&f, 0, sizeof(f));
        f.timestamp_us = i * 1000u;
        Mandom_PushFrame(&bb, &f);
        if (i == 4u) Mandom_Trigger(&bb, MANDOM_TRIG_GYRO_SPIKE);
        if (i == 5u) Mandom_Trigger(&bb, MANDOM_TRIG_MANUAL); /* 应被忽略 */
    }
    assert(bb.trigger_abs_pos == 4u && bb.trigger_reason == MANDOM_TRIG_GYRO_SPIKE);
    printf("[OK] V1.0 首帧触发 / 零补录精确下标(4) / 并发多故障 / 保留首次原因 测试全部通过\n");
}

int main(void)
{
    assert(sizeof(MandomFileHeader_t) == 64u);
    assert(sizeof(MandomFrame_t) == 96u);
    assert(sizeof(MandomCheckpoint_t) == 128u);

    test_ring_wrap_and_export();
    test_first_frame_and_zero_post_and_multi_trigger();
    return 0;
}
