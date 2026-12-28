/**
 * @file mandom_schema.h
 * @brief Mandom V2.0 自描述自定义通道黑匣子头文件（纯 C99、零 malloc、适配任意非 RM 场景）
 *
 * 适用场景：
 *   - Robocon 抛射/取环/攀爬机构（自定义角度、气压、拉力通道）
 *   - 多轴机械臂关节（自由命名各轴位置/力矩）
 *   - 无人机/无人船/物联网传感器节点
 *
 * 相比 V1.0 固定 96B 帧：
 *   - 单帧长度 = 4(timestamp_us) + 4 * channel_count + 2(fault_flags)；
 *   - 例如 5 通道仅 26 字节/帧（比 V1.0 省 73% RAM，STM32F407 也能轻松录制 5 秒以上）；
 *   - 导出文件内置每个通道的 UTF-8 名称、物理单位与角色标签，拖进 Mandom-Studio 零配置自动识别。
 */

#ifndef MANDOM_SCHEMA_H
#define MANDOM_SCHEMA_H

#include "mandom_blackbox.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MANDOM_V2_VERSION        0x0200u
#define MANDOM_V2_MAX_CHANNELS   32u
#define MANDOM_V2_DESC_SIZE      32u
#define MANDOM_V2_FLAG_HAS_FAULT 0x01u

/** 自定义通道在工作台中的语义角色（便于自动关联 3D 视图、误差计算与平行宇宙推演） */
typedef enum {
    MANDOM_ROLE_GENERIC = 0, /**< 普通观测通道 */
    MANDOM_ROLE_TARGET  = 1, /**< 控制目标值 */
    MANDOM_ROLE_MEASURE = 2, /**< 主反馈测量值 */
    MANDOM_ROLE_RATE    = 3, /**< 速率/角速度反馈 */
    MANDOM_ROLE_OUTPUT  = 4, /**< 控制器输出指令 */
    MANDOM_ROLE_POWER   = 5, /**< 功率通道 */
    MANDOM_ROLE_BUFFER  = 6  /**< 能量/缓冲/气压通道 */
} MandomChannelRole_t;

#pragma pack(push, 1)

/** V2.0 文件头（固定 64 字节） */
typedef struct MANDOM_PACKED {
    char     magic[4];         /**< "MNDM" */
    uint16_t version;          /**< 0x0200 */
    uint16_t frame_size;       /**< 单帧字节数 = 4 + channel_count*4 + 2 */
    uint8_t  channel_count;    /**< 自定义通道数 (1..32) */
    uint8_t  flags;            /**< bit0=是否包含 uint16 fault_flags */
    uint16_t sample_rate_hz;   /**< 采样频率 Hz */
    uint32_t frame_count;      /**< 导出帧数 */
    uint32_t trigger_index;    /**< 触发点帧下标 */
    uint8_t  trigger_reason;   /**< MandomTriggerReason_t */
    uint8_t  robot_type;       /**< 兼容动力学模板枚举（0=通用） */
    uint16_t reserved;         /**< 保留对齐 */
    char     scene_name[40];   /**< UTF-8 场景名 */
} MandomV2Header_t;

/** 通道描述符（每个通道固定 32 字节） */
typedef struct MANDOM_PACKED {
    char    name[16];          /**< UTF-8 通道名，如 "throw_angle" */
    char    unit[8];           /**< UTF-8 物理单位，如 "deg" / "MPa" */
    uint8_t role;              /**< MandomChannelRole_t */
    uint8_t color_idx;         /**< 建议配色索引 (0..7) */
    uint8_t reserved[6];       /**< 预留 */
} MandomChannelDesc_t;

#pragma pack(pop)

/** 自描述黑匣子实例（全静态内存由调用方传入） */
typedef struct {
    MandomChannelDesc_t   channels[MANDOM_V2_MAX_CHANNELS]; /**< 通道元数据表 */
    uint8_t               channel_count;                    /**< 实际通道数 */
    uint16_t              sample_bytes;                     /**< 单条紧凑帧字节数 */
    uint8_t              *raw_buffer;                       /**< 用户提供的字节环形缓冲 */
    uint32_t              capacity;                         /**< 容量（帧数） */
    uint32_t              write_idx;                        /**< 写入索引 */
    uint32_t              count;                            /**< 有效帧数 */
    uint32_t              post_frames_cfg;                  /**< 触发后补录帧数 */
    uint32_t              post_remaining;                   /**< 剩余补录帧数 */
    uint32_t              trigger_abs_pos;                  /**< 触发绝对序号 */
    uint32_t              generation;   /**< 本地采集代次，不写入文件 */
    uint32_t              total_pushed;                     /**< 累计写入帧数 */
    uint16_t              sample_rate_hz;                   /**< 采样频率 */
    uint8_t               robot_type;                       /**< 动力学模板类型 */
    uint8_t               trigger_reason;                   /**< 触发原因 */
    MandomRecorderState_t state;                            /**< 状态机 */
    char                  scene_name[40];                   /**< 场景名 */
} MandomSchemaBox_t;

/**
 * @brief 计算 V2.0 单帧紧凑字节数
 */
#define MANDOM_V2_SAMPLE_BYTES(ch_count) ((uint16_t)(4u + (uint16_t)(ch_count) * 4u + 2u))

/**
 * @brief 便捷构造一个通道描述符的辅助函数
 */
MandomChannelDesc_t MandomSchema_MakeChannel(const char *name,
                                             const char *unit,
                                             MandomChannelRole_t role,
                                             uint8_t color_idx);

/**
 * @brief 初始化 V2.0 自描述自定义通道黑匣子
 * @param backing_bytes 用户静态分配的字节数组，大小必须 >= capacity_frames * MANDOM_V2_SAMPLE_BYTES(channel_count)
 */
int MandomSchema_Init(MandomSchemaBox_t *sb,
                      const MandomChannelDesc_t *channels,
                      uint8_t channel_count,
                      uint8_t *backing_bytes,
                      size_t backing_size,
                      uint32_t capacity_frames,
                      uint32_t post_trigger_frames,
                      uint16_t sample_rate_hz,
                      MandomRobotType_t robot_type,
                      const char *scene_name);

/**
 * @brief 推入一条自定义通道采样（values 数组长度须等于 channel_count）
 * @note 若与 MandomSchema_Trigger() 分开调用，必须先 Push 再 Trigger；推荐改用 MandomSchema_PushAndTrigger()。
 */
int MandomSchema_PushSample(MandomSchemaBox_t *sb,
                            uint32_t timestamp_us,
                            const float *values,
                            uint16_t fault_flags);

/**
 * @brief 原子操作：先保存带全部故障位的当前 V2 采样，再按首次原因触发冻结/补录
 * @return 0=继续录制/补录，1=本次调用完成冻结，-1=已冻结或参数无效
 */
int MandomSchema_PushAndTrigger(MandomSchemaBox_t *sb,
                                uint32_t timestamp_us,
                                const float *values,
                                uint16_t fault_flags,
                                MandomTriggerReason_t reason);

/**
 * @brief 触发异常冻结（指向最近一次已写入帧，保留首次触发原因）
 */
void MandomSchema_Trigger(MandomSchemaBox_t *sb, MandomTriggerReason_t reason);
int MandomSchema_ResetFrozen(MandomSchemaBox_t *sb, uint32_t generation);
void MandomSchema_Reset(MandomSchemaBox_t *sb);

static inline int MandomSchema_IsFrozen(const MandomSchemaBox_t *sb)
{
    return (sb && sb->state == MANDOM_STATE_FROZEN) ? 1 : 0;
}

/**
 * @brief 流式导出 V2.0 自描述 .mandom 二进制文件（严禁在 1kHz 控制中断内直接调用）
 */
int32_t MandomSchema_ExportStream(const MandomSchemaBox_t *sb, MandomWriteFn_t write_fn, void *user_ctx);

#ifdef __cplusplus
}
#endif

#endif /* MANDOM_SCHEMA_H */
