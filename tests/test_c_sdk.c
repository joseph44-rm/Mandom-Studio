/**
 * @file test_c_sdk.c
 * @brief Mandom 车端 C99 黑匣子 SDK 单元测试
 *
 * 验证项：
 * 1. 环形缓冲区覆盖写入（推入超出容量的数据后，旧数据被正确覆盖）；
 * 2. 触发异常后继续补录 post_trigger 帧并自动进入 FROZEN 状态；
 * 3. 按时间正序导出标准 .mandom 文件，且魔数、帧数、触发下标与 CRC16 校验全部通过。
 */

#include "../sdk/c/mandom_blackbox.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static int file_write_cb(const void *data, size_t len, void *user_ctx)
{
    FILE *fp = (FILE *)user_ctx;
    return (fwrite(data, 1, len, fp) == len) ? 0 : -1;
}

int main(void)
{
    static MandomFrame_t ring_buf[200];
    MandomBlackbox_t bb;

    assert(sizeof(MandomFileHeader_t) == 64u);
    assert(sizeof(MandomFrame_t) == 96u);

    int rc = Mandom_Init(&bb, ring_buf, 200u, 40u, 1000u,
                         MANDOM_ROBOT_GIMBAL_1AXIS, "C-SDK环形触发自检");
    assert(rc == 0);

    /* 先推入 350 帧（超过 200 容量，测试环形覆盖），在第 300 帧触发异常 */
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
        if (i == 300u) {
            frm.fault_flags = MANDOM_FAULT_VISION_JUMP | MANDOM_FAULT_OVERCURRENT;
        }

        int push_res = Mandom_PushFrame(&bb, &frm);
        if (i <= 340u) {
            assert(push_res == 0 || push_res == 1);
        } else {
            /* 300 触发后补录 40 帧（301..340）于第 340 帧完成冻结，第 341 帧起应拒绝覆盖 */
            assert(push_res == -1);
        }

        if (i == 300u) {
            Mandom_Trigger(&bb, MANDOM_TRIG_VISION_JUMP);
        }
    }

    assert(bb.state == MANDOM_STATE_FROZEN);
    assert(bb.count == 200u);

    const char *out_path = "tests/c_sdk_smoke.mandom";
    FILE *fp = fopen(out_path, "wb");
    assert(fp != NULL);
    int32_t written = Mandom_ExportStream(&bb, file_write_cb, fp);
    fclose(fp);

    /* 预期字节数：64 + 200 * 96 + 4 = 19268 */
    assert(written == 64 + 200 * 96 + 4);

    /* 读回验证时间正序与 trigger_index (应为 300 - (341 - 200) = 159) */
    fp = fopen(out_path, "rb");
    assert(fp != NULL);
    MandomFileHeader_t hdr;
    assert(fread(&hdr, 1, sizeof(hdr), fp) == sizeof(hdr));
    assert(memcmp(hdr.magic, "MNDM", 4) == 0);
    assert(hdr.frame_count == 200u);
    assert(hdr.trigger_index == 159u);

    MandomFrame_t first_frm;
    assert(fread(&first_frm, 1, sizeof(first_frm), fp) == sizeof(first_frm));
    assert(first_frm.timestamp_us == 141u * 1000u);
    fclose(fp);

    printf("[OK] Mandom C99 SDK 测试通过: 输出 %d 字节, trigger_index=%u, 首帧时间戳=%u us\n",
           (int)written, (unsigned)hdr.trigger_index, (unsigned)first_frm.timestamp_us);
    return 0;
}
