/**
 * @file mandom_export.h
 * @brief Mandom 可靠非阻塞分包导出状态机（适配 STM32 USB CDC 与 UART DMA 异步传输）
 *
 * 设计铁律：
 * 1. 严禁在 1kHz 高频实时控制任务/中断内调用导出轮询；仅在低优先级后台任务调用 MandomExport_Poll()；
 * 2. 导出采用分包协议（"MXPT" + 序号 + 总包数 + 每包 CRC16 + PC 端 ACK/NACK 确认）；
 * 3. DMA / USB 传输期间（TX_IN_FLIGHT），静态 tx_buf 内容绝对不会被修改或释放，直到回调通知完成；
 * 4. 任何发送失败、BUSY、超时、NACK 或中断重传期间，黑匣子【绝不会】被 Reset 清空；
 *    仅当状态进入 MANDOM_EXP_DONE（PC 端完整接收并 ACK）后，MandomExport_CanReset() 才返回 1！
 */

#ifndef MANDOM_EXPORT_H
#define MANDOM_EXPORT_H

#include "mandom_blackbox.h"
#include "mandom_schema.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MANDOM_PKT_MAGIC_0      'M'
#define MANDOM_PKT_MAGIC_1      'X'
#define MANDOM_PKT_MAGIC_2      'P'
#define MANDOM_PKT_MAGIC_3      'T'
#define MANDOM_PKT_HEADER_SIZE  16u
#define MANDOM_PKT_FOOTER_SIZE  2u
#define MANDOM_PKT_OVERHEAD     (MANDOM_PKT_HEADER_SIZE + MANDOM_PKT_FOOTER_SIZE)
#define MANDOM_PKT_MAX_PAYLOAD  128u

/** 分包头部标志位（兼容 V1.0：bit0=SOF, bit1=EOF；V1.1 新增 bit2 携带 21-bit 整包摘要） */
#define MANDOM_PKT_FLAG_SOF        0x01u
#define MANDOM_PKT_FLAG_EOF        0x02u
#define MANDOM_PKT_FLAG_HAS_DIGEST 0x04u

/** 协议消息类型 */
typedef enum {
    MANDOM_MSG_DATA  = 1, /**< MCU -> PC：黑匣子数据包 */
    MANDOM_MSG_ABORT = 2, /**< 双向：中断当前会话 */
    MANDOM_MSG_ACK   = 3, /**< PC -> MCU：单包接收成功确认（seq=0xFFFF 表示整包 CRC 确认） */
    MANDOM_MSG_NACK  = 4  /**< PC -> MCU：单包校验失败/缺失，请求重传该 seq */
} MandomMsgType_t;

/** 传输层单次发送返回值 */
typedef enum {
    MANDOM_TX_OK    = 0,  /**< 已成功启动异步发送（tx_buf 需保持有效直至 OnTxComplete） */
    MANDOM_TX_BUSY  = 1,  /**< 硬件忙碌（如 USBD_BUSY / DMA 忙），稍后自动重试 */
    MANDOM_TX_ERROR = -1  /**< 发送失败，触发重试或进入失败态并保留冻结数据 */
} MandomTxStatus_t;

/** 导出状态机状态 */
typedef enum {
    MANDOM_EXP_IDLE         = 0, /**< 空闲 */
    MANDOM_EXP_SENDING      = 1, /**< 待向驱动提交当前数据包 */
    MANDOM_EXP_TX_IN_FLIGHT = 2, /**< DMA/USB 正在发送 tx_buf（禁止修改 tx_buf） */
    MANDOM_EXP_WAIT_ACK     = 3, /**< 硬件发送完成，等待 PC 端 ACK/NACK */
    MANDOM_EXP_DONE         = 4, /**< 全部数据已发送且 PC 端 ACK 确认完整，可安全 Reset */
    MANDOM_EXP_FAILED       = 5  /**< 超时/重试耗尽/中止（必须保留冻结黑匣子数据，支持重新导出） */
} MandomExportState_t;

#pragma pack(push, 1)

/** 16 字节分包协议头 */
typedef struct MANDOM_PACKED {
    char     magic[4];      /**< "MXPT" */
    uint8_t  msg_type;      /**< MandomMsgType_t */
    uint8_t  flags;         /**< bit0=SOF, bit1=EOF, bit2=HAS_DIGEST, bit3..7=整包摘要高5位 */
    uint16_t session_id;    /**< 会话 ID（每次重新导出递增，过滤旧会话残留 ACK） */
    uint16_t seq;           /**< 当前包序号 (0 .. total_packets-1) */
    uint16_t total_packets; /**< 总包数 */
    uint16_t payload_len;   /**< 本包有效载荷长度 */
    uint16_t reserved;      /**< V1.1: 整包 FNV-1a 21-bit 摘要低16位（旧版 V1.0 固定为 0） */
} MandomPacketHeader_t;

#pragma pack(pop)

/** 异步发送回调：返回 MANDOM_TX_OK / MANDOM_TX_BUSY / MANDOM_TX_ERROR */
typedef MandomTxStatus_t (*MandomAsyncSendFn_t)(const uint8_t *buf, size_t len, void *user_ctx);

/** 导出配置 */
typedef struct {
    uint16_t max_payload;      /**< 单包最大载荷（建议 64~128B，须 <= tx_buf_size - 18） */
    uint8_t  max_retries;      /**< 单包最大重试次数（如 5） */
    uint32_t tx_timeout_ms;    /**< 等待 DMA/USB TX 完成超时（如 200ms） */
    uint32_t ack_timeout_ms;   /**< 等待 PC ACK 超时（如 300ms） */
    uint32_t busy_retry_ms;    /**< BUSY/发送错误退避间隔（如 5ms） */
    uint32_t busy_timeout_ms;  /**< 持续 BUSY 总超时（如 500ms），防止死等 */
} MandomExportConfig_t;

/** 导出会话源类型 */
typedef enum {
    MANDOM_SRC_NONE = 0,
    MANDOM_SRC_V1   = 1,
    MANDOM_SRC_V2   = 2
} MandomExportSrc_t;

/** 非阻塞导出器句柄（无堆内存分配） */
typedef struct {
    MandomExportSrc_t      src_type;
    const MandomBlackbox_t *bb_v1;
    const MandomSchemaBox_t *sb_v2;
    const MandomCheckpoint_t *ckpts;
    uint32_t               ckpt_count;

    uint8_t               *tx_buf;        /**< 调用方提供的静态 DMA/USB 安全缓冲区 */
    size_t                 tx_buf_size;
    size_t                 tx_pkt_len;    /**< 当前 tx_buf 中已打包的总字节数 */
    int                    pkt_prepared;  /**< 当前 seq 是否已在 tx_buf 中准备就绪 */

    MandomAsyncSendFn_t    send_fn;
    void                  *user_ctx;
    MandomExportConfig_t   cfg;

    volatile MandomExportState_t state;
    uint16_t               session_id;
    uint16_t               cur_seq;
    uint16_t               total_packets;
    uint32_t               total_stream_bytes;
    uint8_t                retry_count;
    uint32_t               state_ts_ms;
    uint32_t               next_try_ms;
    uint32_t               busy_start_ms;  /**< 持续 BUSY 起始时间，0 表示当前未处于 BUSY */
    uint8_t                busy_active;
    volatile uint8_t       tx_hw_pending;  /**< 1=硬件仍可能占有 tx_buf，未收到完成/错误回调前严禁覆写 */

    /* 预计算的整包快照元数据（确保导出期间即使外部并发也使用一致快照） */
    uint32_t               snap_generation;
    uint32_t               snap_count;
    uint32_t               snap_cap;
    uint32_t               snap_write_idx;
    uint32_t               snap_trig_idx;
    uint8_t                snap_trig_reason;
    uint16_t               stream_crc;       /**< 整个 .mandom 主体流的 CRC16 */
    uint32_t               stream_digest21;  /**< 覆盖主体 + MCKP 全字节流的 21-bit CRC32 折叠 摘要 */
    uint32_t               main_bytes;       /**< Header + [Desc] + Frames + 4B Footer */
    uint32_t               ckpt_bytes;       /**< 可选 MCKP 块总字节数 */
    uint8_t                rewind_count;     /**< 因 PC 端缺少前置包退回重传的次数（受 max_retries 限制） */
    uint8_t                last_err;         /**< 错误码：0=无,1=TX超时/错误,2=ACK超时,3=重试耗尽,4=ABORT,5=持续BUSY超时 */
} MandomExporter_t;

/** 获取推荐默认配置 */
MandomExportConfig_t MandomExport_DefaultConfig(void);

/** 初始化导出器（不分配堆内存，不清空黑匣子） */
int MandomExport_Init(MandomExporter_t *exp,
                      uint8_t *static_tx_buf,
                      size_t tx_buf_size,
                      MandomAsyncSendFn_t send_fn,
                      void *user_ctx,
                      const MandomExportConfig_t *cfg);

/**
 * @brief 启动 V1.0 黑匣子可靠导出（可重复调用实现“中断传输后重新导出”）
 * @note 要求黑匣子已冻结（Mandom_IsFrozen == 1）；本函数绝不清空黑匣子。
 */
int MandomExport_StartV1(MandomExporter_t *exp,
                         const MandomBlackbox_t *bb,
                         const MandomCheckpoint_t *ckpts,
                         uint32_t ckpt_count,
                         uint32_t now_ms);

/**
 * @brief 启动 V2.0 自描述黑匣子可靠导出（可重复调用实现重新导出）
 */
int MandomExport_StartV2(MandomExporter_t *exp,
                         const MandomSchemaBox_t *sb,
                         const MandomCheckpoint_t *ckpts,
                         uint32_t ckpt_count,
                         uint32_t now_ms);

/**
 * @brief 在低优先级后台任务中周期性调用（非阻塞，每次最多推进一包）
 */
MandomExportState_t MandomExport_Poll(MandomExporter_t *exp, uint32_t now_ms);

/**
 * @brief 由 HAL_UART_TxCpltCallback / CDC_TransmitCplt_FS 调用，释放 tx_buf 并进入等待 ACK 状态
 */
void MandomExport_OnTxComplete(MandomExporter_t *exp, uint32_t now_ms);

/**
 * @brief 由 HAL_UART_ErrorCallback 等发送错误回调调用，安全重试或进入失败态
 */
void MandomExport_OnTxError(MandomExporter_t *exp, uint32_t now_ms);

/**
 * @brief 将 PC 端回传的控制帧（ACK/NACK/ABORT）喂入导出器
 */
int MandomExport_OnRxPacket(MandomExporter_t *exp, const uint8_t *rx_buf, size_t len, uint32_t now_ms);

/**
 * @brief 主动中止导出（保留黑匣子冻结数据，随后可重新 Start 导出）
 */
void MandomExport_Abort(MandomExporter_t *exp);

/**
 * @brief 唯一允许 Reset 黑匣子的判断条件：全部包已发出且 PC 端 ACK 确认完整接收
 */
static inline int MandomExport_CanReset(const MandomExporter_t *exp)
{
    if (!exp || exp->state != MANDOM_EXP_DONE || exp->tx_hw_pending) return 0;
    if (exp->src_type == MANDOM_SRC_V1)
        return Mandom_IsFrozen(exp->bb_v1) && exp->bb_v1->generation == exp->snap_generation;
    return exp->src_type == MANDOM_SRC_V2 && MandomSchema_IsFrozen(exp->sb_v2) &&
           exp->sb_v2->generation == exp->snap_generation;
}

/**
 * @brief 安全 Reset V1 黑匣子：仅在完整导出并确认成功后才清空，否则返回 -1 并保留全部故障数据
 */
int MandomExport_ResetV1IfConfirmed(MandomExporter_t *exp, MandomBlackbox_t *bb);

/**
 * @brief 安全 Reset V2 黑匣子：仅在完整导出并确认成功后才清空，否则返回 -1 并保留全部故障数据
 */
int MandomExport_ResetV2IfConfirmed(MandomExporter_t *exp, MandomSchemaBox_t *sb);

#ifdef __cplusplus
}
#endif

#endif /* MANDOM_EXPORT_H */
