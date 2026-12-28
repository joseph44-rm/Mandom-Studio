/**
 * @file mandom_export.c
 * @brief Mandom 可靠非阻塞分包导出状态机实现（纯 C99、零 malloc、DMA/USB 安全）
 */

#include "mandom_export.h"
#include <string.h>

typedef char mandom_pkt_hdr_check[(sizeof(MandomPacketHeader_t) == MANDOM_PKT_HEADER_SIZE) ? 1 : -1];

static uint16_t exp_crc16_update(uint16_t crc, const uint8_t *data, size_t len)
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

static void write_le16(uint8_t *dst, uint16_t v)
{
    dst[0] = (uint8_t)(v & 0xFFu);
    dst[1] = (uint8_t)((v >> 8) & 0xFFu);
}

static void write_le32(uint8_t *dst, uint32_t v)
{
    dst[0] = (uint8_t)(v & 0xFFu);
    dst[1] = (uint8_t)((v >> 8) & 0xFFu);
    dst[2] = (uint8_t)((v >> 16) & 0xFFu);
    dst[3] = (uint8_t)((v >> 24) & 0xFFu);
}

static uint16_t read_le16(const uint8_t *src)
{
    return (uint16_t)src[0] | ((uint16_t)src[1] << 8);
}

/* 按绝对流偏移读取一个字节（无须把几百 KB 整个拷贝到额外缓冲区！） */
static uint8_t stream_read_byte(const MandomExporter_t *exp, uint32_t pos)
{
    /* A. 主体 .mandom 流 */
    if (pos < exp->main_bytes) {
        /* 末尾 4 字节 CRC16 Footer */
        if (pos >= exp->main_bytes - 4u) {
            uint32_t fi = pos - (exp->main_bytes - 4u);
            if (fi == 0u) return (uint8_t)(exp->stream_crc & 0xFFu);
            if (fi == 1u) return (uint8_t)((exp->stream_crc >> 8) & 0xFFu);
            return 0u;
        }

        if (exp->src_type == MANDOM_SRC_V1 && exp->bb_v1) {
            if (pos < sizeof(MandomFileHeader_t)) {
                MandomFileHeader_t hdr;
                memset(&hdr, 0, sizeof(hdr));
                hdr.magic[0] = MANDOM_MAGIC_0;
                hdr.magic[1] = MANDOM_MAGIC_1;
                hdr.magic[2] = MANDOM_MAGIC_2;
                hdr.magic[3] = MANDOM_MAGIC_3;
                hdr.version        = MANDOM_PROTOCOL_VERSION;
                hdr.frame_size     = MANDOM_FRAME_SIZE;
                hdr.robot_type     = exp->bb_v1->robot_type;
                hdr.trigger_reason = exp->snap_trig_reason;
                hdr.sample_rate_hz = exp->bb_v1->sample_rate_hz;
                hdr.frame_count    = exp->snap_count;
                hdr.trigger_index  = exp->snap_trig_idx;
                memcpy(hdr.scene_name, exp->bb_v1->scene_name, sizeof(hdr.scene_name));
                return ((const uint8_t *)&hdr)[pos];
            }
            uint32_t body_off = pos - (uint32_t)sizeof(MandomFileHeader_t);
            uint32_t frame_i  = body_off / MANDOM_FRAME_SIZE;
            uint32_t byte_i   = body_off % MANDOM_FRAME_SIZE;
            uint32_t oldest   = (exp->snap_count < exp->snap_cap) ? 0u : exp->snap_write_idx;
            uint32_t ring_idx = (oldest + frame_i) % exp->snap_cap;
            return ((const uint8_t *)&exp->bb_v1->buffer[ring_idx])[byte_i];
        }

        if (exp->src_type == MANDOM_SRC_V2 && exp->sb_v2) {
            uint32_t desc_bytes = (uint32_t)exp->sb_v2->channel_count * sizeof(MandomChannelDesc_t);
            if (pos < sizeof(MandomV2Header_t)) {
                MandomV2Header_t hdr;
                memset(&hdr, 0, sizeof(hdr));
                hdr.magic[0] = MANDOM_MAGIC_0;
                hdr.magic[1] = MANDOM_MAGIC_1;
                hdr.magic[2] = MANDOM_MAGIC_2;
                hdr.magic[3] = MANDOM_MAGIC_3;
                hdr.version        = MANDOM_V2_VERSION;
                hdr.frame_size     = exp->sb_v2->sample_bytes;
                hdr.channel_count  = exp->sb_v2->channel_count;
                hdr.flags          = MANDOM_V2_FLAG_HAS_FAULT;
                hdr.sample_rate_hz = exp->sb_v2->sample_rate_hz;
                hdr.frame_count    = exp->snap_count;
                hdr.trigger_index  = exp->snap_trig_idx;
                hdr.trigger_reason = exp->snap_trig_reason;
                hdr.robot_type     = exp->sb_v2->robot_type;
                memcpy(hdr.scene_name, exp->sb_v2->scene_name, sizeof(hdr.scene_name));
                return ((const uint8_t *)&hdr)[pos];
            }
            if (pos < sizeof(MandomV2Header_t) + desc_bytes) {
                uint32_t doff = pos - (uint32_t)sizeof(MandomV2Header_t);
                return ((const uint8_t *)exp->sb_v2->channels)[doff];
            }
            uint32_t body_off = pos - (uint32_t)sizeof(MandomV2Header_t) - desc_bytes;
            uint32_t frame_i  = body_off / exp->sb_v2->sample_bytes;
            uint32_t byte_i   = body_off % exp->sb_v2->sample_bytes;
            uint32_t oldest   = (exp->snap_count < exp->snap_cap) ? 0u : exp->snap_write_idx;
            uint32_t ring_idx = (oldest + frame_i) % exp->snap_cap;
            return exp->sb_v2->raw_buffer[ring_idx * exp->sb_v2->sample_bytes + byte_i];
        }
        return 0u;
    }

    /* B. 可选 MCKP Checkpoint 尾部扩展块 */
    if (exp->ckpts && exp->ckpt_count > 0u) {
        uint32_t cp = pos - exp->main_bytes;
        uint32_t data_len = exp->ckpt_count * MANDOM_CHECKPOINT_SIZE;
        if (cp < 8u) {
            uint8_t blk_hdr[8];
            blk_hdr[0] = (uint8_t)MANDOM_CKPT_MAGIC_0;
            blk_hdr[1] = (uint8_t)MANDOM_CKPT_MAGIC_1;
            blk_hdr[2] = (uint8_t)MANDOM_CKPT_MAGIC_2;
            blk_hdr[3] = (uint8_t)MANDOM_CKPT_MAGIC_3;
            write_le32(&blk_hdr[4], exp->ckpt_count);
            return blk_hdr[cp];
        }
        if (cp < 8u + data_len) {
            uint32_t off = cp - 8u;
            return ((const uint8_t *)exp->ckpts)[off];
        }
        uint32_t fi = cp - (8u + data_len);
        uint16_t ck_crc = 0xFFFFu;
        uint8_t blk_hdr[8];
        blk_hdr[0] = (uint8_t)MANDOM_CKPT_MAGIC_0;
        blk_hdr[1] = (uint8_t)MANDOM_CKPT_MAGIC_1;
        blk_hdr[2] = (uint8_t)MANDOM_CKPT_MAGIC_2;
        blk_hdr[3] = (uint8_t)MANDOM_CKPT_MAGIC_3;
        write_le32(&blk_hdr[4], exp->ckpt_count);
        ck_crc = exp_crc16_update(ck_crc, blk_hdr, sizeof(blk_hdr));
        ck_crc = exp_crc16_update(ck_crc, (const uint8_t *)exp->ckpts, data_len);
        if (fi == 0u) return (uint8_t)(ck_crc & 0xFFu);
        if (fi == 1u) return (uint8_t)((ck_crc >> 8) & 0xFFu);
    }
    return 0u;
}

static uint16_t compute_main_stream_crc(const MandomExporter_t *exp)
{
    uint16_t crc = 0xFFFFu;
    uint32_t body_end = (exp->main_bytes >= 4u) ? (exp->main_bytes - 4u) : 0u;
    for (uint32_t i = 0; i < body_end; ++i) {
        uint8_t b = stream_read_byte(exp, i);
        crc = exp_crc16_update(crc, &b, 1u);
    }
    return crc;
}

/* 计算覆盖主体流 + 可选 MCKP 扩展块全部字节的 21-bit CRC32 折叠摘要（与 Python zlib.crc32 严格一致） */
static uint32_t compute_whole_stream_digest21(const MandomExporter_t *exp)
{
    uint32_t crc = 0xFFFFFFFFu;
    for (uint32_t i = 0; i < exp->total_stream_bytes; ++i) {
        uint8_t b = stream_read_byte(exp, i);
        crc ^= (uint32_t)b;
        for (int bit = 0; bit < 8; ++bit) {
            if (crc & 1u) {
                crc = (crc >> 1) ^ 0xEDB88320u;
            } else {
                crc >>= 1;
            }
        }
    }
    crc ^= 0xFFFFFFFFu;
    return ((crc >> 11) ^ crc) & 0x1FFFFFu;
}

static void prepare_packet(MandomExporter_t *exp)
{
    uint32_t start = (uint32_t)exp->cur_seq * (uint32_t)exp->cfg.max_payload;
    uint32_t remain = (start < exp->total_stream_bytes) ? (exp->total_stream_bytes - start) : 0u;
    uint16_t plen = (remain > exp->cfg.max_payload) ? exp->cfg.max_payload : (uint16_t)remain;

    uint8_t flags = MANDOM_PKT_FLAG_HAS_DIGEST |
                    (uint8_t)(((exp->stream_digest21 >> 16) & 0x1Fu) << 3);
    if (exp->cur_seq == 0u) flags |= MANDOM_PKT_FLAG_SOF;
    if (exp->cur_seq + 1u >= exp->total_packets) flags |= MANDOM_PKT_FLAG_EOF;

    MandomPacketHeader_t hdr;
    hdr.magic[0]      = MANDOM_PKT_MAGIC_0;
    hdr.magic[1]      = MANDOM_PKT_MAGIC_1;
    hdr.magic[2]      = MANDOM_PKT_MAGIC_2;
    hdr.magic[3]      = MANDOM_PKT_MAGIC_3;
    hdr.msg_type      = (uint8_t)MANDOM_MSG_DATA;
    hdr.flags         = flags;
    hdr.session_id    = exp->session_id;
    hdr.seq           = exp->cur_seq;
    hdr.total_packets = exp->total_packets;
    hdr.payload_len   = plen;
    hdr.reserved      = (uint16_t)(exp->stream_digest21 & 0xFFFFu);

    memcpy(exp->tx_buf, &hdr, sizeof(hdr));
    for (uint16_t i = 0; i < plen; ++i) {
        exp->tx_buf[MANDOM_PKT_HEADER_SIZE + i] = stream_read_byte(exp, start + i);
    }

    uint16_t crc = exp_crc16_update(0xFFFFu, exp->tx_buf, (size_t)MANDOM_PKT_HEADER_SIZE + plen);
    write_le16(&exp->tx_buf[MANDOM_PKT_HEADER_SIZE + plen], crc);

    exp->tx_pkt_len   = (size_t)MANDOM_PKT_OVERHEAD + plen;
    exp->pkt_prepared = 1;
}

MandomExportConfig_t MandomExport_DefaultConfig(void)
{
    MandomExportConfig_t cfg;
    cfg.max_payload     = MANDOM_PKT_MAX_PAYLOAD;
    cfg.max_retries     = 5u;
    cfg.tx_timeout_ms   = 200u;
    cfg.ack_timeout_ms  = 300u;
    cfg.busy_retry_ms   = 5u;
    cfg.busy_timeout_ms = 500u;
    return cfg;
}

int MandomExport_Init(MandomExporter_t *exp,
                      uint8_t *static_tx_buf,
                      size_t tx_buf_size,
                      MandomAsyncSendFn_t send_fn,
                      void *user_ctx,
                      const MandomExportConfig_t *cfg)
{
    if (!exp || !static_tx_buf || !send_fn || tx_buf_size <= MANDOM_PKT_OVERHEAD) {
        return -1;
    }
    memset(exp, 0, sizeof(*exp));
    exp->tx_buf      = static_tx_buf;
    exp->tx_buf_size = tx_buf_size;
    exp->send_fn     = send_fn;
    exp->user_ctx    = user_ctx;
    exp->cfg         = cfg ? *cfg : MandomExport_DefaultConfig();

    size_t max_allowed = tx_buf_size - MANDOM_PKT_OVERHEAD;
    if (max_allowed > MANDOM_PKT_MAX_PAYLOAD) max_allowed = MANDOM_PKT_MAX_PAYLOAD;
    if (exp->cfg.max_payload == 0u || exp->cfg.max_payload > max_allowed) {
        exp->cfg.max_payload = (uint16_t)((max_allowed > 65535u) ? 65535u : max_allowed);
    }
    exp->state = MANDOM_EXP_IDLE;
    return 0;
}

static int start_common(MandomExporter_t *exp, uint32_t now_ms)
{
    if (exp->total_stream_bytes == 0u) return -1;
    uint32_t pkts = (exp->total_stream_bytes + exp->cfg.max_payload - 1u) / exp->cfg.max_payload;
    if (pkts == 0u || pkts > 65000u) return -2;

    exp->session_id++;
    if (exp->session_id == 0u) exp->session_id = 1u;
    exp->cur_seq         = 0u;
    exp->total_packets   = (uint16_t)pkts;
    exp->retry_count     = 0u;
    exp->rewind_count    = 0u;
    exp->pkt_prepared    = 0;
    exp->last_err        = 0u;
    exp->busy_active     = 0u;
    exp->busy_start_ms   = 0u;
    exp->tx_hw_pending   = 0u;
    exp->state_ts_ms     = now_ms;
    exp->next_try_ms     = now_ms;
    exp->stream_digest21 = compute_whole_stream_digest21(exp);
    exp->state           = MANDOM_EXP_SENDING;
    return 0;
}

int MandomExport_StartV1(MandomExporter_t *exp,
                         const MandomBlackbox_t *bb,
                         const MandomCheckpoint_t *ckpts,
                         uint32_t ckpt_count,
                         uint32_t now_ms)
{
    if (!exp || !bb || bb->count == 0u) return -1;
    if (exp->state == MANDOM_EXP_TX_IN_FLIGHT || exp->tx_hw_pending) return -2; /* 严禁在 DMA 仍持有 tx_buf 时覆盖状态 */

    MANDOM_ENTER_CRITICAL();
    if (!Mandom_IsFrozen(bb)) {
        MANDOM_EXIT_CRITICAL();
        return -3;
    }
    exp->state = MANDOM_EXP_IDLE;
    exp->snap_generation = bb->generation;
    exp->src_type         = MANDOM_SRC_V1;
    exp->bb_v1            = bb;
    exp->sb_v2            = NULL;
    exp->ckpts            = ckpts;
    exp->ckpt_count       = ckpts ? ckpt_count : 0u;
    exp->snap_count       = bb->count;
    exp->snap_cap         = bb->capacity;
    exp->snap_write_idx   = bb->write_idx;
    exp->snap_trig_reason = bb->trigger_reason;
    uint32_t oldest_abs   = (bb->total_pushed >= bb->count) ? (bb->total_pushed - bb->count) : 0u;
    exp->snap_trig_idx    = (bb->trigger_reason != MANDOM_TRIG_NONE && bb->trigger_abs_pos >= oldest_abs)
                            ? (bb->trigger_abs_pos - oldest_abs) : 0u;
    if (exp->snap_trig_idx >= exp->snap_count) exp->snap_trig_idx = exp->snap_count - 1u;
    MANDOM_EXIT_CRITICAL();

    exp->main_bytes = MANDOM_HEADER_SIZE + exp->snap_count * MANDOM_FRAME_SIZE + 4u;
    exp->ckpt_bytes = (exp->ckpts && exp->ckpt_count > 0u)
                      ? (8u + exp->ckpt_count * MANDOM_CHECKPOINT_SIZE + 4u) : 0u;
    exp->total_stream_bytes = exp->main_bytes + exp->ckpt_bytes;
    exp->stream_crc = compute_main_stream_crc(exp);
    return start_common(exp, now_ms);
}

int MandomExport_StartV2(MandomExporter_t *exp,
                         const MandomSchemaBox_t *sb,
                         const MandomCheckpoint_t *ckpts,
                         uint32_t ckpt_count,
                         uint32_t now_ms)
{
    if (!exp || !sb || sb->count == 0u) return -1;
    if (exp->state == MANDOM_EXP_TX_IN_FLIGHT || exp->tx_hw_pending) return -2;

    MANDOM_ENTER_CRITICAL();
    if (!MandomSchema_IsFrozen(sb)) {
        MANDOM_EXIT_CRITICAL();
        return -3;
    }
    exp->state = MANDOM_EXP_IDLE;
    exp->snap_generation = sb->generation;
    exp->src_type         = MANDOM_SRC_V2;
    exp->bb_v1            = NULL;
    exp->sb_v2            = sb;
    exp->ckpts            = ckpts;
    exp->ckpt_count       = ckpts ? ckpt_count : 0u;
    exp->snap_count       = sb->count;
    exp->snap_cap         = sb->capacity;
    exp->snap_write_idx   = sb->write_idx;
    exp->snap_trig_reason = sb->trigger_reason;
    uint32_t oldest_abs   = (sb->total_pushed >= sb->count) ? (sb->total_pushed - sb->count) : 0u;
    exp->snap_trig_idx    = (sb->trigger_reason != MANDOM_TRIG_NONE && sb->trigger_abs_pos >= oldest_abs)
                            ? (sb->trigger_abs_pos - oldest_abs) : 0u;
    if (exp->snap_trig_idx >= exp->snap_count) exp->snap_trig_idx = exp->snap_count - 1u;
    MANDOM_EXIT_CRITICAL();

    uint32_t desc_bytes = (uint32_t)sb->channel_count * MANDOM_V2_DESC_SIZE;
    exp->main_bytes = MANDOM_HEADER_SIZE + desc_bytes + exp->snap_count * (uint32_t)sb->sample_bytes + 4u;
    exp->ckpt_bytes = (exp->ckpts && exp->ckpt_count > 0u)
                      ? (8u + exp->ckpt_count * MANDOM_CHECKPOINT_SIZE + 4u) : 0u;
    exp->total_stream_bytes = exp->main_bytes + exp->ckpt_bytes;
    exp->stream_crc = compute_main_stream_crc(exp);
    return start_common(exp, now_ms);
}

static void schedule_retry(MandomExporter_t *exp, uint32_t now_ms, uint8_t err_code)
{
    exp->last_err = err_code;
    if (exp->retry_count >= exp->cfg.max_retries) {
        exp->state    = MANDOM_EXP_FAILED;
        exp->last_err = 3u; /* 重试耗尽 */
        return;
    }
    exp->retry_count++;
    exp->next_try_ms = now_ms + exp->cfg.busy_retry_ms;
    exp->state       = MANDOM_EXP_SENDING;
}

MandomExportState_t MandomExport_Poll(MandomExporter_t *exp, uint32_t now_ms)
{
    if (!exp) return MANDOM_EXP_FAILED;

    switch (exp->state) {
    case MANDOM_EXP_SENDING:
        if ((int32_t)(now_ms - exp->next_try_ms) < 0) {
            return exp->state;
        }
        /* 若本包已在 tx_buf 中就绪（例如刚才 BUSY 或重试），直接复用绝不重复打包 */
        if (exp->tx_hw_pending) {
            /* 硬件 DMA 仍可能持有 tx_buf，未释放前严禁覆写 */
            return exp->state;
        }
        if (!exp->pkt_prepared) {
            prepare_packet(exp);
        }
        {
            /* 投递前发布占用状态，允许端口在 send_fn 返回之前报告完成。 */
            exp->state_ts_ms = now_ms;
            exp->tx_hw_pending = 1u;
            exp->state = MANDOM_EXP_TX_IN_FLIGHT;
            MandomTxStatus_t rc = exp->send_fn(exp->tx_buf, exp->tx_pkt_len, exp->user_ctx);
            if (rc == MANDOM_TX_OK) {
                exp->busy_active = 0u;
                break;  /* 回调可能已经切换到 WAIT_ACK，不能再覆盖它 */
            }
            if (exp->state != MANDOM_EXP_TX_IN_FLIGHT) break;
            exp->tx_hw_pending = 0u;  /* BUSY/ERROR 契约为端口未接管缓冲 */
            exp->state = MANDOM_EXP_SENDING;
            if (rc == MANDOM_TX_BUSY) {
                if (!exp->busy_active) {
                    exp->busy_active   = 1u;
                    exp->busy_start_ms = now_ms;
                } else if (exp->cfg.busy_timeout_ms > 0u &&
                           (uint32_t)(now_ms - exp->busy_start_ms) >= exp->cfg.busy_timeout_ms) {
                    /* 持续 BUSY 超时：安全退出为 FAILED 并保留全部冻结数据 */
                    exp->busy_active = 0u;
                    exp->state       = MANDOM_EXP_FAILED;
                    exp->last_err    = 5u;
                    return exp->state;
                }
                exp->next_try_ms = now_ms + exp->cfg.busy_retry_ms;
            } else {
                exp->busy_active = 0u;
                schedule_retry(exp, now_ms, 1u);
            }
        }
        break;

    case MANDOM_EXP_TX_IN_FLIGHT:
        /* 发送期间严格禁止修改 tx_buf；DMA 超时后进入 FAILED 保留冻结数据（不盲目覆写 DMA 缓冲） */
        if ((uint32_t)(now_ms - exp->state_ts_ms) >= exp->cfg.tx_timeout_ms) {
            exp->state    = MANDOM_EXP_FAILED;
            exp->last_err = 1u;
        }
        break;

    case MANDOM_EXP_WAIT_ACK:
        if ((uint32_t)(now_ms - exp->state_ts_ms) >= exp->cfg.ack_timeout_ms) {
            schedule_retry(exp, now_ms, 2u);
        }
        break;

    default:
        break;
    }
    return exp->state;
}

void MandomExport_OnTxComplete(MandomExporter_t *exp, uint32_t now_ms)
{
    if (!exp || !exp->tx_hw_pending) return;
    exp->tx_hw_pending = 0u;
    if (exp->state != MANDOM_EXP_TX_IN_FLIGHT) return;
    exp->state_ts_ms = now_ms;
    exp->state       = MANDOM_EXP_WAIT_ACK;
}

void MandomExport_OnTxError(MandomExporter_t *exp, uint32_t now_ms)
{
    if (!exp || !exp->tx_hw_pending) return;
    exp->tx_hw_pending = 0u;
    if (exp->state != MANDOM_EXP_TX_IN_FLIGHT) return;
    schedule_retry(exp, now_ms, 1u);
}

int MandomExport_OnRxPacket(MandomExporter_t *exp, const uint8_t *rx_buf, size_t len, uint32_t now_ms)
{
    if (!exp || !rx_buf || len < MANDOM_PKT_OVERHEAD) return -1;
    if (rx_buf[0] != MANDOM_PKT_MAGIC_0 || rx_buf[1] != MANDOM_PKT_MAGIC_1 ||
        rx_buf[2] != MANDOM_PKT_MAGIC_2 || rx_buf[3] != MANDOM_PKT_MAGIC_3) {
        return -1;
    }

    uint16_t plen = read_le16(&rx_buf[12]);
    if (len != (size_t)MANDOM_PKT_OVERHEAD + plen) return -1;

    uint16_t calc_crc = exp_crc16_update(0xFFFFu, rx_buf, (size_t)MANDOM_PKT_HEADER_SIZE + plen);
    uint16_t got_crc  = read_le16(&rx_buf[MANDOM_PKT_HEADER_SIZE + plen]);
    if (calc_crc != got_crc) return -2;

    uint8_t  msg_type = rx_buf[4];
    uint16_t sid      = read_le16(&rx_buf[6]);
    uint16_t seq      = read_le16(&rx_buf[8]);

    /* 过滤旧会话残留 ACK/NACK */
    if (sid != exp->session_id || plen != 0u || exp->state == MANDOM_EXP_DONE) return 0;

    if (msg_type == (uint8_t)MANDOM_MSG_ABORT) {
        exp->state    = MANDOM_EXP_FAILED;
        exp->last_err = 4u;
        return 0;
    }

    if (exp->state != MANDOM_EXP_WAIT_ACK) return 0;

    if (msg_type == (uint8_t)MANDOM_MSG_NACK) {
        if (seq == exp->cur_seq) {
            schedule_retry(exp, now_ms, 2u);
        } else if (seq < exp->cur_seq) {
            /* PC 端缺少前置分包（如 PC 中途重启重连请求 NACK(0)）：受最大重试次数约束退回缺失包序号重传 */
            exp->last_err = 2u;
            if (exp->rewind_count >= exp->cfg.max_retries) {
                exp->state    = MANDOM_EXP_FAILED;
                exp->last_err = 3u;
            } else {
                exp->rewind_count++;
                exp->retry_count  = 0u;
                exp->cur_seq      = seq;
                exp->pkt_prepared = 0;
                exp->next_try_ms  = now_ms + exp->cfg.busy_retry_ms;
                exp->state        = MANDOM_EXP_SENDING;
            }
        }
        return 0;
    }

    if (msg_type == (uint8_t)MANDOM_MSG_ACK) {
        /* 唯一允许进入 DONE 的条件：PC 端完成全部数据包、主体 CRC 与可选 MCKP CRC 校验后回传 ACK(0xFFFF) */
        if (seq == 0xFFFFu && exp->cur_seq + 1u >= exp->total_packets) {
            /* MXPT 1.2 保持 18 B 控制帧，要求回显总包数与本次完整数据摘要。 */
            const uint32_t echo = ((uint32_t)(rx_buf[5] >> 3) << 16) | read_le16(rx_buf + 14);
            if ((rx_buf[5] & 7u) != MANDOM_PKT_FLAG_HAS_DIGEST ||
                read_le16(rx_buf + 10) != exp->total_packets || echo != exp->stream_digest21)
                return 0;
            exp->state = MANDOM_EXP_DONE;
            return 1;
        }
        /* 普通单包 ACK：仅在非末包时推进序号；若为末包普通 ACK，绝不允许直接进入 DONE！ */
        if (seq == exp->cur_seq && exp->cur_seq + 1u < exp->total_packets) {
            exp->retry_count  = 0u;
            exp->pkt_prepared = 0;
            exp->cur_seq++;
            exp->next_try_ms = now_ms;
            exp->state       = MANDOM_EXP_SENDING;
            return 1;
        }
        return 0;
    }
    return 0;
}

void MandomExport_Abort(MandomExporter_t *exp)
{
    if (!exp) return;
    exp->state        = MANDOM_EXP_FAILED;
    exp->last_err     = 4u;
    exp->pkt_prepared = 0;
}

int MandomExport_ResetV1IfConfirmed(MandomExporter_t *exp, MandomBlackbox_t *bb)
{
    if (!exp || !bb || !MandomExport_CanReset(exp)) {
        return -1;
    }
    if (exp->src_type != MANDOM_SRC_V1 || exp->bb_v1 != bb ||
        Mandom_ResetFrozen(bb, exp->snap_generation) != 0) return -1;
    exp->state = MANDOM_EXP_IDLE;
    return 0;
}

int MandomExport_ResetV2IfConfirmed(MandomExporter_t *exp, MandomSchemaBox_t *sb)
{
    if (!exp || !sb || !MandomExport_CanReset(exp)) {
        return -1;
    }
    if (exp->src_type != MANDOM_SRC_V2 || exp->sb_v2 != sb ||
        MandomSchema_ResetFrozen(sb, exp->snap_generation) != 0) return -1;
    exp->state = MANDOM_EXP_IDLE;
    return 0;
}
