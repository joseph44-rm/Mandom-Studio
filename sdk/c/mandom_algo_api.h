/**
 * @file mandom_algo_api.h
 * @brief Mandom 车端与 PC 端 100% 同源控制算法接口规范
 *
 * 约定：
 * 1. 控制算法逻辑仅通过此纯 C 接口与外部交互，不直接调用 STM32 HAL/RTOS API；
 * 2. 同一份 .c 源文件既可编译进 STM32 固件，也可由 Mandom Studio 热编译为动态库，
 *    在时间轴任意点进行“开环影子重演”或“局部闭环平行宇宙推演”。
 */

#ifndef MANDOM_ALGO_API_H
#define MANDOM_ALGO_API_H

#include <stdint.h>

#ifdef _WIN32
#define MANDOM_EXPORT __declspec(dllexport)
#else
#define MANDOM_EXPORT __attribute__((visibility("default")))
#endif

#ifdef __cplusplus
extern "C" {
#endif

/** 单步输入（由真实传感器或平行宇宙动力学模型提供） */
typedef struct {
    double dt;               /**< 步长（秒），1kHz 为 0.001 */
    double target;           /**< 控制目标值 */
    double measure;          /**< 当前实际测量值 */
    double rate;             /**< 当前速率/角速度 */
    double prev_measure;     /**< 上一帧测量值 */
    double power_limit;      /**< 裁判系统功率上限 (W) */
    double power_actual;     /**< 当前实测功率 (W) */
    double buffer_energy;    /**< 裁判系统当前缓冲能量 (J) */
    double motor_rpm;        /**< 电机当前转速 */
    double vision_valid;     /**< 视觉目标有效标志 (1.0/0.0) */
    double vision_age_ms;    /**< 视觉延迟 (ms) */
    double ctrl_mode;        /**< 控制模式 */
} MandomAlgoInput_t;

/** 控制器内部持久化状态（在时间分叉点会从历史状态重建） */
typedef struct {
    double integral;         /**< PID 积分器累积值 */
    double prev_err;         /**< 上一拍误差 */
    double prev_target;      /**< 上一拍目标（用于检测目标突变与斜坡规划） */
    double filtered_target;  /**< 经过斜坡/滤波平滑后的内部目标 */
    double prev_d;           /**< 滤波后的微分项 */
    double last_out;         /**< 上一拍输出 */
    uint32_t tick;           /**< 步数计数 */
    double user_mem[8];      /**< 供用户算法自由使用的额外状态槽 */
} MandomAlgoState_t;

/** 可热调参数表（PC 工作台滑块实时绑定到对应槽位） */
typedef struct {
    double kp;               /**< 比例增益 */
    double ki;               /**< 积分增益 */
    double kd;               /**< 微分增益 */
    double kf;               /**< 前馈增益 */
    double max_out;          /**< 总输出限幅 */
    double max_i;            /**< 积分限幅 */
    double aux[8];           /**< 扩展参数槽（如目标斜坡限速、功率安全余量、抗饱和阈值等） */
} MandomAlgoParam_t;

/** 单步输出 */
typedef struct {
    double cmd_out;          /**< 主控输出（如电流值或期望力矩） */
    double p_term;           /**< P 项贡献 */
    double i_term;           /**< I 项贡献 */
    double d_term;           /**< D 项贡献 */
    double aux_out[4];       /**< 额外诊断输出 */
} MandomAlgoOutput_t;

/** 所有插件必须导出的标准步进函数签名 */
MANDOM_EXPORT void Mandom_AlgoStep(const MandomAlgoInput_t *in,
                                   MandomAlgoState_t *state,
                                   const MandomAlgoParam_t *param,
                                   MandomAlgoOutput_t *out);

#ifdef __cplusplus
}
#endif

#endif /* MANDOM_ALGO_API_H */
