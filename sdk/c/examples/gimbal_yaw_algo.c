/**
 * @file gimbal_yaw_algo.c
 * @brief RoboMaster 云台 Yaw 轴自瞄控制示例（含常见切目标甩头 Bug 与稳态修复开关）
 *
 * 参数映射约定：
 *   kp, ki, kd, kf, max_out, max_i -> PID 与前馈主参数
 *   aux[0] -> 目标变化率斜坡限制 (deg/s)，<= 0 表示不限制（原版易引发阶跃过冲）
 *   aux[1] -> 切目标抗积分饱和阈值 (deg)，> 0 时大误差自动冻结积分并抑制反冲
 *   aux[2] -> 微分先行开关 (1.0=仅对实际角速度/测量值微分，0.0=对误差微分)
 */

#include "../mandom_algo_api.h"
#include <math.h>

static double clamp_val(double v, double limit)
{
    if (limit <= 0.0) {
        return v;
    }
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

    if (state->tick == 0u) {
        state->filtered_target = in->target;
        state->prev_target     = in->target;
        state->prev_err        = in->target - in->measure;
    }

    /* 1. 目标斜坡规划（抑制自瞄切换装甲板瞬间的 40°+ 大阶跃） */
    double target_used = in->target;
    if (param->aux[0] > 0.0) {
        double max_step = param->aux[0] * dt;
        double diff     = in->target - state->filtered_target;
        diff = clamp_val(diff, max_step);
        state->filtered_target += diff;
        target_used = state->filtered_target;
    } else {
        state->filtered_target = in->target;
    }

    double err = target_used - in->measure;

    /* 2. P 项 */
    double p_term = param->kp * err;

    /* 3. I 项（含变速积分 / 抗饱和：大误差阶段或输出已打满时不继续累积积分） */
    double anti_windup_thresh = param->aux[1];
    double target_jump = fabs(in->target - state->prev_target);
    if (anti_windup_thresh > 0.0) {
        if (target_jump > 15.0) {
            state->integral *= 0.25; /* 切目标瞬间快速衰减历史积分，消除反向过冲 */
        }
        if (fabs(err) < anti_windup_thresh && fabs(state->last_out) < param->max_out * 0.95) {
            state->integral += err * dt;
        }
    } else {
        /* 原版写法：无条件积分，极易在大阶跃阶段严重饱和 */
        state->integral += err * dt;
    }
    state->integral = clamp_val(state->integral, (param->ki > 1e-6) ? (param->max_i / param->ki) : 0.0);
    double i_term = param->ki * state->integral;

    /* 4. D 项（微分先行 vs 对误差直接微分） */
    double d_raw;
    if (param->aux[2] >= 0.5) {
        /* 微分先行：直接使用平滑后的陀螺仪角速度阻尼，彻底消除目标阶跃引起的微分尖峰 */
        d_raw = -param->kd * in->rate;
    } else {
        d_raw = param->kd * ((err - state->prev_err) / dt);
    }
    double d_term = 0.7 * state->prev_d + 0.3 * d_raw;

    /* 5. 前馈项（抑制视觉丢帧时的预测尖刺） */
    double target_vel = (target_used - state->prev_target) / dt;
    target_vel = clamp_val(target_vel, 350.0);
    double ff_term = param->kf * target_vel;

    double total = clamp_val(p_term + i_term + d_term + ff_term, param->max_out);

    state->prev_err    = err;
    state->prev_target = target_used;
    state->prev_d      = d_term;
    state->last_out    = total;
    state->tick++;

    out->cmd_out   = total;
    out->p_term    = p_term;
    out->i_term    = i_term;
    out->d_term    = d_term;
    out->aux_out[0] = target_used;
}
