/**
 * @file chassis_power_algo.c
 * @brief RoboMaster 全向底盘速度跟踪与 60J 缓冲能量防超功率控制示例
 *
 * 贴合《裁判系统串口协议》0x0201 / 0x0202：
 *   当缓冲能量（满额 60J）跌破警戒线时，必须根据功率模型对电流指令进行二次动态缩放，
 *   防止缓冲能量归零引发底盘 24V 断电或严重扣血惩罚。
 *
 * 参数映射约定：
 *   kp, ki, kd, max_out, max_i -> 底盘轮速/总推力 PI 控制器
 *   aux[0] -> 缓冲能量保护开关（1.0=启用缓冲能量闭环缩放，0.0=关闭）
 *   aux[1] -> 缓冲能量警戒起点 (J)，例如 35.0
 *   aux[2] -> 缓冲能量硬保底阈值 (J)，例如 12.0
 */

#include "../mandom_algo_api.h"
#include <math.h>

static double clamp_val(double v, double limit)
{
    if (limit <= 0.0) return v;
    if (v > limit) return limit;
    if (v < -limit) return -limit;
    return v;
}

MANDOM_EXPORT void Mandom_AlgoStep(const MandomAlgoInput_t *in,
                                   MandomAlgoState_t *state,
                                   const MandomAlgoParam_t *param,
                                   MandomAlgoOutput_t *out)
{
    double dt = (in->dt > 1e-5) ? in->dt : 0.001;
    double err = in->target - in->measure;

    double p_term = param->kp * err;
    state->integral += err * dt;
    double i_max = (param->ki > 1e-6) ? (param->max_i / param->ki) : 0.0;
    state->integral = clamp_val(state->integral, i_max);
    double i_term = param->ki * state->integral;
    double d_term = -param->kd * in->rate;

    double unclamped = p_term + i_term + d_term;
    double raw_cmd = clamp_val(unclamped, param->max_out);
    double final_cmd = raw_cmd;
    double power_scale = 1.0;

    /* 基于 60J 缓冲能量 + 功率上限的闭环缩放护栏 */
    if (param->aux[0] >= 0.5) {
        double warn_j = (param->aux[1] > 1.0) ? param->aux[1] : 35.0;
        double min_j  = (param->aux[2] > 0.5) ? param->aux[2] : 12.0;
        double buf    = in->buffer_energy;

        /* 估算当前输出下的预测功率 P_est = k_t * |I * w| + k2 * I^2 + P_idle（对齐 RM 四轮总功耗量级） */
        double w_rad = fabs(in->measure) * 10.0; /* 等效轮电机角速度映射 */
        double p_est = 0.00032 * fabs(raw_cmd * w_rad) + 0.00000095 * raw_cmd * raw_cmd + 10.0;
        double p_allow = in->power_limit;

        if (buf < warn_j) {
            double ratio = (buf - min_j) / (warn_j - min_j);
            if (ratio < 0.0) ratio = 0.0;
            if (ratio > 1.0) ratio = 1.0;
            /* 缓冲能量越低，允许功率越贴近甚至略低于上限，留出回充空间 */
            p_allow = in->power_limit * (0.72 + 0.28 * ratio);
        } else {
            /* 缓冲能量充足时允许短时小幅爆发 */
            p_allow = in->power_limit * 1.15;
        }

        if (p_est > p_allow && p_est > 10.0) {
            power_scale = sqrt(p_allow / p_est);
            if (power_scale < 0.15) power_scale = 0.15;
            final_cmd *= power_scale;
            /* 同步衰减积分，避免限功率期间积分继续疯狂累加 */
            state->integral *= 0.96;
        }
    }

    state->prev_err = err;
    state->last_out = final_cmd;
    state->tick++;

    out->cmd_out    = final_cmd;
    out->p_term     = p_term;
    out->i_term     = i_term;
    out->d_term     = d_term;
    out->aux_out[0] = power_scale;
    out->aux_out[1] = unclamped; /* 控制器原始未限幅输出 */
    out->aux_out[2] = raw_cmd;   /* 限幅后、限功率前输出 */
}
