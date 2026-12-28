/**
 * @file test_schema_sdk.c
 * @brief Mandom V2.0 自描述自定义通道 C99 SDK 全面单元测试
 *
 * 覆盖：环形回绕、原子 PushAndTrigger、首帧触发、零补录触发、并发故障位与保留首次触发原因。
 */

#include "../sdk/c/mandom_schema.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>

static int write_cb(const void *data, size_t len, void *ctx)
{
    FILE *fp = (FILE *)ctx;
    return (fwrite(data, 1, len, fp) == len) ? 0 : -1;
}

int main(void)
{
    const MandomChannelDesc_t chs[5] = {
        MandomSchema_MakeChannel("throw_tgt",  "deg", MANDOM_ROLE_TARGET,  0),
        MandomSchema_MakeChannel("throw_pos",  "deg", MANDOM_ROLE_MEASURE, 1),
        MandomSchema_MakeChannel("throw_vel",  "d/s", MANDOM_ROLE_RATE,    2),
        MandomSchema_MakeChannel("valve_cmd",  "N·m", MANDOM_ROLE_OUTPUT,  3),
        MandomSchema_MakeChannel("air_press",  "MPa", MANDOM_ROLE_BUFFER,  4),
    };

    /* 1. 环形回绕 + 原子 PushAndTrigger + 连续触发保留首次原因 */
    static uint8_t ring_bytes[250u * MANDOM_V2_SAMPLE_BYTES(5u)];
    MandomSchemaBox_t sb;
    assert(MandomSchema_Init(&sb, chs, 5u, ring_bytes, sizeof(ring_bytes),
                             250u, 50u, 500u, MANDOM_ROBOT_GIMBAL_1AXIS,
                             "Robocon抛射机构V2自检") == 0);
    assert(sb.sample_bytes == 26u);

    for (uint32_t i = 0; i < 280u; ++i) {
        float t = (float)i * 0.002f;
        float vals[5];
        vals[0] = (i >= 180u) ? 72.0f : 10.0f;
        vals[1] = 10.0f + 50.0f * (i >= 180u ? 1.0f : 0.0f) * sinf(t * 9.0f);
        vals[2] = 120.0f * cosf(t * 9.0f);
        vals[3] = (i >= 180u) ? 18.5f : 2.1f;
        vals[4] = (i >= 200u) ? 0.42f : 0.72f;
        uint16_t fault = 0u;
        MandomTriggerReason_t reason = MANDOM_TRIG_NONE;
        if (i == 200u) {
            fault  = MANDOM_FAULT_BUFFER_LOW | MANDOM_FAULT_OVERCURRENT;
            reason = MANDOM_TRIG_POWER_BUFFER;
        } else if (i == 215u) {
            fault  = MANDOM_FAULT_24V_OFF;
            reason = MANDOM_TRIG_POWER_CUTOFF;
        }
        int rc = MandomSchema_PushAndTrigger(&sb, i * 2000u, vals, fault, reason);
        if (i == 250u) assert(rc == 1);
        else if (i > 250u) assert(rc == -1);
    }

    assert(MandomSchema_IsFrozen(&sb) == 1);
    assert(sb.trigger_abs_pos == 200u);
    assert(sb.trigger_reason == MANDOM_TRIG_POWER_BUFFER);

    char out_path[512];
    const char *out_dir = getenv("MANDOM_TEST_OUT_DIR");
    if (!out_dir || !out_dir[0]) out_dir = "tests";
    snprintf(out_path, sizeof(out_path), "%s/robocon_schema_smoke.mandom", out_dir);
    FILE *fp = fopen(out_path, "wb");
    assert(fp != NULL);
    int32_t written = MandomSchema_ExportStream(&sb, write_cb, fp);
    fclose(fp);
    assert(written == 64 + 5 * 32 + 250 * 26 + 4);

    /* 2. 首帧触发与零补录精确下标测试（下标 4 触发，绝不能丢帧或偏移为 3） */
    static uint8_t small_bytes[16u * MANDOM_V2_SAMPLE_BYTES(5u)];
    float dummy[5] = {1.0f, 2.0f, 3.0f, 4.0f, 5.0f};
    assert(MandomSchema_Init(&sb, chs, 5u, small_bytes, sizeof(small_bytes),
                             16u, 0u, 500u, MANDOM_ROBOT_GENERIC, "V2零补录") == 0);
    for (uint32_t i = 0; i < 6u; ++i) {
        int rc = MandomSchema_PushAndTrigger(&sb, i * 2000u, dummy,
                                             (i == 4u) ? (MANDOM_FAULT_VISION_JUMP | MANDOM_FAULT_OVERCURRENT) : 0u,
                                             (i == 4u) ? MANDOM_TRIG_VISION_JUMP : MANDOM_TRIG_NONE);
        if (i < 4u) assert(rc == 0);
        else if (i == 4u) assert(rc == 1);
        else assert(rc == -1);
    }
    assert(sb.count == 5u && sb.trigger_abs_pos == 4u && sb.trigger_reason == MANDOM_TRIG_VISION_JUMP);

    assert(MandomSchema_Init(&sb, chs, 5u, small_bytes, sizeof(small_bytes),
                             16u, 2u, 500u, MANDOM_ROBOT_GENERIC, "V2首帧") == 0);
    assert(MandomSchema_PushAndTrigger(&sb, 0u, dummy, MANDOM_FAULT_USER_MARK, MANDOM_TRIG_MANUAL) == 0);
    assert(sb.trigger_abs_pos == 0u && sb.trigger_reason == MANDOM_TRIG_MANUAL);

    printf("[OK] Mandom V2.0 自定义通道 C99 SDK 全部测试通过: 单帧 %uB, 总导出 %d 字节\n",
           (unsigned)sb.sample_bytes, (int)written);
    return 0;
}
