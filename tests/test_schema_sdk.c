/**
 * @file test_schema_sdk.c
 * @brief Mandom V2.0 自描述自定义通道 C99 SDK 单元测试（以 Robocon 5 通道抛射机构为例）
 */

#include "../sdk/c/mandom_schema.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>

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

    /* 仅 26 字节/帧 * 250 帧 = 6.5KB 静态 RAM（相比 V1.0 省 73%） */
    static uint8_t ring_bytes[250u * MANDOM_V2_SAMPLE_BYTES(5u)];
    MandomSchemaBox_t sb;

    int rc = MandomSchema_Init(&sb, chs, 5u, ring_bytes, sizeof(ring_bytes),
                               250u, 50u, 500u, MANDOM_ROBOT_GIMBAL_1AXIS,
                               "Robocon抛射机构V2自检");
    assert(rc == 0);
    assert(sb.sample_bytes == 26u);

    for (uint32_t i = 0; i < 280u; ++i) {
        float t = (float)i * 0.002f;
        float vals[5];
        vals[0] = (i >= 180u) ? 72.0f : 10.0f;
        vals[1] = 10.0f + 50.0f * (i >= 180u ? 1.0f : 0.0f) * sinf(t * 9.0f);
        vals[2] = 120.0f * cosf(t * 9.0f);
        vals[3] = (i >= 180u) ? 18.5f : 2.1f;
        vals[4] = (i >= 200u) ? 0.42f : 0.72f;
        uint16_t fault = (i == 200u) ? MANDOM_FAULT_BUFFER_LOW : 0u;
        MandomSchema_PushSample(&sb, i * 2000u, vals, fault);
        if (i == 200u) {
            MandomSchema_Trigger(&sb, MANDOM_TRIG_POWER_BUFFER);
        }
    }

    assert(MandomSchema_IsFrozen(&sb) == 1);
    FILE *fp = fopen("tests/robocon_schema_smoke.mandom", "wb");
    assert(fp != NULL);
    int32_t written = MandomSchema_ExportStream(&sb, write_cb, fp);
    fclose(fp);

    /* 预期字节数：64(头) + 5*32(通道表) + 250*26(帧) + 4(尾) = 6728 */
    assert(written == 64 + 5 * 32 + 250 * 26 + 4);
    printf("[OK] Mandom V2.0 自定义通道 C99 SDK 测试通过: 单帧 %uB, 总导出 %d 字节\n",
           (unsigned)sb.sample_bytes, (int)written);
    return 0;
}
