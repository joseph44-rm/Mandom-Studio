/**
 * @file test_reliable_export.c
 * @brief Mandom 可靠非阻塞分包导出状态机 C99 单元测试
 *
 * 覆盖真实 STM32 异步异常场景：
 * 1. USB/DMA 返回 BUSY 与第 2 包发送失败 -> 绝不清空冻结黑匣子，且 DMA 发送期间 tx_buf 严格不变；
 * 2. 等待 TX 完成超时与等待 ACK 超时 -> 自动重试并在耗尽后进入 FAILED，冻结数据完整保留；
 * 3. NACK 请求重传当前 seq；
 * 4. 中断传输后重新导出（session_id 递增，过滤旧会话残留 ACK）；
 * 5. 导出 V1（附带 MCKP 快照）与 V2 完整 "MXPT" 分包流供 Python 端互通验证。
 */

#include "../sdk/c/mandom_export.h"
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

typedef struct {
    int   busy_once;
    int   fail_on_call;
    int   send_calls;
    uint8_t last_buf_copy[256];
    size_t  last_len;
    FILE   *dump_fp;
} MockTx_t;

static MandomTxStatus_t mock_send(const uint8_t *buf, size_t len, void *ctx)
{
    MockTx_t *m = (MockTx_t *)ctx;
    m->send_calls++;
    if (m->busy_once > 0) {
        m->busy_once--;
        return MANDOM_TX_BUSY;
    }
    if (m->fail_on_call > 0 && m->send_calls == m->fail_on_call) {
        return MANDOM_TX_ERROR;
    }
    assert(len <= sizeof(m->last_buf_copy));
    memcpy(m->last_buf_copy, buf, len);
    m->last_len = len;
    if (m->dump_fp) {
        uint16_t l = (uint16_t)len;
        fwrite(&l, sizeof(l), 1, m->dump_fp);
        fwrite(buf, 1, len, m->dump_fp);
    }
    return MANDOM_TX_OK;
}

static void make_ctrl_pkt(uint8_t out[18], uint8_t msg_type, uint16_t sid, uint16_t seq)
{
    memset(out, 0, 18);
    out[0] = 'M'; out[1] = 'X'; out[2] = 'P'; out[3] = 'T';
    out[4] = msg_type;
    out[6] = (uint8_t)(sid & 0xFFu);
    out[7] = (uint8_t)((sid >> 8) & 0xFFu);
    out[8] = (uint8_t)(seq & 0xFFu);
    out[9] = (uint8_t)((seq >> 8) & 0xFFu);
    uint16_t crc = Mandom_CRC16(out, 16u);
    out[16] = (uint8_t)(crc & 0xFFu);
    out[17] = (uint8_t)((crc >> 8) & 0xFFu);
}

static void make_final(uint8_t ctrl[18], const MandomExporter_t *exp, uint32_t digest)
{
    make_ctrl_pkt(ctrl, MANDOM_MSG_ACK, exp->session_id, 0xFFFFu);
    ctrl[5] = (uint8_t)(MANDOM_PKT_FLAG_HAS_DIGEST | ((digest >> 16) << 3));
    ctrl[10] = (uint8_t)exp->total_packets;
    ctrl[11] = (uint8_t)(exp->total_packets >> 8);
    ctrl[14] = (uint8_t)digest;
    ctrl[15] = (uint8_t)(digest >> 8);
    uint16_t crc = Mandom_CRC16(ctrl, 16u);
    ctrl[16] = (uint8_t)crc;
    ctrl[17] = (uint8_t)(crc >> 8);
}

static MandomTxStatus_t immediate(const uint8_t *data, size_t len, void *ctx)
{
    (void)data; (void)len;
    MandomExport_OnTxComplete((MandomExporter_t *)ctx, 0u);
    return MANDOM_TX_OK;
}

static MandomTxStatus_t immediate_error(const uint8_t *data, size_t len, void *ctx)
{
    (void)data; (void)len;
    MandomExport_OnTxError((MandomExporter_t *)ctx, 0u);
    return MANDOM_TX_OK;
}

int main(void)
{
    /* 1. 准备已冻结的 V1 黑匣子 + 1 条 pre_step Checkpoint */
    static MandomFrame_t v1_buf[8];
    MandomBlackbox_t bb;
    assert(Mandom_Init(&bb, v1_buf, 8u, 0u, 1000u, MANDOM_ROBOT_GIMBAL_1AXIS, "可靠导出V1") == 0);
    for (uint32_t i = 0; i < 6u; ++i) {
        MandomFrame_t f;
        memset(&f, 0, sizeof(f));
        f.timestamp_us = i * 1000u;
        f.target  = 25.0f;
        f.measure = (float)i * 2.0f;
        f.cmd_out = 1000.0f + (float)i * 100.0f;
        Mandom_PushAndTrigger(&bb, &f,
                              (i == 5u) ? MANDOM_FAULT_OVERCURRENT : 0u,
                              (i == 5u) ? MANDOM_TRIG_OVERCURRENT : MANDOM_TRIG_NONE);
    }
    assert(Mandom_IsFrozen(&bb) == 1);

    MandomCheckpoint_t ck;
    memset(&ck, 0, sizeof(ck));
    ck.magic[0] = 'M'; ck.magic[1] = 'C'; ck.magic[2] = 'K'; ck.magic[3] = 'P';
    ck.timestamp_us = 0u;
    ck.integral = 12.5;

    static uint8_t tx_buf[MANDOM_PKT_OVERHEAD + 128u];
    MandomExporter_t exp;
    assert(MandomExport_Init(&exp, tx_buf, sizeof(tx_buf), immediate, &exp, NULL) == 0);
    assert(MandomExport_StartV1(&exp, &bb, NULL, 0, 0) == 0);
    assert(MandomExport_Poll(&exp, 0) == MANDOM_EXP_WAIT_ACK && !exp.tx_hw_pending);
    MandomExport_OnTxComplete(&exp, 100u);
    MandomExport_OnTxError(&exp, 101u);
    assert(exp.state == MANDOM_EXP_WAIT_ACK && exp.state_ts_ms == 0u);
    MandomExport_Abort(&exp);
    assert(MandomExport_Init(&exp, tx_buf, sizeof(tx_buf), immediate_error, &exp, NULL) == 0);
    assert(MandomExport_StartV1(&exp, &bb, NULL, 0, 0) == 0);
    assert(MandomExport_Poll(&exp, 0) == MANDOM_EXP_SENDING);
    assert(!exp.tx_hw_pending && exp.retry_count == 1 && !MandomExport_CanReset(&exp));
    MandomExport_Abort(&exp);
    MockTx_t mock;
    memset(&mock, 0, sizeof(mock));
    MandomExportConfig_t cfg = MandomExport_DefaultConfig();
    cfg.max_payload    = 128u;
    cfg.max_retries    = 2u;
    cfg.tx_timeout_ms  = 100u;
    cfg.ack_timeout_ms = 100u;
    cfg.busy_retry_ms  = 5u;

    assert(MandomExport_Init(&exp, tx_buf, sizeof(tx_buf), mock_send, &mock, &cfg) == 0);

    /* 1.5 测试持续 BUSY 超时退出并保留冻结数据 */
    MandomExportConfig_t busy_cfg = MandomExport_DefaultConfig();
    busy_cfg.busy_retry_ms   = 10u;
    busy_cfg.busy_timeout_ms = 50u;
    busy_cfg.max_retries     = 5u;
    mock.busy_once    = 100;
    mock.fail_on_call = 0;
    assert(MandomExport_Init(&exp, tx_buf, sizeof(tx_buf), mock_send, &mock, &busy_cfg) == 0);
    assert(MandomExport_StartV1(&exp, &bb, &ck, 1u, 0u) == 0);
    assert(MandomExport_Poll(&exp, 0u) == MANDOM_EXP_SENDING);
    assert(MandomExport_Poll(&exp, 30u) == MANDOM_EXP_SENDING);
    assert(MandomExport_Poll(&exp, 55u) == MANDOM_EXP_FAILED);
    assert(exp.last_err == 5u && Mandom_IsFrozen(&bb) == 1);

    /* 恢复测试配置 */
    mock.busy_once  = 0;
    mock.send_calls = 0;
    assert(MandomExport_Init(&exp, tx_buf, sizeof(tx_buf), mock_send, &mock, &cfg) == 0);

    /* 2. 测试 BUSY 重试、DMA tx_buf 不可变性、第 2 包失败后禁止 Reset */
    mock.busy_once    = 1;
    mock.fail_on_call = 3; /* 第 1 次 BUSY, 第 2 次发包0 OK, 第 3 次发包1 ERROR */
    assert(MandomExport_StartV1(&exp, &bb, &ck, 1u, 0u) == 0);
    assert(MandomExport_Poll(&exp, 0u) == MANDOM_EXP_SENDING); /* BUSY */
    assert(MandomExport_ResetV1IfConfirmed(&exp, &bb) == -1);
    assert(Mandom_IsFrozen(&bb) == 1); /* 冻结数据严禁被清空 */

    assert(MandomExport_Poll(&exp, 5u) == MANDOM_EXP_TX_IN_FLIGHT);
    /* DMA 发送中途再次 Poll 或尝试重新 Start，不得修改 tx_buf 或覆盖状态 */
    assert(MandomExport_Poll(&exp, 10u) == MANDOM_EXP_TX_IN_FLIGHT);
    assert(memcmp(tx_buf, mock.last_buf_copy, mock.last_len) == 0);
    assert(MandomExport_StartV1(&exp, &bb, &ck, 1u, 10u) == -2);

    /* 发送完成并收到包 0 的 ACK */
    MandomExport_OnTxComplete(&exp, 12u);
    assert(exp.state == MANDOM_EXP_WAIT_ACK);
    uint8_t ctrl[18];
    make_ctrl_pkt(ctrl, MANDOM_MSG_ACK, exp.session_id, 0u);
    assert(MandomExport_OnRxPacket(&exp, ctrl, sizeof(ctrl), 15u) == 1);
    assert(exp.cur_seq == 1u && exp.state == MANDOM_EXP_SENDING);

    /* 第 2 包发送返回 ERROR -> 进入重试，随后模拟超时耗尽进入 FAILED */
    assert(MandomExport_Poll(&exp, 15u) == MANDOM_EXP_SENDING);
    assert(MandomExport_ResetV1IfConfirmed(&exp, &bb) == -1);
    assert(Mandom_IsFrozen(&bb) == 1);

    /* 模拟恢复后正常发包 1，再测试 ACK 超时耗尽进入 FAILED */
    mock.fail_on_call = 0;
    assert(MandomExport_Poll(&exp, 20u) == MANDOM_EXP_TX_IN_FLIGHT);
    MandomExport_OnTxComplete(&exp, 25u);
    /* 125ms 超时 -> retry 2 */
    assert(MandomExport_Poll(&exp, 125u) == MANDOM_EXP_SENDING);
    assert(MandomExport_Poll(&exp, 130u) == MANDOM_EXP_TX_IN_FLIGHT);
    /* 230ms TX 超时 -> 进入 FAILED 且 tx_hw_pending=1（未收到硬件回调前严禁覆写重启） */
    assert(MandomExport_Poll(&exp, 230u) == MANDOM_EXP_FAILED);
    assert(exp.tx_hw_pending == 1u);
    assert(MandomExport_StartV1(&exp, &bb, &ck, 1u, 235u) == -2);
    assert(MandomExport_ResetV1IfConfirmed(&exp, &bb) == -1);
    assert(Mandom_IsFrozen(&bb) == 1 && bb.count == 6u);
    /* 硬件报错回调释放 DMA 缓冲后才允许重新发起导出 */
    MandomExport_OnTxError(&exp, 240u);
    assert(exp.tx_hw_pending == 0u);

    /* 3. 中断后重新导出（新 session_id，过滤旧会话残留 ACK），并保存真实包流供 Python 验证 */
    uint16_t old_sid = exp.session_id;
    memset(&mock, 0, sizeof(mock));
    char dump_v1_path[512];
    make_test_out_path(dump_v1_path, sizeof(dump_v1_path), "export_v1_packets.bin");
    FILE *dump_v1 = fopen(dump_v1_path, "wb");
    assert(dump_v1 != NULL);
    mock.dump_fp = dump_v1;
    uint32_t t = 1000u;
    assert(MandomExport_StartV1(&exp, &bb, &ck, 1u, t) == 0);
    assert(exp.session_id != old_sid);

    /* 注入旧会话残留 ACK，必须被忽略 */
    make_ctrl_pkt(ctrl, MANDOM_MSG_ACK, old_sid, 0u);
    assert(MandomExport_OnRxPacket(&exp, ctrl, sizeof(ctrl), t) == 0);
    assert(exp.cur_seq == 0u);

    /* 正常完成全部数据包，验证：NACK 重传 + 末包普通 ACK 绝不能直接进入 DONE！ */
    int nack_tested = 0;
    int last_normal_ack_tested = 0;
    while (exp.state != MANDOM_EXP_DONE) {
        MandomExportState_t st = MandomExport_Poll(&exp, t);
        if (st == MANDOM_EXP_TX_IN_FLIGHT) {
            MandomExport_OnTxComplete(&exp, t + 1u);
            if (!nack_tested && exp.cur_seq == 1u) {
                nack_tested = 1;
                make_ctrl_pkt(ctrl, MANDOM_MSG_NACK, exp.session_id, 1u);
                MandomExport_OnRxPacket(&exp, ctrl, sizeof(ctrl), t + 2u);
            } else if (exp.cur_seq + 1u >= exp.total_packets && !last_normal_ack_tested) {
                last_normal_ack_tested = 1;
                /* 发送末包普通 ACK(cur_seq)，必须拒绝进入 DONE！ */
                make_ctrl_pkt(ctrl, MANDOM_MSG_ACK, exp.session_id, exp.cur_seq);
                assert(MandomExport_OnRxPacket(&exp, ctrl, sizeof(ctrl), t + 2u) == 0);
                assert(exp.state == MANDOM_EXP_WAIT_ACK);
                assert(MandomExport_ResetV1IfConfirmed(&exp, &bb) == -1);
                /* 再发整包校验确认 ACK(0xFFFF) 才允许进入 DONE！ */
                make_ctrl_pkt(ctrl, MANDOM_MSG_ACK, exp.session_id, 0xFFFFu);
                assert(MandomExport_OnRxPacket(&exp, ctrl, sizeof(ctrl), t + 3u) == 0);
                make_final(ctrl, &exp, exp.stream_digest21 ^ 1u);
                assert(MandomExport_OnRxPacket(&exp, ctrl, sizeof(ctrl), t + 3u) == 0);
                assert(!MandomExport_CanReset(&exp));
                make_final(ctrl, &exp, exp.stream_digest21);
                assert(MandomExport_OnRxPacket(&exp, ctrl, sizeof(ctrl), t + 3u) == 1);
            } else {
                uint16_t ack_seq = (exp.cur_seq + 1u >= exp.total_packets) ? 0xFFFFu : exp.cur_seq;
                make_ctrl_pkt(ctrl, MANDOM_MSG_ACK, exp.session_id, ack_seq);
                MandomExport_OnRxPacket(&exp, ctrl, sizeof(ctrl), t + 2u);
            }
        }
        t += 5u;
        assert(t < 5000u);
    }
    assert(last_normal_ack_tested == 1);
    fclose(dump_v1);
    assert(MandomExport_CanReset(&exp) == 1);
    MandomBlackbox_t other = bb;
    assert(MandomExport_ResetV1IfConfirmed(&exp, &other) == -1 && other.count == 6u);
    MandomExporter_t stale = exp;
    assert(MandomExport_ResetV1IfConfirmed(&exp, &bb) == 0);
    assert(MandomExport_StartV1(&exp, &bb, NULL, 0, 0) < 0);
    MandomFrame_t fresh = {0};
    Mandom_PushAndTrigger(&bb, &fresh, MANDOM_FAULT_USER_MARK, MANDOM_TRIG_MANUAL);
    assert(!MandomExport_CanReset(&stale));
    assert(MandomExport_ResetV1IfConfirmed(&stale, &bb) < 0 && bb.count == 1);
    Mandom_Reset(&bb);
    assert(Mandom_IsFrozen(&bb) == 0 && bb.count == 0u);

    /* 4. 顺带验证 V2 可靠导出与 Reset 保护 */
    const MandomChannelDesc_t chs[2] = {
        MandomSchema_MakeChannel("tgt", "deg", MANDOM_ROLE_TARGET, 0),
        MandomSchema_MakeChannel("pos", "deg", MANDOM_ROLE_MEASURE, 1),
    };
    static uint8_t v2_mem[8u * MANDOM_V2_SAMPLE_BYTES(2u)];
    MandomSchemaBox_t sb;
    assert(MandomSchema_Init(&sb, chs, 2u, v2_mem, sizeof(v2_mem), 8u, 0u, 500u, MANDOM_ROBOT_GENERIC, "V2可靠导出") == 0);
    float vals[2] = {10.0f, 9.5f};
    assert(MandomSchema_PushAndTrigger(&sb, 0u, vals, MANDOM_FAULT_USER_MARK, MANDOM_TRIG_MANUAL) == 1);
    assert(MandomExport_StartV2(&exp, &sb, NULL, 0u, 0u) == 0);
    assert(MandomExport_ResetV2IfConfirmed(&exp, &sb) == -1);
    assert(MandomSchema_IsFrozen(&sb) == 1);

    char dump_v2_path[512];
    make_test_out_path(dump_v2_path, sizeof(dump_v2_path), "export_v2_packets.bin");
    FILE *dump_v2 = fopen(dump_v2_path, "wb");
    assert(dump_v2 != NULL);
    mock.dump_fp = dump_v2;
    t = 10u;
    while (exp.state != MANDOM_EXP_DONE) {
        if (MandomExport_Poll(&exp, t) == MANDOM_EXP_TX_IN_FLIGHT) {
            MandomExport_OnTxComplete(&exp, t + 1u);
            uint16_t ack_seq = (exp.cur_seq + 1u >= exp.total_packets) ? 0xFFFFu : exp.cur_seq;
            if (ack_seq == 0xFFFFu) make_final(ctrl, &exp, exp.stream_digest21);
            else make_ctrl_pkt(ctrl, MANDOM_MSG_ACK, exp.session_id, ack_seq);
            MandomExport_OnRxPacket(&exp, ctrl, sizeof(ctrl), t + 2u);
        }
        t += 5u;
    }
    fclose(dump_v2);
    MandomSchemaBox_t another = sb;
    assert(MandomExport_ResetV1IfConfirmed(&exp, &other) < 0 && other.count == 6u);
    assert(MandomExport_ResetV2IfConfirmed(&exp, &another) < 0 && another.count == sb.count);
    assert(MandomExport_ResetV2IfConfirmed(&exp, &sb) == 0);
    assert(MandomExport_ResetV2IfConfirmed(&exp, &sb) < 0);

    printf("[OK] Mandom 可靠非阻塞分包导出 C99 单元测试全部通过（BUSY/ERROR/超时/NACK/重导/Reset保护）\n");
    return 0;
}
