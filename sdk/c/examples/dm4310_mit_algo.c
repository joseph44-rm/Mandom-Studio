/**
 * @file dm4310_mit_algo.c
 * @brief 达妙 DM4310 关节电机 MIT 模式过坎/冲击抗扰控制示例
 *
 * 参数映射约定：
 *   kp -> 位置刚度 Kp (N·m/rad)
 *   kd -> 速度阻尼 Kd (N·m·s/rad)
 *   kf -> 冲击检测自适应附加阻尼增益
 *   max_out -> 电机峰值力矩限制 (N·m -> 映射电流)
 *   aux[0] -> 开启冲击自适应阻尼（1.0=开启，0.0=纯固定MIT参数）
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
    double pos_err = in->target - in->measure;
    double vel_err = 0.0 - in->rate;

    double kp_eff = param->kp;
    double kd_eff = param->kd;

    /* 过坎大冲击自适应变阻尼策略：角速度突增时临时压低刚度、拉高阻尼吸收能量 */
    if (param->aux[0] >= 0.5 && fabs(in->rate) > 6.0) {
        double excess = fabs(in->rate) - 6.0;
        if (excess > 12.0) excess = 12.0;
        kp_eff *= (1.0 - 0.03 * excess);
        kd_eff += param->kf * excess;
    }

    double p_term = kp_eff * pos_err;
    double d_term = kd_eff * vel_err;
    double i_term = 0.0; /* MIT 模式通常用 T_ff 前馈替代大积分 */

    double torque = clamp_val(p_term + d_term + i_term, param->max_out);

    state->prev_err = pos_err;
    state->last_out = torque;
    state->tick++;

    out->cmd_out    = torque;
    out->p_term     = p_term;
    out->i_term     = i_term;
    out->d_term     = d_term;
    out->aux_out[0] = kd_eff;
}
