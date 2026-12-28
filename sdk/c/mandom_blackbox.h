/**
 * @file mandom_blackbox.h
 * @brief Mandom 车端嵌入式 C99 极简黑匣子头文件（无动态内存分配，可直接用于 STM32 / FreeRTOS）
 *
 * 设计目标：
 * 1. 零 malloc，由用户传入静态环形缓冲数组（可放置于 STM32H7 AXI SRAM 或 F4 CCM/SRAM）；
 * 2. 单帧固定 96 字节紧凑小端序结构体，1kHz 下仅占 96KB/s，拷贝耗时极低；
 * 3. 支持“异常自动触发冻结”：触发后继续录满设定后置帧数（如前4秒+后1秒），随后自动锁定只读，
 *    通过 USB CDC / 串口 / SD 卡导出为标准 .mandom 文件。
 */

#ifndef MANDOM_BLACKBOX_H
#define MANDOM_BLACKBOX_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief 编译期总开关（默认为 1）
 * 正式比赛若 F407 等主控 RAM 极度紧张，只需定义 -DMANDOM_ENABLE=0（或在包含前定义 #define MANDOM_ENABLE 0），
 * 即可在不删除业务代码的前提下实现零 RAM / 零 CPU 开销。
 */
#ifndef MANDOM_ENABLE
#define MANDOM_ENABLE 1
#endif

/**
 * @brief 可覆写的临界区保护宏（用于中断与低优先级后台任务并发访问时的状态保护）
 * 示例（FreeRTOS）：
 *   #define MANDOM_ENTER_CRITICAL() taskENTER_CRITICAL()
 *   #define MANDOM_EXIT_CRITICAL()  taskEXIT_CRITICAL()
 * 示例（裸机 STM32）：
 *   #define MANDOM_ENTER_CRITICAL() uint32_t _mandom_primask = __get_PRIMASK(); __disable_irq()
 *   #define MANDOM_EXIT_CRITICAL()  __set_PRIMASK(_mandom_primask)
 */
#ifndef MANDOM_ENTER_CRITICAL
#define MANDOM_ENTER_CRITICAL() do { } while (0)
#endif
#ifndef MANDOM_EXIT_CRITICAL
#define MANDOM_EXIT_CRITICAL()  do { } while (0)
#endif

#define MANDOM_MAGIC_0 'M'
#define MANDOM_MAGIC_1 'N'
#define MANDOM_MAGIC_2 'D'
#define MANDOM_MAGIC_3 'M'
#define MANDOM_CKPT_MAGIC_0 'M'
#define MANDOM_CKPT_MAGIC_1 'C'
#define MANDOM_CKPT_MAGIC_2 'K'
#define MANDOM_CKPT_MAGIC_3 'P'
#define MANDOM_PROTOCOL_VERSION 0x0100u
#define MANDOM_FRAME_SIZE       96u
#define MANDOM_HEADER_SIZE      64u
#define MANDOM_CHECKPOINT_SIZE  128u

/** 机器人/子系统动力学模板类型 */
typedef enum {
    MANDOM_ROBOT_GENERIC       = 0, /**< 通用自定义场景 */
    MANDOM_ROBOT_GIMBAL_1AXIS  = 1, /**< 云台单轴旋转系统（Yaw/Pitch） */
    MANDOM_ROBOT_CHASSIS_POWER = 2, /**< 全向/麦轮底盘与 60J 缓冲能量系统 */
    MANDOM_ROBOT_JOINT_MIT     = 3  /**< 达妙 DM 系列关节 MIT 力位混合系统 */
} MandomRobotType_t;

/** 黑匣子触发冻结原因 */
typedef enum {
    MANDOM_TRIG_NONE           = 0,
    MANDOM_TRIG_MANUAL         = 1, /**< 操作手拨杆手动抓拍 */
    MANDOM_TRIG_OVERCURRENT    = 2, /**< 电机堵转/过流异常 */
    MANDOM_TRIG_GYRO_SPIKE     = 3, /**< 陀螺仪角速度异常阶跃/撞击 */
    MANDOM_TRIG_POWER_BUFFER   = 4, /**< 裁判系统 60J 缓冲能量跌破危险阈值 */
    MANDOM_TRIG_POWER_CUTOFF   = 5, /**< 裁判系统 24V 供电被强行切断 */
    MANDOM_TRIG_VISION_JUMP    = 6  /**< 视觉目标异常大阶跃或长时丢帧 */
} MandomTriggerReason_t;

/** 单帧异常标志位（可按位或组合，用于在工作台时间轴自动标红） */
enum {
    MANDOM_FAULT_NONE          = 0u,
    MANDOM_FAULT_OVERCURRENT   = (1u << 0), /**< 电机电流触及满幅限幅 */
    MANDOM_FAULT_I_SATURATED   = (1u << 1), /**< PID 积分项饱和 */
    MANDOM_FAULT_VISION_DROP   = (1u << 2), /**< 视觉丢帧超过阈值 */
    MANDOM_FAULT_VISION_JUMP   = (1u << 3), /**< 视觉目标瞬间大幅跳变 */
    MANDOM_FAULT_BUFFER_LOW    = (1u << 4), /**< 底盘缓冲能量低于安全线 */
    MANDOM_FAULT_24V_OFF       = (1u << 5), /**< 裁判系统 24V 输出被关闭 */
    MANDOM_FAULT_OSC_DETECTED  = (1u << 6), /**< 检测到剧烈震荡发散 */
    MANDOM_FAULT_USER_MARK     = (1u << 7)  /**< 用户手动打点标记 */
};

/** 触发器工作状态 */
typedef enum {
    MANDOM_STATE_RECORDING     = 0, /**< 正常环形覆盖录制中 */
    MANDOM_STATE_POST_CAPTURE  = 1, /**< 已触发异常，正在补录后置窗口（如事后 1 秒） */
    MANDOM_STATE_FROZEN        = 2  /**< 已完全冻结锁定，等待导出并解锁 */
} MandomRecorderState_t;

#if defined(__GNUC__) || defined(__clang__)
#define MANDOM_PACKED __attribute__((packed))
#else
#define MANDOM_PACKED
#endif

#pragma pack(push, 1)

/** V1.0 单帧 aux[5] 标准控制流水线槽位约定（保持 96B 结构 100% 向后兼容） */
enum {
    MANDOM_AUX_ALGO_DIAG    = 0, /**< 算法自定义诊断值（如 filtered_target / power_scale / kd_eff） */
    MANDOM_AUX_CTRL_RAW     = 1, /**< 控制器原始未限幅输出 ctrl_raw_out */
    MANDOM_AUX_CTRL_CLAMPED = 2, /**< 经 max_out 限幅后的输出 ctrl_clamped_out */
    MANDOM_AUX_CTRL_SAFE    = 3, /**< 经安全保护处理后的输出 ctrl_safe_out（断电/急停/堵转清零后） */
    MANDOM_AUX_ACTUATOR_CMD = 4  /**< 实际提交给执行器/电调的最终指令 actuator_cmd */
};

/** 64 字节文件头 */
typedef struct MANDOM_PACKED {
    char     magic[4];         /**< "MNDM" */
    uint16_t version;          /**< 0x0100 */
    uint16_t frame_size;       /**< 96 */
    uint8_t  robot_type;       /**< MandomRobotType_t */
    uint8_t  trigger_reason;   /**< MandomTriggerReason_t */
    uint16_t sample_rate_hz;   /**< 采样频率，例如 1000 */
    uint32_t frame_count;      /**< 导出的帧总数 */
    uint32_t trigger_index;    /**< 触发点所在帧下标 */
    uint32_t reserved_crc;     /**< 头预留/校验扩展 */
    char     scene_name[40];   /**< UTF-8 场景名，不足补 0 */
} MandomFileHeader_t;

/** 96 字节单帧时空记录
 *
 * 【输入/输出/执行器分层记录规范】
 * 1. 输入字段（target/measure/rate/ref_power_limit/ref_power_actual/ref_buffer_energy/motor_rpm/vision_*）
 *    必须记录调用 Mandom_AlgoStep() 【之前】真正传入控制器的同一时刻快照；
 * 2. cmd_out 记录控制器算法计算并经功率闭环后的输出（out->cmd_out，用于一致性自检对标）；
 * 3. aux[1..4] 分别记录原始输出、限幅输出、安全保护后输出、实际提交给执行器的指令；
 * 4. motor_current / motor_raw_angle / motor_temp / power_24v_mask 记录执行器实际反馈及使能状态。
 */
typedef struct MANDOM_PACKED {
    uint32_t timestamp_us;      /**< 微秒时间戳 */
    float    target;            /**< 目标给定值 */
    float    measure;           /**< 实际测量反馈 */
    float    rate;              /**< 速率/角速度反馈 */
    float    cmd_out;           /**< 控制器总输出 */
    float    p_term;            /**< P 分量 */
    float    i_term;            /**< I 分量或前馈 */
    float    d_term;            /**< D 分量 */
    int16_t  motor_raw_angle;   /**< 电机机械角度 0~8191 */
    int16_t  motor_rpm;         /**< 电机转速 RPM */
    int16_t  motor_current;     /**< 电机实际转矩电流 */
    uint8_t  motor_temp;        /**< 电机温度（℃） */
    uint8_t  power_24v_mask;    /**< 24V 输出状态掩码：bit0云台 bit1底盘 bit2发射 */
    float    ref_power_limit;   /**< 裁判系统底盘功率上限 (W) */
    float    ref_power_actual;  /**< 裁判系统实时底盘功率 (W) */
    float    ref_buffer_energy; /**< 裁判系统缓冲能量 (0~60J) */
    uint16_t ref_heat;          /**< 枪口实时热量 */
    uint16_t ref_heat_limit;    /**< 枪口热量上限 */
    float    vision_target;     /**< 视觉下发原始目标 */
    uint16_t vision_age_ms;     /**< 视觉数据年龄 (ms) */
    uint8_t  vision_valid;      /**< 视觉有效标志 0/1 */
    uint8_t  ctrl_mode;         /**< 控制模式枚举 */
    int16_t  rc_ch[4];          /**< 遥控器 4 通道 (-660~660) */
    uint16_t vt13_key_mask;     /**< 图传链路 0x0304 按键位掩码 */
    uint16_t fault_flags;       /**< 故障标志位 */
    float    aux[5];            /**< 5 个自定义扩展浮点通道 */
} MandomFrame_t;

/**
 * @brief 128 字节控制器内部状态快照（Checkpoint）
 *
 * 【明确语义定义：pre_step（控制算法执行前状态）】
 *   本快照必须保存第 k 帧调用 Mandom_AlgoStep(in[k], &state, &param, &out[k]) 【之前】的 state。
 *   这样 PC 端在恢复 timestamp_us 对应的快照后，直接执行第 k 帧即可得到与真机完全一致的 out[k]，
 *   绝不会漏步或重复推进。
 *
 * 建议低频周期性保存（如每 50~100ms 存一条，50 条仅占 6.25 KB RAM）或在环形窗口首帧保存。
 * 字段与 mandom_algo_api.h 中的 MandomAlgoState_t 严格 1:1 对应。
 */
typedef struct MANDOM_PACKED {
    char     magic[4];         /**< 固定 "MCKP" */
    uint32_t timestamp_us;     /**< 快照对应的微秒时间戳 */
    uint32_t tick;             /**< 控制器累计执行步数 */
    uint32_t state_mode;       /**< 状态机当前阶段/模式枚举 */
    double   integral;         /**< PID 积分器累积值 */
    double   prev_err;         /**< 上一拍误差 */
    double   prev_target;      /**< 上一拍目标（斜坡/前馈历史） */
    double   filtered_target;  /**< 斜坡/滤波平滑后的内部目标 */
    double   prev_d;           /**< 滤波后的微分项历史 */
    double   last_out;         /**< 上一拍总输出 */
    double   user_mem[8];      /**< 扩展槽：卡尔曼状态、电机多圈累计角、滤波器历史等 */
} MandomCheckpoint_t;

#pragma pack(pop)

/** 黑匣子实例句柄 */
typedef struct {
    MandomFrame_t        *buffer;          /**< 用户提供的静态帧数组 */
    uint32_t              capacity;        /**< 环形缓冲区总容量（帧数） */
    uint32_t              write_idx;       /**< 下一次写入索引 */
    uint32_t              count;           /**< 当前已写入的有效帧数（<= capacity） */
    uint32_t              post_frames_cfg; /**< 触发后继续补录的帧数 */
    uint32_t              post_remaining;  /**< 触发后剩余待补录帧数 */
    uint32_t              trigger_abs_pos; /**< 触发瞬间累计写入序号 */
    uint32_t              generation;   /**< 本地采集代次，不写入文件 */
    uint32_t              total_pushed;    /**< 自解锁以来累计推入帧数 */
    uint16_t              sample_rate_hz;  /**< 采样率 Hz */
    uint8_t               robot_type;      /**< 车型模板 */
    uint8_t               trigger_reason;  /**< 触发原因 */
    MandomRecorderState_t state;           /**< 当前状态机 */
    char                  scene_name[40];  /**< 场景名 */
} MandomBlackbox_t;

/** 导出流式回调函数：用于通过串口 DMA / USB CDC / 文件系统写出数据 */
typedef int (*MandomWriteFn_t)(const void *data, size_t len, void *user_ctx);

/**
 * @brief 初始化黑匣子实例（不分配堆内存）
 */
int Mandom_Init(MandomBlackbox_t *bb,
                MandomFrame_t *backing_buffer,
                uint32_t capacity_frames,
                uint32_t post_trigger_frames,
                uint16_t sample_rate_hz,
                MandomRobotType_t robot_type,
                const char *scene_name);

/**
 * @brief 向环形缓冲区推入一帧控制数据（建议在 1kHz 控制环末尾调用）
 * @note 若与 Mandom_Trigger() 分开调用，必须先调用 Mandom_PushFrame() 再调用 Mandom_Trigger()，
 *       或直接优先使用原子接口 Mandom_PushAndTrigger() 以避免触发下标偏移与零补录丢帧。
 * @return 0=正常录制，1=触发后冻结完成，-1=已锁定（需导出并 Reset 后继续录）
 */
int Mandom_PushFrame(MandomBlackbox_t *bb, const MandomFrame_t *frame);

/**
 * @brief 原子操作：先写入带全部故障标志的当前帧，再触发冻结（强烈推荐）
 *
 * 规则：
 * 1. 先将 frame（叠加 extra_fault_flags 全部故障位）写入当前槽位；
 * 2. 若 reason != MANDOM_TRIG_NONE 且当前处于 RECORDING，则锁定本次为首次触发原因并精确指向刚写入的本帧；
 * 3. 若已处于 POST_CAPTURE，保留首次触发原因与触发下标不被覆盖，同时继续记录本帧故障位并推进补录倒计时；
 * 4. 若 post_trigger_frames == 0，本帧被完整写入后再进入 FROZEN 并返回 1（绝不丢失故障帧）。
 *
 * @return 0=继续录制/补录，1=本次调用完成冻结，-1=黑匣子已冻结或参数无效
 */
int Mandom_PushAndTrigger(MandomBlackbox_t *bb,
                          const MandomFrame_t *frame,
                          uint16_t extra_fault_flags,
                          MandomTriggerReason_t reason);

/**
 * @brief 触发异常冻结（标记对象为【最近一次已写入帧】，仅保留首次触发原因）
 * @warning 请务必在 Mandom_PushFrame() 之后调用本函数；推荐改用 Mandom_PushAndTrigger()。
 */
void Mandom_Trigger(MandomBlackbox_t *bb, MandomTriggerReason_t reason);

/**
 * @brief 解锁并清空黑匣子，重新开始环形录制
 */
int Mandom_ResetFrozen(MandomBlackbox_t *bb, uint32_t generation);
void Mandom_Reset(MandomBlackbox_t *bb);

/**
 * @brief 查询黑匣子是否已完成冻结等待导出（供低优先级后台任务安全轮询）
 */
static inline int Mandom_IsFrozen(const MandomBlackbox_t *bb)
{
    return (bb && bb->state == MANDOM_STATE_FROZEN) ? 1 : 0;
}

/**
 * @brief 计算标准 CRC16-CCITT（多项式 0x1021，初值 0xFFFF）
 */
uint16_t Mandom_CRC16(const uint8_t *data, size_t len);

/**
 * @brief 将当前黑匣子窗口按时间正序导出为完整 .mandom 二进制流（含 64B 头 + N*96B 帧 + 4B 尾校验）
 * @warning 严禁在 1kHz 高频控制任务/中断内直接调用本函数（CRC 计算与串口/USB 发送会阻塞实时控制）；
 *          请仅在机器人停稳、低优先级后台任务或调试导出命令中调用。
 * @return 成功返回写入总字节数；失败返回 -1
 */
int32_t Mandom_ExportStream(const MandomBlackbox_t *bb, MandomWriteFn_t write_fn, void *user_ctx);

/**
 * @brief 可选：在 .mandom 主体（Header + Frames + Footer）之后附加 Checkpoint 状态快照扩展块
 * @note 建议仅在导出端低优先级任务中调用；PC 端 Mandom-Studio 会自动识别并恢复对应状态。
 * @return 成功返回附加的字节数；失败返回 -1
 */
int32_t Mandom_ExportCheckpoints(const MandomCheckpoint_t *ckpts,
                                 uint32_t count,
                                 MandomWriteFn_t write_fn,
                                 void *user_ctx);

#ifdef __cplusplus
}
#endif

#endif /* MANDOM_BLACKBOX_H */
